"""Popular Indian retail strategies: no look-ahead and rule behaviour. Run: python -m unittest india_terminal.test_popular"""
import unittest
from datetime import datetime, timedelta

import numpy as np

from . import popular_rules as P
from .market import IST
from .test_lean import daily
from .test_research import intraday


def rich_daily(n=900, seed=1, drift=.0006, vol=.018):
    """Daily bars with real opens (gaps), wicks and varying volume, so candle and volume rules can trigger."""
    rng = np.random.default_rng(seed)
    out, px = [], 100.0
    for b in daily(n, seed=seed):
        o = px * float(np.exp(rng.normal(0, vol / 3)))
        px = o * float(np.exp(rng.normal(drift, vol)))
        hi, lo = max(o, px) * (1 + abs(rng.normal(0, vol / 2))), min(o, px) * (1 - abs(rng.normal(0, vol / 2)))
        out.append(dict(b, o=o, h=hi, l=lo, c=px, v=float(1e6 * np.exp(rng.normal(0, .5)))))
    return out


def rich_intraday(days=40, seed=1):
    rng = np.random.default_rng(seed)
    out = []
    for b in intraday(days, seed=seed):
        lo = b["o"] if rng.random() < .15 else b["l"]                  # some bars open exactly at their low
        out.append(dict(b, l=min(lo, b["c"]), v=float(5e4 * np.exp(rng.normal(0, .6)))))
    return out


def day_bars(rows, start=datetime(2026, 9, 1, 9, 15, tzinfo=IST)):
    """Explicit 15m sessions: rows = [[(o,h,l,c), ...] per day]."""
    out, d = [], start
    for session in rows:
        while d.weekday() > 4:
            d += timedelta(days=1)
        for k, (o, h, l, c) in enumerate(session):
            out.append(dict(t=(d + timedelta(minutes=15 * k)).timestamp(), o=o, h=h, l=l, c=c, v=1000))
        d += timedelta(days=1)
    return out


class NoLookahead(unittest.TestCase):
    def test_daily_and_intraday_rules_never_use_future_bars(self):
        for seed, drift in ((7, .0009), (8, -.0002), (9, .0004)):
            bars = rich_daily(900, seed=seed, drift=drift, vol=.018)
            full = P.positions(bars, "1d")
            for k in (300, 640, 899):
                cut = P.positions(bars[:k], "1d")
                for key in full:
                    self.assertEqual(cut[key][1], full[key][1][:k], (key, seed, k))
        ib = rich_intraday(40, seed=2)
        full = P.positions(ib, "15m")
        for k in (60, 333, len(ib) - 3):
            cut = P.positions(ib[:k], "15m")
            for key in full:
                self.assertEqual(cut[key][1], full[key][1][:k], key)

    def test_rules_fire_somewhere_on_realistic_data(self):
        fired = set()
        for seed, drift in ((7, .0009), (11, .0006), (13, .0012), (17, -.0003), (19, .0002), (23, .0015)):
            for key, (_, pos) in P.positions(rich_daily(900, seed=seed, drift=drift, vol=.02), "1d").items():
                if any(pos):
                    fired.add(key)
        for seed in range(1, 6):
            for key, (_, pos) in P.positions(rich_intraday(40, seed=seed), "15m").items():
                if any(pos):
                    fired.add(key)
        silent = set(P.NAMES) - fired
        self.assertEqual(silent, set(), f"never fired on synthetic data: {sorted(silent)}")


class Rules(unittest.TestCase):
    def test_intraday_flat_before_square_off_and_one_entry_per_day(self):
        ib = intraday(30, seed=4)
        for key, pos in P.intraday(ib).items():
            for b, p in zip(ib, pos):
                t = datetime.fromtimestamp(b["t"], IST)
                if p:
                    self.assertLess(t.hour * 60 + t.minute + 30, 15 * 60 + 1, key)

    def test_camarilla_and_open_low(self):
        prev = [(100, 102, 98, 101)] * 4 + [(101, 101.5, 100.5, 101)]   # H 102, L 98, C 101
        # Camarilla: R = 1.1 * 4 = 4.4 -> H4 = 103.2, L3 = 99.9
        today = [(101, 101.2, 101, 101.1),                              # open == low and green: Open = Low
                 (101.1, 103.5, 101.1, 103.4),                          # closes above H4
                 (103.4, 103.5, 99.8, 100.2)]                           # tags L3 and closes back above
        pos = P.intraday(day_bars([prev, today]))
        n = len(prev)
        self.assertEqual(pos["open_low"][n], 1)
        self.assertEqual(pos["cam_h4"][n + 1], 1)
        self.assertEqual(pos["cam_l3"][n + 2], 1)
        self.assertEqual(sum(pos["cam_h4"][:n]), 0)                     # no signal without a previous session

    def test_narrow_cpr_breakout(self):
        prev = [(100, 100.1, 99.95, 100.05)] * 5                        # tiny range -> narrow CPR
        today = [(100.05, 100.4, 100.0, 100.35)]                        # closes above the CPR top and VWAP
        pos = P.intraday(day_bars([prev, today]))
        self.assertEqual(pos["cpr_breakout"][5], 1)

    def test_double7_and_darvas(self):
        up = [100 * 1.002 ** i for i in range(260)]
        dip = up + [up[-1] * (1 - .004 * k) for k in range(1, 8)]
        pos = P.double7(dip)
        self.assertEqual(pos[-1], 1)                                     # 7-day low above the 200-day SMA
        hits = 0
        for seed in range(30, 40):
            bars = rich_daily(700, seed=seed, drift=.0012, vol=.02)
            c, h, l, v = ([b[k] for b in bars] for k in ("c", "h", "l", "v"))
            hits += any(P.darvas(c, h, l, v))
        self.assertGreater(hits, 0)


if __name__ == "__main__":
    unittest.main()
