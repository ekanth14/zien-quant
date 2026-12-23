"""Sector Map page. Run: python -m unittest india_terminal.test_sector_map"""
import json
import unittest
from datetime import datetime, timedelta

from . import sector_map as M
from .market import IST
from .quant_api import clean

START = datetime(2026, 1, 1, 9, 15, tzinfo=IST)


def series(daily_ret, n=120, base=100.0, skip=()):
    """n daily bars growing by `daily_ret` a session (weekdays only), leaving out the session indexes in `skip`."""
    out, c, d, i = [], base, START, 0
    while len(out) < n:
        if d.weekday() < 5:
            if i not in skip:
                prev = c
                c = c * (1 + daily_ret)
                out.append({"t": d.timestamp(), "o": prev, "h": max(prev, c) * 1.002, "l": min(prev, c) * 0.998, "c": c,
                            "v": 1000.0, "source": "TEST"})
            i += 1
        d += timedelta(days=1)
    return out


def source(quotes=None, nifty_snaps=None, nifty_skip=()):
    sectors = {"FAST1": "Fast", "FAST2": "Fast", "FAST3": "Fast", "SLOW1": "Slow", "SLOW2": "Slow", "SLOW3": "Slow",
               "DOWN1": "Down", "DOWN2": "Down", "DOWN3": "Down"}
    rates = {"Fast": 0.004, "Slow": 0.001, "Down": -0.002}
    bars = {s: series(rates[sec] + k * 0.0001) for k, (s, sec) in enumerate(sectors.items())}
    bars[M.NIFTY] = series(0.0015, skip=nifty_skip)
    universe = [{"symbol": s, "rank": k + 1, "median_turnover": 1e8 * (9 - k)} for k, s in enumerate(sectors)]
    return {"universe": universe, "sectors": sectors, "bars": bars, "quotes": quotes or {}, "nifty_snaps": nifty_snaps or {}}


class Pieces(unittest.TestCase):
    def test_equal_weight_index_skips_bad_prints(self):
        d = [datetime(2026, 1, k).date() for k in (5, 6, 7)]
        closes = {"A": {d[0]: 100, d[1]: 110, d[2]: 110}, "B": {d[0]: 100, d[1]: 100, d[2]: 50}, "C": {d[0]: 100, d[1]: 102, d[2]: 102}}
        line = M.ew_index(["A", "B", "C"], closes, d)
        self.assertIsNone(line[0])
        self.assertAlmostEqual(line[1], 100 * (1 + (0.10 + 0 + 0.02) / 3))
        self.assertAlmostEqual(line[2], line[1])                              # B's -50% is left out; A and C flat

    def test_calendar_drops_stray_days(self):
        bars = {s: series(0.001, n=30) for s in ("A", "B", "C", "D")}
        stray = dict(bars["A"][-1], t=bars["A"][-1]["t"] + 86400 * 2)       # a weekend bar on one stock only
        bars["A"] = bars["A"] + [stray]
        days = M.calendar(bars)
        self.assertEqual(len(days), 30)

    def test_stock_stats_prefers_a_newer_quote(self):
        b = series(0.01, n=60)
        later = datetime.fromtimestamp(b[-1]["t"], IST) + timedelta(days=1)
        st = M.stock_stats(b, {"price": 999.0, "stamp": later.timestamp(), "change": 1.5})
        self.assertTrue(st["live"])
        self.assertAlmostEqual(st["today"], 0.015)
        self.assertEqual(st["price"], 999.0)
        old = M.stock_stats(b, {"price": 1.0, "stamp": b[-1]["t"], "change": 9.0})
        self.assertFalse(old["live"])
        self.assertAlmostEqual(old["today"], 0.01, places=6)
        self.assertAlmostEqual(old["w1"], 1.01 ** 5 - 1, places=6)
        self.assertTrue(old["above50"])

    def test_stale_stock_has_no_today_move(self):
        b = series(0.01, n=60)
        session = datetime.fromtimestamp(b[-1]["t"], IST).date() + timedelta(days=3)
        self.assertIsNone(M.stock_stats(b, None, session)["today"])


class Views(unittest.TestCase):
    def setUp(self):
        self.snap = M.build(source())

    def test_horizon_ranks_and_nifty(self):
        h = M.horizon(self.snap, "m1")
        self.assertEqual([r["name"] for r in h["sectors"]], ["Fast", "Slow", "Down"])
        self.assertEqual([r["rank"] for r in h["sectors"]], [1, 2, 3])
        self.assertAlmostEqual(h["nifty"]["move"], 1.0015 ** 21 - 1, places=6)
        fast = h["sectors"][0]
        self.assertAlmostEqual(fast["vs_nifty"], fast["move"] - h["nifty"]["move"])
        self.assertEqual(h["beating"], 1)
        self.assertEqual(len(fast["rank_hist"]), 11)
        json.dumps(clean(h), allow_nan=False)

    def test_today_uses_member_moves(self):
        h = M.horizon(self.snap, "today")
        fast = next(r for r in h["sectors"] if r["name"] == "Fast")
        self.assertAlmostEqual(fast["move"], sum(0.004 + k * 0.0001 for k in range(3)) / 3, places=6)
        with self.assertRaises(ValueError):
            M.horizon(self.snap, "y5")

    def test_detail_and_stock(self):
        d = M.detail(self.snap, "fast")                                       # case-insensitive
        self.assertEqual(d["name"], "Fast")
        self.assertEqual(d["breadth"]["n"], 3)
        self.assertEqual(d["breadth"]["rose_week"], 3)
        self.assertEqual(d["movers"][0]["symbol"], "FAST3")
        self.assertEqual(len(d["chart"]["sector"]), 60)
        self.assertAlmostEqual(d["chart"]["sector"][0], 100)
        s = M.stock(self.snap, "SLOW1")
        self.assertEqual(s["sector"], "Slow")
        self.assertEqual(s["rank"], {"pos": 3, "of": 3})
        self.assertEqual({p["symbol"] for p in s["peers"]}, {"SLOW2", "SLOW3"})
        self.assertAlmostEqual(s["lines"]["stock"][0], 100)
        with self.assertRaises(ValueError):
            M.detail(self.snap, "Nope")
        with self.assertRaises(ValueError):
            M.stock(self.snap, "NOPE")

    def test_snapshot_stands_in_for_a_lagging_index(self):
        src = source(nifty_skip=(119,))                                       # index archive ends a session early
        last_nifty = src["bars"][M.NIFTY][-1]["c"]
        session = datetime.fromtimestamp(src["bars"]["FAST1"][-1]["t"], IST).date()
        src["nifty_snaps"] = {session: {"t": src["bars"]["FAST1"][-1]["t"], "price": last_nifty * 1.01, "prev": last_nifty}}
        snap = M.build(src)
        self.assertAlmostEqual(snap["nifty_moves"]["today"], 0.01)
        self.assertTrue(snap["nifty_basis"].startswith("money-flow snapshot"))
        self.assertAlmostEqual(snap["nifty"][-1], last_nifty * 1.01)


if __name__ == "__main__":
    unittest.main()
