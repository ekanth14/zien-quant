"""Action Desk and Strategy Lab: causality, fills and statistical honesty."""
import math
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "marketscope"))

import action_desk as desk  # noqa: E402
import strategy_lab as lab  # noqa: E402


def series(n=420, seed=3):
    """Deterministic test candles (a fixture, never served by the app)."""
    out, price, state = [], 100.0, seed
    for i in range(n):
        state = (state * 1103515245 + 12345) % 2**31
        drift = math.sin(i / 23) * 0.012 + ((state % 1000) / 1000 - 0.5) * 0.03
        o = price
        c = max(1.0, o * (1 + drift))
        h, l = max(o, c) * 1.006, min(o, c) * 0.994
        out.append({"t": 1_600_000_000 + i * 86400, "o": o, "h": h, "l": l, "c": c,
                    "v": 1e6 * (1 + (state % 7) / 3), "closed": True})
        price = c * (1 + ((state % 11) - 5) / 2000)
    return out


class ActionDeskTests(unittest.TestCase):
    def test_models_are_causal(self):
        c = series()
        full = desk.pm_scores(desk.model_votes(c))
        for cut in (80, 200, 333):
            part = desk.pm_scores(desk.model_votes(c[:cut]))
            self.assertEqual(part, full[:cut], f"score at bar {cut - 1} changed when future bars were added")

    def test_paper_book_fills_at_next_open(self):
        c = series()
        scores = desk.pm_scores(desk.model_votes(c))
        book = desk.paper_book(c, scores, fee=0.0)
        self.assertTrue(book["trades"])
        times = {x["t"]: i for i, x in enumerate(c)}
        for tr in book["trades"]:
            i = times[tr["entry_t"]]
            self.assertEqual(tr["entry_px"], c[i]["o"])
            self.assertGreaterEqual(scores[i - 1], desk.BUY_AT)

    def test_forming_bar_is_ignored(self):
        c = series()
        base = desk.analyze(c, with_scoreboard=False)
        forming = dict(c[-1], t=c[-1]["t"] + 86400, c=c[-1]["c"] * 3, h=c[-1]["c"] * 3, closed=False)
        moved = desk.analyze(c + [forming], with_scoreboard=False)
        self.assertEqual(base["decision"], moved["decision"])
        self.assertIsNotNone(moved["forming_bar"])

    def test_insufficient_history_is_reported(self):
        with self.assertRaises(desk.InsufficientData):
            desk.analyze(series(40))

    def test_permutation_p_is_bounded_and_perfect_rule_is_significant(self):
        fwd = [0.01 if i % 2 else -0.01 for i in range(400)]
        perfect = [1 if f > 0 else -1 for f in fwd]
        p = desk.permutation_p(perfect, fwd, trials=200)
        self.assertLess(p, 0.01)
        self.assertGreater(p, 0)
        self.assertIsNone(desk.permutation_p([0] * 10, [0.1] * 10))

    def test_scoreboard_uses_bonferroni(self):
        c = series()
        sb = desk.scoreboard(c, desk.model_votes(c), desk.pm_scores(desk.model_votes(c)))
        self.assertAlmostEqual(sb["bonferroni_threshold"], 0.05 / 5)
        self.assertEqual(len(sb["rows"]), 5)

    def test_scanner_rank_marks_at_most_five_eligible_picks(self):
        rows = [{"symbol": f"S{i}", "momentum": i, "r5": i / 100, "turnover": 1e9, "atr_pct": 0.02,
                 "eligible": i % 2 == 0} for i in range(14)]
        ranked = desk.rank_universe(rows)
        picks = [r for r in ranked if r["pick"]]
        self.assertEqual(len(picks), 5)
        self.assertTrue(all(r["eligible"] for r in picks))

    def test_yahoo_parser_drops_invalid_candles(self):
        raw = {"chart": {"result": [{"timestamp": [1, 2, 3], "indicators": {"quote": [{
            "open": [10, None, 10], "high": [11, 11, 9], "low": [9, 9, 8], "close": [10.5, 10, 10], "volume": [5, 5, 5]}]}}]}}
        self.assertEqual([c["t"] for c in desk.parse_yahoo_chart(raw, "1d", now=10**10)], [1])


class StrategyLabTests(unittest.TestCase):
    def test_every_strategy_is_causal(self):
        c = series()
        C, H, L = [x["c"] for x in c], [x["h"] for x in c], [x["l"] for x in c]
        for key, _, _, _, fn in lab.STRATEGIES:
            full = fn(c, C, H, L)
            cut = 300
            part = fn(c[:cut], C[:cut], H[:cut], L[:cut])
            self.assertEqual(part, full[:cut], f"{key} looks ahead")

    def test_run_lab_reports_every_strategy_with_bonferroni(self):
        result = lab.run_lab(series())
        self.assertEqual(len(result["strategies"]), len(lab.STRATEGIES))
        self.assertAlmostEqual(result["bonferroni_threshold"], 0.05 / len(lab.STRATEGIES))
        for row in result["strategies"]:
            self.assertTrue(row["p_value"] is None or 0 < row["p_value"] <= 1)
            self.assertLessEqual(row["max_dd"], 0)

    def test_always_long_matches_buy_and_hold_without_fees(self):
        c = series()
        r = lab.bar_returns(c, [1] * len(c), 0.0)
        eq = 1.0
        for x in r[1:]:
            eq *= 1 + x
        # Decision at close 0 fills at open 1 (no lookahead).
        self.assertAlmostEqual(eq, c[-1]["c"] / c[1]["o"], places=9)

    def test_short_history_is_rejected(self):
        with self.assertRaises(desk.InsufficientData):
            lab.run_lab(series(300))


if __name__ == "__main__":
    unittest.main()
