"""India research strategies, analytics, ranking and flows. Run: python -m unittest india_terminal.test_india_rules"""
import json
import math
import unittest
from datetime import datetime, timedelta
from unittest.mock import patch

import numpy as np

from . import analytics, india_rules as R, potential
from .fleet import vix_multiplier
from .market import IST


def daily(n=900, beta=1.2, drift=0.0006, seed=3, late=None):
    """A NIFTY path and a stock = beta * NIFTY + idiosyncratic drift, on weekday sessions."""
    rng = np.random.default_rng(seed)
    m = rng.normal(0.0003, 0.01, n)
    e = rng.normal(drift, 0.012, n)
    if late is not None:                       # idiosyncratic drift only in the last 250 sessions
        e[-250:] += late
    day = datetime(2023, 1, 2, 9, 15, tzinfo=IST)
    stock, nifty, p, q = [], [], 100.0, 18000.0
    for i in range(n):
        while day.weekday() >= 5:
            day += timedelta(days=1)
        p *= math.exp(beta * m[i] + e[i]); q *= math.exp(m[i])
        t = int(day.timestamp())
        stock.append({"t": t, "o": p * .998, "h": p * 1.01, "l": p * .99, "c": p, "v": 1e6})
        nifty.append({"t": t, "o": q, "h": q * 1.005, "l": q * .995, "c": q, "v": 0})
        day += timedelta(days=1)
    return stock, nifty


class TestIndiaRules(unittest.TestCase):
    def test_daily_rules_are_causal_with_market_context(self):
        stock, nifty = daily()
        delivery = {R._day(b["t"]): 40 + (i % 17) * 2.0 for i, b in enumerate(stock)}
        full = R.positions(stock, "1d", {"nifty": nifty, "delivery": delivery, "sector": nifty})
        self.assertEqual(set(full), {"in_" + k for k in ()} | {"resid_mom", "mom_score", "low_vol", "delivery_accum", "sector_rs", "tom"})
        for cut in (620, 777):
            part = R.positions(stock[:cut], "1d", {"nifty": nifty, "delivery": delivery, "sector": nifty})
            for k, (_, pos) in part.items():
                self.assertEqual(full[k][1][:cut], pos, k)

    def test_residual_momentum_sees_idiosyncratic_drift_not_beta(self):
        # Residual momentum (Blitz et al.) is recent outperformance vs the stock's own 3-year norm: a constant
        # drift is absorbed by the regression alpha, so the test adds drift only in the final year.
        up, nifty = daily(drift=0.0, late=0.003)
        flat, _ = daily(drift=0.0, late=-0.003)
        a = R.residual_momentum([b["c"] for b in up], R.align(up, nifty))[-1]
        b = R.residual_momentum([b["c"] for b in flat], R.align(flat, nifty))[-1]
        self.assertGreater(a, 1.5)
        self.assertLess(b, -1.5)

    def test_align_carries_last_close_over_a_gap(self):
        stock, nifty = daily(50)
        gappy = nifty[:20] + nifty[21:]
        a = R.align(stock, gappy)
        self.assertEqual(a[20], nifty[19]["c"])
        self.assertNotIn(None, a)

    def test_turn_of_month_window_uses_dates_only(self):
        bars = [{"t": int(datetime(2026, 1, d, 9, 15, tzinfo=IST).timestamp())} for d in (2, 5, 26, 27, 28, 29, 30)]
        self.assertEqual(R.turn_of_month(bars), [1, 0, 0, 1, 1, 1, 1])   # Jan has 31 days: day > 26 (27-31) or < 3

    def test_gap_rules_flat_before_square_off(self):
        day1 = datetime(2026, 11, 19, 9, 15, tzinfo=IST)
        day2 = datetime(2026, 11, 20, 9, 15, tzinfo=IST)
        bars = [{"t": int((day1 + timedelta(minutes=15 * i)).timestamp()), "o": 100, "h": 101, "l": 99, "c": 100, "v": 1} for i in range(25)]
        bars += [{"t": int((day2 + timedelta(minutes=15 * i)).timestamp()), "o": 102 if i == 0 else 103, "h": 104, "l": 101,
                  "c": 103, "v": 1} for i in range(25)]
        p = R.positions_intraday(bars, 15)
        go = p["gap_go"][25:]
        self.assertEqual(go[0], 1)                                    # 2% gap up, green first bar
        stamps = [datetime.fromtimestamp(b["t"], IST).strftime("%H:%M") for b in bars[25:]]
        self.assertEqual(go[stamps.index("14:45")], 1)                # the 15:00 bar still ends by 15:15
        self.assertEqual(go[stamps.index("15:00")], 0)                # flat: exit at the 15:15 open
        self.assertEqual(p["gap_fade"], [0] * 50)

    def test_vix_sizing_only_shrinks(self):
        self.assertEqual([vix_multiplier(v) for v in (None, 14, 22, 28, 40)], [1.0, 1.0, .75, .5, .25])


class TestAnalytics(unittest.TestCase):
    def test_beta_garch_and_tails(self):
        stock, nifty = daily(800, beta=1.5, drift=0)
        a = analytics.analyze(stock, nifty, {})
        self.assertAlmostEqual(a["beta"], 1.5, delta=0.15)
        self.assertLess(a["garch"]["persistence"], 1)
        self.assertLess(a["var95"], 0)
        self.assertLessEqual(a["cvar95"], a["var95"])
        self.assertTrue(0 <= a["half_kelly"] <= 1)
        with self.assertRaises(ValueError):
            analytics.analyze(stock[:30], nifty, {})

    def test_potential_zscores_are_winsorised(self):
        vals = {f"S{i}": float(i) for i in range(50)}
        vals["OUT"] = 1e6
        z = potential._z(vals)
        self.assertLess(z["OUT"], 3)                                   # one extreme value cannot dominate
        self.assertEqual(potential._z({"A": 1.0}), {})


class TestFlows(unittest.TestCase):
    def test_parse_fii_dii(self):
        from . import flows
        payload = json.dumps([{"buyValue": "18492.63", "category": "DII", "date": "20-Nov-2026", "netValue": "-4859.8", "sellValue": "23352.43"},
                              {"buyValue": "23596.4", "category": "FII/FPI", "date": "20-Nov-2026", "netValue": "10308.42", "sellValue": "13287.98"}]).encode()

        class Resp:
            def __init__(self, body): self.body = body
            def read(self, n=-1): return self.body

        class Opener:
            def open(self, req, timeout=0):
                return Resp(payload if "api" in req.full_url else b"<html>")
        with patch("urllib.request.build_opener", return_value=Opener()):
            rows = flows.fetch()
        self.assertEqual({(r["category"], r["net"]) for r in rows}, {("DII", -4859.8), ("FII", 10308.42)})
        self.assertEqual(rows[0]["day"], "2026-11-20")


if __name__ == "__main__":
    unittest.main()
