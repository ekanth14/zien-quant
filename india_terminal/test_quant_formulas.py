"""Research-note formulas against the note's own worked numbers. Run: python -m unittest india_terminal.test_quant_formulas"""
import math
import unittest

import numpy as np

from . import quant_formulas as Q

SLEEVES = dict(mu=[0.185, 0.173, 0.14], vols=[0.15, 0.11, 0.12],
               corr=[[1, 0.25, 0.10], [0.25, 1, 0.15], [0.10, 0.15, 1]])


class CostTable(unittest.TestCase):
    """Section 2's post-April 2026 cost table, row by row (rupees)."""

    def check(self, row, stt, other, brokerage, explicit, slippage, all_in, **extra):
        for key, want in dict(stt=stt, other=other, brokerage=brokerage, explicit=explicit, slippage=slippage,
                              all_in=all_in, **extra).items():
            self.assertAlmostEqual(row[key], want, delta=0.011, msg=key)

    def test_equity_delivery_nifty50(self):
        r = Q.round_trip_cost("delivery", 10_00_000, slip_bps=2.5)
        self.check(r, 2000.00, 240.74, 0.0, 2240.74, 500.00, 2740.74, explicit_bps=22.41, all_in_bps=27.41)

    def test_equity_delivery_smallcap(self):
        r = Q.round_trip_cost("delivery", 10_00_000, slip_bps=25)
        self.check(r, 2000.00, 240.74, 0.0, 2240.74, 5000.00, 7240.74, all_in_bps=72.41)

    def test_equity_intraday(self):
        r = Q.round_trip_cost("intraday", 10_00_000, slip_bps=4)
        self.check(r, 250.00, 112.01, 40.0, 402.01, 800.00, 1202.01, explicit_bps=4.02, all_in_bps=12.02)

    def test_nifty_futures_before_and_after_the_stt_hike(self):
        cv = 26000 * 65
        pre = Q.round_trip_cost("futures_pre", cv, units=65, slip_points=0.75)
        self.check(pre, 338.00, 117.98, 40.0, 495.98, 97.50, 593.48, breakeven_points=9.13, explicit_points=7.63)
        post = Q.round_trip_cost("futures", cv, units=65, slip_points=0.75)
        self.check(post, 845.00, 117.98, 40.0, 1002.98, 97.50, 1100.48, breakeven_points=16.93, explicit_points=15.43)
        self.assertAlmostEqual(post["explicit_bps"], 5.93, delta=0.01)

    def test_straddles(self):
        one = Q.round_trip_cost("options", 150 * 65, legs=2, units=65, slip_points=0.5)
        self.check(one, 29.25, 31.38, 80.0, 140.63, 130.00, 270.63, breakeven_points=2.08)
        self.assertAlmostEqual(one["explicit_pct"], 0.72, delta=0.01)
        five = Q.round_trip_cost("options", 150 * 325, legs=2, units=325, slip_points=0.5)
        self.check(five, 146.25, 99.31, 80.0, 325.56, 650.00, 975.56, breakeven_points=1.50)

    def test_iron_condors(self):
        one = Q.round_trip_cost("options", 75 * 65, legs=4, units=65, slip_points=0.4)
        self.check(one, 29.25, 45.78, 160.0, 235.03, 208.00, 443.03, breakeven_points=1.70)
        self.assertAlmostEqual(one["all_in_pct"], 2.27, delta=0.01)
        five = Q.round_trip_cost("options", 75 * 325, legs=4, units=325, slip_points=0.4)
        self.check(five, 146.25, 113.71, 160.0, 419.96, 1040.00, 1459.96, breakeven_points=1.12)
        self.assertAlmostEqual(five["explicit_pct"], 0.43, delta=0.01)


class DeflatedSharpeTable(unittest.TestCase):
    """Section 5's table: T = 1,260 days, annual trial-Sharpe variance V = 0.25."""

    def row(self, sr, n, skew, kurt, hurdle, dsr, verdict, years):
        r = Q.deflated_sharpe(sr, n, 0.25, 1260, skew, kurt)
        self.assertAlmostEqual(r["hurdle_annual"], hurdle, delta=0.006)
        self.assertAlmostEqual(r["dsr"], dsr, delta=0.0006)
        self.assertEqual(r["pass"], verdict)
        self.assertAlmostEqual(r["min_track_record_years"], years, delta=0.02)

    def test_normal_equities(self):
        self.row(1.50, 1, 0, 3, 0.00, 0.9996, True, 1.21)
        self.row(1.50, 50, 0, 3, 1.14, 0.7902, False, 20.76)
        self.row(2.00, 50, 0, 3, 1.14, 0.9725, True, 3.68)

    def test_short_volatility_vrp(self):
        self.row(1.50, 1, -1.5, 8, 0.00, 0.9991, True, 1.40)
        self.row(1.50, 50, -1.5, 8, 1.14, 0.7739, False, 23.92)
        self.row(2.00, 200, -1.5, 8, 1.38, 0.8945, False, 8.64)


class PortfolioSection7(unittest.TestCase):
    def test_three_sleeve_statistics(self):
        s = Q.portfolio_stats([0.55, 0.30, 0.15], SLEEVES["mu"], SLEEVES["vols"], SLEEVES["corr"], rf=0.065)
        self.assertAlmostEqual(s["return"], 0.1746, delta=0.0001)
        self.assertAlmostEqual(s["vol"], 0.1003, delta=0.0002)
        self.assertAlmostEqual(s["sharpe"], 1.09, delta=0.01)
        self.assertAlmostEqual(s["cvar95_daily"], -0.0134, delta=0.0002)

    def test_kelly_leverage(self):
        full = Q.kelly(SLEEVES["mu"], SLEEVES["vols"], SLEEVES["corr"], rf=0.065)
        self.assertAlmostEqual(full["leverage"], 14.55, delta=0.05)
        self.assertAlmostEqual(Q.kelly(SLEEVES["mu"], SLEEVES["vols"], SLEEVES["corr"], 0.065, 0.25)["leverage"], 3.64, delta=0.02)

    def test_collateral_5050(self):
        c = Q.collateral_5050(55_00_000, 45_00_000)
        self.assertAlmostEqual(c["non_cash"] / 1e5, 44.0, delta=0.01)
        self.assertAlmostEqual(c["cash_equivalent"] / 1e5, 41.6, delta=0.05)
        self.assertAlmostEqual(c["usable_margin"] / 1e5, 83.2, delta=0.1)
        self.assertAlmostEqual(c["peak_margin_ceiling"] / 1e5, 29.1, delta=0.1)

    def test_drawdown_deleveraging_rule(self):
        self.assertEqual(Q.drawdown_exposure(-0.02), 1.0)
        self.assertAlmostEqual(Q.drawdown_exposure(-0.12), 0.35)
        self.assertAlmostEqual(Q.drawdown_exposure(-0.085), 0.675)
        self.assertEqual(Q.drawdown_exposure(-0.20), 0.20)

    def test_monte_carlo_deleveraging_cuts_the_tail_for_a_small_cost(self):
        mc = Q.monte_carlo(0.1746, 0.1003, paths=4000, seed=3)
        un, man = mc["unmanaged"], mc["managed"]
        self.assertAlmostEqual(un["median_cagr"], 0.1858, delta=0.006)          # note: 18.58 %
        self.assertAlmostEqual(un["dd_p95"], -0.1485, delta=0.012)              # note: -14.85 %
        self.assertAlmostEqual(un["dd_p99"], -0.1856, delta=0.02)               # note: -18.56 %
        self.assertGreater(man["dd_p99"], un["dd_p99"] + 0.03)                  # note: -12.59 %
        self.assertLess(un["median_cagr"] - man["median_cagr"], 0.012)          # note: 36 bps


class Microstructure(unittest.TestCase):
    def test_avellaneda_stoikov_skews_against_inventory(self):
        flat = Q.avellaneda_stoikov(100, 0, 0.1, 2.0, 1.0, 1.5)
        long = Q.avellaneda_stoikov(100, 5, 0.1, 2.0, 1.0, 1.5)
        self.assertAlmostEqual(flat["reservation"], 100)
        self.assertAlmostEqual(long["reservation"], 100 - 5 * 0.1 * 4 * 1.0)
        self.assertAlmostEqual(flat["spread"], 0.1 * 4 + 20 * math.log(1 + 0.1 / 1.5))
        self.assertLess(long["ask"], flat["ask"])

    def test_order_flow_imbalance(self):
        books = [(100.0, 500, 100.1, 400), (100.0, 700, 100.1, 400), (100.05, 300, 100.1, 200), (100.05, 300, 100.15, 600)]
        r = Q.order_flow_imbalance(books)
        # bid size added at an unchanged bid (+200); bid up and the ask queue shrinking (+300 +200);
        # ask up, so the old ask queue counts as pressure removed (+200)
        self.assertEqual(r["events"], [200, 500, 200])
        self.assertEqual(r["ofi"], 900)

    def test_impact_cost(self):
        asks, bids = [(100.1, 100), (100.2, 100)], [(100.0, 100)]
        self.assertAlmostEqual(Q.impact_cost(asks, bids, 100.1 * 100), (100.1 - 100.05) / 100.05 * 100)
        self.assertIsNone(Q.impact_cost(asks, bids, 1e9))

    def test_implied_correlation_recovers_a_known_correlation(self):
        w, s, rho = np.array([0.5, 0.3, 0.2]), np.array([0.25, 0.30, 0.35]), 0.6
        own = np.sum(w ** 2 * s ** 2)
        index_var = own + rho * (np.sum(w * s) ** 2 - own)
        self.assertAlmostEqual(Q.implied_correlation(math.sqrt(index_var), w, s), rho)


class StatArb(unittest.TestCase):
    def setUp(self):
        self.rng = np.random.default_rng(5)

    def ou(self, n=600, b=-0.1):
        s = [0.0]
        for _ in range(n - 1):
            s.append(s[-1] + b * s[-1] + self.rng.normal(0, 1))
        return np.array(s)

    def test_half_life_of_a_known_process(self):
        fit = Q.ou_fit(self.ou(4000, -0.1))
        self.assertAlmostEqual(fit["half_life"], -math.log(2) / math.log(0.9), delta=0.8)

    def test_hurst_separates_mean_reversion_from_a_random_walk(self):
        walk = np.cumsum(self.rng.normal(0, 1, 3000))
        self.assertAlmostEqual(Q.generalized_hurst(walk), 0.5, delta=0.08)
        self.assertLess(Q.generalized_hurst(self.ou(3000, -0.2)), 0.45)

    def test_adf_and_engle_granger(self):
        self.assertLess(Q.adf(self.ou(500, -0.15))["p"], 0.01)
        self.assertGreater(Q.adf(np.cumsum(self.rng.normal(0, 1, 500)))["p"], 0.10)
        x = np.cumsum(self.rng.normal(0, 1, 500)) + 100
        y = 1.5 * x + self.ou(500, -0.2)
        eg = Q.engle_granger(y, x)
        self.assertAlmostEqual(eg["beta"], 1.5, delta=0.05)
        self.assertLess(eg["p"], 0.05)
        crit = Q.mackinnon_critical(2, 10**6)
        self.assertAlmostEqual(Q.mackinnon_p(crit[0.05], 2, 10**6), 0.05, delta=1e-6)

    def test_benjamini_hochberg(self):
        self.assertEqual(Q.benjamini_hochberg([0.001, 0.008, 0.039, 0.041, 0.6]), [True, True, False, False, False])

    def test_sue(self):
        eps = [1, 1, 1, 1, 1.1, 1.0, 1.2, 0.9, 1.3, 1.05, 1.25, 1.0, 2.0]
        out = Q.sue(eps)
        self.assertIsNone(out[3])
        self.assertGreater(out[-1], 3)


class Volatility(unittest.TestCase):
    def test_bsm_put_call_parity_and_delta_strikes(self):
        c = Q.bsm(26000, 26000, 6 / 365, 0.15, kind="call")
        p = Q.bsm(26000, 26000, 6 / 365, 0.15, kind="put")
        self.assertAlmostEqual(c["price"] - p["price"], 26000 - 26000 * math.exp(-0.065 * 6 / 365), delta=0.01)
        leg = Q.strike_for_delta(26000, 6 / 365, 0.15, 0.16, "call")
        self.assertAlmostEqual(leg["delta"], 0.16, delta=0.03)
        self.assertGreater(leg["strike"], 26000)
        self.assertEqual(leg["strike"] % 50, 0)

    def test_vrp(self):
        r = Q.variance_risk_premium(15.0, [0.01, -0.01] * 10)
        self.assertAlmostEqual(r["implied_var"], 0.0225)
        self.assertAlmostEqual(r["realized_var"], 0.0252)
        t = Q.vrp_tstat([1.016e-4] * 50 + [1.0e-4] * 50, [0.767e-4] * 50 + [0.8e-4] * 50)
        self.assertGreater(t["t"], 10)

    def test_regimes_and_hmm(self):
        up = list(np.linspace(20000, 26000, 260))
        self.assertEqual(Q.regime_rule(up, 14)["regime"], 1)
        down = list(np.linspace(26000, 21000, 260))
        self.assertEqual(Q.regime_rule(down, 28)["regime"], 3)
        self.assertEqual(Q.regime_rule(up, 22)["regime"], 2)
        rng = np.random.default_rng(2)
        X = np.vstack([rng.normal([0.001, 0.1], 0.01, (200, 2)), rng.normal([-0.002, 0.3], 0.01, (200, 2))])
        hmm = Q.GaussianHMM(2, 40).fit(X)
        post = hmm.filtered(X)
        self.assertGreater(abs(post[:200, 0].mean() - post[200:, 0].mean()), 0.8)


class Factors(unittest.TestCase):
    def test_normalized_momentum_and_composite(self):
        score = Q.nse_normalized_momentum([0.5, 0.2, -0.1, 0.0], [0.3, 0.1, -0.2, 0.05], [0.25, 0.25, 0.25, 0.25])
        self.assertGreater(score[0], 1)
        self.assertLess(score[2], 1)
        self.assertTrue(all(s > 0 for s in score))
        comp = Q.factor_composite({"momentum": [1.0, None], "value": [0.0, 2.0]}, {"momentum": 0.5, "value": 0.5})
        self.assertEqual(comp, [0.5, 2.0])


if __name__ == "__main__":
    unittest.main()
