"""Quant page: money flow, the five-strategy blueprint and the API. Run: python -m unittest india_terminal.test_quant_page"""
import json
import math
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

from . import blueprint as B
from . import moneyflow as M
from . import quant_api as A
from .market import IST


class MoneyFlowFormulas(unittest.TestCase):
    def test_close_location_and_labels(self):
        self.assertEqual(M.clv(110, 110, 100), 1.0)
        self.assertEqual(M.clv(100, 110, 100), -1.0)
        self.assertEqual(M.clv(105, 110, 100), 0.0)
        self.assertIsNone(M.clv(105, 100, 100))
        self.assertEqual(M.label(0.02, 0.8), "Buyers in control")
        self.assertEqual(M.label(0.02, -0.6), "Fading from highs")
        self.assertEqual(M.label(-0.02, 0.6), "Bouncing off lows")
        self.assertEqual(M.label(-0.02, -0.9), "Sellers in control")

    def test_pivots(self):
        p = M.pivots({"h": 110, "l": 90, "c": 100})
        self.assertAlmostEqual(p["pivot"], 100)
        self.assertAlmostEqual(p["s1"], 90)
        self.assertAlmostEqual(p["r1"], 110)

    def test_sector_classification(self):
        lists = {"PSU Bank": {"SBIN"}, "Bank": {"SBIN", "HDFCBANK"}}
        self.assertEqual(M.classify("SBIN", "Financial Services", lists), "PSU Bank")
        self.assertEqual(M.classify("HDFCBANK", "Financial Services", lists), "Bank")
        self.assertEqual(M.classify("HDFCLIFE", "Financial Services", lists), "Insurance")
        self.assertEqual(M.classify("BAJFINANCE", "Financial Services", lists), "NBFC")
        self.assertEqual(M.classify("HAL", "Capital Goods", lists), "Defence")
        self.assertEqual(M.classify("TCS", "Information Technology", lists), "IT")
        self.assertEqual(M.classify("XYZ", None, lists, "Healthcare"), "Pharma")
        csv_text = "Company Name,Industry,Symbol,Series,ISIN Code\nTata Consultancy,Information Technology,TCS,EQ,INE467B01029\n"
        self.assertEqual(M.parse_index_csv(csv_text), {"TCS": "Information Technology"})


class FakeFyers:
    name = "FYERS"

    def __init__(self, prices):
        self.prices, self.calls = prices, 0

    def call(self, path, query):
        self.calls += 1
        out = []
        for t in query["symbols"].split(","):
            p, o, h, l, pc, atp, v = self.prices[t]
            out.append({"n": t, "s": "ok", "v": {"lp": p, "open_price": o, "high_price": h, "low_price": l,
                                                 "prev_close_price": pc, "atp": atp, "volume": v}})
        return {"s": "ok", "d": out}


class Snapshots(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        for target, value in ((M, "SNAPS"),):
            p = patch.object(target, value, Path(self.tmp.name))
            p.start()
            self.addCleanup(p.stop)
        for name, value in (("top_symbols", lambda n=M.TOP_N: ["AAA", "BBB"]),
                            ("sector_map", lambda: {"AAA": "IT", "BBB": "Bank"}),
                            ("_daily", lambda s, k: tuple({"t": 1, "o": 100, "h": 102, "l": 98, "c": 100, "v": 1000} for _ in range(21)))):
            p = patch.object(M, name, value)
            p.start()
            self.addCleanup(p.stop)
        p = patch.object(M, "session", lambda now: {"status": "Open"})
        p.start()
        self.addCleanup(p.stop)

    def test_two_snapshots_give_day_and_interval_flows(self):
        t0 = datetime(2026, 12, 1, 10, 0, tzinfo=IST)
        prices = {"NSE:AAA-EQ": [101.0, 100, 102, 99, 100, 100.5, 500], "NSE:BBB-EQ": [99.0, 100, 101, 98.5, 100, 99.5, 400],
                  "NSE:NIFTY50-INDEX": [26100, 26000, 26150, 25950, 26050, 0, 0], "NSE:INDIAVIX-INDEX": [15, 15.5, 15.6, 14.9, 15.2, 0, 0],
                  "NSE:NIFTYBANK-INDEX": [59000, 58800, 59100, 58700, 58900, 0, 0]}
        broker = FakeFyers(prices)
        self.assertEqual(M.snapshot(broker, t0), 5)
        self.assertIsNone(M.snapshot(broker, t0 + timedelta(minutes=2)))            # not yet due
        prices["NSE:AAA-EQ"] = [102.0, 100, 102.2, 99, 100, 101, 800]
        prices["NSE:BBB-EQ"] = [98.6, 100, 101, 98.5, 100, 99.2, 700]
        self.assertEqual(M.snapshot(broker, t0 + timedelta(minutes=5)), 5)
        board = M.board(t0 + timedelta(minutes=6))
        self.assertEqual(board["mode"], "intraday")
        self.assertEqual(board["snapshots"], 2)
        a = next(s for s in board["stocks"] if s["symbol"] == "AAA")
        self.assertAlmostEqual(a["clv"], ((102 - 99) - (102.2 - 102)) / (102.2 - 99))
        self.assertAlmostEqual(a["flow"], 800 * 101 * a["clv"])
        self.assertAlmostEqual(a["interval_flow"], 300 * 102.0)                       # tick rule: price rose
        b = next(s for s in board["stocks"] if s["symbol"] == "BBB")
        self.assertLess(b["flow"], 0)
        self.assertAlmostEqual(b["interval_flow"], -300 * 98.6)
        self.assertEqual({r["sector"] for r in board["sectors"]}, {"IT", "Bank"})
        self.assertEqual(board["top_in"], ["AAA"])
        self.assertEqual(board["top_out"], ["BBB"])
        self.assertIn("NIFTY", board["indices"])
        self.assertEqual(len(board["sectors"][0]["line"]), 2)
        self.assertAlmostEqual(board["inflow"] + board["outflow"], board["net"])

    def test_closed_market_takes_no_snapshot(self):
        with patch.object(M, "session", lambda now: {"status": "Closed"}):
            self.assertIsNone(M.snapshot(FakeFyers({}), datetime(2026, 12, 1, 20, 0, tzinfo=IST)))


class Blueprint(unittest.TestCase):
    def test_condor_structure_and_expiry_payoff(self):
        k = B.condor(26000, 15, 6 / 365)
        self.assertLess(k["long_put"], k["short_put"])
        self.assertLess(k["short_put"], 26000)
        self.assertLess(26000, k["short_call"])
        self.assertLess(k["short_call"], k["long_call"])
        self.assertEqual(k["long_call"] - k["short_call"], 300)
        self.assertGreater(k["credit"], 0)
        self.assertAlmostEqual(k["credit"] + k["max_loss"], 300)
        self.assertAlmostEqual(B.condor_value(26000, 15, 1e-9, k), 0, places=4)      # inside the shorts at expiry
        self.assertAlmostEqual(B.condor_value(k["long_call"] + 500, 15, 1e-9, k), 300, places=3)

    def test_selection_caps_sectors_and_keeps_buffered_holdings(self):
        rows = [{"symbol": f"S{i}", "sector": "IT" if i < 15 else f"X{i}", "momentum": 3 - i * 0.1, "low_vol": 0.0,
                 "value": None, "quality": None} for i in range(40)]
        picks = B.select(rows, {"momentum": 1.0}, held=["S30"], n=20)
        self.assertEqual(len(picks), 20)
        self.assertLessEqual(sum(p["sector"] == "IT" for p in picks), 5)               # 25 % of 20
        self.assertIn("S30", [p["symbol"] for p in picks])                             # rank 31 < buffer 45
        self.assertTrue(all(p["weight"] <= 0.05 for p in picks))

    def test_weekly_condor_gates(self):
        ctx = {"vix": 16.0, "rv10": 0.11, "spot": 26000}
        wed = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
        s = B.strategy2(ctx, wed)
        status = {g["name"]: g["status"] for g in s["gates"]}
        self.assertEqual(status["Entry window: Wednesday 09:45 (6 DTE)"], "pass")
        self.assertEqual(status["12.5 <= India VIX <= 28"], "pass")
        self.assertEqual(status["VRP: VIX > 1.10 x RV10"], "pass")
        self.assertEqual(s["signal"]["expiry"], "2026-12-08")
        self.assertEqual(s["signal"]["units"], 65 * 5)
        low = B.strategy2({"vix": 11.0, "rv10": 0.12, "spot": 26000}, wed)
        self.assertEqual({g["name"]: g["status"] for g in low["gates"]}["12.5 <= India VIX <= 28"], "fail")

    def test_pair_test_and_expiry_calendar(self):
        rng = np.random.default_rng(4)
        x = np.cumsum(rng.normal(0, 0.01, 252)) + 5
        s = [0.0]
        for _ in range(251):
            s.append(0.6 * s[-1] + rng.normal(0, 0.01))
        t = B.pair_test(1.2 * x + np.array(s), x)
        self.assertLess(t["p"], 0.05)
        self.assertLess(t["half_life"], 10)
        self.assertEqual(B.monthly_expiry(date(2026, 12, 3)), date(2026, 12, 29))      # last Tuesday
        self.assertEqual(B.monthly_expiry(date(2025, 8, 3)), date(2025, 8, 28))        # last Thursday (pre-Sep 2025)
        self.assertEqual(B.lot_size(date(2026, 12, 1)), 65)
        self.assertEqual(B.expiry_weekday(date(2025, 8, 1)), 3)


class Api(unittest.TestCase):
    def test_responses_are_json_safe(self):
        out = A.clean({"a": math.inf, "b": [np.float64(1.5), np.bool_(True), (1, 2)], "c": float("nan"), "d": np.int64(3)})
        self.assertEqual(out, {"a": None, "b": [1.5, True, [1, 2]], "c": None, "d": 3})
        json.dumps(out, allow_nan=False)

    def test_formula_validation(self):
        with self.assertRaises(ValueError):
            A.formula("costs", {"segment": "crypto"})
        with self.assertRaises(ValueError):
            A.formula("dsr", {"sr": "abc"})
        r = A.formula("costs", {"segment": "futures", "value": "1690000", "units": "65", "slip_points": "0.75"})
        self.assertAlmostEqual(r["breakeven_points"], 16.93, delta=0.01)


if __name__ == "__main__":
    unittest.main()
