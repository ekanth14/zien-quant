"""Desk intervals agree with each other: 5m/15m/1h are completed from finer bars when native history stops short,
and 1h is built from 15m when no native hourly bars exist. Temporary candle archive; no network."""
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet_directions  # noqa: F401,E402  (stubs heavy numeric libraries where absent)
from india_terminal import chartfeed, data                                   # noqa: E402
from india_terminal.market import IST, session                              # noqa: E402

DAY = datetime(2026, 11, 23, 9, 15, tzinfo=IST)
NOW = datetime(2026, 11, 23, 20, 0, tzinfo=IST)
CLOSE = session(DAY)["close"]                                                # the configured continuous-session end


class Cascade(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.db = sqlite3.connect(self.dir / "candles.db")
        self.db.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT)")
        end = DAY.replace(hour=int(CLOSE[:2]), minute=int(CLOSE[3:]))
        t, px = DAY, 100.0
        while t < end:                                                        # a full session of 1-minute bars
            px += 0.01
            self.add(1, t, px, "FYERS")
            t += timedelta(minutes=1)
        self.last_1m_close = px
        for i in range(6):                                                    # native 15m only until 10:45
            self.add(15, DAY + timedelta(minutes=15 * i), 50.0, "FYERS")     # a different level: native must win
        self.db.commit()

    def add(self, tf, t, px, source):
        self.db.execute("INSERT INTO candles VALUES('ABC',?,?,?,?,?,?,?,?)", (tf, int(t.timestamp()), px, px + .05, px - .05, px, 100, source))

    def bars(self, iv):
        return data.candles("ABC", iv, self.dir, now=NOW)

    def test_15m_is_completed_from_1m_after_native_history_stops(self):
        b = self.bars("15m")
        last_start = DAY.replace(hour=int(CLOSE[:2]), minute=int(CLOSE[3:])) - timedelta(minutes=15)
        self.assertEqual(datetime.fromtimestamp(b[-1]["t"], IST), last_start)
        self.assertAlmostEqual(b[-1]["c"], self.last_1m_close, places=6)        # same last price as the 1m chart
        self.assertEqual(b[0]["c"], 50.0)                                     # native bars kept where they exist

    def test_1h_exists_without_native_hourly_bars(self):
        b = self.bars("1h")
        self.assertTrue(b)
        self.assertEqual(datetime.fromtimestamp(b[0]["t"], IST), DAY)
        self.assertTrue(all((b2["t"] - b1["t"]) == 3600 for b1, b2 in zip(b, b[1:])))

    def test_5m_and_1m_end_at_the_same_price(self):
        self.assertAlmostEqual(self.bars("5m")[-1]["c"], self.bars("1m")[-1]["c"], places=6)


class Feed(unittest.TestCase):
    def test_desk_intervals_are_fetched_deep_once_then_only_recent_in_session(self):
        calls, fresh = [], []

        class B:
            def history(self, sym, tf, days, **kw):
                calls.append((sym, tf, days))
                fresh.append(kw.get("fresh", False))
        rows = [{"symbol": "ABC", "interval": iv, "at": 0} for iv in ("15m", "1h", "1d")]
        fetched = {}
        closed = datetime(2026, 11, 23, 20, 0, tzinfo=IST).timestamp()
        with unittest.mock.patch.object(chartfeed, "active", return_value=rows):
            chartfeed.step(B(), {}, fetched, now=closed)
            chartfeed.step(B(), {}, fetched, now=closed + 600)                 # market closed: nothing new to fetch
            opened = datetime(2026, 11, 25, 11, 0, tzinfo=IST).timestamp()
            chartfeed.step(B(), {}, fetched, now=opened)
        self.assertEqual(calls, [("ABC", 15, 90), ("ABC", 60, 90), ("ABC", 15, 2), ("ABC", 60, 3)])
        self.assertEqual(fresh, [False, False, True, True])      # in-session refreshes skip the 10-minute cache


import unittest.mock  # noqa: E402

if __name__ == "__main__":
    unittest.main()
