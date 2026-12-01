"""Exchange controls: a scheduled close is not a market halt. Run: python -m unittest india_terminal.test_controls_halt"""
import unittest
from datetime import date, datetime
from unittest.mock import patch

from . import controls as C
from .market import IST


class FakeBroker:
    def __init__(self, halted):
        self._halted = halted
        self.halt_calls = 0
        self.now = None

    def halted(self):
        self.halt_calls += 1
        return self._halted

    def history(self, symbol, tf, days):
        return [{"c": 20000 + i} for i in range(130)]

    def quotes(self, tickers):
        return {t: {"price": 100.0, "stamp": self.now.timestamp(), "change": 0.5, "volume": 1} for t in tickers}

    def depth(self, symbol):
        return {"lower": 90.0, "upper": 110.0, "bid": 99.9, "ask": 100.1}


class HaltStatus(unittest.TestCase):
    def run_refresh(self, status, broker_halted, at):
        written = {}
        latest = date(2026, 11, 30)
        exchange_json = {"session_date": latest.isoformat(), "surveillance_available": True,
                         "symbols": {"ACME": {"price": 100.0, "change": 0.01, "turnover": 1e10, "delivery_pct": 50}}}
        broker = FakeBroker(broker_halted)
        broker.now = at
        reads = {"exchange.json": exchange_json, "watchlist.json": {}}
        with patch.object(C, "session", return_value={"status": status}), \
                patch.object(C.scanner, "last_close_date", return_value=latest), \
                patch.object(C.exchange, "refresh"), \
                patch.object(C.exchange, "bands", return_value={"ACME": 5}), \
                patch.object(C.exchange, "surveillance", return_value=({"ACME": {"surveillance": False}},)), \
                patch.object(C.data, "instruments", return_value=[{"symbol": "ACME", "series": "EQ"}]), \
                patch.object(C.service, "read", side_effect=lambda n, d=None: reads.get(n, d)), \
                patch.object(C.service, "write", side_effect=lambda n, v: written.__setitem__(n, v)), \
                patch.object(C.service, "_directory"), patch.object(C.service, "_scan"):
            C.refresh(broker, now=at, clock=lambda: at)
        return written["controls.json"], broker

    def test_after_hours_close_is_not_a_halt(self):
        snap, broker = self.run_refresh("Closed", True, datetime(2026, 11, 30, 22, 0, tzinfo=IST))
        self.assertIs(snap["market_halt"], False)
        self.assertEqual(broker.halt_calls, 0)            # FYERS' CLOSED / POSTCLOSE_CLOSED is not consulted
        self.assertEqual(snap["session_date"], "2026-11-30")

    def test_halt_during_session_is_recorded(self):
        snap, broker = self.run_refresh("Open", True, datetime(2026, 11, 30, 11, 0, tzinfo=IST))
        self.assertIs(snap["market_halt"], True)
        self.assertEqual(broker.halt_calls, 1)

    def test_open_session_without_halt(self):
        snap, _ = self.run_refresh("Open", False, datetime(2026, 11, 30, 11, 0, tzinfo=IST))
        self.assertIs(snap["market_halt"], False)

    def test_unknown_status_during_session_is_refused(self):
        with self.assertRaisesRegex(ValueError, "halt status unavailable"):
            self.run_refresh("Open", None, datetime(2026, 11, 30, 11, 0, tzinfo=IST))


if __name__ == "__main__":
    unittest.main()
