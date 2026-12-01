"""Quant analytics, portfolio risk and the extended Strategy Lab."""
import math
import random
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "marketscope"))

import portfolio  # noqa: E402
import quant_analytics as qa  # noqa: E402
import strategy_lab as lab  # noqa: E402
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_action_desk import series  # noqa: E402


def gbm(n=700, mu=0.0004, sigma=0.015, seed=1, start=1_600_000_000):
    rng, p, out = random.Random(seed), 100.0, []
    for i in range(n):
        o = p
        p = o * math.exp(rng.gauss(mu - sigma ** 2 / 2, sigma))
        out.append({"t": start + i * 86400, "o": o, "h": max(o, p) * (1 + abs(rng.gauss(0, 0.004))),
                    "l": min(o, p) * (1 - abs(rng.gauss(0, 0.004))), "c": p, "v": 1e6, "closed": True})
    return out


class AnalyticsTests(unittest.TestCase):
    def test_analyze_sections_and_sanity(self):
        c = gbm()
        a = qa.analyze(c, "1d", gbm(seed=2))
        for key in ("distribution", "volatility", "garch", "risk", "market", "character", "monte_carlo"):
            self.assertIn(key, a)
        v = a["volatility"]["w20"]
        for name, value in v.items():
            self.assertTrue(0.05 < value < 0.6, (name, value))
        self.assertEqual(a["garch"]["status"], "OK")
        self.assertLess(a["garch"]["persistence"], 1)
        self.assertLessEqual(a["risk"]["cvar95_hist"], a["risk"]["var95_hist"])
        self.assertLessEqual(a["risk"]["var99_hist"], a["risk"]["var95_hist"])
        mc = a["monte_carlo"]
        self.assertLessEqual(mc["return"]["5"], mc["return"]["50"])
        self.assertLessEqual(mc["return"]["50"], mc["return"]["95"])
        self.assertEqual(sum(a["distribution"]["histogram"]["counts"]), len(c) - 1)

    def test_beta_of_a_levered_copy(self):
        bench = gbm(seed=3)
        lever = [dict(bench[0])]
        for prev, cur in zip(bench, bench[1:]):
            r = cur["c"] / prev["c"] - 1
            p = lever[-1]["c"] * (1 + 2 * r)
            lever.append({**cur, "o": lever[-1]["c"], "c": p, "h": max(p, lever[-1]["c"]) * 1.001,
                          "l": min(p, lever[-1]["c"]) * 0.999})
        m = qa.market_relation(lever, bench, 252)
        self.assertAlmostEqual(m["beta"], 2.0, places=6)
        self.assertAlmostEqual(m["correlation"], 1.0, places=6)

    def test_chi2_survival(self):
        self.assertAlmostEqual(qa.chi2_sf(11.0705, 5), 0.05, places=3)
        self.assertAlmostEqual(qa.chi2_sf(5.9915, 2), 0.05, places=3)

    def test_insufficient_history(self):
        with self.assertRaises(Exception):
            qa.analyze(gbm(60))


class PortfolioTests(unittest.TestCase):
    def setUp(self):
        self.series = {f"S{i}": gbm(400, sigma=0.01 + 0.005 * i, seed=10 + i) for i in range(5)}

    def test_weights_are_valid_and_min_variance_is_lowest(self):
        out = portfolio.analyze(self.series)
        vols = {}
        for w in out["weightings"]:
            weights = list(w["weights"].values())
            self.assertAlmostEqual(sum(weights), 1.0, places=6)
            self.assertTrue(all(x >= -1e-12 for x in weights))
            vols[w["name"]] = w["ann_vol"]
        # The capped solution must beat equal weight (feasible under the cap) ...
        self.assertLessEqual(vols["Minimum variance"], vols["Equal weight"] + 1e-9)
        # ... and the uncapped solver must beat every scheme.
        days, rets = portfolio.aligned_returns(self.series)
        symbols = sorted(rets)
        cov, _, _ = portfolio.covariance(rets, symbols)
        free = portfolio.portfolio_vol(cov, portfolio.min_variance(cov, cap=1.0)) * math.sqrt(252)
        self.assertLessEqual(free, min(vols.values()) + 1e-6)

    def test_risk_parity_equalises_contributions(self):
        out = portfolio.analyze(self.series)
        rp = next(w for w in out["weightings"] if w["name"] == "Risk parity")
        rc = list(rp["risk_contrib"].values())
        self.assertLess(max(rc) - min(rc), 1e-3)

    def test_correlation_matrix_is_symmetric_with_unit_diagonal(self):
        m = portfolio.analyze(self.series)["correlation"]
        for i in range(len(m)):
            self.assertAlmostEqual(m[i][i], 1.0, places=9)
            for j in range(len(m)):
                self.assertAlmostEqual(m[i][j], m[j][i], places=12)


class ExtendedLabTests(unittest.TestCase):
    def test_lab_has_25_causal_strategies_and_validation(self):
        c = series(700)
        result = lab.run_lab(c)
        self.assertEqual(len(result["strategies"]), 25)
        self.assertAlmostEqual(result["bonferroni_threshold"], 0.05 / 25)
        self.assertEqual(result["walk_forward"]["status"], "OK")
        for row in result["strategies"]:
            for k in ("psr", "dsr"):
                self.assertTrue(row[k] is None or 0 <= row[k] <= 1)
            if row["psr"] is not None and row["dsr"] is not None:
                self.assertLessEqual(row["dsr"], row["psr"] + 1e-12)
        C, H, L = [x["c"] for x in c], [x["h"] for x in c], [x["l"] for x in c]
        for key, _, _, _, fn in lab.STRATEGIES:
            self.assertEqual(fn(c[:500], C[:500], H[:500], L[:500]), fn(c, C, H, L)[:500], f"{key} looks ahead")

    def test_probabilistic_sharpe(self):
        st = {"sr": 0.1, "skew": 0.0, "kurt": 3.0, "n": 400}
        self.assertGreater(lab.probabilistic_sharpe(st, 0.0), 0.97)
        self.assertAlmostEqual(lab.probabilistic_sharpe(st, 0.1), 0.5)


if __name__ == "__main__":
    unittest.main()
