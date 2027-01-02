"""The start-up checks on the holiday list and the stocks that can be traded. Run: python -m unittest india_terminal.test_startup_checks"""
from datetime import datetime
import unittest
from unittest.mock import patch

from . import startup
from .market import CONFIG, IST


class Calendar(unittest.TestCase):
    def at(self, *day, years=(2026,2027)):
        with patch.dict(CONFIG["calendar"],{"years":list(years)}):
            return startup.calendar_horizon(datetime(*day,10,tzinfo=IST))

    def test_known_for_long(self):
        self.assertIn("31 Dec 2027",self.at(2027,11,30))

    def test_warns_a_month_before_it_ends(self):
        for day in ((2027,12,1),(2027,12,31),(2028,1,1)):
            with self.assertRaisesRegex(ValueError,"31 Dec 2027"):
                self.at(*day)
        self.assertIn("2028",self.at(2027,12,20,years=(2026,2027,2028)))


class Tradeable(unittest.TestCase):
    def rows(self, **counts):
        return [{"reasons":[] if name=="fine" else name.split("__")} for name,n in counts.items() for _ in range(n)]

    def test_open(self):
        self.assertEqual(startup.tradeable_stocks(self.rows(fine=7,illiquid=3),True),"7 of 10 stocks pass every check")
        with self.assertRaisesRegex(ValueError,r"Only 4 of 30 stocks can be traded. Most often: spread unknown \(20\), illiquid \(6\)"):
            startup.tradeable_stocks(self.rows(fine=4,illiquid=6,spread_unknown=20),True)

    def test_before_the_open_nobody_knows_the_order_book(self):
        self.assertIn("40 of 41 stocks",startup.tradeable_stocks(self.rows(spread_unknown__depth_unknown=40,free_fall=1),False))

    def test_a_weak_market_is_no_fault(self):
        said = startup.tradeable_stocks(self.rows(risk_off=50,illiquid__risk_off=9),True)
        self.assertIn("50 of 59",said)
        self.assertIn("market is weak",said)


if __name__=="__main__":
    unittest.main()
