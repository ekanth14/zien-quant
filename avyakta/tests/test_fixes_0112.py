"""1 Dec 2026 fixes. (1) Before the open the 'Tradeable stocks' check showed 'only 0 of 1208' because no stock has an
order book before 09:15. (2) Stocks listed after May 2023 (GROWW, SWIGGY ...) never got daily candles: FYERS refused
the chunks before their listing and the whole download failed. No broker, no network."""
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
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
from india_terminal import service, startup                                  # noqa: E402
from india_terminal.fyers_history import (FyersHistoryError, FyersHistoryProvider,   # noqa: E402
                                          FyersHistoryRateLimitError)
from india_terminal.market import IST                                        # noqa: E402

BEFORE_OPEN, OPEN = datetime(2026, 12, 1, 9, 10, tzinfo=IST), datetime(2026, 12, 1, 10, 0, tzinfo=IST)
BOOKS = ["spread_unknown", "depth_unknown"]


class TradeableStocks(unittest.TestCase):
    def check(self, rows, now):
        with mock.patch.object(service, "scan", lambda: {"rows": rows}):
            return startup.tradeable_stocks(now)

    def test_before_the_open_order_books_are_not_held_against_a_stock(self):
        rows = [{"symbol": f"S{i}", "reasons": list(BOOKS)} for i in range(60)] + \
               [{"symbol": f"X{i}", "reasons": ["illiquid"] + BOOKS} for i in range(500)]
        text = self.check(rows, BEFORE_OPEN)
        self.assertIn("60 of 560 stocks pass every check that can be made before the open", text)
        self.assertIn("read once the market opens at 09:15", text)
        with self.assertRaises(ValueError) as err:                               # in the session the books must be read
            self.check(rows, OPEN)
        self.assertIn("only 0 of 560", str(err.exception))

    def test_old_candles_still_warn_before_the_open(self):
        rows = [{"symbol": f"S{i}", "reasons": ["stale_daily_history"] + BOOKS} for i in range(100)]
        with self.assertRaises(ValueError) as err:
            self.check(rows, BEFORE_OPEN)
        self.assertIn("stale_daily_history 100", str(err.exception))
        self.assertNotIn("spread_unknown", str(err.exception))
        self.assertIn("BACKFILL CANDLES", str(err.exception))

    def test_in_the_session_unchanged(self):
        rows = [{"symbol": f"S{i}", "reasons": []} for i in range(60)] + [{"symbol": "X", "reasons": BOOKS}]
        self.assertEqual(self.check(rows, OPEN), "60 of 61 stocks pass every check")


class ListedAfterMay2023(unittest.TestCase):
    def provider(self, listed, fail=None):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        p = FyersHistoryProvider(Path(tmp.name))
        self.asked = []

        def chunk(symbol, resolution, start, end):
            self.asked.append((start, end))
            if fail:
                raise fail
            if end < listed:
                raise FyersHistoryError("FYERS could not return historical candles for this range.")
            days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
            return [{"t": int(datetime(d.year, d.month, d.day, 5, 30, tzinfo=IST).timestamp()), "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}
                    for d in days if d >= listed and d.weekday() < 5]
        p._request_chunk = chunk
        p._credentials = lambda: ("APP-100", "token")
        p._load_symbol_master = lambda force=False: [{"symbol": "NSE:GROWW-EQ"}]
        return p

    def test_the_chunks_before_the_listing_are_skipped(self):
        p = self.provider(date(2025, 11, 12))
        got = p.get_candles("NSE:GROWW-EQ", "2023-05-08", "2026-11-30", "D")["candles"]
        first = datetime.fromtimestamp(got[0]["t"], IST).date()
        self.assertEqual(first, date(2025, 11, 12))                              # history from the listing day
        self.assertEqual(len(self.asked), 4)                                     # two refused chunks, two read

    def test_a_refused_last_chunk_or_another_error_still_fails(self):
        with self.assertRaises(FyersHistoryError):                               # nothing at all: still an error
            self.provider(date(2027, 1, 1)).get_candles("NSE:GROWW-EQ", "2023-05-08", "2026-11-30", "D")
        with self.assertRaises(FyersHistoryRateLimitError):                      # a rate limit is never skipped
            self.provider(date(2025, 11, 12), fail=FyersHistoryRateLimitError("rate")).get_candles(
                "NSE:GROWW-EQ", "2023-05-08", "2026-11-30", "D")
        self.assertEqual(len(self.asked), 1)


if __name__ == "__main__":
    unittest.main()
