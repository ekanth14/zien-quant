"""FYERS data budget shared by every process, and the fleet's call volume. Run: python -m unittest india_terminal.test_fyers_budget"""
import asyncio
import io
import os
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from . import fyers_budget as FB
from .ledger import Ledger
from .market import IST, ROOT


class FakeTime:
    def __init__(self, start):
        self.now = start
        self.sleeps = []

    def clock(self):
        return self.now

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.now += seconds


class Budget(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        patcher = patch.object(FB, "PATH", Path(self.tmp.name) / "budget.db")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.t = FakeTime(datetime(2026, 12, 1, 10, 0, tzinfo=IST).timestamp())

    def take(self, n=1, **kw):
        for _ in range(n):
            FB.acquire(clock=self.t.clock, sleep=self.t.sleep, **kw)
            self.t.now += 0.3                                    # each call takes a moment

    def test_never_more_than_the_minute_or_second_limit(self):
        start = self.t.now
        self.take(FB.PER_MINUTE + 5)
        window = [s for s in self.t.sleeps if s > 1]
        self.assertTrue(window, "the 41st call must wait for the minute window")
        self.assertGreaterEqual(self.t.now - start, 60)
        self.assertLessEqual(FB.usage(clock=self.t.clock)["minute"], FB.PER_MINUTE)
        self.assertEqual(FB.usage(clock=self.t.clock)["today"], FB.PER_MINUTE + 5)

    def test_calls_are_spread_evenly_over_the_minute(self):
        stamps = []
        for _ in range(5):
            FB.acquire(clock=self.t.clock, sleep=self.t.sleep)          # no time passes between calls
            stamps.append(self.t.now)
        gaps = [b - a for a, b in zip(stamps, stamps[1:])]
        pace = max(FB.SPACING, 60 / FB.PER_MINUTE)
        self.assertTrue(all(g >= pace - 1e-6 for g in gaps), gaps)     # never a burst, even inside the minute

    def test_per_second_limit(self):
        start = self.t.now
        for _ in range(FB.PER_SECOND + 1):
            FB.acquire(clock=self.t.clock, sleep=self.t.sleep)          # no time passes between calls
        self.assertGreaterEqual(self.t.now - start, 1)

    def test_a_429_pauses_every_caller_past_the_minute(self):
        self.take()
        self.assertEqual(FB.cooldown(clock=self.t.clock), 1)
        before = self.t.now
        self.take()
        self.assertGreaterEqual(self.t.now - before, FB.COOLDOWN)
        self.assertEqual(FB.cooldown(clock=self.t.clock), 2)
        self.assertEqual(FB.usage(clock=self.t.clock)["rate_limited"], 2)

    def test_a_429_lowers_the_minute_cap_and_the_pace_for_the_rest_of_the_day(self):
        self.take(25)
        recent = FB.usage(clock=self.t.clock)["minute"]               # calls in the minute before the 429
        FB.cooldown(clock=self.t.clock)
        cap = FB.usage(clock=self.t.clock)["minute_limit"]
        self.assertEqual(cap, max(FB.MIN_CAP, int(recent * 0.6)))
        self.assertLess(cap, FB.PER_MINUTE)
        self.t.now += FB.COOLDOWN + 60
        stamps = []
        for _ in range(cap + 1):
            FB.acquire(clock=self.t.clock, sleep=self.t.sleep)
            stamps.append(self.t.now)
        self.assertGreaterEqual(stamps[-1] - stamps[0], 60)          # cap + 1 calls span more than a minute
        self.assertTrue(all(b - a >= 60 / cap - 1e-6 for a, b in zip(stamps, stamps[1:])))
        FB.cooldown(clock=self.t.clock)
        self.assertGreaterEqual(FB.usage(clock=self.t.clock)["minute_limit"], FB.MIN_CAP)
        self.t.now = datetime(2026, 12, 2, 9, 0, tzinfo=IST).timestamp()
        self.assertEqual(FB.usage(clock=self.t.clock)["minute_limit"], FB.PER_MINUTE)   # a new day starts over

    def test_daily_budget_stops_calls_until_midnight(self):
        with patch.object(FB, "PER_DAY", 3):
            self.take(3)
            with self.assertRaisesRegex(FB.BudgetExhausted, "midnight"):
                self.take()
            self.t.now = datetime(2026, 12, 2, 9, 0, tzinfo=IST).timestamp()
            self.take()                                              # a new IST day has a new budget
        self.assertEqual(FB.usage(clock=self.t.clock)["today"], 1)

    def test_low_priority_process_leaves_room_for_the_fleet(self):
        with patch.object(FB, "SHARE", 0.5), patch.object(FB, "DAY_RESERVE", 10), patch.object(FB, "PER_DAY", 31):
            start = self.t.now
            self.take(21)
            self.assertGreaterEqual(self.t.now - start, 60)          # waited after half the minute cap
            with self.assertRaises(FB.BudgetExhausted):
                self.take()                                          # 21 used of 31, 10 kept for the fleet

    def test_separate_processes_share_one_budget(self):
        # Two real processes, 6 calls each, with 4 a second allowed in total: 12 calls need more than 2 seconds.
        code = ("import sys; from pathlib import Path; from india_terminal import fyers_budget as FB; "
                "FB.PATH = Path(sys.argv[1]); FB.SPACING = 0.05; FB.PER_MINUTE = 600; "
                "[FB.acquire() for _ in range(6)]")
        path = str(Path(self.tmp.name) / "shared.db")
        start = time.monotonic()
        procs = [subprocess.Popen([sys.executable, "-c", code, path], cwd=ROOT) for _ in range(2)]
        self.assertEqual([p.wait(timeout=60) for p in procs], [0, 0])
        self.assertGreaterEqual(time.monotonic() - start, 2.0)
        with patch.object(FB, "PATH", Path(path)):
            self.assertEqual(FB.usage()["today"], 12)


class BrokerUsesTheBudget(unittest.TestCase):
    def fyers(self):
        from . import broker
        fy = broker.Fyers.__new__(broker.Fyers)
        fy.provider = MagicMock()
        fy.provider._credentials.return_value = ("APP-100", "token")
        return broker, fy

    def run_call(self, replies, path="data/quotes"):
        broker, fy = self.fyers()

        def urlopen(req, timeout):
            reply = replies.pop(0)
            if isinstance(reply, int):
                raise urllib.error.HTTPError(req.full_url, reply, "limit", {}, io.BytesIO(b""))
            return io.BytesIO(reply)
        with patch.object(broker.Fyers, "PACE", MagicMock()), patch.object(broker, "urlopen", side_effect=urlopen), \
             patch.object(FB, "acquire") as acquire, patch.object(FB, "cooldown") as cooldown, \
             patch.object(broker.time, "sleep"):
            try:
                return fy.call(path), acquire, cooldown
            except ValueError as exc:
                return exc, acquire, cooldown

    def test_data_call_takes_a_slot_and_one_429_pauses_then_retries(self):
        value, acquire, cooldown = self.run_call([429, b'{"s":"ok"}'])
        self.assertEqual(value, {"s": "ok"})
        self.assertEqual((acquire.call_count, cooldown.call_count), (2, 1))

    def test_second_429_stops_instead_of_adding_breaches(self):
        value, acquire, cooldown = self.run_call([429, 429, b'{"s":"ok"}'])
        self.assertIsInstance(value, ValueError)
        self.assertIn("429", str(value))
        self.assertEqual((acquire.call_count, cooldown.call_count), (2, 2))

    def test_account_calls_are_not_counted_as_data(self):
        value, acquire, _ = self.run_call([b'{"s":"ok"}'], path="api/v3/profile")
        self.assertEqual(value, {"s": "ok"})
        acquire.assert_not_called()


class QuoteTime(unittest.TestCase):
    """FYERS' quote `tt` is the trading date, not the trade time: live quotes are stamped when FYERS replies."""

    def quotes(self, at, volume=463611, ticker="NSE:RELIANCE-EQ"):
        from . import broker
        fy = broker.Fyers.__new__(broker.Fyers)
        day = int(datetime(2026, 12, 1, 5, 30, tzinfo=IST).timestamp())            # 00:00 UTC on 1 Dec
        reply = {"s": "ok", "d": [{"n": ticker, "s": "ok",
                                   "v": {"lp": 1380.6, "tt": str(day), "chp": -0.2, "volume": volume}}]}
        with patch.object(fy, "call", return_value=reply), patch.object(broker.time, "time", return_value=at):
            return fy.quotes([ticker])[ticker], day

    def test_live_index_quote_is_stamped_on_receipt_without_volume(self):
        at = datetime(2026, 12, 1, 9, 30, tzinfo=IST).timestamp()
        q, _ = self.quotes(at, volume=0, ticker="NSE:NIFTY50-INDEX")
        self.assertEqual(q["stamp"], at)

    def test_live_session_quote_is_stamped_on_receipt(self):
        at = datetime(2026, 12, 1, 9, 21, 33, tzinfo=IST).timestamp()
        q, _ = self.quotes(at)
        self.assertEqual(q["stamp"], at)

    def test_closed_market_or_untraded_stock_keeps_the_date_stamp(self):
        q, day = self.quotes(datetime(2026, 12, 1, 20, 0, tzinfo=IST).timestamp())
        self.assertEqual(q["stamp"], day)
        q, day = self.quotes(datetime(2026, 12, 1, 9, 21, tzinfo=IST).timestamp(), volume=0)
        self.assertEqual(q["stamp"], day)


class FleetCallVolume(unittest.TestCase):
    """The fleet must fit FYERS Standard's 50 data calls a minute and 5,000 a day."""

    def test_one_quote_call_per_poll_and_history_only_when_a_bar_is_due(self):
        from .fleet import Event, Fleet
        from .market import session
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        ledger = Ledger(Path(tmp.name) / "t.db")
        t = FakeTime(datetime(2026, 12, 1, 10, 31, tzinfo=IST).timestamp())
        self.assertEqual(session(datetime.fromtimestamp(t.now, IST))["status"], "Open")
        calls = []

        class Broker:
            def quotes(self, tickers):
                calls.append(("quotes", len(tickers)))
                return {k: {"price": 100.0, "stamp": t.now} for k in tickers}

            def depth(self, ticker):
                calls.append(("depth", ticker))
                return {"ask": 100.0, "bid": 99.9, "lower": 90, "upper": 110}

            def history(self, symbol, tf, days):
                calls.append(("history", symbol))
                return []                                            # bar not published yet

        ledger.control("start", datetime.fromtimestamp(t.now, IST))
        fleet = Fleet(ledger, Broker(), clock=lambda: datetime.fromtimestamp(t.now, IST))
        fleet.selected = [{"symbol": s} for s in ("AAA", "BBB", "CCC", "DDD", "EEE")]
        for _ in range(60):                                          # five minutes of 5-second fleet loops
            asyncio.run(fleet.bus.send(Event("Poll", "", {})))
            t.now += 5
        quote_calls = [c for c in calls if c[0] == "quotes"]
        history_calls = [c for c in calls if c[0] == "history"]
        self.assertEqual(len(quote_calls), 30)                       # one batched call every 10 s
        self.assertTrue(all(n == 5 for _, n in quote_calls))
        self.assertEqual(len(history_calls), 15)                     # three tries per stock for the unpublished bar
        per_minute = len(calls) / 5
        self.assertLessEqual(per_minute, 12, calls)


if __name__ == "__main__":
    unittest.main()
