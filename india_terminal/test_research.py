"""Literature-review strategies: no look-ahead and rule behaviour. Run: python -m unittest india_terminal.test_research"""
import unittest
from datetime import date, datetime, timedelta

import numpy as np

from . import framework as F, research_rules as R
from .market import IST
from .test_lean import daily


def intraday(days=30, seed=3):
    """15-minute bars 09:15-15:15 IST on weekdays."""
    rng = np.random.default_rng(seed)
    out, px = [], 100.0
    d = datetime(2026, 9, 1, 9, 15, tzinfo=IST)
    while len({datetime.fromtimestamp(b["t"], IST).date() for b in out}) < days:
        if d.weekday() < 5:
            for k in range(25):
                t = d + timedelta(minutes=15 * k)
                o = px
                px *= float(np.exp(rng.normal(.0002, .003)))
                out.append(dict(t=t.timestamp(), o=o, h=max(o, px) * 1.001, l=min(o, px) * .999, c=px, v=50000))
        d += timedelta(days=1)
    return out


class Rules(unittest.TestCase):
    def test_no_lookahead_daily_and_intraday(self):
        bars = daily(900, seed=11, drift=.0008)
        nifty = daily(900, seed=12)
        full = R.positions(bars, "1d", {"nifty": nifty})
        for k in (400, 650, 899):
            cut = R.positions(bars[:k], "1d", {"nifty": nifty})
            for key in full:
                self.assertEqual(cut[key][1], full[key][1][:k], key)
        ib = intraday()
        f15 = R.positions(ib, "15m")["intraday_mom"][1]
        for k in (100, 333, len(ib) - 1):
            self.assertEqual(R.positions(ib[:k], "15m")["intraday_mom"][1], f15[:k])

    def test_intraday_momentum_is_flat_before_the_square_off(self):
        ib = intraday(60, seed=5)
        pos = R.intraday_momentum(ib, 15, flat_by="15:00")
        held_times = {datetime.fromtimestamp(b["t"], IST).strftime("%H:%M") for b, p in zip(ib, pos) if p}
        self.assertTrue(held_times, "never fired on 60 synthetic days")
        self.assertTrue(all("13:45" <= t <= "14:30" for t in held_times), held_times)   # signal at the 14:00 close, flat by 15:00

    def test_pre_holiday_marks_the_session_before_the_last_one(self):
        # Tue 2026-03-03 is an NSE holiday (config): the last session before it is Mon 03-02, so the signal
        # (enter at the next open) fires at the close of Fri 02-27.
        days = [date(2026, 2, 25), date(2026, 2, 26), date(2026, 2, 27), date(2026, 3, 2), date(2026, 3, 4)]
        bars = [dict(t=datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp(), o=1, h=1, l=1, c=1, v=1) for d in days]
        self.assertEqual(R.pre_holiday(bars, R.holidays()), [0, 0, 1, 0, 0])
        # historical holidays are inferred from weekdays the NIFTY archive skipped
        nifty = [b for b in daily(60) if datetime.fromtimestamp(b["t"], IST).date() != date(2022, 1, 26)]
        self.assertIn(date(2022, 1, 26), R.holidays(nifty))

    def test_frog_in_the_pan_prefers_continuous_moves(self):
        n = 400
        smooth = [100 * (1.0012 ** i) for i in range(n)]                      # many small up-days
        jumpy = [100.0] * n
        for i in range(1, n):
            jumpy[i] = jumpy[i - 1] * (1.06 if i % 25 == 0 else .9995)       # few jumps, mostly down-days
        self.assertLess(R.info_discreteness(smooth, n - 1), -.5)
        self.assertGreater(R.info_discreteness(jumpy, n - 1), .5)
        self.assertTrue(any(R.fip_momentum(smooth)))
        self.assertFalse(any(R.fip_momentum(jumpy)))


class CrossSectional(unittest.TestCase):
    def setUp(self):
        self.hist = {s: daily(700, seed=i + 20, drift=.0003 * (i - 2)) for i, s in enumerate("ABCDEF")}
        self.hist["NIFTY"] = daily(700, seed=99)

    def test_cross_alphas_have_no_lookahead_and_run_end_to_end(self):
        syms = list("ABCDEF")
        for alpha in F.CROSS:
            # years=10 makes both runs start at the first possible day, so their curves line up day for day
            full = F.run(syms, alpha, "equal", (), 5, 10, history=self.hist)
            cut = F.run(syms, alpha, "equal", (), 5, 10, history={k: v[:-40] for k, v in self.hist.items()})
            n = len(cut["curve"])
            self.assertEqual(full["curve"][0]["day"], cut["curve"][0]["day"])
            self.assertEqual([p["nav"] for p in full["curve"][:n]], [p["nav"] for p in cut["curve"]], alpha)
            self.assertTrue(all(p["nav"] > 0 for p in full["curve"]))
            if alpha != "pairs":                                                          # independent walks never pair up
                self.assertGreater(full["fill_count"], 0, alpha)

    def test_pairs_trades_correlated_stocks_back_to_the_mean(self):
        rng = np.random.default_rng(4)
        common = np.cumsum(rng.normal(.0004, .012, 700))
        hist = {"NIFTY": self.hist["NIFTY"]}
        for j, s in enumerate("PQRS"):
            noise = np.zeros(700)
            for t in range(1, 700):                                                      # mean-reverting spread
                noise[t] = .85 * noise[t - 1] + rng.normal(0, .01)
            px = 100 * np.exp(common + noise)
            hist[s] = [dict(b, o=float(p) * .999, h=float(p) * 1.01, l=float(p) * .99, c=float(p)) for b, p in zip(self.hist["A"], px)]
        r = F.run(list("PQRS"), "pairs", "equal", (), 1, 10, history=hist)
        self.assertGreater(r["fill_count"], 10)

    def test_vol_target_scales_down_exposure(self):
        ins = [F.Insight(s, 1) for s in "ABC"]
        rng = np.random.default_rng(1)
        wild = {s: list(100 * np.cumprod(1 + rng.normal(0, .05, 200))) for s in "ABC"}   # ~80 % annual vol
        calm = {s: list(100 * np.cumprod(1 + rng.normal(0, .002, 200))) for s in "ABC"}
        self.assertLess(sum(F.pcm_vol_target(ins, wild).values()), .5)
        self.assertAlmostEqual(sum(F.pcm_vol_target(ins, calm).values()), 1.0)

    def test_enhanced_momentum_needs_relative_and_absolute_strength(self):
        bars = {s: self.hist[s] for s in "ABCDEF"}
        cal = [datetime.fromtimestamp(b["t"], IST).date().isoformat() for b in self.hist["NIFTY"]]
        idx = {s: {datetime.fromtimestamp(b["t"], IST).date().isoformat(): i for i, b in enumerate(bs)} for s, bs in bars.items()}
        sig = F.cross_enhanced_momentum(bars, cal, idx, {})
        k = len(cal) - 1
        ups = [s for s in bars if sig[s][k][0] == 1]
        mom = {s: bars[s][-22]["c"] / bars[s][-253]["c"] - 1 for s in bars}
        self.assertLessEqual(len(ups), 2)                                              # top 30 % of 6
        self.assertTrue(all(mom[s] > 0 and mom[s] >= sorted(mom.values())[-2] for s in ups), (ups, mom))


if __name__ == "__main__":
    unittest.main()
