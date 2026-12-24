"""Daily history from NSE bhavcopies, and the fleet surviving a failed cycle. Run: python -m unittest india_terminal.test_bhav_history"""
import asyncio
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import bhav_history as H
from .candle_archive import CandleArchive
from .market import IST

HEAD = "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"


def row(sym, day, prev, o, h, l, c, v, series="EQ"):
    return f"{sym}, {series}, {day.strftime('%d-%b-%Y')}, {prev}, {o}, {h}, {l}, {c}, {c}, {c}, {v}, 1.0, 10, 5, 50.0\n"


class Parse(unittest.TestCase):
    def test_eq_row_wins_and_bad_rows_are_skipped(self):
        d = date(2026, 11, 27)
        text = HEAD + row("ACME", d, 100, 101, 103, 99, 102, 5000, "BE") + row("ACME", d, 100, 100, 104, 99, 103, 6000) \
            + row("ZERO", d, 0, 0, 0, 0, 0, 0) + row("BOND", d, 100, 100, 100, 100, 100, 1, "N1")
        out = H.parse(text, d)
        self.assertEqual(out, {"ACME": [100.0, 104.0, 99.0, 103.0, 6000.0, 100.0]})
        with self.assertRaises(ValueError):
            H.parse(text, d + timedelta(days=1))


class Adjust(unittest.TestCase):
    def test_a_two_for_one_split_back_adjusts_earlier_bars(self):
        days = [date(2026, 11, d) for d in (24, 25, 26, 27)]
        hist = [(days[0], [200, 204, 198, 202, 1000, 200]), (days[1], [202, 206, 200, 204, 1000, 202]),
                (days[2], [103, 105, 101, 104, 2100, 102]),           # ex-split: NSE base price 204 / 2 = 102
                (days[3], [104, 106, 103, 105, 2000, 104])]
        bars = H.adjust(hist)
        self.assertAlmostEqual(bars[0]["c"], 101.0)
        self.assertAlmostEqual(bars[1]["c"], 102.0)
        self.assertAlmostEqual(bars[1]["v"], 2000.0)
        self.assertAlmostEqual(bars[2]["c"], 104.0)
        self.assertEqual([b["factor"] for b in bars], [0.5, 0.5, 1.0, 1.0])

    def test_ordinary_days_are_unchanged(self):
        hist = [(date(2026, 11, 24), [100, 101, 99, 100, 10, 99]), (date(2026, 11, 25), [100, 102, 99, 101, 10, 100])]
        self.assertEqual([b["factor"] for b in H.adjust(hist)], [1.0, 1.0])


class Backfill(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        p = patch.object(H, "CACHE", Path(self.tmp.name) / "bhav")
        p.start()
        self.addCleanup(p.stop)
        self.archive = CandleArchive(str(Path(self.tmp.name) / "candles.db"))
        self.days = [date(2026, 11, 23) + timedelta(days=i) for i in range(5)]       # Mon..Fri

    def fetch(self, url):
        stamp = url.rsplit("_", 1)[1][:8]
        d = datetime.strptime(stamp, "%d%m%Y").date()
        if d not in self.days:
            raise OSError("404")
        i = self.days.index(d)
        return HEAD + row("NEWCO", d, 100 + i, 100 + i, 102 + i, 99 + i, 101 + i, 1000) \
            + row("OLDCO", d, 50 + i, 50 + i, 51 + i, 49 + i, 51 + i, 500)

    def stored(self, sym):
        with patch("india_terminal.data.RUNTIME", Path(self.tmp.name)):
            from . import data
            return data.candles(sym, "1d", runtime=Path(self.tmp.name))

    def test_fills_missing_days_without_overwriting_existing_bars(self):
        existing = [{"t": H.bar_time(self.days[0]), "o": 50, "h": 51, "l": 49, "c": 50.5, "v": 777, "closed": True}]
        self.archive.archive_closed_candles("OLDCO", 1440, existing, source="FYERS")
        from . import data
        real = data.candles

        def candles(sym, interval, runtime=None, **kw):              # data.candles calls itself with a db
            return real(sym, interval, Path(self.tmp.name), **kw)
        with patch.object(data, "candles", candles):
            out = H.backfill(["NEWCO", "OLDCO", "GHOST"], sessions=5, end=self.days[-1], fetch=self.fetch, pause=0,
                             archive=self.archive, log=lambda r: None)
            self.assertEqual(out["sessions"], 5)
            self.assertEqual(out["stocks_filled"], 2)
            new, old = candles("NEWCO", "1d"), candles("OLDCO", "1d")
        self.assertEqual(len(new), 5)
        self.assertEqual(len(old), 5)
        self.assertEqual(old[0]["v"], 777)                                          # the FYERS bar stays
        self.assertEqual(datetime.fromtimestamp(new[-1]["t"], IST).date(), self.days[-1])
        self.assertEqual(datetime.fromtimestamp(new[-1]["t"], IST).hour, 9)


class CatchUp(Backfill):
    """The scanner rejects every stock whose daily bars end before the last close."""
    test_fills_missing_days_without_overwriting_existing_bars = None

    def setUp(self):
        super().setUp()
        from . import data
        real = data.candles
        for target, name, value in ((H, "RUNTIME", Path(self.tmp.name)),
                                    (data, "candles", lambda s, i, runtime=None, **kw: real(s, i, Path(self.tmp.name), **kw))):
            p = patch.object(target, name, value)
            p.start()
            self.addCleanup(p.stop)
        self.asked = []

    def catch_up(self, day, clock):
        def fetch(url):
            self.asked.append(url)
            return self.fetch(url)
        now = datetime.combine(day, datetime.strptime(clock, "%H:%M").time(), IST)
        return H.catch_up(["NEWCO", "OLDCO"], now, fetch)

    def test_it_works_at_any_time_of_day(self):
        thursday, friday = self.days[3], self.days[4]
        self.assertEqual(self.catch_up(friday, "09:05"), {"day": thursday, "missing": 0, "of": 2})      # after 09:00, before the open
        self.assertTrue(self.asked)
        self.asked.clear()
        self.assertEqual(self.catch_up(friday, "11:00")["missing"], 0)
        self.assertEqual(self.asked, [])                                            # nothing is missing: NSE is not asked
        self.assertEqual(self.catch_up(friday, "17:00"), {"day": friday, "missing": 0, "of": 2})

    def test_a_day_that_nse_has_not_published(self):
        self.days = self.days[:4]
        self.catch_up(self.days[3], "17:00")
        self.asked.clear()
        self.assertEqual(self.catch_up(date(2026, 11, 27), "15:50")["missing"], 2)
        self.assertEqual(len(self.asked), 1)                                        # one question, no reading of all stocks

    def test_the_chart_feed_asks_whenever_it_runs(self):
        from . import moneyflow
        for clock in ("09:05", "12:00", "20:00"):
            now = datetime.combine(self.days[4], datetime.strptime(clock, "%H:%M").time(), IST)
            with self.subTest(clock=clock), patch.object(moneyflow, "_LAST", {"history": now.date().isoformat(), "stocks": now.date().isoformat(),
                                                                              "sectors": now.date().isoformat()}), \
                    patch.object(H, "catch_up") as asked, patch.object(moneyflow, "snapshot", return_value=1):
                moneyflow.maintain(None, now)
                moneyflow.maintain(None, now + timedelta(minutes=14))
                self.assertEqual(asked.call_count, 1)
                moneyflow.maintain(None, now + timedelta(minutes=15))
                self.assertEqual(asked.call_count, 2)


class StartupCheck(unittest.TestCase):
    def test_the_daily_prices_check(self):
        from .startup import daily_evidence
        morning = datetime(2026, 11, 27, 9, 0, tzinfo=IST)
        state = lambda missing, day=date(2026, 11, 26), of=2000: {"day": day, "missing": missing, "of": of}
        self.assertEqual(daily_evidence(state(1), morning), "1999 of 2000 stocks up to 26 Nov")
        with self.assertRaisesRegex(ValueError, "1713 of 2000 stocks lack the prices of 26 Nov"):
            daily_evidence(state(1713), morning)
        with self.assertRaisesRegex(ValueError, "stock list is empty"):
            daily_evidence(state(0, of=0), morning)
        self.assertIn("not published", daily_evidence(state(2000, morning.date()), morning.replace(hour=16)))


class ClaimTheFleet(unittest.TestCase):
    """Closing ZILLERS without STOP FLEET leaves the ledger marked as running. The next start must work, a second fleet must not."""
    def test_a_leftover_running_mark(self):
        from . import service, startup
        from .ledger import Ledger
        now = datetime(2026, 11, 27, 9, 0, tzinfo=IST)
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, patch.object(service, "STATE", Path(tmp)):
            ledger = Ledger(Path(tmp) / "ledger.db")
            ledger.control("start", now)
            first = startup.claim(ledger, now)
            self.assertIsNotNone(first)
            self.assertFalse(ledger.controls()["running"])
            ledger.control("start", now)                                            # this fleet is running now
            self.assertIsNone(startup.claim(ledger, now))
            self.assertTrue(ledger.controls()["running"])
            first.close()                                                           # its process has ended
            again = startup.claim(ledger, now)
            self.assertIsNotNone(again)
            self.assertFalse(ledger.controls()["running"])
            again.close()


class Rotation(unittest.TestCase):
    """After a restart the fleet has no stock picks. Positions held overnight must not keep it from choosing some."""
    def picks(self, chosen, held):
        from . import fleet as F, service
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            class Ledger:
                def positions(self):
                    return held
            bot = F.Fleet(Ledger(), None, clock=lambda: datetime(2026, 11, 27, 9, 25, tzinfo=IST))
            bot.selected = chosen
            rows = [{"symbol": "NEW", "tier": "TREND", "reasons": []}, {"symbol": "OLD", "tier": "TREND", "reasons": ["stale_daily_history"]}]
            with patch.object(service, "STATE", Path(tmp)), patch.object(service, "scan", return_value={"rows": rows}), \
                    patch.object(F, "controls_fresh", return_value=True):
                asyncio.run(bot.rotate(None))
            return [r["symbol"] for r in bot.selected]

    def test_overnight_positions(self):
        self.assertEqual(self.picks([], []), ["NEW"])
        self.assertEqual(self.picks([], [{"symbol": "HELD"}]), ["NEW"])
        self.assertEqual(self.picks([{"symbol": "KEPT"}], [{"symbol": "HELD"}]), ["NEW"])


class FleetSurvives(unittest.TestCase):
    def test_a_failed_cycle_is_logged_and_the_fleet_keeps_running(self):
        from . import fleet as F
        from .fyers_history import FyersHistoryRateLimitError
        calls = {"n": 0}

        class Ledger:
            def __init__(self):
                self.events = []

            def controls(self):
                calls["n"] += 1
                return {"running": calls["n"] <= 3}

            def tx(self):
                class Tx:
                    def __enter__(s): return None
                    def __exit__(s, *a): return False
                return Tx()

            def event(self, db, now, kind, symbol="", detail=None):
                self.events.append((kind, detail))

        ledger = Ledger()

        class Fleet:
            def __init__(self, ledger, broker):
                self.bus = self.fast = self
                self.clock = lambda: datetime(2026, 12, 1, 11, 0, tzinfo=IST)
                self.pause = lambda: 5

            async def run(self):                                                    # the fast desk's own loop
                raise ValueError("no live prices")

            async def send(self, event):
                if event.kind == "Poll":
                    raise FyersHistoryRateLimitError("FYERS data request limit reached")

        async def no_sleep(_):
            return None
        with patch.object(F, "Fleet", Fleet), patch.object(F, "operator_commands", lambda fleet: no_sleep(0)), \
             patch.object(F, "session", lambda now: {"status": "Open"}), patch.object(F.asyncio, "sleep", no_sleep):
            asyncio.run(F.run(None, ledger))
        alerts = [d for k, d in ledger.events if k == "SystemAlert"]
        self.assertEqual(len(alerts), 3)                                            # three cycles, three alerts, no crash
        self.assertEqual(alerts[0]["reason"], "FyersHistoryRateLimitError")


if __name__ == "__main__":
    unittest.main()
