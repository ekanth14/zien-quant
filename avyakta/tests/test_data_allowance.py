"""FYERS data allowance (Standard plan: 50 requests a minute, 5,000 a day): the fleet asks for data only when it can
use it, charts and backfills never take the fleet's share, and a rate-limit reply pauses every process together.
No network: fake clock, fake broker."""
import asyncio
import collections
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _stub_missing(*names):
    import importlib
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock()


_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import fleet as fleetmod                              # noqa: E402
from india_terminal import fyers_limits                                   # noqa: E402
from india_terminal.fleet import Fleet                                    # noqa: E402
from india_terminal.ledger import Ledger                                  # noqa: E402
from india_terminal.market import IST                                     # noqa: E402

DAY = datetime(2026, 11, 25, tzinfo=IST)          # a Wednesday session
ENV = {"FYERS_DATA_REQ_PER_MINUTE": "45", "FYERS_DATA_REQ_PER_DAY": "100", "FYERS_DATA_TRADING_RESERVE": "40",
       "FYERS_DATA_LOW_PER_MINUTE": "20"}


class Limits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.now = [DAY.replace(hour=10)]
        test = self

        class FakeTime:
            @staticmethod
            def time():
                return test.now[0].timestamp()

            @staticmethod
            def sleep(seconds):
                test.now[0] += timedelta(seconds=max(0.0, seconds))

        class FakeDateTime(datetime):
            @classmethod
            def now(cls, tz=None):
                return test.now[0].astimezone(tz) if tz else test.now[0]

        self.patches = [mock.patch.object(fyers_limits, "time", FakeTime),
                        mock.patch.object(fyers_limits, "datetime", FakeDateTime),
                        mock.patch.dict(os.environ, ENV)]
        for p in self.patches:
            p.start()
        fyers_limits.set_process_priority("normal")

    def tearDown(self):
        for p in self.patches:
            p.stop()
        fyers_limits.set_process_priority("normal")
        self.tmp.cleanup()

    def take(self, n, priority=None):
        stamps = []
        for _ in range(n):
            fyers_limits.acquire_data_api_slot(self.root, priority=priority)
            stamps.append(self.now[0].timestamp())
        return stamps

    def test_pace_and_daily_cap(self):
        stamps = self.take(46)
        self.assertGreaterEqual(stamps[45] - stamps[0], 60.0)                    # 45 a minute at most
        self.assertTrue(all(b - a >= 60 / 45 - 1e-6 for a, b in zip(stamps, stamps[1:])))
        self.take(54)
        with self.assertRaises(fyers_limits.FyersDataQuotaError):
            self.take(1)
        self.assertEqual(fyers_limits.snapshot(self.root)["remaining"], 0)

    def test_charts_and_backfills_leave_the_fleet_its_reserve_in_market_hours(self):
        fyers_limits.set_process_priority("low")
        self.take(60)                                                            # 100 - 40 reserved
        with self.assertRaises(fyers_limits.FyersDataQuotaError) as err:
            self.take(1)
        self.assertIn("trading fleet", str(err.exception))
        self.take(40, priority="normal")                                         # the fleet still has its 40
        with self.assertRaises(fyers_limits.FyersDataQuotaError):
            self.take(1, priority="normal")

    def test_reserve_is_released_after_the_session(self):
        self.now[0] = DAY.replace(hour=16)
        self.take(100, priority="low")
        self.assertEqual(fyers_limits.snapshot(self.root)["used"], 100)

    def test_low_priority_gets_at_most_its_share_of_each_minute(self):
        low = self.take(20, priority="low")
        normal = self.take(1, priority="normal")
        self.assertLess(normal[0] - low[-1], 2.0)                                # the fleet is not held up
        later = self.take(1, priority="low")
        self.assertGreaterEqual(later[0] - low[0], 60.0)                         # the 21st chart request waits

    def test_a_rate_limit_reply_pauses_every_process(self):
        self.take(1)
        before = self.now[0].timestamp()
        self.assertAlmostEqual(fyers_limits.note_rate_limited(self.root), 61.0, delta=0.01)
        after = self.take(1, priority="normal")[0]
        self.assertGreaterEqual(after - before, 61.0)
        fyers_limits.note_rate_limited(self.root)
        self.assertAlmostEqual(fyers_limits.note_rate_limited(self.root), 61.0, delta=0.01)    # third: still a minute,
        self.assertEqual(fyers_limits.snapshot(self.root)["strikes"], 3)                        # but at a lower rate
        self.assertAlmostEqual(fyers_limits.note_rate_limited(self.root), 180.0, delta=0.01)   # fourth: 3 minutes

    def test_after_a_refusal_the_app_stays_slower_for_the_day(self):
        lim = fyers_limits._limits()
        self.assertEqual([fyers_limits.slowed(lim, n) for n in (0, 1, 3, 6)], [(45, 20), (35, 11), (25, 8), (15, 5)])
        self.assertEqual(fyers_limits.snapshot(self.root)["per_minute"], 45)
        fyers_limits.note_rate_limited(self.root)
        self.assertEqual(fyers_limits.snapshot(self.root)["per_minute"], 35)
        self.now[0] += timedelta(seconds=120)                                    # past the pause
        stamps = self.take(3, priority="normal")
        self.assertTrue(all(b - a >= 60 / 35 - 1e-6 for a, b in zip(stamps, stamps[1:])))
        low = self.take(12, priority="low")
        self.assertGreaterEqual(low[-1] - low[0], 60.0)                          # charts and backfills: 11 a minute

    def test_new_day_starts_a_new_count(self):
        self.take(5)
        self.now[0] += timedelta(days=1)
        self.assertEqual(fyers_limits.snapshot(self.root)["used"], 0)
        self.take(1)
        self.assertEqual(fyers_limits.snapshot(self.root)["used"], 1)


class CountingBroker:
    """FYERS-like broker that counts requests. 15-minute bars close on the clock's 15-minute boundaries; with
    lag=True the newest closed bar is not published yet."""
    def __init__(self, clock, name=None):
        self.clock, self.lag, self.price = clock, False, 100.0
        self.calls = collections.Counter()
        self.log = []
        if name:
            self.name = name

    def quotes(self, tickers):
        self.calls["quotes"] += 1
        self.log.append(("quotes", tuple(tickers)))
        return {t: {"price": self.price, "stamp": self.clock().timestamp()} for t in tickers}

    def depth(self, ticker):
        self.calls["depth"] += 1
        return {"bid": 99.95, "ask": 100.05, "spread": .001, "depth": 1e7, "imbalance": .1, "lower": 90.0, "upper": 110.0}

    def history(self, symbol, tf, days, fresh=False):
        self.calls["history"] += 1
        self.log.append(("history", symbol, fresh))
        last_close = int(self.clock().timestamp() // 900) * 900 - (900 if self.lag else 0)
        return [{"t": c - 900, "o": 100, "h": 101, "l": 99, "c": 100, "v": 1000, "closed": True}
                for c in range(last_close - 900 * 60, last_close + 1, 900)]

    def halted(self):
        return False


class Polling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [DAY.replace(hour=10, minute=0, second=6)]
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.ledger.control("start", self.now[0])
        self.broker = CountingBroker(lambda: self.now[0])
        self.fleet = Fleet(self.ledger, self.broker, judge=lambda p: {"verdict": "REJECT"}, clock=lambda: self.now[0])
        self.fleet.selected = [{"symbol": s, "tier": "LIQUID", "reasons": [], "sector": "X", "log_turnover": 22.0}
                               for s in ("AAA", "BBB", "CCC")]
        self.sent = []

        async def capture(event):
            self.sent.append(event)
        self.fleet.bus.send = capture
        self.held = []
        self.patches = [mock.patch.object(fleetmod.paperbots, "snapshot", lambda ledger: []),
                        mock.patch.object(fleetmod.service, "history_coverage", lambda now: {"ok": True}),
                        mock.patch.object(self.ledger, "report", lambda: {"positions": [
                            {"symbol": s, "mark": self.broker.price, "stop": self.stop, "target": 103.0} for s in self.held],
                            "fills": [], "cash": 1_000_000.0, "nav": 1_000_000.0}),
                        mock.patch.object(self.ledger, "positions", lambda: [      # the position monitor's view
                            {"symbol": s, "mark": self.broker.price, "stop": self.stop, "target": 103.0} for s in self.held])]
        self.stop = 98.0
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def poll(self, at=None):
        if at is not None:
            self.now[0] = at
        asyncio.run(self.fleet.poll(None))

    def kinds(self):
        return [e.kind for e in self.sent]

    def test_history_only_after_a_bar_closes_then_one_quote_and_the_books(self):
        self.poll()
        self.assertEqual(self.broker.calls, {"history": 3, "quotes": 1, "depth": 3})
        self.assertTrue(all(fresh for kind, *rest in self.broker.log if kind == "history" for fresh in rest[1:]))
        self.assertEqual(self.kinds(), ["MarketUpdate"] * 3)
        bar = self.sent[0].values["bars"][-1]
        self.assertEqual(bar["t"] + 900, int(DAY.replace(hour=10).timestamp()))   # the 09:45-10:00 bar
        for minute, second in ((0, 11), (5, 0), (10, 30), (15, 0), (15, 4)):    # nothing new until 10:15 + grace
            self.poll(DAY.replace(hour=10, minute=minute, second=second))
        self.assertEqual(self.broker.calls, {"history": 3, "quotes": 1, "depth": 3})
        self.poll(DAY.replace(hour=10, minute=15, second=6))
        self.assertEqual(self.broker.calls, {"history": 6, "quotes": 2, "depth": 6})
        self.assertEqual(self.kinds(), ["MarketUpdate"] * 6)

    def test_a_whole_flat_day_stays_far_inside_the_allowance(self):
        t = DAY.replace(hour=9, minute=15)
        while t < DAY.replace(hour=15, minute=15):
            self.poll(t)
            t += timedelta(seconds=5)
        calls = sum(self.broker.calls.values())
        self.assertEqual(self.broker.calls["history"], 3 * 23)                   # bars closing 09:30 ... 15:00
        self.assertLess(calls, 200)                                              # before: ~45 a minute, all day

    def test_a_late_bar_is_asked_again_a_few_times_then_waits_for_the_next(self):
        self.broker.lag = True
        for second in range(6, 6 + 20 * 6, 5):
            self.poll(DAY.replace(hour=10, minute=0) + timedelta(seconds=second))
        self.assertEqual(self.broker.calls["history"], 3 * 3)                    # first ask + 2 re-asks each
        self.assertEqual(self.kinds(), [])
        self.broker.lag = False
        self.poll(DAY.replace(hour=10, minute=10))
        self.assertEqual(self.broker.calls["history"], 9)                        # waits for the next bar
        self.poll(DAY.replace(hour=10, minute=15, second=6))
        self.assertEqual(self.kinds(), ["MarketUpdate"] * 3)

    def test_nothing_is_asked_before_the_first_bar_closes(self):
        self.poll(DAY.replace(hour=9, minute=20))
        self.poll(DAY.replace(hour=9, minute=30, second=2))
        self.assertEqual(sum(self.broker.calls.values()), 0)
        self.poll(DAY.replace(hour=9, minute=30, second=6))
        self.assertEqual(self.broker.calls["history"], 3)

    def test_open_positions_get_one_batched_quote_every_20_seconds_and_a_daily_band(self):
        self.fleet.selected = []
        self.held = ["AAA", "BBB"]
        start = DAY.replace(hour=11)
        for second in range(0, 61, 5):
            self.poll(start + timedelta(seconds=second))
        quotes = [entry for entry in self.broker.log if entry[0] == "quotes"]
        self.assertEqual(len(quotes), 4)                                         # 0, 20, 40, 60 s
        self.assertEqual(quotes[0][1], ("NSE:AAA-EQ", "NSE:BBB-EQ"))
        self.assertEqual(self.broker.calls["depth"], 2)                          # the band, once per stock
        bars = [e for e in self.sent if e.kind == "Quote"]
        self.assertEqual(len(bars), 8)
        self.assertEqual((bars[0].values["lower"], bars[0].values["upper"]), (90.0, 110.0))

    def test_a_price_near_its_stop_is_checked_every_10_seconds(self):
        self.fleet.selected = []
        self.held = ["AAA"]
        self.stop = 99.9                                                         # 0.1 % below the price
        for second in range(0, 61, 5):
            self.poll(DAY.replace(hour=11) + timedelta(seconds=second))
        self.assertEqual(self.broker.calls["quotes"], 7)                         # 0, 10, ... 60 s

    def test_the_band_is_read_again_near_its_edge(self):
        self.fleet.selected = []
        self.held = ["AAA"]
        self.poll(DAY.replace(hour=11))
        self.broker.price = 109.5                                                # within 1 % of the 110 band
        self.poll(DAY.replace(hour=11, second=20))
        self.assertEqual(self.broker.calls["depth"], 2)

    def test_halt_stops_new_bars_but_not_the_marks(self):
        self.held = ["AAA"]
        self.ledger.control("halt", self.now[0])
        self.poll()
        self.assertEqual(self.broker.calls["history"], 0)
        self.assertEqual(self.kinds(), ["Quote"])

    def test_low_allowance_keeps_what_is_left_for_open_positions(self):
        self.broker.name = "FYERS"
        self.held = ["AAA"]
        with mock.patch.object(fleetmod.fyers_limits, "snapshot", lambda: {"remaining": 250}):
            for second in range(0, 121, 5):
                self.poll(DAY.replace(hour=12) + timedelta(seconds=second))
        self.assertEqual(self.broker.calls["history"], 0)                        # no new entries looked for
        self.assertEqual(self.broker.calls["quotes"], 3)                         # marks once a minute
        with self.ledger.tx() as db:
            alerts = db.execute("SELECT count(*) FROM events WHERE kind='SystemAlert'").fetchone()[0]
        self.assertEqual(alerts, 1)

    def test_a_failing_history_request_is_retried_in_20_seconds_not_every_loop(self):
        def broken(*a, **k):
            self.broker.calls["history"] += 1
            raise ValueError("FYERS connection or authorization failed")
        self.broker.history = broken
        start = DAY.replace(hour=10, minute=0, second=6)
        for second in range(0, 21, 5):
            try:
                self.poll(start + timedelta(seconds=second))
            except ValueError:
                pass
        self.assertEqual(self.broker.calls["history"], 4)           # AAA, BBB, CCC once each, then AAA again at +20 s

    def test_a_failed_rotation_waits_a_minute(self):
        calls = []

        def refresh(*a, **k):
            calls.append(1)
            raise ValueError("FYERS HTTP 503 on data/marketStatus")
        with mock.patch.object(fleetmod.observations, "refresh", refresh):
            for at in (DAY.replace(hour=9, minute=25), DAY.replace(hour=9, minute=25, second=5),
                       DAY.replace(hour=9, minute=25, second=50), DAY.replace(hour=9, minute=26, second=1)):
                self.now[0] = at
                with self.assertRaises(ValueError) if at.second in (0, 1) else contextlib_null():
                    asyncio.run(self.fleet.rotate(None))
        self.assertEqual(len(calls), 2)


def contextlib_null():
    import contextlib
    return contextlib.nullcontext()


class Alerts(unittest.TestCase):
    def test_the_same_alert_is_logged_once_every_five_minutes(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "p.db")
            quiet, t = {}, DAY.replace(hour=11)
            logged = [fleetmod.system_alert(ledger, t + timedelta(seconds=s), "ValueError: FYERS down", quiet) for s in (0, 5, 299)]
            logged.append(fleetmod.system_alert(ledger, t + timedelta(seconds=10), "KeyError: 'lower_ckt'", quiet))
            logged.append(fleetmod.system_alert(ledger, t + timedelta(seconds=300), "ValueError: FYERS down", quiet))
            self.assertEqual(logged, [True, False, False, True, True])
            with ledger.tx() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='SystemAlert'").fetchone()[0], 3)
        self.assertEqual(fleetmod.alert_reason(ValueError("FYERS HTTP 429 on data/quotes")), "ValueError: FYERS HTTP 429 on data/quotes")
        self.assertEqual(fleetmod.alert_reason(KeyError()), "KeyError")


class RateLimitReply(unittest.TestCase):
    def test_a_429_pauses_every_process_then_retries_once(self):
        import contextlib
        import io
        from urllib.error import HTTPError
        from india_terminal import broker
        gw = broker.Fyers.__new__(broker.Fyers)
        gw.provider = mock.Mock(_credentials=lambda: ("APP", "TOKEN"))
        replies = [HTTPError("https://api-t1.fyers.in/data/quotes", 429, "Too Many Requests", {}, None),
                   io.BytesIO(b'{"s": "ok", "d": []}')]

        def fake_urlopen(request, timeout):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return contextlib.nullcontext(reply)
        noted = []
        with mock.patch.object(broker, "urlopen", fake_urlopen), \
                mock.patch.object(broker, "acquire_data_api_slot", lambda *a, **k: None), \
                mock.patch.object(broker, "note_rate_limited", lambda *a, **k: noted.append(1) or 61.0):
            self.assertEqual(gw.call("data/quotes", {"symbols": "NSE:AAA-EQ"})["s"], "ok")
        self.assertEqual(noted, [1])


class StartupRows(unittest.TestCase):
    def test_calendar_horizon_warns_a_month_before_it_runs_out(self):
        from india_terminal import startup
        self.assertIn("31 Dec 2026", startup.calendar_horizon(datetime(2026, 11, 25, 10, tzinfo=IST)))
        with self.assertRaises(ValueError) as err:
            startup.calendar_horizon(datetime(2026, 12, 5, 10, tzinfo=IST))
        self.assertIn("2027", str(err.exception))

    def test_data_allowance_row(self):
        import types
        from india_terminal import startup
        fyers = types.SimpleNamespace(name="FYERS")
        with mock.patch.object(fyers_limits, "snapshot", lambda: {"used": 100, "cap": 4500, "remaining": 4400, "strikes": 0}):
            self.assertIn("100 of 4,500", startup.data_allowance(fyers))
        with mock.patch.object(fyers_limits, "snapshot", lambda: {"used": 3400, "cap": 4500, "remaining": 1100, "strikes": 0}):
            with self.assertRaises(ValueError):
                startup.data_allowance(fyers)
        self.assertIn("not used", startup.data_allowance(types.SimpleNamespace(name="YAHOO")))
        self.assertTrue(startup.data_allowance(None))


if __name__ == "__main__":
    unittest.main()
