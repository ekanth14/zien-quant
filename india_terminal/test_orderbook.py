"""Paper fills from the order book, in the ledger and in the fleet. Run: python -m unittest india_terminal.test_orderbook"""
import asyncio
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

from . import orderbook, risk_gate, rustcore
from .fleet import Event, Fleet
from .ledger import Ledger
from .market import CONFIG
from .tests import clock


class Walk(unittest.TestCase):
    def test_levels(self):
        asks = [[100.0, 10], [100.1, 20], [101.0, 500]]
        self.assertEqual(orderbook.walk(asks, 10), (10, 100.0))
        self.assertEqual(orderbook.walk(asks, 400, 100.2)[0], 30)
        self.assertEqual(orderbook.walk(asks, 5, 99.0), (0, None))
        self.assertEqual(orderbook.sale([[99.0, 10], [98.0, 10]], 40), (20 * 98.5 + 20 * 98.0) / 40)
        self.assertIsNone(orderbook.sale([], 40))


class Fills(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.book, self.now = Ledger(Path(tmp.name) / "t.db"), clock()
        self.book.control("start", self.now)

    def buy(self, symbol="ACME", asks=None, **change):
        proposal = {"symbol": symbol, "entry": 100.0, "stop": 98.0, "target": 106.0, "product": "CNC", "expires": (self.now + timedelta(days=9)).isoformat(),
                    "tier": "TREND", "strategy": "x", "confidence": 1.0, "features": {}, "bar_time": symbol, **change}
        market = {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": symbol, "adv": 1e9, "multiplier": 1.0,
                  "max_correlation": 0.0, "asks": asks}
        return self.book.entry(proposal, {"verdict": "APPROVE", "conviction": 9}, market, self.now)

    def test_an_entry_pays_what_the_book_asks(self):
        self.assertEqual(self.buy(), "APPROVED")                                       # without levels, as before
        self.assertEqual(self.book.positions()[0]["entry"], 100.0)
        self.assertEqual(self.buy("WIDE", [[100.0, 500], [100.1, 9000]]), "APPROVED")
        p = self.book.positions()[1]
        self.assertAlmostEqual(p["entry"], (500 * 100 + (p["qty"] - 500) * 100.1) / p["qty"])
        nav = CONFIG["risk"]["initial_nav"]
        self.assertLessEqual(p["qty"] * (p["entry"] - p["stop"]), nav * CONFIG["risk"]["risk_fraction"])   # the limits hold at the price paid
        self.assertLessEqual(p["qty"] * p["entry"], nav * CONFIG["risk"]["position_cap"])
        self.assertEqual(self.buy("SMALL", [[100.0, 70], [100.5, 9000]]), "APPROVED")
        self.assertEqual((self.book.positions()[2]["qty"], self.book.positions()[2]["entry"]), (70, 100.0))   # the rest is too dear
        self.assertEqual(self.buy("EMPTY", []), "ORDER_BOOK")
        self.assertFalse([e for e in self.book.report()["vetoes"] if e == "OCAML_GATE"])
        if risk_gate.binary() and rustcore.ready():                                    # the OCaml check belongs to the Rust ledger
            with self.book.tx() as db:
                self.assertIn('"agree"', db.execute("SELECT group_concat(detail) FROM events WHERE kind='RiskDecision'").fetchone()[0])

    def poll(self, price, depth):
        test = self
        class Broker:
            def quotes(self, tickers): return {t: {"price": price, "stamp": test.now.timestamp()} for t in tickers}
            def depth(self, ticker):
                if isinstance(depth, Exception):
                    raise depth
                return {"bid": 97.9, "ask": 98.1, "lower": 90.0, "upper": 110.0, "bids": depth, "asks": [[98.1, 100]]}
        self.now += timedelta(seconds=60)
        fleet = Fleet(self.book, Broker(), clock=lambda: self.now)
        asyncio.run(fleet.bus.send(Event("Poll", "", {})))
        return self.book.report()

    def test_a_stop_sells_into_the_bids(self):
        self.buy()
        qty = self.book.positions()[0]["qty"]
        self.assertEqual(self.poll(99.0, [[98.9, 5]])["trades"], [])                   # nothing is due
        trade = self.poll(97.95, [[97.9, 200], [97.5, 300]])["trades"][0]
        self.assertAlmostEqual(trade["exit"], (200 * 97.9 + (qty - 200) * 97.5) / qty)
        self.assertEqual(trade["reason"], "gap_stop")

    def test_without_buyers_the_position_stays_and_is_marked(self):
        self.buy()
        for problem in (ValueError("One-sided or crossed FYERS order book"), []):
            report = self.poll(91.0, problem)
            self.assertEqual((len(report["trades"]), report["positions"][0]["mark"]), (0, 91.0))
        self.assertIn("SystemAlert", report["funnel"])
        self.assertEqual(self.poll(91.0, [[90.9, 90_000]])["trades"][0]["exit"], 90.9)

    def test_a_manual_close(self):
        self.buy()
        with self.assertRaisesRegex(ValueError, "Nobody is buying"):
            self.book.close_now("ACME", 99.0, self.now, bids=[])
        self.assertEqual(self.book.close_now("ACME", 99.0, self.now, bids=[[99.0, 10], [98.0, 0], [97.0, 5]]),
                         (10 * 99.0 + (self.book.report()["trades"][0]["qty"] - 10) * 97.0) / self.book.report()["trades"][0]["qty"])


if __name__ == "__main__":
    unittest.main()
