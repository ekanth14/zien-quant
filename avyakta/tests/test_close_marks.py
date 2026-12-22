"""Positions held overnight (delivery, CNC) are valued at NSE's close. Since 3 Aug 2026 the continuous market of CAS
stocks stopped at 15:15 (since 7 Dec 2026 every stock at 15:30) and a closing auction sets the close, so the fleet's last mark can be far from it:
on 30 Nov 2026 ICICIBANK was last marked 1,636.4 at 15:14 and closed at 1,685.1, and the P&L page kept showing the
old mark and gross. No broker, no network."""
import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _stub_missing(*names):
    import importlib
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock()


_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import __main__ as M                                     # noqa: E402
from india_terminal import data                                              # noqa: E402
from india_terminal import ledger as ledgermod                               # noqa: E402
from india_terminal.fleet import Fleet                                       # noqa: E402
from india_terminal.ledger import Ledger, revalue_at_close                   # noqa: E402
from india_terminal.market import IST                                        # noqa: E402


def at(day, hh, mm, ss=0):
    return datetime(2026, 11, day, hh, mm, ss, tzinfo=IST) if day <= 30 else datetime(2026, 12, day - 30, hh, mm, ss, tzinfo=IST)


MARKED = at(30, 15, 14, 18)                   # the fleet's last quote before the continuous market stopped
POSITIONS = {
    "ICICIBANK": {"entry": 1625.6, "stop": 1615.34, "target": 1646.13, "qty": 92, "mark": 1636.4, "opened": at(30, 9, 45, 49)},
    "TECHM": {"entry": 918.9, "stop": 911.38, "target": 933.95, "qty": 164, "mark": 923.2, "opened": at(30, 12, 46, 5)}}
CLOSE = {"ICICIBANK": 1685.1, "TECHM": 950.5}


def daily(symbol, day=30):
    """Closed daily candles as the archive and broker.history give them: keyed 09:15 IST of the session date."""
    return [{"t": int(at(27, 9, 15).timestamp()), "o": 1, "h": 1, "l": 1, "c": 1.0},
            {"t": int(at(day, 9, 15).timestamp()), "o": 1, "h": 1, "l": 1, "c": CLOSE[symbol]}]


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        with self.ledger.tx() as db:
            for sym, v in POSITIONS.items():
                p = {"symbol": sym, "direction": "LONG", "entry": v["entry"], "stop": v["stop"], "target": v["target"],
                     "product": "CNC", "expires": at(37, 9, 45).isoformat(), "tier": "TREND", "strategy": "EMA 9/21",
                     "features": {"multiplier": 1.0}, "entry_side": "BUY", "exit_side": "SELL", "opened": v["opened"].isoformat(),
                     "qty": v["qty"], "sector": "X", "entry_fee": 200.0, "mark": v["mark"], "last_bar": MARKED.timestamp(),
                     "leverage": 1.0, "margin": v["entry"] * v["qty"], "buy_fee": 200.0}
                db.execute("INSERT INTO positions VALUES(?,?)", (sym, json.dumps(p)))

    def tearDown(self):
        self.tmp.cleanup()

    def held(self):
        return {p["symbol"]: p for p in self.ledger.report()["positions"]}


class Revalue(Base):
    def test_valued_at_the_close_without_an_exit(self):
        self.assertTrue(self.ledger.revalue("ICICIBANK", 1685.1, at(30, 15, 35)))
        p = self.held()["ICICIBANK"]                                         # still open, though past its target
        self.assertEqual((p["mark"], p["mark_source"]), (1685.1, "NSE close"))
        self.assertAlmostEqual(p["gross_unrealised"], (1685.1 - 1625.6) * 92)
        rep = self.ledger.report()
        self.assertEqual(rep["trades"], [])
        day = next(r for r in rep["equity"] if r["day"] == "2026-11-30")      # the session day's closing value
        self.assertAlmostEqual(day["last"], rep["nav"])
        with self.ledger.tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='Revalued'").fetchone()[0], 1)

    def test_never_older_than_the_last_mark_or_the_entry(self):
        self.assertFalse(self.ledger.revalue("ICICIBANK", 1600.0, at(30, 15, 0)))          # before the last mark
        self.assertFalse(self.ledger.revalue("TECHM", 900.0, at(27, 15, 35)))              # a close before it was bought
        self.assertTrue(self.ledger.revalue("ICICIBANK", 1685.1, at(30, 15, 35)))
        self.assertFalse(self.ledger.revalue("ICICIBANK", 1685.1, at(30, 15, 35)))         # the same close again
        self.assertTrue(self.ledger.revalue("ICICIBANK", 1684.9, at(30, 15, 35)))          # a corrected close
        self.assertFalse(self.ledger.revalue("ICICIBANK", float("nan"), at(30, 15, 40)))
        self.assertFalse(self.ledger.revalue("NOPE", 10.0, at(30, 15, 35)))

    def test_next_open_still_checks_the_target_as_a_gap(self):
        self.ledger.revalue("ICICIBANK", 1685.1, at(30, 15, 35))
        morning = at(31, 9, 16)                                               # Tuesday 1 Dec
        self.ledger.control("start", morning)
        bar = {"t": morning.timestamp(), "o": 1680.0, "h": 1680.0, "l": 1680.0, "c": 1680.0}
        self.ledger.quote("ICICIBANK", bar, morning, lower=1500.0, upper=1850.0)
        trade = self.ledger.report()["trades"][0]
        self.assertEqual((trade["symbol"], trade["reason"], trade["exit"]), ("ICICIBANK", "gap_target", 1680.0))


class AtClose(Base):
    def test_only_closed_candles_after_the_last_mark(self):
        self.assertEqual(revalue_at_close(self.ledger, at(30, 15, 34), daily), [])         # not a close yet
        self.assertEqual(sorted(revalue_at_close(self.ledger, at(30, 15, 36), daily)), ["ICICIBANK", "TECHM"])
        self.assertEqual(revalue_at_close(self.ledger, at(30, 23, 40), daily), [])         # already done
        self.assertEqual({s: p["mark"] for s, p in self.held().items()}, CLOSE)

    def test_a_stock_whose_candles_cannot_be_read_is_skipped(self):
        def some(symbol):
            if symbol == "TECHM":
                raise ValueError("FYERS HTTP 503")
            return daily(symbol)
        self.assertEqual(revalue_at_close(self.ledger, at(30, 16, 0), some), ["ICICIBANK"])
        self.assertEqual(self.held()["TECHM"]["mark"], 923.2)


class FleetAfterTheSession(Base):
    def fleet(self, when):
        broker = mock.Mock()
        broker.history.side_effect = lambda symbol, tf, days, fresh=False: daily(symbol)
        f = Fleet(self.ledger, broker, judge=lambda p: {"verdict": "REJECT"}, clock=lambda: when[0])
        return f, broker

    def test_once_a_session_day_from_1545(self):
        when = [at(30, 15, 20)]
        f, broker = self.fleet(when)
        self.assertEqual(asyncio.run(f.close_marks()), [])                  # the closing auction is not over
        when[0] = at(30, 15, 46)
        self.assertEqual(sorted(asyncio.run(f.close_marks())), ["ICICIBANK", "TECHM"])
        self.assertEqual(broker.history.call_args_list[0].kwargs, {"fresh": True})
        self.assertEqual(broker.history.call_args_list[0].args[1:], (1440, 5))
        calls = broker.history.call_count
        when[0] = at(30, 18, 0)
        self.assertEqual(asyncio.run(f.close_marks()), [])
        self.assertEqual(broker.history.call_count, calls)                  # one request per held stock a day
        when[0] = at(28, 16, 0)                                              # Saturday: no session, nothing asked
        f2, broker2 = self.fleet(when)
        self.assertEqual(asyncio.run(f2.close_marks()), [])
        broker2.history.assert_not_called()


class ServerFromTheArchive(Base):
    def test_values_from_the_candle_archive_with_the_fleet_stopped(self):
        with mock.patch.object(ledgermod, "Ledger", lambda: self.ledger), \
                mock.patch.object(data, "candles", lambda symbol, interval, limit=4000: daily(symbol)):
            self.assertEqual(sorted(M.close_marks(at(30, 23, 40))), ["ICICIBANK", "TECHM"])
        self.assertEqual(self.held()["TECHM"]["mark"], 950.5)


if __name__ == "__main__":
    unittest.main()
