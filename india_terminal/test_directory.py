"""Markets list read from the candle archive. Run: python -m unittest india_terminal.test_directory"""
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path

from . import data
from .market import IST


class Directory(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.runtime = Path(self.tmp.name)
        with closing(sqlite3.connect(self.runtime / "stock_master.db")) as db, db:
            db.execute("CREATE TABLE stocks (symbol TEXT, name TEXT, series TEXT, sector TEXT, isin TEXT, exchange TEXT)")
            db.executemany("INSERT INTO stocks VALUES (?,?,'EQ','IT',NULL,'NSE')", [(s, s) for s in ("LONG", "NONE", "ONE", "SHORT")])
        self.today = datetime.now(IST).replace(hour=9, minute=15, second=0, microsecond=0)
        with closing(sqlite3.connect(self.runtime / "candles.db")) as db, db:
            db.execute("CREATE TABLE candles (symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, "
                       "source TEXT, PRIMARY KEY (symbol, timeframe, ts))")
            for symbol, count in (("LONG", 300), ("SHORT", 100), ("ONE", 1)):
                for back in range(count):                                      # back = 0 is today's bar, still forming
                    c = 100.0 + back
                    db.execute("INSERT INTO candles VALUES (?,1440,?,?,?,?,?,?,'FYERS')",
                               (symbol, int((self.today - timedelta(days=back)).timestamp()), c, c + 1, c - 1, c, 10.0))
            db.execute("INSERT INTO candles VALUES ('LONG',15,?,1,9999,1,1,1,'FYERS')", (int((self.today - timedelta(days=1)).timestamp()),))
        self.rows = {r["symbol"]: r for r in data.directory(self.runtime)}

    def test_uses_the_last_252_daily_bars_before_today(self):
        r = self.rows["LONG"]
        self.assertEqual((r["price"], r["as_of"]), (101.0, int((self.today - timedelta(days=1)).timestamp())))
        self.assertAlmostEqual(r["change"], 101 / 102 - 1)
        self.assertEqual(r["turnover"], 1010.0)
        self.assertEqual((r["high52"], r["low52"]), (100 + 252 + 1, 100.0))    # older highs and 15-minute bars do not count

    def test_short_or_missing_history(self):
        self.assertEqual((self.rows["SHORT"]["price"], self.rows["SHORT"]["high52"], self.rows["SHORT"]["low52"]), (101.0, None, None))
        self.assertNotIn("price", self.rows["NONE"])
        self.assertNotIn("price", self.rows["ONE"])                            # its only bar is today's


if __name__ == "__main__":
    unittest.main()
