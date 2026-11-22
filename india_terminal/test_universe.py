"""Universe builder on synthetic NSE full bhavcopies. Run: python -m unittest india_terminal.test_universe"""
import random
import tempfile
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest.mock import patch

from . import universe

DAYS = [date(2026, 11, 20) - timedelta(days=i) for i in range(28) if (date(2026, 11, 20) - timedelta(days=i)).weekday() < 5][:20]


def bhav(day, n=2600):
    rng = random.Random(day.toordinal())
    lines = ["SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, "
             "TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER"]
    for i in range(n):
        sym, series, price = f"S{i:04d}", "EQ", 100.0 + i % 50
        if i % 100 == 7:
            series = "BE"                                   # trade-to-trade
        if i % 100 == 13:
            price = 9.5                                     # penny stock
        if i in (3, 4):
            sym = f"FUND{i}BEES"                            # ETFs: very liquid, still excluded
        if i % 100 == 21 and day.day % 3 and day.day != 20:  # trades on the latest day, but under half the sessions
            continue
        turnover_lacs = (n - i) * 10 * (0.9 + 0.2 * rng.random())
        lines.append(f"{sym}, {series}, {day.strftime('%d-%b-%Y')}, {price}, {price}, {price}, {price}, {price}, {price}, "
                     f"{price}, 1000, {turnover_lacs:.2f}, 10, 500, {40 + i % 30}")
    return "\n".join(lines)


class TestUniverse(unittest.TestCase):
    def test_top_2000_with_every_exclusion_recorded(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            written = {}

            def fetch(url):
                ddmmyyyy = url.rsplit("_", 1)[1][:8]
                day = date(int(ddmmyyyy[4:]), int(ddmmyyyy[2:4]), int(ddmmyyyy[:2]))
                return bhav(day)
            with patch.object(universe, "DB", Path(tmp) / "nse.db"), \
                 patch.object(universe, "sessions", return_value=DAYS), \
                 patch.object(universe, "funds", return_value={}), \
                 patch("india_terminal.service.write", side_effect=lambda n, v: written.update({n: v})):
                out = universe.build(fetch=fetch)
                again = universe.build(fetch=lambda url: self.fail("cached day downloaded again"))
        doc = written["universe.json"]
        self.assertEqual((out["size"], out["target"], len(doc["sessions"])), (2000, 2000, 20))
        self.assertEqual(again["size"], 2000)
        syms = [r["symbol"] for r in doc["symbols"]]
        self.assertEqual(len(set(syms)), 2000)
        self.assertEqual([r["rank"] for r in doc["symbols"][:3]], [1, 2, 3])
        tov = [r["median_turnover"] for r in doc["symbols"]]
        self.assertEqual(tov, sorted(tov, reverse=True))       # ranked by median turnover
        ex = doc["excluded"]
        self.assertIn("ETF", ex["FUND3BEES"])
        self.assertIn("trade-to-trade", ex["S0007"])
        self.assertIn("price", ex["S0013"])
        self.assertIn("sessions", ex["S0021"])
        self.assertTrue(any("outside the top" in v for v in ex.values()))
        self.assertNotIn("FUND3BEES", syms)
        top = doc["symbols"][0]
        self.assertEqual(top["delivery_pct"], 40 + int(top["symbol"][1:]) % 30)   # median of that stock's delivery %


if __name__ == "__main__":
    unittest.main()
