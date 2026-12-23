from datetime import date
import unittest

from .nse_history import parse, window


class NSEHistory(unittest.TestCase):
    start = date(2026,1,1)
    end = date(2026,1,5)
    header = b'Date ,series ,OPEN ,HIGH ,LOW ,close ,VOLUME \n'
    jan2 = b'02-Jan-2026,EQ,100,102,97,100,"1,20,000"\n'
    jan5 = b'05-Jan-2026,EQ,50,51,49,51,200\n'

    def test_rejects_duplicate_wrong_year_and_invalid_prices(self):
        for row in [self.jan2,self.jan5.replace(b'2026',b'2025'),self.jan5.replace(b'49',b'54')]:
            with self.assertRaises(ValueError):
                parse(self.header+self.jan2+row,self.start,self.end)

    def test_split_adjustment_does_not_mutate_archive(self):
        raw = parse(self.header+self.jan2+self.jan5,self.start,self.end)
        action = dict(symbol="ABC",exDate="05-Jan-2026",series="EQ",subject="Bonus-1:1")
        bars,_ = window("ABC",raw,[action],set(raw),self.end)
        self.assertEqual([b["c"] for b in bars],[50,51])
        self.assertEqual(bars[0]["v"],240000)
        self.assertEqual(raw[date(2026,1,2)]["c"],100)

    def test_unsupported_actions_and_missing_sessions_bound_window(self):
        raw = parse(self.header+self.jan2+self.jan5.replace(b'50,51,49,51',b'99,101,99,101'),self.start,self.end)
        event = dict(symbol="ABC",series="EQ",subject="Demerger",exDate="05-Jan-2026")
        for events,days in [([event],set(raw)),([],set(raw)|{date(2026,1,3)})]:
            bars,_ = window("ABC",raw,events,days,self.end)
            self.assertEqual(len(bars),1)
