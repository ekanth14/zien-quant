"""NSE's bulk and block deals. Run: python -m unittest india_terminal.test_deals"""
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import deals, service
from .market import IST

HEAD = "Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks\n"
BULK = HEAD + '''22-DEC-2026,AAA,Alpha Limited,BIG FUND,BUY,"1,00,000",250.50,-
22-DEC-2026,AAA,Alpha Limited,BIG FUND,SELL,"40,000",251.00,-
22-DEC-2026,BBB,Beta Limited,OTHER FUND,SELL,900000,100,-
22-DEC-2026,CCC,Gamma Limited,NOBODY,HOLD,5,100,-
22-DEC-2026,DDD,Delta Limited,NOBODY,BUY,nan,100,-
21-DEC-2026,EEE,Epsilon Limited,BIG FUND,BUY,10,10,-
'''
NONE = HEAD + "NO RECORDS,,,,,,,\n"


class Deals(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        replaced = patch.object(service, "STATE", Path(tmp.name))
        replaced.start()
        self.addCleanup(replaced.stop)

    def read(self, hour, minute, bulk=BULK, day=22):
        def fetch(url):
            self.asked.append(url)
            if bulk is None:
                raise OSError("offline")
            return bulk if url.endswith("bulk.csv") else NONE
        self.asked = []
        return deals.refresh(datetime(2026, 12, day, hour, minute, tzinfo=IST), fetch)

    def test_the_latest_day_largest_first(self):
        self.assertEqual(deals.view(), {"day": None, "rows": [], "read": None, "problem": None})
        self.assertEqual(self.read(18, 0), 4)
        self.assertTrue(all(url.startswith("https://nsearchives.nseindia.com/content/equities/") for url in self.asked) and len(self.asked) == 2)
        found = deals.view()
        self.assertEqual([(r["symbol"], r["side"], r["value"], r["both"]) for r in found["rows"]],
                         [("BBB", "sold", 9e7, False), ("AAA", "bought", 25050000.0, True), ("AAA", "sold", 1.004e7, True)])
        self.assertEqual(found["day"], "2026-12-22")

    def test_it_asks_seldom_and_keeps_what_it_has(self):
        self.read(18, 0)
        self.assertIsNone(self.read(18, 29))
        self.assertEqual(self.read(18, 30, BULK.replace("900000", "950000")), 4)
        self.assertEqual([r["shares"] for r in deals.view()["rows"] if r["symbol"] == "BBB"], [950000])       # corrected, not added
        self.assertIsNone(self.read(23, 0) and self.read(4, 0, day=23))
        self.read(6, 0, None, day=23)                                                  # NSE can't be reached
        kept = deals.view()
        self.assertEqual((len(kept["rows"]), kept["problem"], kept["read"] < datetime(2026, 12, 23, 6, tzinfo=IST).timestamp()), (3, "OSError", True))


if __name__ == "__main__":
    unittest.main()
