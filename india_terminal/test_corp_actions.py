"""Corporate actions: NSE parsing, verification and no double adjustment. Run: python -m unittest india_terminal.test_corp_actions"""
import unittest
from datetime import date, datetime, timedelta
from unittest.mock import patch

from . import corp_actions as CA
from .market import IST, adjusted_bars, effective_actions


def series(prices, start=date(2026, 1, 5)):
    out, d = [], start
    for p in prices:
        while d.weekday() > 4:
            d += timedelta(days=1)
        out.append(dict(t=datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp(), o=p, h=p * 1.01, l=p * .99, c=p, v=1000))
        d += timedelta(days=1)
    return out


class Adjustment(unittest.TestCase):
    split = {"date": "2026-01-08", "kind": "split", "ratio": 5.0}         # Thursday

    def test_raw_series_is_adjusted_and_adjusted_series_is_left_alone(self):
        raw = series([500, 502, 504, 101, 102])                            # the 5:1 split shows as a jump
        keep, amb = effective_actions(raw, [self.split])
        self.assertEqual((keep, amb), ([self.split], []))
        self.assertAlmostEqual(adjusted_bars(raw, keep, "2026-12-31")[2]["c"], 100.8)
        provider = series([100, 100.4, 100.8, 101, 102])                   # FYERS-style: already adjusted
        keep, amb = effective_actions(provider, [self.split])
        self.assertEqual((keep, amb), ([], []))
        self.assertEqual(adjusted_bars(provider, keep, "2026-12-31")[2]["c"], 100.8)   # never divided twice

    def test_ambiguous_jump_and_events_outside_the_data(self):
        weird = series([500, 502, 504, 250, 252])                          # neither 5x nor 1x
        self.assertEqual(effective_actions(weird, [self.split])[1], ["2026-01-08"])
        later = {"date": "2026-06-01", "kind": "bonus", "ratio": 2.0}
        self.assertEqual(effective_actions(series([1, 2, 3]), [later]), ([], []))
        div = {"date": "2026-01-07", "kind": "dividend"}
        self.assertEqual(effective_actions(series([1, 2, 3]), [div])[0], [div])


class Importer(unittest.TestCase):
    def test_parse_and_verify(self):
        rows = [{"exDate": "16-Jun-2025", "subject": "Bonus 4:1", "series": "EQ"},
                {"exDate": "16-Jun-2025", "subject": "Face Value Split (Sub-Division) - From Rs 2/- Per Share To Re 1/- Per Share", "series": "EQ"},
                {"exDate": "30-May-2025", "subject": "Dividend - Rs 44 Per Share", "series": "EQ"},
                {"exDate": "01-Aug-2025", "subject": "Annual General Meeting", "series": "EQ"},
                {"exDate": "-", "subject": "Bonus 1:1", "series": "EQ"},                 # no ex-date yet: ignored
                {"exDate": "01-Jan-2020", "subject": "Bonus 1:1", "series": "EQ"}]       # outside coverage
        fetch = lambda s, a, b: ("https://www.nseindia.com/api/corporates-corporateActions?symbol=" + s, rows)
        rep = CA.verify("BAJFINANCE", date(2024, 1, 1), date(2026, 11, 20), fetch)
        self.assertEqual([(e["date"], e["kind"], e.get("ratio")) for e in rep["events"]],
                         [("2025-05-30", "dividend", None), ("2025-06-16", "bonus", 5.0), ("2025-06-16", "split", 2.0)])
        self.assertEqual((rep["verified_from"], rep["verified_to"]), ("2024-01-01", "2026-11-20"))
        blocked = rows + [{"exDate": "05-Jan-2025", "subject": "Demerger", "series": "EQ"}]
        with self.assertRaises(ValueError):
            CA.verify("ITC", date(2024, 1, 1), date(2026, 11, 20), lambda s, a, b: ("https://www.nseindia.com/x", blocked))

    def test_run_never_keeps_a_stale_verification(self):
        store = {"corporate_actions.json": {"ITC": {"verified_from": "2024-01-01"}}}
        with patch.object(CA.service, "read", side_effect=lambda n, d=None: store.get(n, d)), \
             patch.object(CA.service, "write", side_effect=lambda n, v: store.__setitem__(n, v)):
            out = CA.run(["ITC", "TCS"], date(2024, 1, 1), date(2026, 11, 20), pause=0,
                         fetch=lambda s, a, b: ("https://www.nseindia.com/x", [{"exDate": "05-Jan-2025", "subject": "Demerger"}] if s == "ITC" else []))
        self.assertEqual(out["verified"], 1)
        self.assertNotIn("ITC", store["corporate_actions.json"])
        self.assertIn("TCS", store["corporate_actions.json"])


if __name__ == "__main__":
    unittest.main()


class VerifiedPeriod(unittest.TestCase):
    def test_gate_uses_the_broker_period_and_drops_stray_bars(self):
        from . import service
        bars = series([100 + i * .1 for i in range(700)], start=date(2023, 1, 2))
        for i, b in enumerate(bars):
            b["source"] = "Yahoo chart OHLC" if i < 200 or i == 450 else "FYERS"     # Yahoo prefix + one stray bar
        seen = {}

        def fake_run(b, interval, product, verified, **k):
            seen.update(n=len(b), sources={x["source"] for x in b}, verified=verified)
            return {"promoted": [], "as_of": b[-1]["t"], "rows": []}
        report = {"verified_from": "2023-01-01", "verified_to": "2030-01-01", "events": []}
        store = {"corporate_actions.json": {"ACME": report}}
        with patch.object(service, "records", return_value=bars), \
             patch.object(service, "read", side_effect=lambda n, d=None: store.get(n, d)), \
             patch.object(service, "write"), patch.object(service.data, "candles", return_value=bars), \
             patch("india_terminal.lab.run", side_effect=fake_run):
            service.research("ACME", "1d", "CNC")
        self.assertEqual(seen["n"], 499)                                  # 500 broker-period bars minus the stray one
        self.assertEqual(seen["sources"], {"FYERS"})
        self.assertTrue(seen["verified"])
