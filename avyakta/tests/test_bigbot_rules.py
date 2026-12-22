"""Arithmetic of the Big Player Paper Bot (bigbot_rules.py): levels, first touches, sizes and charges."""
import json
import random
import sys
import unittest
from collections import Counter
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import bigbot as B          # noqa: E402
from india_terminal import bigbot_rules as R    # noqa: E402

A, B6 = D("0.003"), D("0.006")
TOTAL = lambda side, price, qty: B.mis_charges(side, price, qty)["total"]      # noqa: E731


class Levels(unittest.TestCase):
    def test_the_stated_prices_at_100_rupees(self):
        for d, stop, want in ((1, A, ("99.70", "101")), (1, B6, ("99.40", "101")), (-1, A, ("100.30", "99")), (-1, B6, ("100.60", "99"))):
            self.assertEqual(R.levels(d, D(100), stop), tuple(map(D, want)))

    def test_exact_touches_count_on_both_sides_and_for_both_stops(self):
        for d in (1, -1):
            for stop in (A, B6):
                low, high = R.levels(d, D(100), stop)
                step = D("0.01") * d
                self.assertEqual(R.touch(d, D(100), low, stop), "stop")
                self.assertEqual(R.touch(d, D(100), high, stop), "target")
                self.assertIsNone(R.touch(d, D(100), low + step, stop))
                self.assertIsNone(R.touch(d, D(100), high - step, stop))

    def test_awkward_prices_stay_exact(self):
        """313.6 x 1.01 has no finite binary form; the comparison is on decimals without a division."""
        entry = D("313.6")
        for d in (1, -1):
            stop, target = R.levels(d, entry, A)
            self.assertEqual((R.touch(d, entry, stop, A), R.touch(d, entry, target, A)), ("stop", "target"))
            self.assertIsNone(R.touch(d, entry, stop + d * D("0.0000001"), A))

    def test_the_four_baseline_rules_are_the_ones_agreed(self):
        want = {"follow_a": (True, A), "follow_b": (True, B6), "reverse_a": (False, A), "reverse_b": (False, B6)}
        self.assertEqual({k: (R.STRATEGIES[k].follow, R.STRATEGIES[k].stop) for k in R.BASELINE}, want)
        for k in R.BASELINE:
            s = R.STRATEGIES[k]
            self.assertEqual((s.target, s.hold, s.clue, s.only, s.in_atr, s.fitted(None)), (D("0.01"), 3600, None, None, False, s))
            self.assertEqual((s.side("UP"), s.side("DOWN")), (1, -1) if s.follow else (-1, 1))
        self.assertFalse({"reverse_a", "reverse_b", "fade_stretch"} & set(R.SELECTABLE))
        with self.assertRaises(ValueError):
            R.STRATEGIES["follow_a"].side("PEAK")

    def test_rounding_to_the_tick_changes_no_outcome(self):
        rnd = random.Random(7)
        for _ in range(4000):
            tick = D(rnd.choice(("0.01", "0.05", "0.10", "0.50")))
            entry, d, stop = tick * rnd.randint(1200, 40000), rnd.choice((1, -1)), rnd.choice((A, B6))
            price = R.to_grid(entry * (1 + D(rnd.randint(-150, 150)) / 10000), tick, True)
            s, t = R.grid_levels(d, entry, stop, D("0.01"), tick)
            rounded = "stop" if d * (price - s) <= 0 else "target" if d * (price - t) >= 0 else None
            self.assertEqual(rounded, R.touch(d, entry, price, stop), (entry, d, stop, price, tick))

    def test_no_target(self):
        self.assertEqual(R.grid_levels(1, D(200), D("0.0175"), None, D("0.05")), (D("196.50"), None))
        self.assertIsNone(R.touch(1, D(200), D(400), D("0.0175"), None))
        self.assertEqual(R.bar_touch(1, D(200), D(201), D(400), D(190), D("0.0175"), None), "stop")


class FirstTouch(unittest.TestCase):
    def go(self, prices, d=1, stop=A, hold=3600):
        return R.first_touch([(30 * i, D(p)) for i, p in enumerate(prices)], d, D(prices[0]), stop, hold=hold)

    def test_the_first_level_wins_whatever_comes_later(self):
        self.assertEqual(self.go(["100", "99.6", "102"]).exit, "stop")
        self.assertEqual(self.go(["100", "101.2", "95"]).exit, "target")
        self.assertEqual((self.go(["100", "99.6"], -1).exit, self.go(["100", "101.2"], -1).exit), ("incomplete", "stop"))

    def test_a_level_reached_by_the_last_sample_is_not_a_time_exit(self):
        flat = ["100"] * 120
        self.assertEqual(self.go(flat + ["101"]), R.Outcome("target", 3600, D(101), D(1)))
        self.assertEqual(self.go(flat + ["99.7"]).exit, "stop")
        self.assertEqual((self.go(flat + ["100.5"]).exit, self.go(flat + ["100.5"]).move), ("time", D("0.5")))

    def test_an_unfinished_hour_is_never_a_time_exit(self):
        self.assertEqual(self.go(["100"] * 100).exit, "incomplete")
        self.assertTrue(R.complete([30 * i for i in range(121)]))
        self.assertFalse(R.complete([30 * i for i in range(120)]))                      # stops 30 s early
        self.assertFalse(R.complete([30 * i for i in range(121) if i not in (50, 51)]))  # a 90 s hole
        self.assertTrue(R.complete([30 * i for i in range(121) if i != 50]))            # 60 s is allowed

    def test_a_gap_through_the_stop_keeps_the_price_that_was_seen(self):
        o = self.go(["100", "97.5"])
        self.assertEqual((o.exit, o.price, o.move), ("stop", D("97.5"), D("-2.5")))

    def test_bars(self):
        e, g = D(100), D("0.01")
        self.assertEqual(R.bar_touch(1, e, D(100), D("101.5"), D("99.5"), A, g), "ambiguous")
        self.assertEqual(R.bar_touch(1, e, D("99.5"), D("101.5"), D("99.4"), A, g), "stop")      # opened beyond it: that came first
        self.assertEqual(R.bar_touch(1, e, D("101.2"), D("101.5"), D("99.4"), A, g), "target")
        self.assertEqual((R.bar_touch(-1, e, D(100), D("100.4"), D("99.5"), A, g), R.bar_touch(-1, e, D(100), D("100.2"), D("98.9"), A, g)), ("stop", "target"))
        self.assertIsNone(R.bar_touch(1, e, D(100), D("100.5"), D("99.8"), A, g))


class OriginalStudy(unittest.TestCase):
    """The 33 supplied paths must give the outcomes in the supplied files, row by row."""
    @classmethod
    def setUpClass(cls):
        cls.alerts = json.loads((Path(__file__).parent / "fixtures/bigbot/original_33.json").read_text())["alerts"]

    def test_every_supplied_outcome(self):
        rows = Counter()
        for a in self.alerts:
            d, path = 1 if a["call"] == "UP" else -1, [(s, D(p) / 100) for s, p in a["path"]]
            self.assertTrue(R.complete([s for s, _ in path]), a["id"])
            for stop, target, kind, seconds, price, move in a["expected"]:
                o = R.first_touch(path, d, path[0][1], D(stop) / 100, D(target) / 100)
                self.assertEqual((o.exit, o.seconds, o.price * 100), (kind, seconds, price), (a["id"], stop, target))
                self.assertAlmostEqual(float(o.move), float(move), places=5)
                rows[stop, target, kind] += 1
        self.assertEqual(sum(rows.values()), 66 + 132)

    def test_the_reverse_side_is_recomputed_and_not_a_sign_flip(self):
        """In 13 of the 33 hours a 0.3 % stop was hit in both directions: flipping the sign would have called those wins."""
        both = 0
        for a in self.alerts:
            d, path = 1 if a["call"] == "UP" else -1, [(s, D(p) / 100) for s, p in a["path"]]
            with_, against = (R.first_touch(path, x, path[0][1], A) for x in (d, -d))
            both += with_.exit == against.exit == "stop"
        self.assertEqual((len(self.alerts), both), (33, 13))


class Clues(unittest.TestCase):
    def test_distance_from_the_average_price(self):
        c = R.STRATEGIES["fresh_run"].clue
        up = {"vwap": 100, "close": 101, "atr": "0.03"}
        self.assertEqual(c.value("UP", up), D("0.01") / D("0.03"))
        self.assertEqual(c.value("DOWN", up), -c.value("UP", up))
        self.assertTrue(c.passes(D("0.39")) and not c.passes(D("0.4")))
        for missing in ("vwap", "close", "atr"):
            self.assertIsNone(c.value("UP", {**up, missing: None}))

    def test_size_of_the_alert_candle(self):
        s = R.STRATEGIES["fade_stretch"]
        self.assertEqual((s.side("UP"), s.only), (-1, "UP"))
        self.assertTrue(s.clue.passes(s.clue.value("UP", {"open": 100, "close": "102.1", "atr": "0.03"})))
        self.assertFalse(s.clue.passes(s.clue.value("UP", {"open": 100, "close": "102.09", "atr": "0.03"})))

    def test_how_steady_a_candle_was(self):
        up = [(D(100) + i, 10) for i in range(1, 16)]
        self.assertEqual(R.inside_bar([(float(p), v) for p, v in up], 100.0), {"smooth": 1.0, "buying": 1.0})
        self.assertEqual(R.inside_bar([(float(200 - p), v) for p, v in up], 100.0), {"smooth": -1.0, "buying": -1.0})
        saw = [(101 if i % 2 else 100, 10) for i in range(15)]                       # back and forth: 14 steps, no net change
        self.assertEqual(R.inside_bar(saw, 100)["smooth"], 0.0)
        ends = [(100, 10)] * 7 + [(104, 30)] + [(103, 10)] * 7                       # up 4, down 1: 3 of 5
        self.assertEqual(R.inside_bar(ends, 100), {"smooth": .6, "buying": round((30 - 10) / 170, 4)})
        self.assertEqual(R.inside_bar([(100, 0)] * 15, 100), {"smooth": 0.0, "buying": None})
        self.assertEqual(R.inside_bar(up[:12], 100), {"smooth": None, "buying": None})       # too few minutes: unknown, not guessed
        self.assertEqual(R.inside_bar(ends)["smooth"], .6)                           # without an earlier price the first minute is the start

    def test_steadiness_counts_in_the_alerts_direction(self):
        c = R.STRATEGIES["smooth_run"].clue
        self.assertEqual((c.value("UP", {"smooth": .6}), c.value("DOWN", {"smooth": .6}), c.value("DOWN", {"smooth": -.6})), (D("0.6"), D("-0.6"), D("0.6")))
        self.assertIsNone(c.value("UP", {"smooth": None}))
        self.assertIsNone(c.value("UP", {}))
        self.assertTrue(c.passes(D("0.57")) and not c.passes(D("0.5699")))
        self.assertEqual(R.SELECTABLE, ("follow_a", "follow_b", "fresh_run"))        # Smooth run is compared, never offered

    def test_a_volatility_stop_needs_the_stocks_range(self):
        s = R.STRATEGIES["fresh_run"]
        self.assertEqual((s.fitted("0.03").stop, s.fitted("0.03").in_atr), (D("0.015"), False))
        for bad in (None, 0, "-0.01"):
            with self.assertRaises(ValueError):
                s.fitted(bad)

    def test_average_range(self):
        days = [(D(102), D(100), D(101))] * 15
        self.assertAlmostEqual(float(R.average_range(days)), 2 / 101, places=12)
        self.assertIsNone(R.average_range(days[:14]))
        split = days[:7] + [(D(52), D(50), D(51))] * 8                              # an unadjusted 1:2 split is not a 50 % day
        self.assertLess(R.average_range(split), D("0.04"))
        gap = days[:-1] + [(D(111), D(109), D(110))]                                 # the gap from yesterday's close counts
        self.assertAlmostEqual(float(R.average_range(gap)), (13 * 2 / 101 + 10 / 101) / 14, places=12)


class Money(unittest.TestCase):
    BOOK = [(D("100.00"), 400), (D("100.05"), 600), (D("100.10"), 5000)]

    def size(self, d=1, **kw):
        s = kw.pop("strategy", R.STRATEGIES["follow_a"])
        bids = [(D("99.95"), 400), (D("99.90"), 600), (D("99.85"), 5000)]
        args = dict(tick=D("0.05"), spread=D("0.05"), slip_bps=D(2), charges=TOTAL, risk_budget=D(1250), max_notional=D(100000), exposure_room=D(500000),
                    cash=D(500000), depth_share=D("0.25"))
        return R.size(d, self.BOOK if d > 0 else bids, bids if d > 0 else self.BOOK, s, **{**args, **kw})

    def test_a_market_fill_pays_the_book_the_slippage_and_the_worse_tick(self):
        self.assertEqual(R.walk(self.BOOK, 1000, "BUY"), (1000, D("100.03")))
        self.assertEqual(R.market_fill(self.BOOK, 1000, "BUY", D(2), D("0.05")), (1000, D("100.10")))   # 100.03 x 1.0002 = 100.0500 -> up
        self.assertEqual(R.market_fill(self.BOOK, 9000, "BUY", D(0), D("0.05"))[0], 6000)               # never more than is shown
        self.assertEqual(R.worse(D("99.99"), "SELL", D("0.05")), D("99.95"))

    def test_every_limit_holds_and_one_more_share_would_break_one(self):
        rnd, bound = random.Random(3), Counter()
        for _ in range(300):
            kw = dict(risk_budget=D(rnd.randint(50, 3000)), max_notional=D(rnd.randint(2000, 150000)), exposure_room=D(rnd.randint(1000, 200000)), cash=D(rnd.randint(1000, 200000)),
                      strategy=R.STRATEGIES[rnd.choice(R.BASELINE)])
            z = self.size(rnd.choice((1, -1)), **kw)
            bound[z.bound_by] += 1
            if not z.qty:
                continue
            self.assertLessEqual(z.loss_at_stop, kw["risk_budget"])
            self.assertLessEqual(z.notional, min(kw["max_notional"], kw["exposure_room"]))
            self.assertLessEqual(z.notional + z.round_trip, kw["cash"])
            self.assertLessEqual(z.qty, 1500)                                       # a quarter of what is visible
            self.assertEqual(z.allowed[z.bound_by], min(z.allowed.values()))
        self.assertTrue({"risk", "allocation", "exposure", "cash"} <= set(bound), bound)

    def test_the_risk_includes_charges_spread_and_slippage(self):
        z = self.size()
        price_only = z.qty * (z.entry - z.stop)
        self.assertGreater(z.loss_at_stop, price_only + z.round_trip)
        self.assertEqual(z.bound_by, "allocation")
        self.assertEqual(self.size(risk_budget=D(100)).bound_by, "risk")

    def test_a_short_sets_aside_its_full_value(self):
        self.assertLessEqual(self.size(-1, cash=D(20000)).notional, D(20000))

    def test_nothing_fits(self):
        z = self.size(risk_budget=D("0.10"))
        self.assertEqual((z.qty, z.bound_by), (0, "risk"))

    def test_an_unfitted_rule_is_refused(self):
        with self.assertRaises(ValueError):
            self.size(strategy=R.STRATEGIES["fresh_run"])

    def test_the_charges_add_up_and_are_the_sites_own(self):
        for side, price, qty in (("BUY", D("533.55"), 187), ("SELL", D("529.10"), 187), ("SELL", D("3995"), 3)):
            c = B.mis_charges(side, price, qty)
            self.assertAlmostEqual(float(sum(v for k, v in c.items() if k != "total")), float(c["total"]), places=1)
            self.assertEqual(c["stt"] > 0, side == "SELL")
            self.assertEqual(c["stamp"] > 0, side == "BUY")

    def test_break_even_share(self):
        self.assertEqual(round(R.breakeven(A, D(0)), 4), D("0.2308"))
        self.assertEqual(round(R.breakeven(B6, D(0)), 4), D("0.3750"))
        self.assertEqual(round(R.breakeven(A, D("0.0012")), 4), D("0.3231"))
        self.assertEqual(R.breakeven(B6, D("0.0012")), D("0.45"))

    def test_summary(self):
        s = R.summary([D(x) for x in (100, -50, -80, 200)])
        self.assertEqual((s["wins"], s["losses"], s["total"], s["median"], s["largest_loss"], s["drawdown"]), (2, 2, D(170), D(25), D(-80), D(130)))
        self.assertEqual(s["profit_factor"], D(300) / D(130))
        self.assertIsNone(R.summary([D(5)])["profit_factor"])
        self.assertEqual(R.summary([]), {"n": 0})


if __name__ == "__main__":
    unittest.main()
