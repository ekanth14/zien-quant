"""Upstox as an extra market-data provider (2 Dec 2026: it replaced Dhan, whose market data needs a paid plan):
the free read-only Analytics Token, full market quotes with 5-level books (500 a request), V3 candles (historical up to
yesterday, intraday for today only when today's bar can count), the read-only allowlist, Upstox's error format, its
own quota lanes, no live-feed route, Upstox first for bulk routes, and the terminal flow. No network."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import mdcli, mdconfig, netio, quota, smoke     # noqa: E402
from india_terminal.market import IST                               # noqa: E402
from india_terminal.providers import upstox                         # noqa: E402

MON = datetime(2026, 11, 23, 11, 0, tzinfo=IST)                     # a trading Monday
TOKEN = "eyJhbGciOiJIUzI1NiJ9.eyJleHAiOjE4Mjc5MzM4MDB9.c2lnbmF0dXJlc2lnbmF0dXJl"
REL = "NSE_EQ|INE002A01018"
QUOTE = {"status": "success", "data": {"NSE_EQ:RELIANCE": {
    "ohlc": {"open": 1342.0, "high": 1351.0, "low": 1338.0, "close": 1348.7}, "instrument_token": REL,
    "depth": {"buy": [{"quantity": 100 * (i + 1), "price": 1348.6 - i * .1, "orders": 2} for i in range(5)],
              "sell": [{"quantity": 90 * (i + 1), "price": 1348.7 + i * .1, "orders": 3} for i in range(5)]},
    "symbol": "RELIANCE", "last_price": 1348.7, "volume": 4567890, "average_price": 1345.2, "net_change": 8.7,
    "total_buy_quantity": 120000, "total_sell_quantity": 110000, "lower_circuit_limit": 1213.8,
    "upper_circuit_limit": 1483.5, "last_trade_time": "1795940999000"}}}


class Adapter(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        rt = Path(self.dir.name)
        (rt / "upstox_nse.json").write_text(json.dumps([
            {"segment": "NSE_EQ", "instrument_key": REL, "trading_symbol": "RELIANCE", "instrument_type": "EQ",
             "tick_size": 10.0, "isin": "INE002A01018"},
            {"segment": "NSE_FO", "instrument_key": "NSE_FO|1", "trading_symbol": "RELIANCE FUT", "instrument_type": "FUT"}]))
        self.p = upstox.Upstox(runtime=rt, env={"UPSTOX_ANALYTICS_TOKEN": TOKEN})
        self.calls = []

    def tearDown(self):
        self.dir.cleanup()

    def fake(self, payloads):
        def request(provider, method, url, **kw):
            self.calls.append((method, url.replace(upstox.API, ""), kw["lane"]))
            self.assertEqual(kw["headers"]["Authorization"], "Bearer " + TOKEN)
            self.assertIn(TOKEN, kw["secrets"])                                        # redacted from any error
            for part, payload in payloads.items():
                if part in url:
                    return payload
            return {"status": "success", "data": {"candles": []}}
        return mock.patch.object(upstox.netio, "request", request)

    def test_instrument_map_uses_isin_keys_and_tick_in_rupees(self):
        self.assertEqual(self.p.security("EQ", "RELIANCE"), ("NSE_EQ", REL, {"id": REL, "tick": 0.1, "isin": "INE002A01018"}))
        self.assertEqual(self.p.security("INDEX", "NIFTY50")[1], "NSE_INDEX|Nifty 50")
        with self.assertRaises(upstox.ProviderError):
            self.p.security("EQ", "NOSUCH")
        self.assertEqual((upstox.tick_rupees(5.0), upstox.tick_rupees(0.05), upstox.tick_rupees(None)), (0.05, 0.05, None))

    def test_full_quote_becomes_a_five_level_book(self):
        with self.fake({"/v2/market-quote/quotes": QUOTE}):
            o = self.p.snapshot(["NSE:RELIANCE-EQ"], priority="smoke")["NSE:RELIANCE-EQ"]
        self.assertEqual((o["ltp"], len(o["bids"]), len(o["asks"]), o["evidence_kind"]), (1348.7, 5, 5, "QUOTE_BOOK"))
        self.assertEqual((o["bid"], o["ask"]), (1348.6, 1348.7))
        self.assertEqual((o["lower"], o["upper"]), (1213.8, 1483.5))
        self.assertAlmostEqual(o["exchange_trade_at"], 1795940999.0)
        self.assertAlmostEqual(o["change_pct"], 8.7 / 1340.0 * 100, places=6)
        m = o["provider_meta"]                                          # the big-player radar's live bars use these
        self.assertEqual((m["day_open"], m["day_high"], m["day_low"]), (1342.0, 1351.0, 1338.0))
        method, path, lane = self.calls[0]
        self.assertEqual((method, lane), ("GET", "quote"))
        self.assertIn("instrument_key=" + REL, path)

    def test_candles_up_to_yesterday_then_today_only_when_it_counts(self):
        candle = {"status": "success", "data": {"candles": [["2026-11-20T00:00:00+05:30", 1, 2, .5, 1.5, 100, 0]]}}
        with self.fake({"/v3/historical-candle/": candle}):
            self.p._history("EQ", "RELIANCE", 15, MON - timedelta(days=5), MON)
            self.assertEqual([(c[1].split("/minutes/")[1], c[2]) for c in self.calls],
                             [("15/2026-11-22/2026-11-18", "history"), ("15", "intraday")])
            self.calls.clear()
            rows = self.p._history("EQ", "RELIANCE", 1440, MON - timedelta(days=15), MON)        # 11:00: no daily today
            self.assertEqual([c[2] for c in self.calls], ["history"])
            self.assertEqual(rows[0]["o"], 1)
            self.calls.clear()
            self.p._history("EQ", "RELIANCE", 1440, MON - timedelta(days=15), MON.replace(hour=16))  # after the close
            self.assertEqual([c[2] for c in self.calls], ["history", "intraday"])
            self.assertTrue(self.calls[1][1].endswith("/days/1"))

    def test_token_check_and_expiry(self):
        with self.fake({"/v2/market/status/NSE": {"status": "success", "data": {"status": "NORMAL_OPEN"}}}):
            st = self.p.status()
        self.assertEqual((st["provider"], st["expires"]), ("UPSTOX", 1827933800.0))
        self.assertTrue(self.p.profile()["entitled"])
        with self.assertRaises(upstox.ProviderError):
            upstox.Upstox(runtime=Path(self.dir.name), env={})


class Network(unittest.TestCase):
    def test_only_read_only_market_data_urls_are_allowed(self):
        ok = ("https://api.upstox.com/v2/market-quote/quotes?instrument_key=NSE_EQ|INE002A01018,NSE_INDEX|Nifty+50",
              "https://api.upstox.com/v3/historical-candle/NSE_EQ%7CINE002A01018/minutes/15/2026-11-22/2026-11-18",
              "https://api.upstox.com/v3/historical-candle/NSE_EQ%7CINE002A01018/days/1/2026-11-22",
              "https://api.upstox.com/v3/historical-candle/intraday/NSE_EQ%7CINE002A01018/minutes/15",
              "https://api.upstox.com/v2/market/status/NSE")
        for url in ok:
            self.assertTrue(netio.allowed("UPSTOX", "GET", url), url)
        for method, url in (("POST", "https://api.upstox.com/v2/order/place"),
                            ("GET", "https://api.upstox.com/v2/portfolio/long-term-holdings"),
                            ("GET", "https://api.upstox.com/v2/user/profile"),
                            ("POST", "https://api.upstox.com/v2/market-quote/quotes?instrument_key=x")):
            self.assertFalse(netio.allowed("UPSTOX", method, url), url)

    def test_upstox_errors_are_classified(self):
        err = lambda code: {"status": "error", "errors": [{"errorCode": code, "message": "m"}]}
        self.assertEqual(netio.classify("UPSTOX", 429, err("UDAPI10005")), ("throttled", "UDAPI10005"))
        self.assertEqual(netio.classify("UPSTOX", 200, err("UDAPI10005"))[0], "throttled")
        self.assertEqual(netio.classify("UPSTOX", 401, err("UDAPI100050"))[0], "auth_required")
        self.assertEqual(netio.classify("UPSTOX", 403, err("UDAPI1"))[0], "not_entitled")
        self.assertEqual(netio._message(err("x")), "m")

    def test_lanes_stay_inside_the_published_limits(self):
        for lane in ("UPSTOX:quote", "UPSTOX:history", "UPSTOX:intraday"):
            lim = quota.lane_limits(lane, cfg={})
            self.assertGreaterEqual(lim["spacing"], 1 / 50)
            self.assertLessEqual(lim["minute"], 500)
            self.assertLessEqual(lim["hour"], 2000)                     # never 2,000 in any 30 minutes


class Routing(unittest.TestCase):
    def store(self):
        box = {}
        read = lambda name, default=None: box.get(name, default)
        write = lambda name, value: box.__setitem__(name, value)
        return box, read, write

    def test_upstox_has_no_live_feed_and_goes_first_for_bulk(self):
        box, read, write = self.store()
        ok = {"UPSTOX": {"ok": True}, "ANGEL": {"ok": True}}
        with self.assertRaises(ValueError) as err:
            mdconfig.change({"provider": "UPSTOX", "route": "stream", "state": "active"}, "t", ok, {}, read=read, write=write)
        self.assertIn("no live feed", str(err.exception))
        self.assertNotIn("stream", mdconfig.supported("UPSTOX"))
        box[mdconfig.FILE] = {"mode": "multi", "providers": {"UPSTOX": {"stream": "active", "history": "active"},
                                                             "ANGEL": {"history": "active", "stream": "active"}}}
        s = mdconfig.settings(read=read)
        self.assertEqual(mdconfig.route_state("UPSTOX", "stream", s), "off")       # forced off even if stored
        self.assertEqual(mdconfig.providers_for("history", "active", s), ["UPSTOX", "ANGEL"])

    def test_activate_upstox_turns_on_its_four_routes(self):
        box, read, write = self.store()
        change = lambda doc, actor, sm, ss: mdconfig.change(doc, actor, sm, ss, read=read, write=write)
        said = []
        self.assertTrue(mdcli.activate(["upstox"], out=said.append, change=change, results={"UPSTOX": {"ok": True}},
                                       sessions={}))
        self.assertEqual(box[mdconfig.FILE]["providers"]["UPSTOX"],
                         {"history": "active", "scanner": "active", "marks": "active", "books": "active"})
        self.assertIn("no live feed", said[0])
        self.assertIn("Upstox -> Dhan -> Angel One", " ".join(said))

    def test_status_and_key_entry_know_upstox(self):
        with tempfile.TemporaryDirectory() as d:
            env = Path(d) / ".env"
            env.write_text("FYERS_APP_ID=X\n", encoding="utf-8")
            saved = mdcli.enter_keys("UPSTOX", ask=lambda p: "", secret=lambda p: TOKEN, path=env, out=lambda s: None,
                                     environ={})
            self.assertEqual(saved, ["UPSTOX_ANALYTICS_TOKEN"])
            said = []
            mdcli.status(out=said.append, path=env, settings=mdconfig.settings(read=lambda n, d=None: d),
                         results={"UPSTOX": {"ok": True, "at": 1796200000}}, sessions={})
        line = next(x for x in said if x.startswith("Upstox:"))
        self.assertIn("keys in .env · test PASSED", line)
        self.assertNotIn("stream", line)
        self.assertNotIn(TOKEN, "\n".join(said))

    def test_panel_trusts_a_newer_smoke_test_over_stale_key_flags(self):
        # 2 Dec 2026: the panel said Angel One's keys were missing (flags from the 09:01 checks) although its test at
        # 11:11 had passed and it was streaming
        from india_terminal import mdpanel
        stale = {"ANGEL": False, "UPSTOX": False}
        smoke_doc = {"ANGEL": {"ok": True, "at": 2000, "checks": [{"name": "Credentials", "status": "ok"}]},
                     "UPSTOX": {"ok": False, "at": 500, "checks": [{"name": "Credentials", "status": "ok"}]}}
        self.assertTrue(mdpanel.keys_present("ANGEL", smoke_doc, stale, 1000))       # newer test saw the keys
        self.assertFalse(mdpanel.keys_present("UPSTOX", smoke_doc, stale, 1000))     # older test: the checks decide
        self.assertIsNone(mdpanel.keys_present("DHAN", smoke_doc, {}, 1000))

    def test_smoke_skips_the_feed_for_upstox(self):
        class Fake:
            def status(self):
                return {"expires": None}

            def profile(self):
                return {"entitled": True, "data_plan": "free"}

            def security(self, kind, sym):
                return ("NSE_EQ", REL, {})

            def snapshot(self, tickers, priority=None):
                return {}

            def history(self, s, tf, days):
                return []
        doc = {}
        with mock.patch.object(smoke.service, "read", lambda n, d=None: doc.get(n, d)), \
                mock.patch.object(smoke.service, "write", lambda n, v: doc.__setitem__(n, v)):
            out = smoke.run("UPSTOX", stream=True, make=lambda n: Fake())
        feed = next(c for c in out["checks"] if c["name"] == "Live feed")
        self.assertEqual(feed["status"], "skip")


if __name__ == "__main__":
    unittest.main()


class LeadRouting(unittest.TestCase):
    """Upstox answers before FYERS for prices, order books and decision bars (2 Dec 2026: FYERS hit 4,500 of 4,500)."""

    def setUp(self):
        from test_providers_multi import FakePrimary, FakeSecondary
        from india_terminal.obsstore import Store
        self.tmp = tempfile.TemporaryDirectory()
        self.primary, self.sec = FakePrimary(self.tmp.name), FakeSecondary(ltp=101.0)
        self.sec.name = "UPSTOX"
        self.store = Store(path=Path(self.tmp.name) / "obs.db")

    def tearDown(self):
        self.tmp.cleanup()

    def router(self, state="active", lead=("UPSTOX",)):
        from india_terminal.providers.multi import MultiProvider
        prov = {p: {r: "off" for r in mdconfig.ROUTES} for p in mdconfig.PROVIDERS}
        prov["UPSTOX"].update({r: state for r in mdconfig.supported("UPSTOX")})
        s = mdconfig._merge(mdconfig.DEFAULT, {"mode": "multi", "providers": prov, "lead": list(lead)})
        return MultiProvider(self.primary, {"UPSTOX": self.sec}, runtime=Path(self.tmp.name), settings=lambda: s,
                             store=self.store, start_worker=False)

    def test_prices_and_books_come_from_upstox_first(self):
        from india_terminal import marketdata as md
        m = self.router()
        with md.using("mark"):
            q = m.quotes(["NSE:RELIANCE-EQ"])["NSE:RELIANCE-EQ"]
        self.assertEqual(q["price"], 101.0)
        self.assertNotIn("quotes", [c[0] for c in self.primary.calls])               # FYERS not spent
        with md.using("book"):
            d = m.depth("NSE:RELIANCE-EQ")
        self.assertEqual(d["bid"], 100.95)
        self.assertNotIn("depth", [c[0] for c in self.primary.calls])
        m = self.router(lead=())                                                       # lead off: FYERS first again
        with md.using("mark"):
            m.quotes(["NSE:RELIANCE-EQ"])
        self.assertIn("quotes", [c[0] for c in self.primary.calls])

    def test_decision_bars_need_the_newest_bar(self):
        from india_terminal.providers.multi import has_latest_bar
        now = MON.timestamp() + 7                                                      # 11:00:07, session open
        self.assertTrue(has_latest_bar([{"t": MON.timestamp() - 900}], 15, now))       # the 10:45 bar is there
        self.assertFalse(has_latest_bar([{"t": MON.timestamp() - 1800}], 15, now))     # not published yet
        self.assertTrue(has_latest_bar([{"t": 1}], 1440, now))


class TokenKind(unittest.TestCase):
    def test_the_daily_token_is_refused_with_the_reason(self):
        import base64
        tok = lambda exp: "eyJhbGciOiJIUzI1NiJ9." + base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=") + ".c2lnbmF0dXJlc2ln"
        now = 1796200000
        self.assertTrue(mdcli.too_short_lived("UPSTOX_ANALYTICS_TOKEN", tok(now + 6 * 3600), now))      # daily token
        self.assertFalse(mdcli.too_short_lived("UPSTOX_ANALYTICS_TOKEN", tok(now + 300 * 86400), now))  # 1-year token
        with tempfile.TemporaryDirectory() as d:
            said, answers = [], iter([tok(int(__import__("time").time()) + 3600), tok(int(__import__("time").time()) + 360 * 86400)])
            saved = mdcli.enter_keys("UPSTOX", ask=lambda p: "", secret=lambda p: next(answers), path=Path(d) / ".env",
                                     out=said.append, environ={})
        self.assertEqual(saved, ["UPSTOX_ANALYTICS_TOKEN"])
        self.assertTrue(any("DAILY access token" in x for x in said))


class LiveTokenReload(unittest.TestCase):
    """3 Dec 2026: the owner saved a fresh Analytics Token at 09:51; the server, chart feed and fleet had started at
    09:43 and kept sending the expired one (35 x UDAPI100050). Workers now follow .env, and stop re-sending a
    rejected token."""

    def setUp(self):
        from india_terminal import env_loader, market
        self.dir = tempfile.TemporaryDirectory()
        self.root = Path(self.dir.name)
        (self.root / ".env").write_text("UPSTOX_ANALYTICS_TOKEN=old-token-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa\n")
        env_loader._SEEN.clear()
        self.patches = [mock.patch.object(market, "ROOT", self.root),
                        mock.patch.dict("os.environ", {"UPSTOX_ANALYTICS_TOKEN": "old-token-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"})]
        for p in self.patches:
            p.start()
        self.p = upstox.Upstox(runtime=self.root)
        self.sent = []

    def tearDown(self):
        for p in reversed(self.patches):
            p.stop()
        self.dir.cleanup()

    def request(self, reject=()):
        def fn(provider, method, url, **kw):
            tok = kw["headers"]["Authorization"].split(" ", 1)[1]
            self.sent.append(tok)
            if tok in reject:
                raise netio.DataError("UPSTOX", "auth_required", "HTTP 401 UDAPI100050: Invalid token used to access API", 401)
            return {"status": "success", "data": {"status": "NORMAL_OPEN"}}
        return mock.patch.object(upstox.netio, "request", fn)

    def save(self, token):
        import os
        import time as _t
        (self.root / ".env").write_text(f"UPSTOX_ANALYTICS_TOKEN={token}\n")
        st = (self.root / ".env").stat()
        os.utime(self.root / ".env", ns=(st.st_atime_ns, st.st_mtime_ns + 2_000_000_000))   # a later save, even within one tick

    def test_a_token_saved_after_start_is_used_without_restart(self):
        old, new = "old-token-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa", "new-token-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb"
        with self.request(reject={old}):
            with self.assertRaises(netio.DataError):
                self.p.status()
            with self.assertRaises(netio.DataError) as again:            # paused: not sent a second time
                self.p.status()
            self.assertIn("paused", str(again.exception))
            self.assertEqual(self.sent, [old])
            self.save(new)
            self.assertTrue(self.p.status()["valid"])                    # new token lifts the pause at once
        self.assertEqual(self.sent, [old, new])
        self.assertNotIn(new, str(self.p.__dict__.get("_rejected")))

    def test_the_pause_ends_after_five_minutes(self):
        old = "old-token-aaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaaa"
        with self.request(reject={old}):
            with self.assertRaises(netio.DataError):
                self.p.status()
            self.p._rejected = (old, self.p._rejected[1] - upstox.AUTH_PAUSE_S - 1)
            with self.assertRaises(netio.DataError):
                self.p.status()
        self.assertEqual(self.sent, [old, old])

    def test_injected_env_never_reads_dotenv(self):
        p = upstox.Upstox(runtime=self.root, env={"UPSTOX_ANALYTICS_TOKEN": TOKEN})
        self.save("new-token-bbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbbb")
        self.assertEqual(p.secrets(), [TOKEN])

    def test_each_caller_sees_the_change(self):
        from india_terminal import env_loader
        path = self.root / ".env"
        self.assertIn("UPSTOX_ANALYTICS_TOKEN", env_loader.reread(path, ("UPSTOX_ANALYTICS_TOKEN",)))
        self.assertIsNone(env_loader.reread(path, ("UPSTOX_ANALYTICS_TOKEN",)))           # unchanged
        self.assertEqual(env_loader.reread(path, ("ANGEL_API_KEY",)), {})                    # another caller: own view

    def test_angel_switches_to_re_saved_keys_with_a_fresh_login(self):
        from india_terminal.providers import angel
        keys = {k: "v1-" + k for k in angel.ENV}
        with mock.patch.dict("os.environ", keys):
            a = angel.Angel(runtime=self.root)
        a._jwt, a._jwt_at = "jwt-1", __import__("time").time()
        (self.root / ".env").write_text("".join(f"{k}=v2-{k}\n" for k in angel.ENV))
        self.assertTrue(a._keys_changed())
        self.assertEqual(a._env["ANGEL_API_KEY"], "v2-ANGEL_API_KEY")
        self.assertIsNone(a._jwt)                                         # logs in again with the new keys
        self.assertFalse(a._keys_changed())


class PanelProblems(unittest.TestCase):
    def test_rejected_token_stays_unavailable_and_says_the_fix(self):
        from india_terminal import mdpanel
        import time as _t
        now = _t.time()
        s = {"mode": "multi", "providers": {"UPSTOX": {"history": "active"}}}
        smoke_doc = {"UPSTOX": {"ok": True, "checks": []}}
        q = {"lanes": {}, "health": {"last_error_kind": "auth_required", "last_error": "HTTP 401 UDAPI100050",
                                     "last_error_at": now - 3600, "last_ok_at": now - 4000, "errors_in_row": 35}}
        st = mdpanel.status_of("UPSTOX", s, smoke_doc, {"UPSTOX": True}, q)
        self.assertEqual(st["state"], "Unavailable")                     # an hour later, still
        self.assertIn("marketdata --keys UPSTOX", st["why"])
        q["health"]["last_ok_at"] = now - 10                              # new token worked: errors reset
        q["health"]["errors_in_row"] = 0
        self.assertEqual(mdpanel.status_of("UPSTOX", s, smoke_doc, {"UPSTOX": True}, q)["state"], "Active")

    def test_angel_candle_throttle_is_explained_and_ages_out(self):
        from india_terminal import mdpanel
        import time as _t
        now = _t.time()
        q = {"health": {"last_error_kind": "throttled", "last_error": "HTTP 403", "last_error_at": now - 1800,
                        "last_ok_at": now - 1801, "errors_in_row": 1},
             "events": [{"lane": "", "kind": "throttled"}, {"lane": "history", "kind": "throttled"}]}
        p = mdpanel.problem("ANGEL", q)
        self.assertTrue(p["recovered"])
        self.assertIn("quotes and the live feed are unaffected", p["text"])
        q["health"]["last_error_at"] = now - 60
        self.assertFalse(mdpanel.problem("ANGEL", q)["recovered"])
        self.assertIsNone(mdpanel.problem("ANGEL", {"health": {}}))
