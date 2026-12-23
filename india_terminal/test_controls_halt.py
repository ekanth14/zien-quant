"""Exchange controls: a scheduled close is not a market halt. Run: python -m unittest india_terminal.test_controls_halt"""
import unittest
from datetime import date, datetime, timedelta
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
    def run_refresh(self, status, broker_halted, at, surveillance=None):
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
                patch.object(C.exchange, "surveillance", **({"side_effect": surveillance} if surveillance else
                             {"return_value": ({"ACME": {"surveillance": False}},)})), \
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

    def test_todays_surveillance_file_not_yet_published_uses_the_last_one(self):
        missing = ValueError("NSE surveillance indicator unavailable")
        at = datetime(2026, 12, 1, 9, 21, tzinfo=IST)
        snap, _ = self.run_refresh("Open", False, at, surveillance=missing)
        self.assertEqual(snap["session_date"], "2026-12-01")
        self.assertEqual(snap["surveillance_date"], "2026-11-30")
        snap, _ = self.run_refresh("Open", False, at)
        self.assertEqual(snap["surveillance_date"], "2026-12-01")


class PacedSweep(unittest.TestCase):
    """The FYERS budget spreads the quote sweep over minutes; every quote received during it still counts."""

    def test_quotes_from_early_in_a_slow_sweep_are_current(self):
        start = datetime(2026, 12, 1, 10, 0, tzinfo=IST)
        clock = {"now": start}
        names = [f"S{i:03d}" for i in range(120)]                 # three quote calls of 50, 50 and 20

        class SlowBroker(FakeBroker):
            def quotes(self, tickers):
                stamp = clock["now"].timestamp()                   # stamped on receipt, then the budget waits
                clock["now"] = clock["now"] + timedelta(seconds=90)
                return {t: {"price": 100.0, "stamp": stamp, "change": 0.5, "volume": 1} for t in tickers}

        written = {}
        latest = date(2026, 11, 30)
        reports = {"session_date": latest.isoformat(), "surveillance_available": True,
                   "symbols": {s: {"price": 100.0, "change": 0.01, "turnover": 1e10} for s in names}}
        reads = {"exchange.json": reports, "watchlist.json": {}}
        with patch.object(C, "session", return_value={"status": "Open"}), \
                patch.object(C.scanner, "last_close_date", return_value=latest), \
                patch.object(C.exchange, "refresh"), \
                patch.object(C.exchange, "bands", return_value={s: 5 for s in names}), \
                patch.object(C.exchange, "surveillance", return_value=({s: {"surveillance": False} for s in names},)), \
                patch.object(C.data, "instruments", return_value=[{"symbol": s, "series": "EQ"} for s in names]), \
                patch.object(C.service, "read", side_effect=lambda n, d=None: reads.get(n, d)), \
                patch.object(C.service, "write", side_effect=lambda n, v: written.__setitem__(n, v)), \
                patch.object(C.service, "_directory"), patch.object(C.service, "_scan"):
            C.refresh(SlowBroker(False), now=start, clock=lambda: clock["now"])
        rows = written["controls.json"]["symbols"]
        self.assertEqual(sum(r.get("circuit_locked") is not None for r in rows.values()), 120)
        self.assertEqual(written["controls.json"]["regime"]["nifty"], 100.0)
        self.assertEqual(written["controls.json"]["regime"]["breadth"], 120.0)    # 120 advances, 0 declines


if __name__ == "__main__":
    unittest.main()
