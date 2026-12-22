"""The sector list the risk check needs (scripts/refresh_sectors.py): parsing NSE's index CSV and writing the master."""
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import refresh_sectors as rs                                                # noqa: E402

CSV = "﻿Company Name,Industry,Symbol,Series,ISIN Code\nWipro Ltd.,Information Technology,WIPRO,EQ,INE075A01022\n" \
      "State Bank of India,Financial Services,SBIN,EQ,INE062A01020\nNo Industry,,NOIND,EQ,X\n"


class Sectors(unittest.TestCase):
    def test_parse_nse_list(self):
        rows = rs.parse(CSV)
        self.assertEqual([r[0] for r in rows], ["WIPRO", "SBIN"])
        self.assertEqual(rows[0][2], "Information Technology")
        self.assertEqual(rs.parse("a,b\n1,2\n"), [])                          # not an index list

    def test_write_updates_general_and_keeps_others(self):
        path = Path(tempfile.mkdtemp()) / "stock_master.db"
        with sqlite3.connect(path) as db:
            db.execute("""CREATE TABLE stocks(symbol TEXT, name TEXT, exchange TEXT, series TEXT, isin TEXT, listing_date TEXT,
                          sector TEXT, face_value REAL, bse_code TEXT, updated_at TEXT)""")
            db.execute("INSERT INTO stocks(symbol,name,exchange,series,sector) VALUES('WIPRO','Wipro','NSE/BSE','EQ','General')")
            db.execute("INSERT INTO stocks(symbol,name,exchange,series,sector) VALUES('ONGC','ONGC','NSE/BSE','EQ','Energy & Utilities')")
        self.assertEqual(rs.write(rs.parse(CSV), path), 3)
        with sqlite3.connect(path) as db:
            got = dict(db.execute("SELECT symbol, sector FROM stocks"))
        self.assertEqual(got, {"WIPRO": "Information Technology", "ONGC": "Energy & Utilities", "SBIN": "Financial Services"})


if __name__ == "__main__":
    unittest.main()
