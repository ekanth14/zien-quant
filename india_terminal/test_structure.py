"""Smart-money structure read (Desk panel). Run: python -m unittest india_terminal.test_structure"""
import json
import math
import random
import unittest
from datetime import datetime

from . import structure as S
from .market import IST
from .quant_api import clean


def bar(t, o, h, l, c, v=1000):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


def daily(closes, start=datetime(2026, 1, 5, 9, 15, tzinfo=IST), spread=1.0):
    """Daily bars from closes: open at the previous close, high / low one `spread` outside the body."""
    out, prev = [], closes[0]
    for i, c in enumerate(closes):
        t = start.timestamp() + i * 86400
        out.append(bar(t, prev, max(prev, c) + spread, min(prev, c) - spread, c))
        prev = c
    return out


class Swings(unittest.TestCase):
    def test_pivot_is_confirmed_k_bars_later_and_labelled(self):
        closes = [10, 11, 12, 13, 14, 20, 14, 13, 12, 11, 12, 13, 14, 15, 22, 15, 14, 13, 12, 11, 10]
        pts = [p for p in S.swings(daily(closes), 3) if p["kind"] == "high"]
        self.assertEqual([p["i"] for p in pts], [5, 14])
        self.assertEqual(pts[0]["confirmed"], 8)
        self.assertEqual([p["label"] for p in pts], ["H", "HH"])

    def test_lower_low_label(self):
        closes = [20, 19, 18, 17, 16, 10, 16, 17, 18, 19, 18, 17, 16, 15, 8, 15, 16, 17, 18]
        lows = [p for p in S.swings(daily(closes), 3) if p["kind"] == "low"]
        self.assertEqual([p["label"] for p in lows], ["L", "LL"])


class Breaks(unittest.TestCase):
    def test_bos_then_choch(self):
        up = [10, 11, 12, 13, 14, 20, 14, 13, 12, 13, 14, 15, 16, 21, 22]      # breaks the swing high at 20 + spread
        down = [21, 20, 18, 16, 14, 12, 11, 10, 9, 8, 7, 6]                   # then breaks the swing low
        bars = daily(up + down)
        events = S.breaks(bars, S.swings(bars, 3))
        self.assertTrue(events)
        self.assertEqual(events[0]["dir"], 1)
        self.assertEqual(events[0]["kind"], "BOS")
        downs = [e for e in events if e["dir"] < 0]
        self.assertTrue(downs and downs[0]["kind"] == "CHoCH")
        for e in events:                                                     # a break needs a confirmed swing
            self.assertGreater(e["i"], e["from"])

    def test_each_level_breaks_once(self):
        bars = daily([10, 11, 12, 13, 14, 20, 14, 13, 12, 13, 22, 23, 24, 25, 26, 27])
        events = S.breaks(bars, S.swings(bars, 3))
        self.assertEqual(len([e for e in events if e["level"] == 21.0]), 1)


class Gaps(unittest.TestCase):
    def test_bullish_gap_then_filled(self):
        bars = [bar(i, 100, 101, 99, 100) for i in range(20)]
        bars += [bar(20, 100, 101, 99.5, 100.8), bar(21, 101, 106, 100.9, 105.5), bar(22, 105.5, 107, 103, 106)]
        atrs = S.atr(bars)
        gaps = S.fair_value_gaps(bars, atrs)
        self.assertEqual(len(gaps), 1)
        g = gaps[0]
        self.assertEqual((g["dir"], g["bottom"], g["top"], g["status"]), (1, 101, 103, "open"))
        bars2 = bars + [bar(23, 106, 106, 102, 103), bar(24, 103, 103.5, 100.5, 101)]
        g2 = S.fair_value_gaps(bars2, S.atr(bars2))[0]
        self.assertEqual(g2["status"], "filled")
        self.assertEqual(g2["filled"], 24)

    def test_tiny_gaps_are_ignored(self):
        bars = [bar(i, 100, 101, 99, 100) for i in range(20)] + [bar(20, 100, 101, 100, 101), bar(21, 101, 102, 101.01, 102)]
        self.assertEqual(S.fair_value_gaps(bars, S.atr(bars)), [])


class OrderBlocks(unittest.TestCase):
    def test_last_red_candle_before_a_bullish_break(self):
        bars = [bar(0, 10, 11, 9, 10), bar(1, 10, 10.5, 8, 8.5), bar(2, 8.5, 12, 8.4, 11.8), bar(3, 11.8, 13, 11, 12.5),
                bar(4, 12.5, 12.6, 10.2, 10.6), bar(5, 10.6, 11, 7.5, 7.9)]
        event = {"i": 3, "dir": 1, "kind": "BOS"}
        ob = S.order_blocks(bars, [event])[0]
        self.assertEqual((ob["i"], ob["top"], ob["bottom"]), (1, 10.5, 8))
        self.assertEqual(ob["status"], "broken")                              # bar 5 closed under the block
        self.assertEqual(ob["touched"], 4)


class Levels(unittest.TestCase):
    def test_previous_day_cpr_and_opening_range(self):
        d1 = datetime(2026, 3, 2, 9, 15, tzinfo=IST).timestamp()
        d2 = datetime(2026, 3, 3, 9, 15, tzinfo=IST).timestamp()
        day1 = [bar(d1 + k * 900, 100, 110 if k == 3 else 104, 95 if k == 5 else 99, 102) for k in range(25)]
        day2 = [bar(d2 + k * 900, 102, 103 + (k == 0) * 2, 101 - (k == 0), 102) for k in range(4)]
        lv = S.levels(day1 + day2, intraday=True)
        self.assertEqual((lv["PDH"], lv["PDL"], lv["PDC"]), (110, 95, 102))
        pivot = (110 + 95 + 102) / 3
        self.assertAlmostEqual(lv["CPR_P"], pivot)
        self.assertLessEqual(lv["CPR_BC"], lv["CPR_TC"])
        self.assertEqual((lv["ORH"], lv["ORL"]), (105, 100))                  # first 15 minutes = first 15m bar

    def test_daily_sweep_of_previous_high(self):
        bars = daily([100 + i * .1 for i in range(30)])
        p = bars[-1]
        bars.append(bar(p["t"] + 86400, p["c"], p["h"] + 2, p["c"] - 1, p["h"] - .5))   # wick above, close back below
        sw = S.sweeps(bars, {}, intraday=False)
        self.assertTrue(any(s["level"] == "PDH" and s["dir"] == -1 and s["i"] == len(bars) - 1 for s in sw))


class Zones(unittest.TestCase):
    def test_cluster_within_half_atr(self):
        pts = [{"i": 1, "price": 100.0}, {"i": 5, "price": 100.4}, {"i": 9, "price": 100.7}, {"i": 12, "price": 110.0}]
        zs = S.zones(pts, width=2.0, close=105)
        top = zs[0]
        self.assertEqual((top["lo"], top["hi"], top["touches"], top["kind"]), (100.0, 100.7, 3, "support"))
        self.assertEqual(next(z for z in zs if z["lo"] == 110.0)["kind"], "resistance")


class Read(unittest.TestCase):
    def test_read_on_a_random_walk_is_json_safe(self):
        rng = random.Random(7)
        closes, c = [], 100.0
        for _ in range(400):
            c *= math.exp(rng.gauss(0, 0.015))
            closes.append(c)
        out = S.read(daily(closes, spread=0.8), 1440)
        for key in ("bars", "swings", "events", "order_blocks", "fvgs", "levels", "zones", "regime", "summary", "timeline"):
            self.assertIn(key, out)
        self.assertEqual(len(out["bars"]), S.DRAW)
        self.assertIn(out["structure"], ("bullish", "bearish", "undecided"))
        self.assertTrue(0 <= out["regime"]["percentile"] <= 100)
        json.dumps(clean(out), allow_nan=False)

    def test_needs_thirty_bars(self):
        with self.assertRaises(ValueError):
            S.read(daily(list(range(10, 30))), 1440)

    def test_ordinal(self):
        self.assertEqual([S.ordinal(x) for x in (1, 2, 3, 4, 11, 12, 13, 21, 22, 57.6, 100)],
                         ["1st", "2nd", "3rd", "4th", "11th", "12th", "13th", "21st", "22nd", "58th", "100th"])


if __name__ == "__main__":
    unittest.main()
