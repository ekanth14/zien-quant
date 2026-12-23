"""The brokers in Rust against the Python versions: same requests, answers, pauses and errors. Every call goes to a stand-in on
this computer with made-up keys.

Run: python -m unittest india_terminal.test_rust_network
"""
import base64
import json
import os
import random
import re
import sys
import tempfile
import unittest
import warnings
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import broker, fyers_budget as FB, rustcore
from .fake_network import FakeNetwork
from .fyers_history import FyersHistoryAuthError, FyersHistoryNotConfigured
from .market import IST
from .providers import base, core
from .providers.angel import Angel
from .providers.dhan import Dhan
from .providers.fyers import FyersProvider
from .providers.upstox import Upstox
from .providers.yahoo import Yahoo

REQUIRED = sys.platform == "win32" and os.environ.get("ZIEN_REQUIRE_RUST") == "1"      # elsewhere Python does this work

PYTHON = {"FYERS": FyersProvider, "DHAN": Dhan, "ANGEL": Angel, "UPSTOX": Upstox, "YAHOO": Yahoo}
OPEN = datetime(2026, 12, 21, 11, 0, tzinfo=IST).timestamp()
CLOSED = datetime(2026, 12, 20, 11, 0, tzinfo=IST).timestamp()
DATE = datetime(2026, 12, 21, 5, 30, tzinfo=IST).timestamp()   # how FYERS stamps a trading day
_payload = base64.urlsafe_b64encode(json.dumps({"exp": 1800000000}).encode()).decode().rstrip("=")
ENV = {"FYERS_APP_ID": "FAKE-APP", "FYERS_ACCESS_TOKEN": f"fake.{_payload}.SECRET", "DHAN_CLIENT_ID": "1000000001",
       "DHAN_PIN": "", "DHAN_TOTP_SECRET": "", "DHAN_ACCESS_TOKEN": "dhan-SECRET", "ANGEL_API_KEY": "angel-SECRET",
       "ANGEL_CLIENT_CODE": "C1", "ANGEL_PIN": "0000-SECRET", "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP",
       "UPSTOX_ANALYTICS_TOKEN": "upstox-SECRET", "UPSTOX_ACCESS_TOKEN": ""}
AUTOMATIC = {"DHAN_PIN": "1111-SECRET", "DHAN_TOTP_SECRET": "JBSWY3DPEHPK3PXP", "DHAN_ACCESS_TOKEN": ""}
WANTED = ["NSE:RELIANCE-EQ", "NSE:M&M-EQ", "NSE:NIFTY50-INDEX", "NSE:UNKNOWN-EQ", "NSE:RELIANCE-EQ", "NSE:MISSING-INDEX"]
START, END = datetime(2026, 6, 1, 9, 0, tzinfo=IST), datetime(2026, 12, 21, 11, 0, 30, 500, tzinfo=IST)


def levels(quantity, *rows):
    return [{"price": p, quantity: q} for p, q in rows]


BUY, SELL = [(100.1, 50), (100.05, 10), (99.0, 900), (0, 5)], [(100.2, 7), (100.25, 30), (103, 800)]
FYERS_QUOTES = {"s": "ok", "d": [
    {"n": "NSE:RELIANCE-EQ", "s": "ok", "v": {"lp": 1400.5, "tt": str(int(DATE)), "chp": 1.2, "volume": 12345}},
    {"n": "NSE:M&M-EQ", "s": "ok", "v": {"lp": "3100", "tt": int(DATE), "chp": -0.4, "volume": 0}},
    {"n": "NSE:NIFTY50-INDEX", "s": "ok", "v": {"lp": 26000, "tt": int(DATE), "chp": 0.1}},
    {"n": "NSE:UNKNOWN-EQ", "s": "error", "v": {"errmsg": "bad"}},
    {"n": "NSE:OTHER-EQ", "s": "ok", "v": {"lp": 1, "tt": 1}}]}
FYERS_DEPTH = {"s": "ok", "d": {"NSE:M&M-EQ": {"bids": levels("volume", *BUY), "ask": levels("volume", *SELL),
                                              "lower_ckt": 90, "upper_ckt": 110.5}}}
STATUS = [{"exchange": 10, "segment": 10, "market_type": "NORMAL", "status": "OPEN"},
          {"exchange": 10, "segment": 11, "market_type": "NORMAL", "status": "CLOSED"},
          {"exchange": 10, "segment": 10, "market_type": "ODD_LOT", "status": "CLOSED"}]
FYERS_CANDLES = {"s": "ok", "candles": [[int(OPEN) - 86400 * i, 10, 11.5, 9, 10.25, 100 + i] for i in range(5)]
                 + [[1, 2], "damaged", [int(OPEN), "x", 1, 1, 1, 1], [int(OPEN) - 60, 1, 2, 0.5, 1.5, None]]}
DHAN_ROW = {"last_price": 1400.5, "net_change": 10.5, "volume": 900, "average_price": 1395.2, "last_trade_time": "21/12/2026 10:59:58",
            "ohlc": {"open": 1390, "high": 1402, "low": 0, "close": 1390}, "lower_circuit_limit": 1260, "upper_circuit_limit": 0,
            "depth": {"buy": levels("quantity", *BUY), "sell": levels("quantity", *SELL)}}
DHAN_QUOTES = {"status": "success", "data": {
    "NSE_EQ": {"2885": DHAN_ROW, "2031": {"last_price": 3100, "volume": 5, "last_trade_time": "01/01/1980 00:00:00",
                                          "ohlc": {"close": 3000}}, "99": {"last_price": 1}},
    "IDX_I": {"13": {"last_price": 26000.0, "net_change": 0, "last_trade_time": 1766295000}}}}
DHAN_COLUMNS = {"timestamp": [int(OPEN), int(OPEN) + 300, int(OPEN) + 600], "open": [1, 2, 3], "high": [2, 3, 4], "low": [1, 1, 1],
                "close": [1.5, 2.5, None], "volume": [10, 20, 30]}
DHAN_LOGIN = {"accessToken": "new-SECRET", "expiryTime": "2026-12-22 10:59:00"}
ANGEL_LOGIN = {"status": True, "data": {"jwtToken": "jwt-SECRET"}}
ANGEL_ROW = {"symbolToken": "2885", "ltp": 1400.5, "percentChange": 1.2, "exchFeedTime": "21-Dec-2026 10:59:59", "tradeVolume": 12,
             "lowerCircuit": 1260, "upperCircuit": 1540.5,
             "depth": {"buy": levels("quantity", *BUY), "sell": levels("quantity", *SELL)}}
ANGEL_QUOTES = {"status": True, "data": {"fetched": [ANGEL_ROW, {"symbolToken": "2031", "ltp": 3100, "exchFeedTime": "soon"},
                                                   {"symbolToken": "99926000", "ltp": 0}, {"symbolToken": "1", "ltp": 5}]}}
CANDLES = [["2026-11-19T00:00:00+05:30", 1, 2, 0.5, 1.5, 10, 0], ["2026-11-20T09:15:00+05:30", 1.5, 2, 1, 2, None, 0]]
ANGEL_CANDLES = [row[:6] for row in CANDLES]
UPSTOX_ROW = {"instrument_token": "NSE_EQ|INE002A01018", "last_price": 1100, "net_change": 10, "volume": 500,
              "last_trade_time": str(int(OPEN) * 1000 + 250), "lower_circuit_limit": 990, "upper_circuit_limit": 1210,
              "depth": {"buy": levels("quantity", *BUY), "sell": levels("quantity", *SELL)}}
UPSTOX_QUOTES = {"status": "success", "data": {"a": UPSTOX_ROW, "b": {
    "instrument_token": "NSE_EQ|INE101A01026", "last_price": 3100.5, "timestamp": "2026-12-21T10:59:59.123+05:30"},
    "c": {"instrument_token": "NSE_INDEX|Nifty 50", "last_price": 26000, "net_change": 26000, "last_trade_time": "?"}}}
UPSTOX_OPEN = {"status": "success", "data": {"status": "NORMAL_OPEN"}}


def spark(*metas):
    return {"spark": {"result": [{"symbol": m["symbol"], "response": [{"meta": m}]} for m in metas]}}


def meta(symbol, price=100.5, **more):
    return {"symbol": symbol, "regularMarketPrice": price, "chartPreviousClose": 99, "regularMarketTime": int(OPEN) - 5,
            "regularMarketVolume": 7, **more}


def chart(**result):
    return {"chart": {"result": [result]}}


YAHOO_TIMES = [int(OPEN) + 60 * m for m in (-105, -100, 0, 7, 15, 30, 240, 255, 270)] + [int(OPEN) + 1]
YAHOO_BARS = chart(timestamp=YAHOO_TIMES, indicators={"quote": [{
    k: [v + i for i in range(9)] + [None] for k, v in {"open": 10, "high": 12, "low": 9, "close": 11, "volume": 100}.items()}]})


def quotes(p):
    return p.quotes(WANTED)


def depth(p):
    return p.depth("NSE:RELIANCE-EQ")


def history(tf, start=START):
    return lambda p: p._history("EQ", "RELIANCE", tf, start, END)


def fyers_candles(p):
    return p.gw.provider._fetch("NSE:M&M-EQ", "15", int(START.timestamp()), int(END.timestamp()))


def status(p):
    return p.status()


def halted(p):
    return p.halted()


ERRORS = [401, 403, 429, 500, "drop", b"not JSON", b"", b"\xff"]
CASES = [("FYERS", quotes, [FYERS_QUOTES]), ("FYERS", quotes, [{"s": "error"}]), ("FYERS", quotes, [{"s": "ok"}]),
         ("FYERS", lambda p: p.depth("NSE:M&M-EQ"), [FYERS_DEPTH]), ("FYERS", halted, [{"s": "ok", "marketStatus": STATUS}]),
         ("FYERS", halted, [{"s": "ok", "marketStatus": [{**STATUS[0], "status": "CLOSE"}]}]), ("FYERS", halted, [{"s": "ok"}]),
         ("FYERS", status, [{"s": "ok"}]), ("FYERS", lambda p: p.call("data/quotes", {"symbols": "NSE:M&M-EQ,A B"}), [FYERS_QUOTES]),
         ("FYERS", fyers_candles, [FYERS_CANDLES]), ("FYERS", fyers_candles, [{"s": "no_data", "message": "No data found"}]),
         ("FYERS", fyers_candles, [{"s": "error", "code": -300, "message": "Invalid symbol"}]),
         ("FYERS", fyers_candles, [{"s": "error", "code": -16}]), ("FYERS", fyers_candles, [{"s": "error"}]),
         ("FYERS", quotes, ["drop", "drop", FYERS_QUOTES]), ("FYERS", quotes, ["drop"] * 3), ("FYERS", quotes, [429, FYERS_QUOTES]),
         ("FYERS", quotes, [429, 429]), ("FYERS", status, [429, 429, 429, {"s": "ok"}]), ("FYERS", status, [429] * 4),
         *[("FYERS", fyers_candles, [e]) for e in ERRORS], *[("FYERS", halted, [e] * 3) for e in ERRORS],
         ("DHAN", quotes, [DHAN_QUOTES]), ("DHAN", quotes, [{"status": "failure", "remarks": "No plan " * 20}]),
         ("DHAN", quotes, [{"data": None}]), ("DHAN", lambda p: p.ohlc_rows(WANTED), [DHAN_QUOTES]), ("DHAN", depth, [DHAN_QUOTES]),
         ("DHAN", depth, [{"data": {}}]), ("DHAN", lambda p: p.depth("NSE:UNKNOWN-EQ"), []), ("DHAN", history(5), [DHAN_COLUMNS] * 3),
         ("DHAN", history(1440, datetime(2024, 1, 1, tzinfo=IST)), [DHAN_COLUMNS, {}, DHAN_COLUMNS]), ("DHAN", history(3), []),
         ("DHAN", status, [{"dataPlan": "Active", "tokenValidity": "22/12/2026 10:00", "dataValidity": "2027-01-01"}]),
         ("DHAN", status, [{"dataPlan": "Deactive"}]), ("DHAN", quotes, [429, 429, DHAN_QUOTES]), ("DHAN", quotes, [429] * 3),
         *[("DHAN", quotes, [e] * 3) for e in ERRORS],
         ("ANGEL", quotes, [ANGEL_LOGIN, ANGEL_QUOTES]), ("ANGEL", lambda p: [quotes(p), depth(p)], [ANGEL_LOGIN] + [ANGEL_QUOTES] * 2),
         ("ANGEL", history(1440), [ANGEL_LOGIN, {"status": True, "data": ANGEL_CANDLES}]), ("ANGEL", history(3), []),
         ("ANGEL", history(5), [ANGEL_LOGIN] + [{"status": True, "data": ANGEL_CANDLES}] * 2 + [{"status": True, "data": None}]),
         ("ANGEL", status, [ANGEL_LOGIN]), ("ANGEL", status, [{"status": False, "message": "Invalid totp"}]),
         ("ANGEL", quotes, [ANGEL_LOGIN, {"status": False, "errorcode": "AB1010"}]), ("ANGEL", depth, [ANGEL_LOGIN, {"status": True}]),
         *[("ANGEL", quotes, [ANGEL_LOGIN, e]) for e in ERRORS], *[("ANGEL", status, [e]) for e in ERRORS],
         ("UPSTOX", quotes, [UPSTOX_QUOTES]), ("UPSTOX", depth, [UPSTOX_QUOTES]), ("UPSTOX", halted, [UPSTOX_OPEN]),
         ("UPSTOX", halted, [{"status": "success", "data": {"status": "CLOSING_END"}}]), ("UPSTOX", status, [UPSTOX_OPEN]),
         ("UPSTOX", halted, [{"status": "success"}]), ("UPSTOX", quotes, [{"status": "error", "errors": [{"message": "Bad"}]}]),
         ("UPSTOX", quotes, [{"status": "error"}]), ("UPSTOX", history(1440), [{"status": "success", "data": {"candles": CANDLES}}]),
         ("UPSTOX", history(15, datetime(2026, 11, 1, tzinfo=IST)), [{"status": "success", "data": {"candles": CANDLES}}] * 3),
         ("UPSTOX", history(60), [{"status": "success"}] * 4), *[("UPSTOX", quotes, [e]) for e in ERRORS],
         ("YAHOO", quotes, [spark(meta("RELIANCE.NS"), meta("M&M.NS", 0), meta("^NSEI", chartPreviousClose=None, previousClose=101))]),
         ("YAHOO", lambda p: p.quotes(WANTED[:2]), [spark(meta("M&M.NS")), chart(meta=meta("RELIANCE.NS"))]),
         ("YAHOO", lambda p: p.quotes(WANTED[:2]), [500, chart(meta=meta("RELIANCE.NS")), 500]),
         ("YAHOO", lambda p: p.quotes(WANTED[:2]), [500, 500]), ("YAHOO", lambda p: p.quotes(WANTED[:2]), [429]),
         ("YAHOO", lambda p: p.quotes(WANTED[:2]), [{}, chart(meta=meta("OTHER.NS")), {}]),
         ("YAHOO", history(15), [YAHOO_BARS]), ("YAHOO", history(60), [YAHOO_BARS]), ("YAHOO", history(1440), [YAHOO_BARS]),
         ("YAHOO", history(15), [chart(meta={})]), ("YAHOO", history(3), []), *[("YAHOO", quotes, [e] * 5) for e in ERRORS]]


@unittest.skipUnless(core.ready() or REQUIRED, "The Rust core is not loaded in this process")
class Case(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        warnings.simplefilter("ignore", ResourceWarning)       # urllib leaves the socket of an error answer open
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def run_case(self, cls, work, answers, now=OPEN, env=None):
        """What one version asked, answered, raised and waited."""
        folder = Path(tempfile.mkdtemp(dir=self.folder))
        for name, content in (
                ("dhan_nse.json", {"RELIANCE": 2885, "M&M": 2031}),
                ("angel_scrip_master.json", [{"exch_seg": "NSE", "symbol": s + "-EQ", "token": t} for s, t in
                                             (("RELIANCE", "2885"), ("M&M", "2031"))]),
                ("upstox_nse.json", [{"segment": "NSE_EQ", "trading_symbol": s, "instrument_key": k, "instrument_type": "EQ"}
                                     for s, k in (("RELIANCE", "NSE_EQ|INE002A01018"), ("M&M", "NSE_EQ|INE101A01026"))])):
            (folder / name).write_text(json.dumps(content))
            os.utime(folder / name, (now, now))
        sleeps, real = [], rustcore.run

        def run(name, python, **fields):
            reply = real(name, lambda: self.fail("Python answered: " + str(rustcore._failure)), **fields)
            sleeps.extend(int(s) for s in reply.get("held_back", ()))
            return reply
        with FakeNetwork() as net, patch.dict(os.environ, {**ENV, **(env or {})}), patch("time.time", return_value=now), \
                patch("time.sleep", lambda s: sleeps.append(s) if type(s) is int else None), patch.object(rustcore, "run", run), \
                patch.dict(core.OPTIONS, {"waiting": 0}), patch.object(FB, "PATH", folder / "budget.db"), \
                patch.object(FB.acquire, "__defaults__", (lambda: now + 200 * len(net.calls), None, 180.0)), \
                patch.object(FB.cooldown, "__defaults__", (lambda: now,)), \
                patch.object(broker, "ROOT", folder), patch.object(broker, "load_dotenv"), \
                patch.object(broker.Fyers, "PACE", base.Limiter(1000)), patch.object(broker, "RUNTIME", folder):
            net.answers = list(answers)
            try:
                out = work(cls(runtime=folder))
            except AssertionError:
                raise
            except Exception as exc:
                out = (exc, str(exc))
            return {"out": out, "calls": net.calls, "sleeps": sleeps, "left": len(net.answers)}

    def compare(self, name, work, answers, **kw):
        old, new = (self.run_case(cls, work, answers, **kw) for cls in (PYTHON[name], core._CLASSES[name]))
        for side in (old, new):
            self.assertNotIn("SECRET", str(side["out"]))
            if isinstance(side["out"], tuple):
                exc, text = side["out"]
                # The kind of a dropped connection has several names, and Python's own errors for damaged answers have many.
                text = re.sub(r"connection failed \(\w+\)", "connection failed", text)
                damaged = "unreadable" in text or not isinstance(exc, ValueError) and type(exc).__module__ == "builtins"
                side["out"] = "damaged answer" if damaged else text
        if "drop" in answers:                                  # Rust opens a lost connection once more before it gives up
            for side in (old, new):
                side["calls"] = [c for i, c in enumerate(side["calls"]) if i == 0 or c != side["calls"][i - 1]]
                side["left"] = None
        self.assertEqual(len(old["calls"]), len(new["calls"]))
        for a, b in zip(old["calls"], new["calls"]):
            self.assertEqual(a, b)
        self.assertEqual((old["sleeps"], old["left"]), (new["sleeps"], new["left"]))
        self.same(old["out"], new["out"])
        return old, new

    def same(self, a, b, at="answer"):
        if isinstance(a, dict) and isinstance(b, dict):
            self.assertEqual(list(a), list(b), at)
            for k in a:
                self.same(a[k], b[k], f"{at}.{k}")
        elif isinstance(a, list) and isinstance(b, list):
            self.assertEqual(len(a), len(b), at)
            for i, (x, y) in enumerate(zip(a, b)):
                self.same(x, y, f"{at}[{i}]")
        elif at.endswith((".stamp", ".expires")) and a and b:  # Rust's clock runs on during a call
            self.assertLess(abs(a - b), 400, at)
        else:
            self.assertEqual(a, b, at)


class Brokers(Case):
    def check(self, name):
        cases = [(i, *c[1:]) for i, c in enumerate(CASES) if c[0] == name]
        self.assertGreater(len(cases), 10)
        for i, work, answers in cases:
            for now in (OPEN, CLOSED):
                with self.subTest(case=i, answers=str(answers)[:60], now=now):
                    self.compare(name, work, answers, now=now)

    def test_fyers(self):
        self.check("FYERS")

    def test_dhan(self):
        self.check("DHAN")

    def test_angel(self):
        self.check("ANGEL")

    def test_upstox(self):
        self.check("UPSTOX")

    def test_yahoo(self):
        self.check("YAHOO")


class Logins(Case):
    def test_dhan_logs_in_once_and_again_when_the_token_is_refused(self):
        two = lambda p: [quotes(p), quotes(p)]                                               # noqa: E731
        for answers in ([DHAN_LOGIN, DHAN_QUOTES, DHAN_QUOTES], [DHAN_LOGIN, 401, DHAN_LOGIN, DHAN_QUOTES, DHAN_QUOTES],
                        [DHAN_LOGIN, 401, DHAN_LOGIN, 401], [{"message": "Invalid PIN"}], [{"accessToken": ""}], [500], ["drop"],
                        [{**DHAN_LOGIN, "expiryTime": None}, DHAN_QUOTES, DHAN_QUOTES],
                        [{**DHAN_LOGIN, "expiryTime": "2026-12-21 11:20:00"}, DHAN_QUOTES, DHAN_LOGIN, DHAN_QUOTES]):
            with self.subTest(answers=str(answers)[:80]):
                old, _ = self.compare("DHAN", two, answers, env=AUTOMATIC)
        self.assertEqual(len(old["calls"]), 4)

    def test_each_language_uses_the_other_ones_login(self):
        for first, second in ((Dhan, core.CoreDhan), (core.CoreDhan, Dhan)):
            shared = self.folder / first.__name__
            shared.mkdir()

            def work(p):
                p.db_path = shared / "dhan.db"
                return quotes(p)
            a = self.run_case(first, work, [DHAN_LOGIN, DHAN_QUOTES], env=AUTOMATIC)
            b = self.run_case(second, work, [DHAN_QUOTES], env=AUTOMATIC)
            self.assertEqual((len(a["calls"]), len(b["calls"])), (2, 1))
            self.assertEqual(b["calls"][0]["headers"]["access-token"], "new-SECRET")

    def test_a_renewed_fyers_token_is_picked_up_once(self):
        def work(p):
            (broker.ROOT / ".env").write_text("FYERS_APP_ID=FAKE-APP\nFYERS_ACCESS_TOKEN='renewed-SECRET'\n")
            return quotes(p)
        old, new = self.compare("FYERS", work, [401, FYERS_QUOTES])
        self.assertEqual([c["headers"]["authorization"].split(":")[1] for c in new["calls"]],
                         [ENV["FYERS_ACCESS_TOKEN"], "renewed-SECRET"])
        self.compare("FYERS", work, [401, 401])

    def test_errors_keep_their_classes(self):
        # The history backfill stops on these.
        out = self.run_case(core.CoreFyers, fyers_candles, [401])["out"][0]
        self.assertIsInstance(out, FyersHistoryAuthError)
        out = self.run_case(core.CoreFyers, lambda p: (os.environ.pop("FYERS_ACCESS_TOKEN"), fyers_candles(p)), [])["out"][0]
        self.assertIsInstance(out, FyersHistoryNotConfigured)
        with patch.object(FB, "PER_DAY", 0):
            for work in (fyers_candles, quotes):
                old, new = self.compare("FYERS", work, [])
                self.assertIn("resets at midnight", new["out"])
                self.assertIsInstance(self.run_case(core.CoreFyers, work, [])["out"][0], FB.BudgetExhausted)

    def test_python_takes_over_when_the_core_fails(self):
        with patch.object(rustcore, "call", side_effect=rustcore.CoreError("broken")), FakeNetwork() as net, \
                patch.dict(os.environ, ENV), patch("time.sleep"):
            net.answers = [UPSTOX_OPEN]
            (self.folder / "upstox_nse.json").write_text("[]")
            self.assertTrue(core.CoreUpstox(runtime=self.folder).status()["valid"])
            self.assertEqual(len(net.calls), 1)
        rustcore._failure = None

    def test_a_key_does_not_follow_a_redirect(self):
        for cls, work in ((core.CoreFyers, fyers_candles), (core.CoreFyers, quotes), (core.CoreDhan, quotes),
                          (core.CoreAngel, status), (core.CoreUpstox, quotes)):
            got = self.run_case(cls, work, [(302, b""), (302, b"")])
            self.assertEqual((len(got["calls"]), got["left"]), (1, 1))
            self.assertIn("HTTP 302", got["out"][1])

    def test_only_this_computer_can_stand_in(self):
        for address in ("http://example.com:80", "http://127.0.0.1.example.com:80", "https://127.0.0.1:443"):
            with patch.dict(os.environ, {**ENV, "INDIA_FAKE_NETWORK": address}):
                with self.assertRaisesRegex(base.ProviderError, "connection failed"):
                    core.ask("UPSTOX", "status", lambda: self.fail("Python answered"))


class Budget(Case):
    def test_both_languages_keep_one_budget(self):
        """Random calls and refusals over three days, decided by Python and Rust from equal files, then from a shared one."""
        rng = random.Random(7)
        settings = core._budget()
        for share, reserve, per_day in ((1.0, 0, 4800), (.5, 10, 60), (1.0, 0, 25)):
            files = {k: self.folder / f"{share}{per_day}{k}.db" for k in ("python", "rust")}
            now, taken = OPEN - 3 * 3600, {"python": 0, "rust": 0}
            for _ in range(150):
                now += rng.choice((.05, .3, 1, 2.9, 3.1, 20, 60, 3000 if rng.random() < .1 else 5))
                limits = {"SHARE": share, "DAY_RESERVE": reserve, "PER_DAY": per_day}
                refused = rng.random() < .04
                with patch.multiple(FB, PATH=files["python"], **limits):
                    if refused:
                        a = FB.cooldown(clock=lambda: now)
                    else:
                        try:
                            a = {"taken": FB.acquire(clock=lambda: now, max_wait=-1e9)}
                        except FB.BudgetExhausted as exc:
                            a = str(exc)
                b = rustcore.call("budget", now=now, op="cooldown" if refused else "slot", budget={
                    **settings, "path": str(files["rust"]), "share": share, "reserve": reserve, "per_day": per_day})
                if isinstance(a, str):
                    self.assertEqual("wait" in b, "busy" in a, (a, b))
                    if "wait" in b:
                        self.assertIn(f"{b['wait']:.0f} s away", a)
                else:
                    self.assertEqual(a, b)
                    taken["python"] += not refused
            import sqlite3
            rows = []
            for path in files.values():
                with closing(sqlite3.connect(path)) as db:
                    rows.append([db.execute("SELECT * FROM calls ORDER BY t").fetchall(),
                                 db.execute("SELECT * FROM state ORDER BY k").fetchall()])
            self.assertEqual(*rows)
            self.assertGreater(taken["python"], 20)


if __name__ == "__main__":
    unittest.main()
