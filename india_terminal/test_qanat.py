"""Qanat-style point-in-time results, PEAD, point-in-time universe and the order-flow river.
Run: python -m unittest india_terminal.test_qanat"""
import json
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path

from . import framework as F, fundamentals as FD, orderflow as OF, research_rules as R
from .market import IST
from .test_lean import daily


def ts(day, hm="20:00"):
    return datetime.fromisoformat(f"{day}T{hm}").replace(tzinfo=IST).timestamp()


def xbrl(start, end, ytd_start, revenue, profit, eps):
    return f"""<xbrl>
<in-capmkt:DateOfStartOfReportingPeriod contextRef="OneD">{start}</in-capmkt:DateOfStartOfReportingPeriod>
<in-capmkt:DateOfEndOfReportingPeriod contextRef="OneD">{end}</in-capmkt:DateOfEndOfReportingPeriod>
<in-capmkt:DateOfStartOfReportingPeriod contextRef="FourD">{ytd_start}</in-capmkt:DateOfStartOfReportingPeriod>
<in-capmkt:DateOfEndOfReportingPeriod contextRef="FourD">{end}</in-capmkt:DateOfEndOfReportingPeriod>
<in-capmkt:RevenueFromOperations contextRef="FourD" unitRef="INR" decimals="-5">{revenue * 3}</in-capmkt:RevenueFromOperations>
<in-capmkt:RevenueFromOperations contextRef="OneD" unitRef="INR" decimals="-5">{revenue}</in-capmkt:RevenueFromOperations>
<in-capmkt:ProfitLossForPeriod contextRef="OneD" unitRef="INR">{profit}</in-capmkt:ProfitLossForPeriod>
<in-capmkt:BasicEarningsLossPerShareFromContinuingOperations contextRef="OneD">{eps}</in-capmkt:BasicEarningsLossPerShareFromContinuingOperations>
</xbrl>"""


def quarter_row(end, published, revenue, profit, eps):
    return {"period_end": end, "published": published, "revenue": revenue, "income": None, "profit": profit, "eps": eps,
            "basis": "Consolidated", "source": "x"}


class Results(unittest.TestCase):
    def test_xbrl_takes_the_quarter_not_year_to_date(self):
        v = FD.parse_xbrl(xbrl("2026-07-01", "2026-09-30", "2026-04-01", 100.0, 20.0, 5.5))
        self.assertEqual((v["period_start"], v["period_end"], v["revenue"], v["profit"], v["eps"]),
                         ("2026-07-01", "2026-09-30", 100.0, 20.0, 5.5))

    def test_filings_keep_originals_earliest_and_consolidated(self):
        legacy = [{"toDate": "31-Dec-2024", "consolidated": "Consolidated", "period": "Quarterly", "broadCastDate": "16-Jan-2025 19:40:13", "xbrl": "a.xml"},
                  {"toDate": "31-Dec-2024", "consolidated": "Non-Consolidated", "period": "Quarterly", "broadCastDate": "16-Jan-2025 19:42:10", "xbrl": "b.xml"},
                  {"toDate": "31-Dec-2011", "consolidated": "Consolidated", "period": "Quarterly", "broadCastDate": "12-Jan-2012 08:00:00", "xbrl": "-"}]
        integ = [{"qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "broadcast_Date": "23-Oct-2026 20:16:14", "type_Sub": "Original", "xbrl": "c.xml"},
                 {"qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "broadcast_Date": "29-Oct-2026 17:05:14", "type_Sub": "Revision", "xbrl": "d.xml"},
                 {"qe_Date": "30-JUN-2026", "consolidated": "Standalone", "broadcast_Date": "23-Jul-2026 17:41:05", "type_Sub": "Original", "xbrl": "e.xml"}]
        got = FD.filings(legacy, integ, date(2022, 1, 1))
        self.assertEqual([(f["period_end"], f["basis"], f["xbrl"]) for f in got],
                         [("2024-12-31", "Consolidated", "a.xml"), ("2026-06-30", "Standalone", "e.xml"), ("2026-09-30", "Consolidated", "c.xml")])

    def test_as_of_never_sees_later_publications(self):
        rows = [quarter_row(e, ts(p), 100 + k * 10, 10 + k, 1 + k * .1) for k, (e, p) in enumerate(
            [("2025-03-31", "2025-04-20"), ("2025-06-30", "2025-07-20"), ("2025-09-30", "2025-10-20"), ("2025-12-31", "2026-01-20"),
             ("2026-03-31", "2026-04-20"), ("2026-06-30", "2026-07-20")])]
        seen = FD.as_of(rows, ts("2026-04-19", "23:59"))            # a day before the March 2026 quarter came out
        self.assertEqual(seen[-1]["period_end"], "2025-12-31")
        m = FD.metrics(seen, 50.0)
        self.assertAlmostEqual(m["eps_ttm"], 1.0 + 1.1 + 1.2 + 1.3)
        self.assertAlmostEqual(m["pe"], 50 / 4.6, places=4)
        self.assertIsNone(m["profit_yoy"])                           # no quarter a year earlier yet
        later = FD.metrics(FD.as_of(rows, ts("2026-07-21")), 50.0)
        self.assertAlmostEqual(later["profit_yoy"], 15 / 11 - 1, places=5)   # Jun-2026 vs Jun-2025

    def test_update_with_a_fake_nse(self):
        files = {"L": json.dumps([]), "I": json.dumps({"data": [
            {"qe_Date": "30-SEP-2026", "consolidated": "Consolidated", "broadcast_Date": "23-Oct-2026 20:16:14", "type_Sub": "Original", "xbrl": "q.xml"}]}),
            "q.xml": xbrl("2026-07-01", "2026-09-30", "2026-04-01", 4924.4, 783.8, 19.32)}
        get = lambda url: (files["L"] if "corporates-financial" in url else files["I"] if "integrated" in url else files[url]).encode()
        with tempfile.TemporaryDirectory() as tmp:
            db = FD.connect(Path(tmp) / "f.db")
            self.assertEqual(FD.update("INFY", get=get, db=db, pause=0), 1)
            self.assertEqual(FD.update("INFY", get=get, db=db, pause=0), 0)          # incremental: nothing twice
            h = FD.history("INFY", db)
            db.close()
        self.assertEqual((h[0]["period_end"], h[0]["eps"], h[0]["source"]), ("2026-09-30", 19.32, "q.xml"))
        self.assertEqual(datetime.fromtimestamp(h[0]["published"], IST).strftime("%Y-%m-%d %H:%M"), "2026-10-23 20:16")

    def test_eps_restated_for_later_splits(self):
        rows = [quarter_row(e, ts(p), 100, 10, 8.0) for e, p in
                [("2025-03-31", "2025-04-20"), ("2025-06-30", "2025-07-20"), ("2025-09-30", "2025-10-20"), ("2025-12-31", "2026-01-20")]]
        bonus = [{"date": "2025-08-01", "kind": "bonus", "ratio": 2.0}]          # after Q1/Q2 were published
        rows[2]["eps"] = rows[3]["eps"] = 4.0                                       # later filings already on the new count
        m = FD.metrics(rows, 40.0, bonus)
        self.assertAlmostEqual(m["eps_ttm"], 16.0)                                  # 4 + 4 + 4 + 4, not 8 + 8 + 4 + 4
        self.assertAlmostEqual(m["pe"], 2.5)
        self.assertAlmostEqual(FD.metrics(rows, 40.0)["eps_ttm"], 24.0)            # without the event: mixed bases

    def test_clauses(self):
        self.assertEqual(FD.parse_clauses("pe<30, profit_yoy>=0.2"), [("pe", "<", 30.0), ("profit_yoy", ">=", 0.2)])
        for bad in ("pe<<3", "price>1", "pe<abc"):
            with self.assertRaises(ValueError):
                FD.parse_clauses(bad)


class Pead(unittest.TestCase):
    def test_reacts_on_the_session_after_the_broadcast_without_lookahead(self):
        bars = daily(120, seed=5)
        d = lambda i: datetime.fromtimestamp(bars[i]["t"], IST).date().isoformat()
        rows = [quarter_row("2021-06-30", ts(d(10)), 100, 10, 1), quarter_row("2021-09-30", ts(d(30)), 100, 10, 1),
                quarter_row("2021-12-31", ts(d(50)), 100, 10, 1), quarter_row("2022-03-31", ts(d(70)), 100, 10, 1),
                quarter_row("2022-06-30", ts(d(90), "19:30"), 130, 15, 1.5)]             # +50 % profit, after the close on day 90
        bars[91]["c"] = bars[90]["c"] * 1.03                                               # the market likes it next morning
        pos = R.pead(bars, rows)
        self.assertEqual(pos[90], 0)
        self.assertEqual(pos[91], 1)                                                       # decided at the close of the reaction day
        self.assertEqual(R.pead(bars[:91], rows), pos[:91])                                # nothing before it changes
        bars[91]["c"] = bars[90]["c"] * .995                                               # market disagrees: no trade
        self.assertFalse(any(R.pead(bars, rows)))


class Universe(unittest.TestCase):
    def test_point_in_time_members_use_only_past_turnover(self):
        bars = {s: daily(200, seed=k) for k, s in enumerate("ABC")}
        for b in bars["C"][:150]:
            b["v"] /= 100                                      # C is illiquid until bar 150 ...
        for b in bars["C"][150:]:
            b["v"] *= 100                                      # ... then becomes the most traded
        cal = [datetime.fromtimestamp(b["t"], IST).date().isoformat() for b in bars["A"]]
        idx = {s: {datetime.fromtimestamp(b["t"], IST).date().isoformat(): i for i, b in enumerate(bs)} for s, bs in bars.items()}
        early = F.pit_members(bars, idx, cal[120], 2)
        late = F.pit_members(bars, idx, cal[199], 2)
        self.assertNotIn("C", early)                           # not yet liquid at bar 120
        self.assertIn("C", late)


class OrderFlow(unittest.TestCase):
    def test_classification_splits_volume_without_lookahead(self):
        bars = daily(300, seed=8)
        rows = OF.classify(bars)
        for r, b in zip(rows, bars):
            self.assertAlmostEqual(r["buy"] + r["sell"], b["v"], places=6)
        self.assertEqual(OF.classify(bars[:200]), rows[:200])
        up = [r for r, a, b in zip(rows[60:], bars[59:], bars[60:]) if b["c"] > a["c"]]
        self.assertTrue(all(r["buy"] > r["sell"] for r in up))                # an up-bar is mostly buyer-initiated
        self.assertTrue(all(0 <= r["vpin"] <= 1 for r in rows if r["vpin"] is not None))


if __name__ == "__main__":
    unittest.main()
