"""Universe builder on synthetic NSE full bhavcopies, and the bar backfill against a fake FYERS.
Run: python -m unittest india_terminal.test_universe"""
import json
import random
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import fyers_budget, universe
from .fyers_history import MIN_HISTORY_DATE, FyersHistoryAuthError, FyersHistoryError
from .market import IST

DAYS =[date(2026, 11, 20) - timedelta(days=i) for i in range(28) if (date(2026, 11, 20) - timedelta(days=i)).weekday() < 5][:20]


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


def last_weekday():
    day = datetime.now(IST).date() - timedelta(days=1)
    while day.weekday() >= 5:
        day -= timedelta(days=1)
    return day


LAST = last_weekday()                                   # the "last completed session" the backfill sees


class FakeFyers:
    """FYERS as the backfill meets it: `history(symbol, tf, days)` counts days back from today, a range starting before
    6 May 2023 is refused with FYERS' own message, and the bars served land in an in-memory candle archive."""
    name, realtime = "FYERS", True

    def __init__(self, listed=None, broken=(), budget_calls=None, dead_token=False):
        self.archive, self.calls = {}, []
        self.listed, self.broken, self.budget_calls, self.dead_token = listed or {}, set(broken), budget_calls, dead_token

    def history(self, symbol, tf, days):
        start = datetime.now(IST).date() - timedelta(days=days)
        self.calls.append((symbol, tf, start))
        if self.dead_token:
            raise FyersHistoryAuthError("FYERS rejected the access token or the app lacks market-data permission.")
        if self.budget_calls is not None and len(self.calls) > self.budget_calls:
            raise fyers_budget.BudgetExhausted("FYERS daily data budget used (4,800 calls today); it resets at midnight IST")
        if start < MIN_HISTORY_DATE:
            raise FyersHistoryError("The chart history starts on 6 May 2023.")
        if symbol in self.broken:
            raise FyersHistoryError("FYERS does not recognize this instrument symbol.")
        rows, day = [], max(start, self.listed.get(symbol, start))
        while day <= LAST:
            if day.weekday() < 5:
                at = datetime(day.year, day.month, day.day, 9 if tf == 1440 else 15, 15, tzinfo=IST)
                rows.append({"t": int(at.timestamp()), "c": 100.0})
            day += timedelta(days=1)
        key = (symbol, "1d" if tf == 1440 else "15m")
        merged = {b["t"]: b for b in self.archive.get(key, []) + rows}
        self.archive[key] = [merged[t] for t in sorted(merged)]
        return rows

    def candles(self, symbol, interval, *args, **kwargs):
        return list(self.archive.get((symbol, interval), []))


class TestBackfill(unittest.TestCase):
    STOCKS = ["AAA", "BBB", "NEWCO", "BAD"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)

    def run_backfill(self, broker, stocks=None, hold=None):
        states = []
        with patch.object(universe, "DB", Path(self.tmp.name) / "nse.db"), \
             patch.object(universe, "members", return_value=list(stocks or self.STOCKS)), \
             patch.object(universe, "sessions", return_value=[LAST]), \
             patch.object(universe, "settings", return_value={**universe.DEFAULTS, "intraday_top": 2}), \
             patch.object(universe, "_broker_hold", return_value=hold), \
             patch("india_terminal.data.candles", side_effect=broker.candles):
            out = universe.backfill(broker, progress=lambda d: states.append(json.loads(json.dumps(d, allow_nan=False))))
        self.assertEqual(states[-1], json.loads(json.dumps(out)))
        return out

    def test_fyers_history_is_requested_from_6_may_2023_not_before(self):
        broker = FakeFyers(listed={"NEWCO": date(2025, 3, 3)}, broken={"BAD"})
        out = self.run_backfill(broker)
        self.assertTrue(all(start >= MIN_HISTORY_DATE for _, _, start in broker.calls), broker.calls[:5])
        daily_starts = {start for sym, tf, start in broker.calls if tf == 1440}
        self.assertEqual(daily_starts, {MIN_HISTORY_DATE})          # each stock and index: all FYERS has, in one go
        self.assertGreater(len(broker.archive[("AAA", "1d")]), 800)  # >= 252 bars for the Quant factor model
        self.assertEqual((out["done"], out["skipped"], out["failed"], out["pending"]), (3, 0, 1, 0))
        self.assertFalse(out["running"])
        self.assertNotIn("stopped", out)
        self.assertEqual(out["since"], "2023-05-06")
        self.assertEqual(out["failed_symbols"], {"BAD": "FYERS does not recognize this instrument symbol."})
        self.assertEqual(out["failures"], {"FYERS does not recognize this instrument symbol.": 1})
        self.assertEqual(out["errors"], ["FYERS does not recognize this instrument symbol. (1 stock: BAD)"])
        self.assertEqual(out["index_errors"], {})
        self.assertIn(("NSE:NIFTY50-INDEX", "1d"), broker.archive)

        # Next night: every stock is current (NEWCO too, though it can never reach DEEP_BARS), so nothing is
        # re-fetched but the failed one; AAA, with a month missing, is topped up from its last bar, not from 2023.
        aaa = broker.archive[("AAA", "1d")]
        broker.archive[("AAA", "1d")] = kept = [b for b in aaa if b["t"] < aaa[-1]["t"] - 30 * 86400]
        broker.calls.clear()
        out = self.run_backfill(broker)
        kept_last = datetime.fromtimestamp(kept[-1]["t"], IST).date()
        self.assertEqual(broker.calls, [("AAA", 1440, kept_last - timedelta(days=7)), ("BAD", 1440, MIN_HISTORY_DATE)])
        self.assertEqual((out["done"], out["skipped"], out["failed"], out["pending"]), (1, 2, 1, 0))
        self.assertEqual(broker.archive[("AAA", "1d")][-1]["t"], aaa[-1]["t"])

    def test_current_public_rows_do_not_prevent_broker_refresh(self):
        broker = FakeFyers()
        self.run_backfill(broker, ["AAA"])
        for interval in ("1d","15m"):
            broker.archive["AAA",interval][-1]["source"] = "Yahoo chart OHLC"
        broker.calls.clear()
        self.run_backfill(broker, ["AAA"])
        self.assertEqual({tf for sym,tf,start in broker.calls if sym=="AAA"},{1440,15})

    def test_provider_under_another_name_retries_from_the_floor(self):
        broker = FakeFyers()
        broker.name = "FYERS-PAPER"                               # no known floor: learns it from FYERS' refusal
        out = self.run_backfill(broker, ["AAA"])
        self.assertEqual((out["done"], out["failed"]), (1, 0))
        self.assertLess(broker.calls[0][2], MIN_HISTORY_DATE)
        self.assertEqual(broker.calls[1], ("AAA", 1440, MIN_HISTORY_DATE))

    def test_used_budget_stops_the_run_and_leaves_the_rest_pending(self):
        broker = FakeFyers(budget_calls=2)                        # AAA daily + 15m, then the day's budget is gone
        out = self.run_backfill(broker)
        self.assertEqual((out["done"], out["failed"], out["pending"]), (1, 0, 3))
        self.assertIn("midnight", out["stopped"])
        self.assertTrue(out["errors"][0].startswith("Stopped with 3 stocks pending: FYERS daily data budget used"))
        self.assertEqual(len(broker.calls), 3)                    # no index calls after the refusal

    def test_rejected_token_stops_the_run_instead_of_failing_every_stock(self):
        broker = FakeFyers(dead_token=True)
        out = self.run_backfill(broker)
        self.assertEqual((len(broker.calls), out["failed"], out["pending"]), (1, 0, 4))
        self.assertIn("access token", out["stopped"])

    def test_no_broker_calls_while_the_nse_session_is_open(self):
        broker = FakeFyers()
        out = self.run_backfill(broker, hold="NSE session open")
        self.assertEqual(broker.calls, [])
        self.assertEqual((out["done"], out["pending"]), (0, 4))
        self.assertTrue(out["stopped"].startswith("NSE session open; the universe scheduler resumes"))
        self.assertFalse(out["running"])

    def test_broker_hold_during_the_session_and_after_midnight(self):
        tue = date(2026, 12, 1)                                   # a regular NSE session day
        at = lambda d, h: datetime(d.year, d.month, d.day, h, 0, tzinfo=IST)
        self.assertIn("session open", universe._broker_hold(tue, at(tue, 11)))
        self.assertIsNone(universe._broker_hold(tue, at(tue, 19)))     # the scheduler's evening run
        self.assertIn("midnight", universe._broker_hold(tue, at(tue + timedelta(days=1), 1)))


if __name__ == "__main__":
    unittest.main()
