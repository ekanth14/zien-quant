"""Offline tests of the Zerodha Kite provider: a stand-in for the Kite CLI answers. No network, no login.

Run: python -m unittest india_terminal.test_kite
"""
import json
import os
import subprocess
import tempfile
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import providers, service, universe
from .market import IST
from .providers import base, kite

MASTER = """instrument_token,exchange_token,tradingsymbol,name,last_price,expiry,strike,tick_size,lot_size,instrument_type,segment,exchange
738561,2885,RELIANCE,RELIANCE INDUSTRIES,0,,0,0.1,1,EQ,NSE,NSE
4267265,16669,BAJAJ-AUTO,BAJAJ AUTO,0,,0,1,1,EQ,NSE,NSE
111,1,OLDCO-BE,OLD COMPANY,0,,0,0.05,1,EQ,NSE,NSE
112,1,RELIANCE-BE,RELIANCE INDUSTRIES,0,,0,0.05,1,EQ,NSE,NSE
113,1,754KL26-SG,STATE LOAN,0,,0,0.01,100,EQ,NSE,NSE
256265,1001,NIFTY 50,NIFTY 50,0,,0,0,0,EQ,INDICES,NSE
"""
QUOTE = {"instrument_token": 738561, "timestamp": "2026-12-22 15:29:59", "last_trade_time": "2026-12-22 15:29:58",
         "last_price": 1100.0, "volume": 5000, "average_price": 1095.5, "net_change": 0, "lower_circuit_limit": 990.0,
         "upper_circuit_limit": 1210.0, "ohlc": {"open": 1080.0, "high": 1105.0, "low": 1075.0, "close": 1000.0},
         "depth": {"buy": [{"price": 1099.9, "quantity": 10, "orders": 1}, {"price": 0, "quantity": 0, "orders": 0}],
                   "sell": [{"price": 1100.1, "quantity": 20, "orders": 2}]}}
NIFTY = {"instrument_token": 256265, "timestamp": "2026-12-22 15:30:00", "last_price": 25000.0,
         "ohlc": {"open": 24900.0, "high": 25100.0, "low": 24800.0, "close": 25000.0}}
QUOTES = {"NSE:RELIANCE": QUOTE, "NSE:NIFTY 50": NIFTY}


def refusal(kind, message):
    return {"ok": False, "error": {"type": kind, "message": message}}


class Cli:
    """Stands in for subprocess.run: answers `doctor` itself and everything else from `replies`."""

    def __init__(self, config, *replies, present=True):
        self.config, self.replies, self.present, self.calls, self.environments = config, list(replies), present, [], []

    def __call__(self, command, **options):
        self.calls.append(command[2:])
        self.environments.append(options["env"])
        if command[2] == "doctor":
            reply = {"ok": self.present, "auth": {"access_token": {"present": self.present, "value": "abcd…2345"}},
                     "config": {"path": str(self.config)}}
        else:
            reply = self.replies.pop(0)
        if isinstance(reply, Exception):
            raise reply
        text = reply if isinstance(reply, str) else json.dumps(reply)
        return subprocess.CompletedProcess(command, 0, text, "")

    @property
    def asked(self):
        return [c for c in self.calls if c[0] != "doctor"]


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.runtime = Path(tmp.name)
        self.config = self.runtime / "config.json"
        self.config.write_text("{}")
        for p in (patch.object(kite, "find", return_value="C:/kite.exe"), patch.object(kite.time, "sleep"),
                  patch.object(kite, "download", return_value=MASTER.encode())):
            p.start()
            self.addCleanup(p.stop)

    def kite(self, *replies, **options):
        self.cli = Cli(self.config, *replies, **options)
        p = patch.object(kite.subprocess, "run", self.cli)
        p.start()
        self.addCleanup(p.stop)
        return kite.Kite(runtime=self.runtime)


class ReadOnly(Base):
    def test_only_the_four_read_commands_can_start(self):
        k = self.kite()
        started = len(self.cli.calls)
        for command in (("orders", "place"), ("orders", "modify"), ("orders", "cancel"), ("gtt", "place"), ("request", "post"),
                        ("request", "get"), ("portfolio", "holdings"), ("portfolio", "convert"), ("alerts", "create"),
                        ("auth", "login"), ("auth", "logout"), ("config", "show")):
            for start in (k._run, k._command):
                with self.assertRaises(base.ProviderError):
                    start(*command)
        self.assertEqual(len(self.cli.calls), started)
        self.assertEqual(kite.READS, {("market", "quote"), ("historical", "candles"), ("doctor", "--no-live"), ("stream", "ticks")})

    def test_the_cli_never_sees_other_brokers_keys(self):
        with patch.dict(os.environ, {"FYERS_ACCESS_TOKEN": "fy-SECRET", "DHAN_PIN": "1234", "KITE_ACCESS_TOKEN": "k-SECRET",
                                     "KITE_API_ROOT": "https://elsewhere.example", "TEMP": "t"}):
            self.kite(QUOTES).quotes(["NSE:RELIANCE-EQ"])
        for seen in self.cli.environments:
            self.assertEqual(seen["TEMP"], "t")
            self.assertLessEqual(set(seen), set(kite.ENVIRONMENT))
        self.assertFalse([n for n in kite.ENVIRONMENT if "TOKEN" in n or "KEY" in n or "PIN" in n or "ROOT" in n and n != "SYSTEMROOT"])


class Feed:
    """Stands in for subprocess.Popen: a feed that has already said `lines`."""

    def __init__(self, *lines):
        self.lines, self.killed = lines, False

    def __call__(self, command, **options):
        self.command, self.environment = command[2:], options["env"]
        self.stdout = iter(l if isinstance(l, str) else json.dumps(l) for l in self.lines)
        return self

    def kill(self):
        self.killed = True

    def wait(self):
        pass


class Ticks(Base):
    TICK = {"instrument_token": 738561, "last_price": 1100.0, "volume": 5000, "exchange_time": 0, "depth": QUOTE["depth"]}

    def ticks(self, *lines, symbols=("RELIANCE", "NIFTY50", "UNKNOWN")):
        self.feed = Feed(*lines)
        with patch.object(kite.subprocess, "Popen", self.feed):
            return self.kite().ticks(list(symbols))

    def test_ticks_with_the_order_book(self):
        now = time.time()
        with patch.object(kite.time, "time", return_value=now):
            got = list(self.ticks({**self.TICK, "exchange_time": int(now) - 3}, "not json", {"instrument_token": 5, "last_price": 1.0},
                                  {**self.TICK, "last_price": 0}, [{"instrument_token": 256265, "last_price": 25000.0, "exchange_time": int(now) + 2}]))
        self.assertEqual(got, [("RELIANCE", {"price": 1100.0, "stamp": float(int(now) - 3), "volume": 5000.0, "bids": [[1099.9, 10]], "asks": [[1100.1, 20]]}),
                               ("NIFTY50", {"price": 25000.0, "stamp": now - .001, "volume": 0.0, "bids": [], "asks": []})])      # the PC's clock is behind
        self.assertEqual(self.feed.command, ["stream", "ticks", "--mode", "full", "--limit", "0", "--timeout-seconds", "7200", "--tokens", "738561", "256265"])
        self.assertLessEqual(set(self.feed.environment), set(kite.ENVIRONMENT))

    def test_a_refused_feed_says_why_and_can_be_closed(self):
        ticks = self.ticks(refusal("MissingSession", "not logged in; run `kite auth login`"))
        with self.assertRaises(base.SignedOut):
            list(ticks)
        ticks.close()
        self.assertTrue(self.feed.killed)
        with self.assertRaisesRegex(base.ProviderError, "none of these"):
            self.ticks(symbols=["UNKNOWN"])


class SignIn(Base):
    def test_no_cli_or_no_session(self):
        with patch.object(kite, "find", return_value=None), self.assertRaisesRegex(base.ProviderError, "not installed"):
            kite.Kite(runtime=self.runtime)
        with self.assertRaisesRegex(base.SignedOut, "kite auth login"):
            self.kite(present=False)

    def test_a_session_from_before_six_has_ended(self):
        reset = kite.last_reset(datetime.now(IST)).timestamp()
        os.utime(self.config, (reset - 60, reset - 60))
        with self.assertRaisesRegex(base.SignedOut, "daily session has ended"):
            self.kite()
        os.utime(self.config, (reset + 1, reset + 1))
        self.assertEqual(self.kite().name, "KITE")

    def test_last_reset(self):
        day = datetime(2026, 12, 23, tzinfo=IST)
        self.assertEqual(kite.last_reset(day.replace(hour=5, minute=59)), day.replace(day=22, hour=6))
        self.assertEqual(kite.last_reset(day.replace(hour=6)), day.replace(hour=6))

    def test_every_form_of_signed_out(self):
        for reply in (refusal("MissingSession", "not logged in; run `kite auth login`"),
                      refusal("Error", "session expired; run `kite auth login`"),
                      refusal("Error", "Invalid `api_key` or `access_token`. (TokenException, HTTP 403)")):
            with self.assertRaises(base.SignedOut):
                self.kite(reply).quotes(["NSE:RELIANCE-EQ"])
            self.assertEqual(len(self.cli.asked), 1)                       # not repeated

    def test_a_backfill_stops_when_signed_out(self):
        class Out:
            name, realtime, calls = "KITE", True, 0

            def history(self, *a):
                Out.calls += 1
                raise base.SignedOut("Kite is signed out")
        with patch.object(universe, "members", return_value=["A", "B", "C"]), patch.object(universe, "_complete", return_value=set()), \
             patch.object(universe, "sessions", return_value=[datetime.now(IST).date()]), \
             patch.object(universe, "_broker_hold", return_value=None), patch("india_terminal.data.candles", return_value=[]):
            state = universe.backfill(Out(), progress=lambda d: None)
        self.assertEqual((Out.calls, state["failed"]), (1, 0))
        self.assertIn("signed out", state["stopped"])


class Prices(Base):
    def test_instruments(self):
        names = kite.parse_master(MASTER)
        self.assertEqual(names, {"RELIANCE": ("RELIANCE", 738561), "BAJAJ-AUTO": ("BAJAJ-AUTO", 4267265),
                                 "OLDCO": ("OLDCO-BE", 111), "INDEX:NIFTY 50": ("NIFTY 50", 256265)})
        first = MASTER.splitlines()
        self.assertEqual(kite.parse_master("\n".join([first[0], first[4], first[1]]))["RELIANCE"], ("RELIANCE", 738561))

    def test_quotes(self):
        k = self.kite(QUOTES)
        got = k.quotes(["NSE:RELIANCE-EQ", "NSE:NIFTY50-INDEX", "NSE:UNKNOWN-EQ"])
        self.assertEqual(self.cli.asked, [["market", "quote", "NSE:RELIANCE", "NSE:NIFTY 50"]])
        self.assertEqual(set(got), {"NSE:RELIANCE-EQ", "NSE:NIFTY50-INDEX"})
        share = got["NSE:RELIANCE-EQ"]
        self.assertAlmostEqual(share["change"], 10.0)                       # from the last close, not Kite's net_change of 0
        self.assertEqual((share["price"], share["volume"]), (1100.0, 5000))
        self.assertEqual(share["stamp"], datetime(2026, 12, 22, 15, 29, 58, tzinfo=IST).timestamp())
        self.assertEqual(got["NSE:NIFTY50-INDEX"]["stamp"], datetime(2026, 12, 22, 15, 30, tzinfo=IST).timestamp())

    def test_a_clock_slightly_behind_kite_does_not_look_like_a_halt(self):
        def at(ahead):
            stamp = datetime.fromtimestamp(time.time() + ahead, IST).isoformat()
            return {"NSE:NIFTY 50": {**NIFTY, "timestamp": stamp}}
        k = self.kite(at(.6), at(4), at(60), at(-300))
        with patch.object(base, "session", return_value={"status": "Open"}):
            self.assertEqual([k.halted() for _ in range(4)], [False, False, True, True])

    def test_nothing_known_makes_no_call(self):
        self.assertEqual(self.kite().quotes(["NSE:UNKNOWN-EQ"]), {})
        self.assertEqual(self.cli.asked, [])

    def test_batches_of_500(self):
        rows = "\n".join(f"{i},1,S{i}X,,0,,0,0.05,1,EQ,NSE,NSE" for i in range(1, 502))
        with patch.object(kite, "download", return_value=(MASTER.splitlines()[0] + "\n" + rows).encode()):
            self.kite({}, {}).quotes([f"NSE:S{i}X-EQ" for i in range(1, 502)])
        self.assertEqual([len(c) - 2 for c in self.cli.asked], [500, 1])

    def test_depth_and_money_flow_rows(self):
        k = self.kite(QUOTES, QUOTES, {"NSE:RELIANCE": {**QUOTE, "depth": {"buy": [], "sell": []}}}, {})
        d = k.depth("NSE:RELIANCE-EQ")
        self.assertEqual((d["bid"], d["ask"], d["lower"], d["upper"]), (1099.9, 1100.1, 990.0, 1210.0))
        self.assertEqual(d["bids"], [[1099.9, 10]])
        self.assertEqual(k.ohlc_rows(["NSE:RELIANCE-EQ"]),
                         {"NSE:RELIANCE-EQ": [1100.0, 1080.0, 1105.0, 1075.0, 1000.0, 1095.5, 5000]})
        with self.assertRaisesRegex(base.ProviderError, "One-sided"):
            k.depth("NSE:RELIANCE-EQ")
        with self.assertRaisesRegex(base.ProviderError, "no depth"):
            k.depth("NSE:RELIANCE-EQ")

    def test_many_order_books_in_one_call(self):
        whole, half = QUOTES["NSE:RELIANCE"], {**QUOTE, "depth": {"buy": [], "sell": []}}
        k = self.kite({"NSE:RELIANCE": whole, "NSE:BAJAJ-AUTO": half})
        books = k.depths(["NSE:RELIANCE-EQ", "NSE:BAJAJ-AUTO-EQ", "NSE:UNKNOWN-EQ"])
        self.assertEqual(list(books), ["NSE:RELIANCE-EQ"])                       # a book without buyers or sellers is left out
        self.assertEqual((books["NSE:RELIANCE-EQ"]["bid"], len(self.cli.asked)), (1099.9, 1))

    def test_all_that_an_order_needs_in_one_call(self):
        now = datetime(2026, 12, 22, 11, 0, tzinfo=IST)
        at = lambda ago: (now-timedelta(seconds=ago)).strftime("%Y-%m-%d %H:%M:%S")
        def rows(index_age):
            return {"NSE:RELIANCE": {**QUOTE, "last_trade_time": at(2)}, "NSE:NIFTY 50": {**NIFTY, "timestamp": at(index_age)}}
        k = self.kite(rows(1), rows(300), {"NSE:RELIANCE": {**QUOTE, "last_trade_time": at(2)}}, rows(1), {"NSE:NIFTY 50": NIFTY})
        clock = lambda opened: (patch.object(kite.time, "time", return_value=now.timestamp()), patch.object(kite, "session", return_value={"status": "Open" if opened else "Closed"}))
        for stopped, opened in ((False, True), (True, True), (None, True), (True, False)):
            a, b = clock(opened)
            with a, b, patch.object(k, "_call", side_effect=lambda *args: k._run(*args[1:])):
                depth, quote, halted = k.order_facts("NSE:RELIANCE-EQ")
            self.assertEqual((depth["ask"], quote["price"], now.timestamp()-quote["stamp"], halted), (1100.1, 1100.0, 2, stopped))
        self.assertEqual(len(self.cli.asked), 4)
        with self.assertRaisesRegex(base.ProviderError, "no depth"):
            k.order_facts("NSE:RELIANCE-EQ")

    def test_a_price_from_this_very_moment_is_never_from_the_future(self):
        """This PC's clock runs a little behind Kite's, and `now`, which has no nanoseconds, is taken in the same instant as the reply."""
        moment = datetime(2026, 12, 22, 11, 0, 0, 400000, tzinfo=IST)
        k = self.kite({"NSE:RELIANCE": {**QUOTE, "last_trade_time": "2026-12-22 11:00:01"}, "NSE:NIFTY 50": NIFTY})
        with patch.object(kite.time, "time", return_value=moment.timestamp()+7e-7), patch.object(k, "_call", side_effect=lambda *args: k._run(*args[1:])):
            quote = k.order_facts("NSE:RELIANCE-EQ")[1]
        self.assertTrue(0 <= moment.timestamp()-quote["stamp"] <= 1)

    def test_status(self):
        k = self.kite(QUOTES, {})
        s = k.status()
        self.assertTrue(s["valid"] and s["realtime"])
        self.assertTrue(0 < s["expires"] - time.time() <= 86400)
        with self.assertRaises(base.ProviderError):
            k.status()


class History(Base):
    def test_daily_and_intraday(self):
        start, end = datetime(2026, 12, 1, 10, 30, tzinfo=IST), datetime(2026, 12, 22, 16, 0, tzinfo=IST)
        k = self.kite({"candles": [["2026-12-21T00:00:00+0530", 1, 3, .5, 2, 100], ["2026-12-22T00:00:00+0530", 2, 4, 1, 3, 0]]},
                      {"candles": [["2026-12-22T09:15:00+0530", 1, 3, .5, 2, 100, 7], ["bad"]]})
        days = k._history("EQ", "RELIANCE", 1440, start, end)
        self.assertEqual([b["t"] for b in days], [base.daily_stamp(datetime(2026, 12, d).date()) for d in (21, 22)])
        self.assertEqual(self.cli.asked[0], ["historical", "candles", "--instrument-token", "738561", "--interval", "day",
                                             "--from", "2026-12-01 00:00:00", "--to", "2026-12-22 16:00:00"])
        bars = k._history("INDEX", "NIFTY50", 15, start, end)
        self.assertEqual(bars, [{"t": int(datetime(2026, 12, 22, 9, 15, tzinfo=IST).timestamp()), "o": 1, "h": 3, "l": .5,
                                 "c": 2, "v": 100.0}])
        self.assertEqual(self.cli.asked[1][3:6], ["256265", "--interval", "15minute"])
        with self.assertRaisesRegex(base.ProviderError, "no 7-minute"):
            k._history("EQ", "RELIANCE", 7, start, end)

    def test_long_ranges_are_split_without_gap_or_overlap(self):
        end = datetime(2026, 12, 22, 16, 0, tzinfo=IST)
        self.kite(*[{"candles": []}] * 3)._history("EQ", "RELIANCE", 1, end - timedelta(days=130), end)
        spans = [(c[7], c[9]) for c in self.cli.asked]
        self.assertEqual(len(spans), 3)
        self.assertEqual((spans[0][0], spans[-1][1]), ("2026-08-14 16:00:00", "2026-12-22 16:00:00"))
        for (_, until), (since, _) in zip(spans, spans[1:]):
            self.assertEqual(datetime.fromisoformat(since) - datetime.fromisoformat(until), timedelta(seconds=1))

    def test_closed_bars_are_archived_as_kite(self):
        day = datetime.now(IST).date() - timedelta(days=5)
        k = self.kite({"candles": [[f"{day}T00:00:00+0530", 1, 3, .5, 2, 100]]})
        self.assertEqual([b["c"] for b in k.history("RELIANCE", 1440, 10)], [2])
        self.assertIn(k.source, service.VERIFIED_SOURCES)


class Limits(Base):
    def test_quotes_and_candles_are_paced_across_processes(self):
        one = self.kite(*[QUOTES] * 3)
        for _ in range(3):
            one.quotes(["NSE:RELIANCE-EQ"])
        waits = [c.args[0] for c in kite.time.sleep.call_args_list]
        self.assertAlmostEqual(waits[0], 0, delta=.01)
        self.assertGreater(waits[2], 1.5)                                  # the third call waits for two slots of 1.05 s
        kite.time.sleep.reset_mock()
        self.kite(QUOTES).quotes(["NSE:RELIANCE-EQ"])                      # another process, the same runtime folder
        self.assertGreater(kite.time.sleep.call_args_list[0].args[0], 2.5)

    def test_a_rate_limit_is_tried_again_and_other_refusals_are_not(self):
        busy = refusal("NetworkException", "kite API error NetworkException (HTTP 429): Too many requests")
        k = self.kite(busy, QUOTES, busy, busy, busy, refusal("InputException", "bad token " + "x" * 200))
        self.assertTrue(k.quotes(["NSE:RELIANCE-EQ"]))
        with self.assertRaisesRegex(base.ProviderError, "Too many requests"):
            k.quotes(["NSE:RELIANCE-EQ"])
        with self.assertRaisesRegex(base.ProviderError, "^Kite: bad token x{90}$"):
            k.quotes(["NSE:RELIANCE-EQ"])
        self.assertEqual(len(self.cli.asked), 6)

    def test_a_silent_missing_or_unreadable_cli(self):
        k = self.kite(subprocess.TimeoutExpired("kite", 1), OSError(), "error: unexpected argument")
        for message in ("did not answer", "could not start", "unreadable"):
            with self.assertRaisesRegex(base.ProviderError, message):
                k.quotes(["NSE:RELIANCE-EQ"])


class Choosing(Base):
    def test_build_uses_kite_when_chosen_and_says_why_when_it_cannot(self):
        with patch("india_terminal.env_loader.load_dotenv", return_value={}), patch.object(base, "RUNTIME", self.runtime):
            self.kite()
            p, why = providers.build("KITE")
            self.assertEqual((p.name, p.realtime, why), ("KITE", True, None))
            self.cli.present = False
            p, why = providers.build("KITE")
        self.assertEqual(p.name, "YAHOO")
        self.assertIn("kite auth login", why)
        self.assertIn("KITE", providers.CHOICES)
        self.assertIn("Kite", providers.LABELS["KITE"])


class Finding(unittest.TestCase):
    def test_never_from_the_current_folder(self):
        name = "kite.exe" if os.name == "nt" else "kite"
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as home:
            (Path(tmp) / name).write_text("")
            here = os.getcwd()
            os.chdir(tmp)
            try:
                with patch.object(kite.os.path, "expanduser", return_value=home):
                    with patch.dict(os.environ, {"PATH": os.pathsep.join(["", ".", "bin"]), "LOCALAPPDATA": ""}):
                        self.assertIsNone(kite.find())
                    with patch.dict(os.environ, {"PATH": tmp, "LOCALAPPDATA": ""}):
                        self.assertEqual(Path(kite.find()), Path(tmp) / name)
            finally:
                os.chdir(here)


if __name__ == "__main__":
    unittest.main()
