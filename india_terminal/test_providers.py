"""Offline provider tests: parsing, fallbacks and secret hygiene. No network, no real keys.

Run: python -m unittest india_terminal.test_providers
"""
import json
import os
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import MagicMock, patch

from .market import IST
from . import providers
from .providers import base
from .providers.angel import Angel, book, totp
from .providers.upstox import Upstox
from .providers.yahoo import Yahoo

FAKE_ENV = {"ANGEL_API_KEY": "ak-SECRET-1", "ANGEL_CLIENT_CODE": "C123", "ANGEL_PIN": "9999",
            "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP", "UPSTOX_ANALYTICS_TOKEN": "up-SECRET-2"}
T0 = int(datetime(2026, 11, 20, 9, 15, tzinfo=IST).timestamp())


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)   # Windows may still hold the SQLite file
        self.runtime = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()


class TestTickersAndHelpers(Base):
    def test_split_and_ticker(self):
        self.assertEqual(base.split("NSE:RELIANCE-EQ"), ("EQ", "RELIANCE"))
        self.assertEqual(base.split("RELIANCE"), ("EQ", "RELIANCE"))
        self.assertEqual(base.split("NSE:NIFTY50-INDEX"), ("INDEX", "NIFTY50"))
        self.assertEqual(base.split("indiavix"), ("INDEX", "INDIAVIX"))
        self.assertEqual(base.ticker("INDEX", "NIFTY50"), "NSE:NIFTY50-INDEX")

    def test_totp_rfc6238(self):
        s = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"
        self.assertEqual(totp(s, at=59, digits=8), "94287082")
        self.assertEqual(totp(s, at=1234567890, digits=8), "89005924")

    def test_book_shape_and_finite_circuits(self):
        b = book([(99.9, 100), (99.8, 50)], [(100.1, 80)], None, None, "X")
        self.assertEqual((b["bid"], b["ask"], b["lower"], b["upper"]), (99.9, 100.1, 0.0, 1e12))
        json.dumps(b, allow_nan=False)                                   # controls.json is written with allow_nan=False
        with self.assertRaises(base.ProviderError):
            book([(100, 1)], [(99, 1)], 1, 2, "X")                       # crossed book


YAHOO_CHART = {"chart": {"result": [{"meta": {}, "timestamp": [T0, T0 + 86400, T0 + 2 * 86400],
    "indicators": {"quote": [{"open": [10, 11, None], "high": [11, 12, None], "low": [9, 10, None],
                              "close": [10.5, 11.5, None], "volume": [100, None, None]}]}}]}}
YAHOO_SPARK = {"spark": {"result": [
    {"symbol": "RELIANCE.NS", "response": [{"meta": {"regularMarketPrice": 110, "chartPreviousClose": 100, "regularMarketTime": T0}}]},
    {"symbol": "^NSEI", "response": [{"meta": {"regularMarketPrice": 25000, "previousClose": 25000, "regularMarketTime": T0}}]}]}}


class TestYahoo(Base):
    def test_chart_fallback_keeps_exchange_time(self):
        y = Yahoo(runtime=self.runtime)
        meta = {"symbol":"TCS.NS","regularMarketPrice":100,"regularMarketTime":T0}
        with patch("india_terminal.providers.yahoo.http_json",side_effect=[{},{"chart":{"result":[{"meta":meta}]}}]):
            self.assertEqual(y.quotes(["TCS"])["TCS"]["stamp"],T0)
        self.assertFalse(y.realtime)

    def test_public_data_cannot_replace_broker_bars(self):
        y = Yahoo(runtime=self.runtime)
        bars = [dict(t=T0,o=100,h=110,l=99,c=105,v=100,closed=True)]
        self.assertEqual(y.archive.archive_closed_candles("TCS",15,bars,"FYERS"),1)
        self.assertEqual(y.archive.archive_closed_candles("TCS",15,bars,Yahoo.source),0)

    def test_history_parses_skips_gaps_and_archives(self):
        y = Yahoo(runtime=self.runtime)
        with patch("india_terminal.providers.yahoo.http_json", return_value=YAHOO_CHART):
            rows = y.history("TCS", 1440, 10)
        self.assertEqual([r["c"] for r in rows], [10.5, 11.5])            # null bar dropped, None volume -> 0
        self.assertEqual(rows[1]["v"], 0.0)
        self.assertEqual(datetime.fromtimestamp(rows[0]["t"], IST).strftime("%H:%M"), "09:15")
        import sqlite3
        src = sqlite3.connect(self.runtime / "candles.db").execute("SELECT DISTINCT source FROM candles").fetchall()
        self.assertEqual(src, [(Yahoo.source,)])

    def test_quotes_change_percent_and_unknown_dropped(self):
        y = Yahoo(runtime=self.runtime)
        with patch("india_terminal.providers.yahoo.http_json", return_value=YAHOO_SPARK):
            q = y.quotes(["NSE:RELIANCE-EQ", "NSE:NIFTY50-INDEX", "NSE:NOPE-EQ"])
        self.assertAlmostEqual(q["NSE:RELIANCE-EQ"]["change"], 10.0)
        self.assertEqual(q["NSE:NIFTY50-INDEX"]["price"], 25000)
        self.assertNotIn("NSE:NOPE-EQ", q)
        self.assertFalse(y.realtime)


ANGEL_MASTER = [{"token": "2885", "symbol": "RELIANCE-EQ", "exch_seg": "NSE", "instrumenttype": "", "name": "RELIANCE"},
                {"token": "99926008", "symbol": "Nifty IT", "exch_seg": "NSE", "instrumenttype": "AMXIDX", "name": "NIFTY IT"}]
ANGEL_QUOTE = {"status": True, "data": {"fetched": [{"symbolToken": "2885", "ltp": 1400.5, "percentChange": 1.2,
    "exchFeedTime": "20-Nov-2026 15:29:59", "tradeVolume": 12345, "lowerCircuit": 1260, "upperCircuit": 1540,
    "depth": {"buy": [{"price": 1400.4, "quantity": 10}], "sell": [{"price": 1400.6, "quantity": 12}]}}]}}


class TestAngel(Base):
    def setUp(self):
        super().setUp()
        (self.runtime / "angel_scrip_master.json").write_text(json.dumps(ANGEL_MASTER))

    def test_missing_keys_raise_without_values(self):
        with patch.dict(os.environ, {}, clear=True):
            with self.assertRaises(base.ProviderError) as e:
                Angel(runtime=self.runtime)
        self.assertIn("ANGEL_API_KEY", str(e.exception))

    def test_login_quotes_depth_history_and_no_secret_in_errors(self):
        calls = []

        def fake(name, url, method="GET", headers=None, body=None, **kw):
            calls.append((url, headers, body))
            if "loginByPassword" in url:
                return {"status": True, "data": {"jwtToken": "jwt-SECRET-3"}}
            if "getCandleData" in url:
                return {"status": True, "data": [["2026-11-19T00:00:00+05:30", 1, 2, 0.5, 1.5, 10]]}
            return ANGEL_QUOTE
        with patch.dict(os.environ, FAKE_ENV), patch("india_terminal.providers.angel.http_json", side_effect=fake):
            began = time.time()
            a = Angel(runtime=self.runtime)
            q = a.quotes(["NSE:RELIANCE-EQ"])["NSE:RELIANCE-EQ"]
            d = a.depth("NSE:RELIANCE-EQ")
            h = a.history("RELIANCE", 1440, 3)
            self.assertEqual(a.token("INDEX", "NIFTYIT"), "99926008")           # index looked up by name
            self.assertEqual(a.token("INDEX", "NIFTY50"), "99926000")
        self.assertEqual((q["price"], q["change"], q["volume"]), (1400.5, 1.2, 12345))
        self.assertEqual(datetime.fromtimestamp(q["stamp"], IST).strftime("%H:%M:%S"), "15:29:59")
        self.assertEqual((d["lower"], d["upper"], d["bid"], d["ask"]), (1260.0, 1540.0, 1400.4, 1400.6))
        self.assertEqual(len(h), 1)
        login = calls[0]
        secret = FAKE_ENV["ANGEL_TOTP_SECRET"]
        self.assertIn(login[2]["totp"], (totp(secret, at=began), totp(secret)))         # the code may change every 30 seconds
        self.assertEqual(calls[1][1]["Authorization"], "Bearer jwt-SECRET-3")
        with patch.dict(os.environ, FAKE_ENV), patch("india_terminal.providers.angel.http_json",
                                                     return_value={"status": False, "message": "Invalid totp"}):
            with self.assertRaises(base.ProviderError) as e:
                Angel(runtime=self.runtime).status()
        self.assertNotIn("SECRET", str(e.exception))


UPSTOX_MASTER = [{"segment": "NSE_EQ", "trading_symbol": "INFY", "instrument_key": "NSE_EQ|INE009A01021", "instrument_type": "EQ"}]


class TestUpstox(Base):
    def setUp(self):
        super().setUp()
        (self.runtime / "upstox_nse.json").write_text(json.dumps(UPSTOX_MASTER))

    def test_quotes_history_status(self):
        urls = []

        def fake(name, url, headers=None, **kw):
            urls.append(url)
            self.assertEqual(headers["Authorization"], "Bearer up-SECRET-2")
            if "market-quote/quotes" in url:
                return {"status": "success", "data": {"NSE_EQ:INFY": {"instrument_token": "NSE_EQ|INE009A01021",
                        "last_price": 1100, "net_change": 10, "volume": 500, "last_trade_time": str(T0 * 1000),
                        "lower_circuit_limit": 990, "upper_circuit_limit": 1210,
                        "depth": {"buy": [{"price": 1099.9, "quantity": 5}], "sell": [{"price": 1100.1, "quantity": 7}]}}}}
            if "historical-candle" in url:
                return {"status": "success", "data": {"candles": [["2026-11-19T09:15:00+05:30", 1, 2, 0.5, 1.5, 10, 0]]}}
            return {"status": "success", "data": {"status": "NORMAL_OPEN"}}
        with patch.dict(os.environ, FAKE_ENV), patch("india_terminal.providers.upstox.http_json", side_effect=fake):
            u = Upstox(runtime=self.runtime)
            q = u.quotes(["NSE:INFY-EQ"])["NSE:INFY-EQ"]
            d = u.depth("NSE:INFY-EQ")
            u.history("INFY", 15, 3)
            self.assertFalse(u.halted())
        self.assertAlmostEqual(q["change"], 10 / 1090 * 100)
        self.assertEqual(q["stamp"], T0)
        self.assertEqual((d["lower"], d["upper"]), (990.0, 1210.0))
        self.assertTrue(any("NSE_EQ%7CINE009A01021" in u_ for u_ in urls))   # instrument key URL-encoded
        self.assertTrue(any("/intraday/" in u_ for u_ in urls))             # today's bars fetched too
        self.assertFalse(any("SECRET" in u_ for u_ in urls))                # token only ever in the header


class TestSelection(Base):
    def test_auto_falls_back_to_yahoo_with_reason_and_status_has_no_keys(self):
        with patch.dict(os.environ, {}, clear=True), \
             patch("india_terminal.env_loader.load_dotenv", return_value={}), \
             patch("india_terminal.providers.choice", return_value="AUTO"):
            p, why = providers.build()
        self.assertEqual(p.name, "YAHOO")
        self.assertIn("FYERS", why)
        self.assertIn("Angel One", why)
        written = {}
        with patch("india_terminal.service.write", side_effect=lambda n, v: written.update({n: v})), \
             patch("india_terminal.providers.choice", return_value="AUTO"):
            providers.write_status(p, why)
        doc = json.dumps(written["provider_status.json"])
        for value in FAKE_ENV.values():
            self.assertNotIn(value, doc)
        self.assertFalse(written["provider_status.json"]["realtime"])

    def test_explicit_choice_uses_that_provider(self):
        (self.runtime / "upstox_nse.json").write_text(json.dumps(UPSTOX_MASTER))
        with patch.dict(os.environ, FAKE_ENV), patch("india_terminal.env_loader.load_dotenv", return_value={}), \
             patch("india_terminal.providers.base.RUNTIME", self.runtime):
            p, why = providers.build("UPSTOX")
        self.assertEqual((p.name, why), ("UPSTOX", None))

    def test_set_choice_validates(self):
        with self.assertRaises(ValueError):
            providers.set_choice("ZERODHA")


class TokenRenewal(unittest.TestCase):
    def test_expired_fyers_token_is_reloaded_from_env_once(self):
        import io
        import urllib.error
        from . import broker
        with tempfile.TemporaryDirectory() as tmp, \
             patch.dict(os.environ, {"FYERS_APP_ID": "APP-100", "FYERS_ACCESS_TOKEN": "old"}), \
             patch.object(broker, "ROOT", Path(tmp)), patch.object(broker.Fyers, "PACE", base.Limiter(1000)):
            (Path(tmp) / ".env").write_text("FYERS_APP_ID=APP-100\nFYERS_ACCESS_TOKEN=renewed\n")
            seen = []

            def urlopen(req, timeout):
                token = req.headers["Authorization"].split(":", 1)[1]
                seen.append(token)
                if token == "old":
                    raise urllib.error.HTTPError(req.full_url, 401, "expired", {}, io.BytesIO(b""))
                return io.BytesIO(b'{"s":"ok"}')
            fy = broker.Fyers.__new__(broker.Fyers)
            fy.provider = broker.FyersHistoryProvider()
            with patch.object(broker, "urlopen", side_effect=urlopen):
                self.assertEqual(fy.call("api/v3/profile"), {"s": "ok"})
                self.assertEqual(seen, ["old", "renewed"])
                (Path(tmp) / ".env").write_text("FYERS_APP_ID=APP-100\nFYERS_ACCESS_TOKEN=renewed\n")
                os.environ["FYERS_ACCESS_TOKEN"] = "old"
                (Path(tmp) / ".env").write_text("FYERS_ACCESS_TOKEN=old\n")       # not renewed yet: fail clearly
                with self.assertRaises(ValueError) as ctx:
                    fy.call("api/v3/profile")
                self.assertIn("401", str(ctx.exception))
                self.assertNotIn("old", str(ctx.exception))


class NetworkBlips(unittest.TestCase):
    def fyers(self):
        from . import broker
        fy = broker.Fyers.__new__(broker.Fyers)
        fy.provider = MagicMock()
        fy.provider._credentials.return_value = ("APP-100", "token")
        return broker, fy

    def test_momentary_timeout_is_retried(self):
        import io
        broker, fy = self.fyers()
        replies = [TimeoutError("timed out"), ConnectionResetError("reset"), io.BytesIO(b'{"s":"ok","d":[1]}')]

        def urlopen(req, timeout):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return reply
        with patch.object(broker.Fyers, "PACE", MagicMock()), patch.object(broker.fyers_budget, "acquire"), patch.object(broker.time, "sleep") as sleep, \
             patch.object(broker, "urlopen", side_effect=urlopen):
            self.assertEqual(fy.call("data/quotes", {"symbols": "NSE:SBIN-EQ"}), {"s": "ok", "d": [1]})
        self.assertEqual([c.args[0] for c in sleep.call_args_list], [2, 4])

    def test_lasting_outage_still_fails_clearly(self):
        broker, fy = self.fyers()
        with patch.object(broker.Fyers, "PACE", MagicMock()), patch.object(broker.fyers_budget, "acquire"), patch.object(broker.time, "sleep"), \
             patch.object(broker, "urlopen", side_effect=TimeoutError("timed out")) as opened:
            with self.assertRaisesRegex(ValueError, "connection or authorization failed"):
                fy.call("data/quotes")
        self.assertEqual(opened.call_count, 3)


if __name__ == "__main__":
    unittest.main()
