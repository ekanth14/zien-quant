"""30-minute stock scans: order books read by one scan are reused by the next (under 50 minutes old, same session),
and only stocks without one are read. Keeps the FYERS data allowance about where the 75-minute scans had it.
Since 1 Dec 2026 a quote with a best bid and ask (FYERS) gives the spread, and the book is read only for the stocks the
fleet is about to choose (controls.check_books)."""
import sys
import time
import unittest
from datetime import date, datetime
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
from india_terminal import controls                                       # noqa: E402
from india_terminal.market import CONFIG, IST                             # noqa: E402

NOW = datetime(2026, 11, 30, 11, 0, tzinfo=IST)
TURNOVER = CONFIG["scanner"]["min_turnover"] * 10


class Broker:
    def __init__(self):
        self.depth_calls = []

    def halted(self):
        return False

    def history(self, symbol, tf, days):
        return [{"t": i, "c": 25000.0 + i} for i in range(100)]

    def quotes(self, tickers):
        return {t: {"price": 500.0, "stamp": NOW.timestamp(), "change": 0.4} for t in tickers}

    def depth(self, ticker):
        self.depth_calls.append(ticker)
        return {"lower": 450.0, "upper": 550.0, "bid": 499.95, "ask": 500.05, "spread": .0002, "depth": 1e7, "imbalance": .1}


class Harness(unittest.TestCase):
    def setUp(self):
        self.stocks = ["AAA", "BBB", "CCC"]
        self.store = {"exchange.json": {"session_date": "2026-11-27", "surveillance_available": True,
                                        "symbols": {s: {"surveillance": False, "turnover": TURNOVER, "price": 500.0}
                                                    for s in ("AAA", "BBB", "CCC", "DDD")}},
                      "watchlist.json": {}}
        self.patches = [
            mock.patch.object(controls.service, "read", lambda name, default=None: self.store.get(name, default)),
            mock.patch.object(controls.service, "write", lambda name, value: self.store.__setitem__(name, value)),
            mock.patch.object(controls.scanner, "last_close_date", lambda now: date(2026, 11, 27)),
            mock.patch.object(controls.exchange, "bands", lambda day: {}),
            mock.patch.object(controls.exchange, "refresh", lambda day: None),
            mock.patch.object(controls.data, "candles", lambda sym, iv: [{}] * 500),
            mock.patch.object(controls.data, "instruments", lambda: [{"symbol": s, "series": "EQ"} for s in self.stocks])]
        for p in self.patches:
            p.start()
        self.broker = Broker()

    def tearDown(self):
        for p in self.patches:
            p.stop()

    def scan(self, **kw):
        self.broker.depth_calls.clear()
        controls.refresh(self.broker, NOW, clock=lambda: NOW, **kw)
        return len(self.broker.depth_calls), self.store["controls.json"]


class BookReuse(Harness):
    """A provider whose quotes carry no bid and ask: the sweep reads the books, as before."""
    def test_every_other_scan_reads_the_books(self):
        calls, first = self.scan(depth_max_age=3000)
        self.assertEqual(calls, 3)
        self.assertIsNotNone(first["depth_at"])
        calls, second = self.scan(depth_max_age=3000)                       # 30 minutes later
        self.assertEqual(calls, 0)
        self.assertEqual(second["symbols"]["AAA"]["spread"], .0002)          # the book figures are carried over
        self.assertFalse(second["symbols"]["AAA"]["circuit_locked"])
        self.assertEqual(second["depth_at"], first["depth_at"])
        for row in self.store["controls.json"]["symbols"].values():          # an hour old: read again
            if "book_at" in row:
                row["book_at"] = time.time() - 3600
        calls, _ = self.scan(depth_max_age=3000)
        self.assertEqual(calls, 3)

    def test_a_new_candidate_is_read_and_checks_always_read_everything(self):
        self.scan(depth_max_age=3000)
        self.stocks.append("DDD")
        calls, _ = self.scan(depth_max_age=3000)
        self.assertEqual(self.broker.depth_calls, ["NSE:DDD-EQ"])
        calls, _ = self.scan()                                               # RUN CHECKS / START ALL: no reuse
        self.assertEqual(calls, 4)



class QuoteBroker(Broker):
    """FYERS: every quote carries the best bid and ask."""
    def quotes(self, tickers):
        return {t: {"price": 500.0, "stamp": NOW.timestamp(), "change": 0.4, "bid": 499.9, "ask": 500.1} for t in tickers}


class SpreadFromQuotes(Harness):
    def setUp(self):
        super().setUp()
        self.broker = QuoteBroker()

    def test_no_book_is_read_by_the_sweep(self):
        calls, snap = self.scan(depth_max_age=3000)
        self.assertEqual(calls, 0)
        row = snap["symbols"]["AAA"]
        self.assertAlmostEqual(row["spread"], 0.2 / 500.0)
        self.assertTrue(row["book_pending"])
        self.assertNotIn("depth", row)
        calls, _ = self.scan()                                               # START ALL checks: none either
        self.assertEqual(calls, 0)

    def test_the_scanner_does_not_hold_the_pending_depth_against_a_stock(self):
        from india_terminal import scanner
        micro = {"spread": .0004, "book_pending": True, "surveillance": False, "circuit_locked": False}
        bars = [{"t": int(NOW.timestamp()) - 86400 * (300 - i), "o": 100, "h": 101, "l": 99, "c": 100, "v": 1e9}
                for i in range(300)]
        with mock.patch.object(scanner, "last_close_date", lambda now: date(2026, 11, 27)):
            row = scanner.factors({"symbol": "AAA", "series": "EQ"}, bars, {**micro, "session_date": "2026-11-30"}, 0.0, NOW)
        self.assertNotIn("depth_unknown", row["reasons"])
        row2 = scanner.factors({"symbol": "AAA", "series": "EQ"}, bars, {"spread": .0004, "surveillance": False,
                               "circuit_locked": False, "session_date": "2026-11-30"}, 0.0, NOW)
        self.assertIn("depth_unknown", row2["reasons"])                     # without the flag: unknown, as before

    def test_books_are_read_for_the_chosen_stocks_best_first_until_enough_pass(self):
        self.stocks.append("DDD")
        self.scan(depth_max_age=3000)
        thin = {"NSE:BBB-EQ"}

        def depth(ticker):
            self.broker.depth_calls.append(ticker)
            book = {"lower": 450.0, "upper": 550.0, "bid": 499.95, "ask": 500.05, "spread": .0002, "depth": 1e7,
                    "imbalance": .1}
            return {**book, "depth": 10.0} if ticker in thin else book
        self.broker.depth = depth
        self.broker.depth_calls.clear()
        rows = [{"symbol": s, "reasons": []} for s in ("AAA", "BBB", "CCC", "DDD")]
        got = controls.check_books(self.broker, rows, 2)
        self.assertEqual([r["symbol"] for r in got], ["AAA", "CCC"])        # BBB's book is thin: the next one instead
        self.assertEqual(self.broker.depth_calls, ["NSE:AAA-EQ", "NSE:BBB-EQ", "NSE:CCC-EQ"])
        saved = self.store["controls.json"]["symbols"]
        self.assertEqual((saved["BBB"]["depth"], saved["BBB"].get("book_pending")), (10.0, None))
        self.assertFalse(saved["AAA"]["circuit_locked"])
        self.assertTrue(saved["DDD"]["book_pending"])                       # not needed: not read
        self.broker.depth_calls.clear()
        again = controls.check_books(self.broker, rows, 2)                  # read earlier: judged on that book
        self.assertEqual([r["symbol"] for r in again], ["AAA", "CCC"])
        self.assertEqual(self.broker.depth_calls, [])
        calls, snap = self.scan(depth_max_age=3000)                         # the next sweep reuses them
        self.assertEqual(calls, 0)
        self.assertEqual(snap["symbols"]["AAA"]["depth"], 1e7)
        self.assertNotIn("book_pending", snap["symbols"]["AAA"])

    def test_reads_are_bounded_and_a_one_sided_book_is_skipped(self):
        self.stocks.extend(["DDD", "EEE"])
        self.store["exchange.json"]["symbols"]["EEE"] = {"surveillance": False, "turnover": TURNOVER, "price": 500.0}
        self.scan(depth_max_age=3000)

        def one_sided(ticker):
            self.broker.depth_calls.append(ticker)
            raise ValueError("One-sided or crossed FYERS order book")
        self.broker.depth = one_sided
        self.broker.depth_calls.clear()
        rows = [{"symbol": s, "reasons": []} for s in ("AAA", "BBB", "CCC", "DDD", "EEE")]
        self.assertEqual(controls.check_books(self.broker, rows, 1, max_reads=3), [])
        self.assertEqual(len(self.broker.depth_calls), 3)
        self.assertIsNone(self.store["controls.json"]["symbols"]["AAA"]["depth"])
        self.assertEqual(controls.check_books(self.broker, [{"symbol": "ZZZ", "reasons": []}], 1),
                         [{"symbol": "ZZZ", "reasons": []}])                # no controls row (another provider): kept


if __name__ == "__main__":
    unittest.main()
