"""Research note (Desk panel). Run: python -m unittest india_terminal.test_stock_note"""
import json
import math
import unittest
from datetime import date, datetime, timedelta

from . import stock_note as N
from .market import IST
from .quant_api import clean

ENDS = ["2025-03-31", "2025-06-30", "2025-09-30", "2025-12-31", "2026-03-31", "2026-06-30", "2026-09-30"]


def filing(end, revenue, profit, eps, days=90):
    e = date.fromisoformat(end)
    published = datetime.combine(e + timedelta(days=40), datetime.min.time(), IST).timestamp()
    return {"period_start": (e - timedelta(days=days)).isoformat(), "period_end": end, "revenue": revenue, "income": None,
            "profit": profit, "eps": eps, "basis": "Consolidated", "published": published}


def growing(rate=0.05):
    return [filing(end, 1e10 * (1 + rate) ** k, 1.5e9 * (1 + rate) ** k, 10.0 * (1 + rate) ** k) for k, end in enumerate(ENDS)]


def bars(n=300, rate=0.002, base=100.0):
    out, d, c = [], datetime(2025, 6, 2, 9, 15, tzinfo=IST), base
    while len(out) < n:
        if d.weekday() < 5:
            prev, c = c, c * (1 + rate * (1 if len(out) % 4 else -1.5))
            out.append({"t": d.timestamp(), "o": prev, "h": max(prev, c) * 1.004, "l": min(prev, c) * 0.996, "c": c, "v": 1e5})
        d += timedelta(days=1)
    return out


class Pieces(unittest.TestCase):
    def test_lin_maps_and_clips(self):
        self.assertAlmostEqual(N.lin(0.125, 0.0, 0.25, 20), 10.0)
        self.assertEqual(N.lin(1.0, 0.0, 0.25, 20), 20.0)
        self.assertEqual(N.lin(-1.0, 0.0, 0.25, 20), 0.0)
        self.assertAlmostEqual(N.lin(45, 80, 10, 20), 10.0)                   # lower is better
        self.assertIsNone(N.lin(None, 0, 1, 5))
        self.assertIsNone(N.lin(math.nan, 0, 1, 5))

    def test_quarters_skip_annual_rows_and_compute_yoy(self):
        rows = growing() + [filing("2026-03-31", 4e10, 6e9, 40.0, days=364)]
        rows.sort(key=lambda r: r["period_end"])
        qs = N.quarters(rows)
        self.assertEqual(len(qs), 7)
        last = qs[-1]
        self.assertEqual((last["period_end"], last["label"]), ("2026-09-30", "Sep 26"))
        self.assertAlmostEqual(last["revenue_cr"], 1e3 * 1.05 ** 6)
        self.assertAlmostEqual(last["revenue_yoy"], 1.05 ** 4 - 1)
        self.assertAlmostEqual(last["margin"], 0.15)
        self.assertIsNone(qs[0]["revenue_yoy"])                               # no year-ago quarter
        self.assertEqual(len(N.quarters(rows, keep=3)), 3)

    def test_price_context(self):
        self.assertEqual(set(N.price_context(bars(20), bars(20))), {"close", "as_of"})
        px = N.price_context(bars(300, 0.003), bars(300, 0.001))
        self.assertEqual([r["label"] for r in px["returns"]], ["1 week", "1 month", "3 months", "6 months", "1 year"])
        self.assertGreater(px["rel63"], 0)
        self.assertLessEqual(px["from_high"], 0)
        self.assertTrue(0 <= px["range_pos"] <= 1)
        self.assertGreater(px["vol63"], 0)
        self.assertLessEqual(px["max_dd"], 0)
        self.assertGreater(px["close"], px["dma200"])

    def test_score_scales_to_the_parts_it_has(self):
        px = N.price_context(bars(300, 0.003), bars(300, 0.001))
        fin = {"revenue_yoy": 0.25, "profit_yoy": 0.40, "net_margin_ttm": 0.25, "pe": 10.0, "eps_ttm": 5.0}
        full = N.score(fin, 20.0, px)
        self.assertEqual(full["covered"], 100)
        parts = {p["key"]: p["points"] for p in full["parts"]}
        self.assertEqual((parts["growth"], parts["profitability"], parts["valuation"]), (25.0, 20.0, 20.0))
        self.assertTrue(0 <= full["total"] <= 100)
        only_price = N.score({}, None, px)
        self.assertEqual(only_price["covered"], 35)
        self.assertTrue(0 <= only_price["total"] <= 100)
        loss = N.score({"eps_ttm": -1.0, "pe": None}, 20.0, {})
        self.assertEqual((loss["covered"], loss["total"]), (20, 0))
        self.assertIsNone(N.score({}, None, {})["total"])

    def test_bullets(self):
        px = {"rel63": 0.12, "from_high": -0.02, "close": 110, "dma200": 100, "vol63": 0.55}
        qs = [{"margin": m} for m in (0.10, 0.11, 0.12, 0.13)]
        out = N.bullets({"revenue_yoy": 0.2, "profit_yoy": -0.1, "pe": 40.0}, 20.0, px, qs, -0.08)
        good, bad = " ".join(out["strengths"]), " ".join(out["weaknesses"])
        self.assertIn("Revenue +20%", good)
        self.assertIn("risen for three quarters", good)
        self.assertIn("within 5% of its 52-week high", good)
        self.assertIn("Profit -10%", bad)
        self.assertIn("well above the sector peers' median", bad)
        self.assertIn("Behind its sector by 8 points", bad)
        self.assertIn("Volatile", bad)


class Build(unittest.TestCase):
    def test_note_with_filings_and_peers(self):
        b, nifty = bars(300, 0.003), bars(300, 0.001)
        out = N.build("TEST", b, nifty, "IT", growing(), {"TEST": 99.0, "P1": 20.0, "P2": 30.0, "P3": 40.0}, [{"symbol": "P1"}],
                      sector_m3=0.02, extra={"rank": 7})
        eps_ttm = sum(10.0 * 1.05 ** k for k in range(3, 7))
        self.assertAlmostEqual(out["financials"]["pe"], b[-1]["c"] / eps_ttm, places=3)
        self.assertEqual(out["valuation"]["sector_median_pe"], 30.0)           # the stock itself is left out
        self.assertEqual(out["valuation"]["peers_with_pe"], 3)
        self.assertEqual(out["score"]["covered"], 100)
        self.assertEqual(out["drivers"], N.DRIVERS["IT"])
        self.assertEqual(out["last_filing"], "2026-11-09")
        self.assertEqual((out["rank"], out["notes"]), (7, []))
        self.assertAlmostEqual(out["vs_sector_m3"], out["price"]["returns"][2]["stock"] - 0.02)
        json.dumps(clean(out), allow_nan=False)

    def test_note_without_filings_or_enough_peers(self):
        out = N.build("TEST", bars(), bars(), None, [], {"P1": 20.0, "P2": 30.0}, [])
        self.assertIsNone(out["valuation"]["sector_median_pe"])
        self.assertEqual(out["score"]["covered"], 35)
        self.assertEqual(out["drivers"], N.DRIVERS["Others"])
        self.assertTrue(out["notes"])
        self.assertIsNone(out["last_filing"])

    def test_bank_filings_score_income_growth_only(self):
        rows = [dict(r, revenue=None, income=r["revenue"], profit=None, eps=None) for r in growing()]
        out = N.build("BANKX", bars(300, 0.003), bars(300, 0.001), "Bank", rows, {}, [])
        self.assertAlmostEqual(out["financials"]["revenue_yoy"], 1.05 ** 4 - 1)
        self.assertEqual(out["score"]["covered"], 60)                          # growth + momentum + stability
        self.assertEqual(len(out["notes"]), 1)
        self.assertIn("income but no profit", out["notes"][0])

    def test_every_board_sector_has_a_driver_line(self):
        from . import moneyflow as mf
        board = set(mf.INDUSTRY.values()) | set(mf.MASTER.values()) | {"PSU Bank", "Bank", "Defence", "Insurance", "Cap mkts", "New-age"}
        self.assertEqual(board - set(N.DRIVERS), set())


if __name__ == "__main__":
    unittest.main()
