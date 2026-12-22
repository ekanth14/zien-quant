"""Multi-provider market data, part 2: the Dhan and Angel One adapters, the multi-provider router (failover, scanner,
books, history, shadow comparisons, coalescing), the owner's gates, the fleet hooks (fill evidence, trigger source,
disagreement veto, Yahoo switch), the System panel states, the smoke test and the chart status. No network, no keys:
every broker reply is a canned fixture."""
import asyncio
import base64
import collections
import json
import os
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import execution, fyers_limits, mdconfig, mdpanel, netio, paper_context, quota, service, smoke  # noqa: E402
from india_terminal import fleet as fleetmod                        # noqa: E402
from india_terminal import marketdata as md                         # noqa: E402
from india_terminal import providers                                # noqa: E402
from india_terminal.candle_archive import CandleArchive             # noqa: E402
from india_terminal.fleet import Event, Fleet                       # noqa: E402
from india_terminal.ledger import Ledger                            # noqa: E402
from india_terminal.market import IST                               # noqa: E402
from india_terminal.obsstore import Store                           # noqa: E402
from india_terminal.providers import angel as angelmod              # noqa: E402
from india_terminal.providers import dhan as dhanmod                # noqa: E402
from india_terminal.providers.multi import Coalescer, MultiProvider, sample  # noqa: E402
import test_paper_audit as audit                                    # noqa: E402

DAY = datetime(2026, 11, 25, tzinfo=IST)
REL = "NSE:RELIANCE-EQ"


def jwt(exp):
    part = base64.urlsafe_b64encode(json.dumps({"exp": exp}).encode()).decode().rstrip("=")
    return f"eyJhbGciOiJIUzUxMiJ9.{part}.c2lnbmF0dXJlc2lnbmF0dXJl"


COMPACT = ("SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SM_SYMBOL_NAME\n"
           "NSE,E,2885,EQUITY,RELIANCE,5.0000,EQ,RELIANCE INDUSTRIES LTD\n"
           "NSE,E,9999,EQUITY,RELIANCE,5.0000,BE,RELIANCE INDUSTRIES LTD\n"
           "NSE,E,1333,EQUITY,HDFCBANK,10.0000,EQ,HDFC BANK LTD\n"
           "BSE,E,500325,EQUITY,RELIANCE,5.0000,A,RELIANCE INDUSTRIES LTD\n")
INDEX_CSV = ("SEM_EXM_EXCH_ID,SEM_SEGMENT,SEM_SMST_SECURITY_ID,SEM_INSTRUMENT_NAME,SEM_TRADING_SYMBOL,SEM_TICK_SIZE,SEM_SERIES,SM_SYMBOL_NAME\n"
             "NSE,I,13,INDEX,NIFTY,5.0000,,NIFTY 50\nNSE,I,21,INDEX,INDIA VIX,5.0000,,INDIA VIX\n")
DETAILED = ("EXCH_ID,SEGMENT,SECURITY_ID,ISIN,INSTRUMENT,UNDERLYING_SECURITY_ID,UNDERLYING_SYMBOL,SYMBOL_NAME,DISPLAY_NAME,SERIES,TICK_SIZE\n"
            "NSE,E,2885,INE002A01018,EQUITY,,RELIANCE,RELIANCE INDUSTRIES LTD,Reliance Industries,EQ,0.05\n")


# ===================================================================================================== Dhan
class DhanAdapter(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = Path(self.tmp.name)
        (self.rt / "dhan_instruments_NSE_EQ.csv").write_text(COMPACT)
        (self.rt / "dhan_instruments_IDX_I.csv").write_text(INDEX_CSV)
        self.calls = []
        self.replies = {}
        self.token = jwt(time.time() + 86400)
        self.p = mock.patch.object(netio, "request", self.fake)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def fake(self, provider, method, url, **kw):
        self.calls.append({"provider": provider, "method": method, "url": url, **kw})
        for key, reply in self.replies.items():
            if key in url:
                return reply(kw) if callable(reply) else reply
        raise AssertionError("unexpected request " + url)

    def make(self, **env):
        return dhanmod.Dhan(self.rt, env={"DHAN_CLIENT_ID": "1000001", "DHAN_ACCESS_TOKEN": self.token, **env})

    def test_missing_keys_are_reported_without_values(self):
        with self.assertRaises(dhanmod.ProviderError) as err:
            dhanmod.Dhan(self.rt, env={"DHAN_CLIENT_ID": "1000001"})
        self.assertIn("DHAN_ACCESS_TOKEN", str(err.exception))

    def test_instrument_lists_in_both_formats(self):
        ids, _ = dhanmod.parse_master(COMPACT + INDEX_CSV.split("\n", 1)[1])
        self.assertEqual(ids["EQ:RELIANCE"]["id"], "2885")                       # EQ series only, NSE only
        self.assertEqual(ids["EQ:RELIANCE"]["tick"], 0.05)                       # paise vote -> rupees
        self.assertEqual(ids["INDEX:NIFTY"]["id"], "13")
        self.assertEqual(ids["INDEX:INDIAVIX"]["id"], "21")
        det, _ = dhanmod.parse_master(DETAILED)
        self.assertEqual((det["EQ:RELIANCE"]["isin"], det["EQ:RELIANCE"]["tick"]), ("INE002A01018", 0.05))
        p = self.make()
        self.assertEqual(p.security("INDEX", "NIFTY50")[:2], ("IDX_I", "13"))
        self.assertEqual(p.security("INDEX", "INDIAVIX")[:2], ("IDX_I", "21"))
        with self.assertRaises(dhanmod.ProviderError):
            p.security("EQ", "NOSUCH")

    def test_trade_time_formats(self):
        self.assertEqual(dhanmod.parse_trade_time("25/11/2026 10:00:01"), DAY.replace(hour=10, second=1).timestamp())
        self.assertIsNone(dhanmod.parse_trade_time("01/01/1980 00:00:00"))
        self.assertIsNone(dhanmod.parse_trade_time(None))

    def test_one_quote_reply_serves_quote_and_book(self):
        self.replies["/marketfeed/quote"] = {"status": "success", "data": {"NSE_EQ": {"2885": {
            "last_price": 2450.5, "last_trade_time": "25/11/2026 10:00:01", "volume": 123456,
            "lower_circuit_limit": 2205.5, "upper_circuit_limit": 2695.5, "ohlc": {"open": 2430, "close": 2440, "high": 2465, "low": 2425},
            "depth": {"buy": [{"price": 2450.4, "quantity": 100, "orders": 2}, {"price": 0, "quantity": 0, "orders": 0}],
                      "sell": [{"price": 2450.6, "quantity": 50, "orders": 1}]}}}}}
        p = self.make()
        o = p.snapshot([REL])[REL]
        call = self.calls[-1]
        self.assertEqual((call["method"], call["body"], call["lane"]), ("POST", {"NSE_EQ": [2885]}, "quote"))
        self.assertEqual(call["headers"], {"access-token": self.token, "client-id": "1000001"})
        self.assertIn(self.token, call["secrets"])
        self.assertEqual((o["ltp"], o["bids"], o["asks"], o["lower"], o["upper"]), (2450.5, [(2450.4, 100)], [(2450.6, 50)], 2205.5, 2695.5))
        self.assertEqual(o["exchange_trade_at"], DAY.replace(hour=10, second=1).timestamp())
        self.assertEqual((o["evidence_kind"], o["tick"]), ("QUOTE_BOOK", 0.05))
        self.assertAlmostEqual(o["change_pct"], (2450.5 / 2440 - 1) * 100)
        q = p.quotes([REL])[REL]
        self.assertEqual((q["price"], q["provider"], q["source"]), (2450.5, "DHAN", "Dhan"))
        d = p.depth(REL)
        self.assertEqual((d["bids"], d["asks"], d["provider"]), ([[2450.4, 100]], [[2450.6, 50]], "DHAN"))

    def test_history_chunks_and_clock_alignment(self):
        start = DAY.replace(hour=9, minute=15).timestamp()
        shifted = [int(start + i * 900 + md.IST_SHIFT) for i in range(25)]         # a session, IST wall clock as epoch
        self.replies["/charts/intraday"] = {"timestamp": shifted, "open": [100] * 25, "high": [101] * 25,
                                            "low": [99] * 25, "close": [100.5] * 25, "volume": [10] * 25}
        p = self.make()
        end = datetime(2026, 12, 1, 15, 30, tzinfo=IST)
        rows = p._history("EQ", "RELIANCE", 15, end - timedelta(days=200), end)
        self.assertEqual(len([c for c in self.calls if "/charts/intraday" in c["url"]]), 3)  # 88-day chunks
        self.assertEqual(rows[0]["t"], int(start))                                     # corrected onto the session grid
        self.assertEqual(rows[0]["clock_basis"], "ist_wallclock")
        same = dhanmod.align_intraday([{"t": int(start + i * 900)} for i in range(3)], 15)   # already right: untouched
        self.assertEqual(same[0]["t"], int(start))
        body = self.calls[-1]["body"]
        self.assertEqual((body["interval"], body["instrument"], body["exchangeSegment"]), ("15", "EQUITY", "NSE_EQ"))
        with self.assertRaises(dhanmod.ProviderError):
            p._history("EQ", "RELIANCE", 30, end - timedelta(days=5), end)          # Dhan has no 30-minute candles

    def test_history_is_stored_per_source_and_only_repairs_the_archive(self):
        start = DAY.replace(hour=9, minute=15).timestamp()
        self.replies["/charts/intraday"] = {"timestamp": [int(start + i * 900) for i in range(3)], "open": [100, 101, 102],
                                            "high": [101, 102, 103], "low": [99, 100, 101], "close": [100.5, 101.5, 102.5],
                                            "volume": [10, 20, 30]}
        p = self.make()
        p.archive.archive_closed_candles("RELIANCE", 15, [{"t": int(start), "o": 1, "h": 2, "l": 1, "c": 2, "v": 5, "closed": True}],
                                         source="FYERS")
        rows = p.history("RELIANCE", 15, 10)
        self.assertEqual(len(rows), 3)
        import sqlite3
        with sqlite3.connect(p.archive.db_path) as db:
            src = dict(db.execute("SELECT ts, source FROM candles WHERE symbol='RELIANCE'").fetchall())
        self.assertEqual(src[int(start)], "FYERS")                                    # the broker candle stays
        self.assertEqual(src[int(start) + 900], "DHAN")
        from india_terminal.obsstore import store
        st = store(self.rt)
        self.assertEqual(len(st.bars_asof(md.instrument_id("RELIANCE"), 15, "DHAN")), 3)
        self.assertEqual(st.missing_sessions(md.instrument_id("RELIANCE"), 15, "DHAN"), ["2026-11-25"])   # 3 of 25 bars

    def test_token_renewal_and_expiry(self):
        self.token = jwt(time.time() + 1800)                                           # expires within the hour
        fresh = jwt(time.time() + 86400)
        self.replies["/RenewToken"] = {"accessToken": fresh}
        self.replies["/profile"] = {"dataPlan": "Active", "dataValidity": "2027-01-01", "tokenValidity": "x"}
        p = self.make()
        self.assertTrue(p.status()["entitled"])
        renew = next(c for c in self.calls if "/RenewToken" in c["url"])
        self.assertEqual(renew["headers"]["dhanClientId"], "1000001")
        self.assertEqual(p._token, fresh)
        f = self.rt / "dhan_session.json"
        self.assertEqual(oct(f.stat().st_mode & 0o777), "0o600")
        self.assertNotIn("1000001", f.read_text())                                     # only a hash of the client id
        self.assertEqual(self.make()._token, fresh)                                     # other workers pick it up
        self.token = jwt(time.time() - 10)
        for path in (self.rt / "dhan_session.json",):
            path.unlink()
        with self.assertRaises(netio.DataError) as err:
            self.make()._ensure_token()
        self.assertEqual(err.exception.kind, "auth_required")


# ===================================================================================================== Angel One
FULL = {"exchange": "NSE", "tradingSymbol": "RELIANCE-EQ", "symbolToken": "2885", "ltp": 2450.5,
        "exchFeedTime": "25-Nov-2026 10:00:01", "exchTradeTime": "25-Nov-2026 10:00:00", "tradeVolume": 12345,
        "percentChange": 0.43, "lowerCircuit": 2205.5, "upperCircuit": 2695.5,
        "depth": {"buy": [{"price": 2450.4, "quantity": 100, "orders": 3}], "sell": [{"price": 2450.6, "quantity": 80, "orders": 2}]}}


class AngelAdapter(unittest.TestCase):
    def setUp(self):
        from india_terminal.providers import angel
        angel._SESSIONS.clear()                    # Angel One sessions are shared per process: start each test fresh
        angel._LOGIN_FAILS.clear()
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = Path(self.tmp.name)
        (self.rt / "angel_scrip_master.json").write_text(json.dumps([
            {"token": "2885", "symbol": "RELIANCE-EQ", "name": "RELIANCE", "exch_seg": "NSE", "tick_size": "5.000000", "instrumenttype": ""},
            {"token": "1333", "symbol": "HDFCBANK-EQ", "name": "HDFCBANK", "exch_seg": "NSE", "tick_size": "5.000000", "instrumenttype": ""},
            {"token": "99926037", "symbol": "Nifty IT", "name": "NIFTY IT", "exch_seg": "NSE", "tick_size": "1", "instrumenttype": "AMXIDX"}]))
        self.calls = []
        self.fail_quote = []
        self.p = mock.patch.object(netio, "request", self.fake)
        self.p.start()
        self.env = {"ANGEL_API_KEY": "apikey123", "ANGEL_CLIENT_CODE": "A12345", "ANGEL_PIN": "4321",
                    "ANGEL_TOTP_SECRET": "JBSWY3DPEHPK3PXP"}

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def fake(self, provider, method, url, **kw):
        self.calls.append((url, kw))
        if url.endswith(angelmod.LOGIN):
            return {"status": True, "data": {"jwtToken": "jwt1", "refreshToken": "r1", "feedToken": "f1"}}
        if angelmod.QUOTE in url:
            if self.fail_quote:
                raise self.fail_quote.pop(0)
            return {"status": True, "data": {"fetched": [FULL], "unfetched": []}}
        if angelmod.CANDLES in url:
            return {"status": True, "data": [["2026-11-25T09:15:00+05:30", 100, 101, 99, 100.5, 1000]]}
        raise AssertionError(url)

    def count(self, path):
        return sum(1 for u, _ in self.calls if path in u)

    def test_official_login_route_and_one_full_reply_for_quote_and_book(self):
        a = angelmod.Angel(self.rt, env=self.env)
        q = a.quotes([REL])[REL]
        d = a.depth(REL)
        self.assertEqual(self.count(angelmod.QUOTE), 1)                                 # the FULL reply was reused
        self.assertEqual(self.calls[0][0], netio.ANGEL_API + "/rest/auth/angelbroking/user/v1/loginByPassword")
        self.assertEqual(self.calls[1][1]["body"], {"mode": "FULL", "exchangeTokens": {"NSE": ["2885"]}})
        self.assertEqual(self.calls[1][1]["headers"]["Authorization"], "Bearer jwt1")
        self.assertEqual(q["stamp"], DAY.replace(hour=10, second=1).timestamp())        # exchange feed time
        self.assertEqual(q["exchange_trade_at"], DAY.replace(hour=10).timestamp())
        self.assertEqual((d["bids"], d["asks"], d["lower"], d["upper"]), ([[2450.4, 100]], [[2450.6, 80]], 2205.5, 2695.5))
        self.assertEqual(a.snapshot([REL])[REL]["tick"], 0.05)
        self.assertEqual(a.feed_credentials()["x-feed-token"], "f1")
        self.assertEqual(a.token("INDEX", "NIFTYIT"), "99926037")

    def test_an_expired_login_is_renewed_once(self):
        a = angelmod.Angel(self.rt, env=self.env)
        self.fail_quote.append(netio.DataError("ANGEL", "auth_required", "Invalid Token"))
        self.assertIn(REL, a.quotes([REL]))
        self.assertEqual(self.count(angelmod.LOGIN), 2)
        self.fail_quote.append(netio.DataError("ANGEL", "throttled", "exceeding access rate"))
        a._full_cache.clear()
        with self.assertRaises(netio.DataError) as err:                                 # a throttle is not a login problem
            a.quotes([REL])
        self.assertEqual(err.exception.kind, "throttled")
        self.assertEqual(self.count(angelmod.LOGIN), 2)

    def test_history_through_the_shared_lane(self):
        a = angelmod.Angel(self.rt, env=self.env)
        rows = a.history("RELIANCE", 15, 5)
        self.assertEqual(rows[0]["c"], 100.5)
        lanes = [kw["lane"] for u, kw in self.calls if angelmod.CANDLES in u]
        self.assertEqual(set(lanes), {"history"})

    def test_upstox_compatible_book_keeps_levels(self):
        b = angelmod.book([(99.9, 10)], [(100.1, 5)], 90, 110, "X", received_at=5.0)
        self.assertEqual((b["bids"], b["asks"], b["received_at"]), ([[99.9, 10]], [[100.1, 5]], 5.0))


# ===================================================================================================== router
class FakePrimary:
    name = source = "FYERS"
    realtime = True

    def __init__(self, tmp):
        self.archive = CandleArchive(str(Path(tmp) / "candles.db"))
        self.busy, self.calls = False, []

    def quotes(self, tickers):
        self.calls.append(("quotes", list(tickers)))
        if self.busy:
            raise fyers_limits.FyersDataBusy("paused")
        now = time.time()
        return {t: {"price": 100.0, "stamp": now, "received_at": now, "bid": 99.95, "ask": 100.05} for t in tickers}

    def depth(self, t):
        self.calls.append(("depth", t))
        if self.busy:
            raise ValueError("FYERS did not answer")
        return {"bid": 99.95, "ask": 100.05, "bids": [[99.95, 10]], "asks": [[100.05, 10]], "lower": 90.0, "upper": 110.0,
                "received_at": time.time(), "spread": .001, "depth": 1e6, "imbalance": 0}

    def history(self, s, tf, days, fresh=False):
        self.calls.append(("history", s))
        return [{"t": int(DAY.replace(hour=9, minute=15).timestamp()), "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 10, "closed": True}]

    def halted(self):
        return False

    def status(self):
        return {"valid": True}


class FakeSecondary:
    name = "DHAN"
    quote_batch = 1000

    def __init__(self, ltp=100.0):
        self.ltp, self.calls = ltp, []

    def snapshot(self, tickers, priority=None):
        self.calls.append((list(tickers), priority))
        now = time.time()
        return {t: md.book(md.quote("DHAN", "/v2/marketfeed/quote", t, ltp=self.ltp, received_at=now),
                           [(self.ltp - .05, 50)], [(self.ltp + .05, 50)]) for t in tickers}

    def history(self, s, tf, days, fresh=False):
        self.calls.append(("history", s))
        return [{"t": int(DAY.replace(hour=9, minute=15).timestamp()), "o": 100, "h": 101, "l": 99, "c": 100.5, "v": 10, "closed": True}]


def settings(**routes):
    prov = {"ANGEL": {r: "off" for r in mdconfig.ROUTES}, "DHAN": {r: "off" for r in mdconfig.ROUTES}}
    for route, state in routes.items():
        prov["DHAN"][route] = state
    return mdconfig._merge(mdconfig.DEFAULT, {"mode": "multi", "providers": prov})


class Router(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = Path(self.tmp.name)
        self.primary, self.sec = FakePrimary(self.tmp.name), FakeSecondary()
        self.store = Store(path=self.rt / "obs.db")

    def tearDown(self):
        self.tmp.cleanup()

    def router(self, **routes):
        s = settings(**routes)
        return MultiProvider(self.primary, {"DHAN": self.sec}, runtime=self.rt, settings=lambda: s, store=self.store,
                             start_worker=False)

    def drain(self, m):
        stats = collections.Counter()
        while m.shadow.queue:
            m._shadow_task(m.shadow.queue.popleft(), stats)
        return stats

    def test_marks_fail_over_to_an_active_broker_not_yahoo(self):
        m = self.router(marks="active")
        self.primary.busy = True
        with md.using("mark"):
            got = m.quotes([REL])
        self.assertEqual((got[REL]["provider"], got[REL]["price"]), ("DHAN", 100.0))
        self.assertEqual(self.sec.calls[0][1], "mark")                                # urgent quota priority
        m2 = self.router(marks="shadow")                                              # shadow never answers
        with md.using("mark"), self.assertRaises(fyers_limits.FyersDataBusy):
            m2.quotes([REL])

    def test_shadow_compares_and_suspends_entries_on_repeated_disagreement(self):
        m = self.router(marks="shadow")
        self.sec.ltp = 101.0
        for _ in range(2):
            with md.using("mark"):
                got = m.quotes([REL])
            self.assertEqual(got[REL]["provider"], "FYERS")                            # the answer is unchanged
            stats = self.drain(m)
        self.assertEqual(stats["compared"], 1)
        ok, why = m.entry_ok("RELIANCE")
        self.assertFalse(ok)
        self.assertIn("DATA_DISAGREEMENT", why)
        self.sec.ltp = 100.0
        with md.using("mark"):
            m.quotes([REL])
        self.drain(m)
        self.assertEqual(m.entry_ok("RELIANCE"), (True, None))
        self.assertGreaterEqual(self.store.stats()["observations"], 4)

    def test_late_shadow_tasks_are_skipped_not_mismatched(self):
        m = self.router(marks="shadow")
        with md.using("mark"):
            m.quotes([REL])
        m.shadow.queue[0]["at"] -= 10
        self.assertEqual(self.drain(m)["skipped_late"], 1)
        self.assertEqual(self.sec.calls, [])

    def test_scanner_route_uses_the_broad_provider_first(self):
        m = self.router(scanner="active")
        tickers = [REL, "NSE:TCS-EQ", "NSE:INFY-EQ"]
        with md.using("scanner"):
            got = m.quotes(tickers)
        self.assertEqual({q["provider"] for q in got.values()}, {"DHAN"})
        self.assertEqual(self.primary.calls, [])                                       # no FYERS request spent
        with md.using("mark"):                                                         # other uses stay on FYERS
            self.assertEqual(m.quotes([REL])[REL]["provider"], "FYERS")

    def test_books_fail_over_to_one_complete_secondary_book(self):
        m = self.router(books="active")
        with md.using("exit"):
            d = m.depth(REL)
        self.assertEqual((d["provider"], d["source_label"]), ("FYERS", "FYERS depth"))
        self.assertTrue(d["observation_id"].startswith("FY-"))
        self.primary.busy = True
        with md.using("exit"):
            d = m.depth(REL)
        self.assertEqual((d["provider"], d["bids"], d["asks"]), ("DHAN", [[99.95, 50]], [[100.05, 50]]))
        self.assertIsNotNone(self.store.get(d["observation_id"]))
        self.assertEqual(self.sec.calls[-1][1], "exit")

    def test_history_route_for_backfills_only(self):
        m = self.router(history="active")
        with md.using("backfill"):
            m.history("RELIANCE", 15, 5)
        self.assertEqual(self.sec.calls[-1], ("history", "RELIANCE"))
        with md.using("entry"):
            m.history("RELIANCE", 15, 5)
        self.assertEqual(self.primary.calls[-1], ("history", "RELIANCE"))

    def test_identical_requests_share_one_reply(self):
        c, calls, gate = Coalescer(self.rt), [], threading.Event()

        def slow():
            calls.append(1)
            gate.wait(2)
            return {"x": 1}
        out = []
        threads = [threading.Thread(target=lambda: out.append(c.run("k", slow, "DHAN", "snapshot"))) for _ in range(2)]
        threads[0].start()
        time.sleep(0.1)
        threads[1].start()
        time.sleep(0.1)
        gate.set()
        [t.join() for t in threads]
        self.assertEqual((len(calls), out), (1, [{"x": 1}, {"x": 1}]))
        self.assertEqual(quota.snapshot("DHAN", runtime=self.rt)["endpoints"]["snapshot"]["coalesced"], 1)

    def test_data_only_view_exposes_the_gate_not_the_snapshot(self):
        view = paper_context.data_only(self.router())
        self.assertEqual(view.entry_ok("RELIANCE"), (True, None))
        with self.assertRaises(paper_context.PaperIsolationError):
            view.snapshot([REL])

    def test_single_mode_returns_the_primary_unchanged(self):
        with mock.patch.object(mdconfig, "settings", lambda: mdconfig._merge(mdconfig.DEFAULT, {})):
            self.assertIs(providers.with_secondaries(self.primary), self.primary)
        with mock.patch.object(mdconfig, "settings", lambda: settings(history="shadow")), \
                mock.patch.object(providers, "_make", side_effect=providers.ProviderError("Dhan keys missing")):
            self.assertIs(providers.with_secondaries(self.primary), self.primary)    # no keys: unchanged
        made = {}
        with mock.patch.object(mdconfig, "settings", lambda: settings(history="shadow")), \
                mock.patch.object(providers, "_make", lambda n: self.sec), \
                mock.patch("india_terminal.providers.multi.MultiProvider", lambda p, s: made.update(p=p, s=s) or "multi"):
            self.assertEqual(providers.with_secondaries(self.primary), "multi")
        self.assertEqual(sorted(made["s"]), ["DHAN"])

    def test_sample_mixes_liquid_illiquid_and_middle(self):
        names = [f"S{i}" for i in range(100)]
        got = sample(names, 30, seed=1)
        self.assertEqual(len(set(got)), 30)
        self.assertTrue({"S0", "S9"} <= set(got) and {"S99", "S90"} <= set(got))


# ===================================================================================================== owner's gates
class Gates(unittest.TestCase):
    def setUp(self):
        self.doc = {}
        self.read = lambda name, default=None: self.doc.get(name, default)
        self.write = lambda name, value: self.doc.__setitem__(name, value)

    def change(self, body, smoke=None, sessions=None):
        return mdconfig.change(body, "admin", smoke or {}, sessions or {}, read=self.read, write=self.write)

    def test_routes_need_a_passed_smoke_test_and_may_go_straight_to_active(self):
        with self.assertRaises(ValueError) as err:
            self.change({"provider": "DHAN", "route": "history", "state": "shadow"})
        self.assertIn("smoke test", str(err.exception))
        ok = {"DHAN": {"ok": True}}
        self.change({"provider": "DHAN", "route": "history", "state": "active"}, ok)
        with self.assertRaises(ValueError):                                                # still no test, still refused
            self.change({"provider": "DHAN", "route": "marks", "state": "active"}, {}, {"DHAN": 5})
        self.change({"provider": "DHAN", "route": "marks", "state": "active"}, ok, {"DHAN": 0})  # owner, 2 Dec 2026:
        self.assertEqual(self.doc[mdconfig.FILE]["providers"]["DHAN"]["marks"], "active")      # no shadow wait
        self.change({"provider": "DHAN", "route": "books", "state": "off"})                # switching off needs nothing
        with self.assertRaises(ValueError):
            self.change({"mode": "everything"})
        with self.assertRaises(ValueError):
            self.change({"provider": "DHAN", "route": "orders", "state": "active"}, ok)
        s = mdconfig.settings(read=self.read)
        self.assertEqual(mdconfig.route_state("DHAN", "history", s), "off")               # single mode: all off
        self.change({"mode": "multi"})
        s = mdconfig.settings(read=self.read)
        self.assertEqual((mdconfig.route_state("DHAN", "history", s), mdconfig.route_state("DHAN", "marks", s)),
                         ("active", "active"))
        self.assertEqual(mdconfig.providers_for("history", "active", s), ["DHAN"])

    def test_yahoo_switch(self):
        self.assertTrue(mdconfig.yahoo_allowed(mdconfig.settings(read=self.read)))      # today's behaviour by default
        self.change({"yahoo_automated": False, "yahoo_permission_verified": False})
        self.assertFalse(mdconfig.yahoo_allowed(mdconfig.settings(read=self.read)))


# ===================================================================================================== fleet hooks
NOW = DAY.replace(hour=11)


class Broker:
    name = "FYERS"

    def __init__(self):
        self.busy = False
        self.agree = True

    def depth(self, ticker):
        return {"bid": 999.9, "ask": 1000.1, "spread": .0002, "depth": 1e9, "imbalance": -.4, "lower": 800.0, "upper": 1200.0,
                "bids": [[999.9, 500]], "asks": [[1000.1, 500]], "received_at": NOW.timestamp()}

    def quotes(self, tickers):
        if self.busy:
            raise fyers_limits.FyersDataBusy("paused")
        return {t: {"stamp": NOW.timestamp(), "price": 1000.0} for t in tickers}

    def halted(self):
        return False

    def entry_ok(self, symbol):
        return (True, None) if self.agree else (False, "DATA_DISAGREEMENT: FYERS 1000 vs DHAN 1010")


class FleetHooks(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.ledger.control("start", NOW)
        self.broker = Broker()
        self.fleet = Fleet(self.ledger, self.broker, judge=lambda p: {"verdict": "APPROVE", "conviction": 8}, clock=lambda: NOW)
        self.sent = []

        async def capture(event):
            self.sent.append(event)
        self.fleet.bus.send = capture
        self.store = {"controls.json": {"session_date": NOW.date().isoformat(),
                                        "symbols": {"RELIANCE": {"surveillance": False, "circuit_locked": False}}}}
        self.patches = [mock.patch.object(fleetmod.service, "read", lambda name, default=None: self.store.get(name, default)),
                        mock.patch.object(fleetmod.observations, "max_correlation", lambda *a: None),
                        mock.patch.object(fleetmod, "short_allowed", lambda s: True)]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def risk_event(self):
        proposal = {"symbol": "RELIANCE", "direction": "LONG", "entry": 1000.1, "stop": 990.0, "target": 1030.0,
                    "product": "MIS", "features": {"multiplier": 1.0}, "bar_time": 1}
        row = {"tier": "LIQUID", "sector": "Energy", "reasons": [], "log_turnover": 22.0}
        return Event("DebateResult", "RELIANCE", {"proposal": proposal, "row": row, "decision": {"verdict": "APPROVE"}})

    def run_risk(self):
        seen = {}
        with mock.patch.object(self.ledger, "entry", lambda p, d, market, now: seen.update(market=market) or "APPROVED"):
            asyncio.run(self.fleet.risk(self.risk_event()))
        return seen["market"]

    def test_entries_are_vetoed_while_providers_disagree(self):
        market = self.run_risk()
        self.assertNotIn("DATA_DISAGREEMENT", market["exclusions"])
        self.assertTrue(market["book"]["observation_id"])                              # entry evidence is citable
        oid = market["book"]["observation_id"]
        self.assertEqual(fleetmod.obs_store(self.ledger).get(oid)["kind"], "book")
        self.broker.agree = False
        self.assertIn("DATA_DISAGREEMENT", self.run_risk()["exclusions"])

    def test_exit_books_are_stored_and_cited(self):
        bk = asyncio.run(self.fleet.book_for("RELIANCE"))
        self.assertEqual((bk["source"], bk["provider"]), ("FYERS depth", "FYERS"))
        self.assertIsNotNone(fleetmod.obs_store(self.ledger).get(bk["observation_id"]))
        sim = execution.simulate("SELL", 10, bk, NOW.timestamp())
        self.assertEqual((sim["evidence"]["observation_id"], sim["evidence"]["provider"]), (bk["observation_id"], "FYERS"))

    def test_without_yahoo_a_paused_feed_keeps_the_last_mark(self):
        self.broker.busy = True
        with mock.patch.object(fleetmod.mdconfig, "yahoo_allowed", lambda: False):
            asyncio.run(self.fleet.marks([], ["RELIANCE"]))
        self.assertIsNone(self.fleet.backup)                                           # Yahoo never contacted
        self.assertEqual(self.fleet.mark_misses, 1)


class TriggerAndFillSources(unittest.TestCase):
    def test_trades_show_the_trigger_source_apart_from_the_fill_book(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(Path(d) / "p.db")
            ledger.control("start", audit.T0)
            audit.short_10(ledger)
            at = audit.T0 + timedelta(seconds=30)
            action = ledger.observe("AAA", {"price": 101.0, "bid": 100.9, "ask": 101.4, "stamp": at.timestamp(),
                                            "source": "Dhan quote", "observation_id": "DH-1"}, at, lower=50, upper=200)
            self.assertEqual((action["source"], action["observation_id"]), ("Dhan quote", "DH-1"))
            fill_at = at + timedelta(seconds=1)
            bk = execution.book({**audit.depth([(100.9, 50)], [(101.4, 10)], fill_at), "observation_id": "FY-9",
                                 "provider": "FYERS"}, received_at=fill_at.timestamp(), source="FYERS depth")
            ledger.exit_fill("AAA", bk, fill_at)
            t = ledger.report()["trades"][0]
            self.assertEqual((t["trigger_source"], t["fill_source"], t["fill_observation"]), ("Dhan quote", "FYERS depth", "FY-9"))


# ===================================================================================================== panel, smoke, chart
class Panel(unittest.TestCase):
    def q(self, paused=0, errors=0, kind=None):
        return {"lanes": {"quote": {"paused_s": paused}}, "health": {"errors_in_row": errors, "last_error_kind": kind,
                                                                     "last_error_at": time.time(), "last_error": "x"}}

    def test_account_states(self):
        s = settings()
        self.assertEqual(mdpanel.status_of("DHAN", s, {}, {"DHAN": False}, self.q())["state"], "Pending verification")
        self.assertEqual(mdpanel.status_of("DHAN", s, {}, {"DHAN": True}, self.q())["state"], "Pending verification")
        nokeys = {"DHAN": {"ok": False, "checks": [{"name": "Credentials", "status": "fail", "detail": "keys missing"}]}}
        self.assertEqual(mdpanel.status_of("DHAN", s, nokeys, {}, self.q())["state"], "Pending verification")
        failed = {"DHAN": {"ok": False, "checks": [{"name": "Entitlement", "status": "fail", "detail": "no plan"}]}}
        self.assertIn("Entitlement", mdpanel.status_of("DHAN", s, failed, {"DHAN": True}, self.q())["why"])
        ok = {"DHAN": {"ok": True}}
        self.assertEqual(mdpanel.status_of("DHAN", s, ok, {"DHAN": True}, self.q(paused=40))["state"], "Throttled")
        self.assertEqual(mdpanel.status_of("DHAN", s, ok, {"DHAN": True}, self.q(errors=3, kind="auth_required"))["state"], "Unavailable")
        self.assertEqual(mdpanel.status_of("DHAN", s, ok, {"DHAN": True}, self.q())["state"], "Ready")
        self.assertEqual(mdpanel.status_of("DHAN", settings(history="shadow"), ok, {}, self.q())["state"], "Shadow")
        self.assertEqual(mdpanel.status_of("DHAN", settings(history="active"), ok, {}, self.q())["state"], "Active")
        candle_only = {"lanes": {"history": {"paused_s": 45}, "quote": {"paused_s": 0}}, "health": {}}
        st = mdpanel.status_of("DHAN", settings(history="active"), ok, {}, candle_only)
        self.assertEqual(st["state"], "Active")                       # prices and the stream still work
        self.assertIn("candle requests paused 45 s", st["why"])


class FakeSmokeProvider:
    def __init__(self, quote_ok=True):
        self.quote_ok = quote_ok

    def status(self):
        return {"expires": time.time() + 3600}

    def profile(self):
        return {"entitled": True, "data_plan": "Active"}

    def security(self, kind, sym):
        return ("NSE_EQ", "2885", {})

    def snapshot(self, tickers, priority=None):
        if not self.quote_ok:
            raise netio.DataError("DHAN", "not_entitled", "Data APIs not subscribed")
        now = time.time()
        return {REL: md.book(md.quote("DHAN", "q", REL, ltp=2450.5, received_at=now, exchange_trade_at=now - 1),
                             [(2450.4, 10)], [(2450.6, 5)])}

    def history(self, s, tf, days):
        return [{"t": int(DAY.replace(hour=9, minute=15).timestamp()), "o": 1, "h": 2, "l": 1, "c": 2, "v": 3}]


class SmokeTests(unittest.TestCase):
    def setUp(self):
        self.doc = {}
        self.p = [mock.patch.object(smoke.service, "read", lambda n, d=None: self.doc.get(n, d)),
                  mock.patch.object(smoke.service, "write", lambda n, v: self.doc.__setitem__(n, v))]
        for p in self.p:
            p.start()

    def tearDown(self):
        for p in self.p:
            p.stop()

    def test_pass_and_fail_are_saved_without_secrets(self):
        out = smoke.run("DHAN", make=lambda n: FakeSmokeProvider())
        self.assertTrue(out["ok"], out["checks"])
        self.assertEqual([c["name"] for c in out["checks"]][:6],
                         ["Credentials", "Login", "Entitlement", "Instrument map", "Quote", "Order book"])
        self.assertTrue(self.doc["market_data_smoke.json"]["DHAN"]["ok"])
        bad = smoke.run("DHAN", make=lambda n: FakeSmokeProvider(quote_ok=False))
        self.assertFalse(bad["ok"])
        self.assertEqual(next(c for c in bad["checks"] if c["name"] == "Quote")["status"], "fail")
        missing = smoke.run("ANGEL", make=lambda n: (_ for _ in ()).throw(providers.ProviderError("Angel One keys missing in .env: ANGEL_PIN")))
        self.assertFalse(missing["ok"])
        self.assertEqual(len(missing["checks"]), 1)

    def test_dhan_free_plan_stops_at_entitlement_with_the_reason(self):
        # 2 Dec 2026: the owner's free Dhan account reported dataPlan "Deactive" with a dataValidity date and was counted
        # as entitled; quote then failed as "auth required" and candles with DH-902
        from india_terminal.providers import dhan
        from datetime import date
        today = date(2026, 12, 2)
        self.assertFalse(dhan.data_plan_active("Deactive", "2027-01-01", today))
        self.assertTrue(dhan.data_plan_active("Active", None, today))
        self.assertTrue(dhan.data_plan_active("", "2027-01-01", today))
        self.assertFalse(dhan.data_plan_active("", "2026-11-30", today))
        self.assertFalse(dhan.data_plan_active("", None, today))

        class FreePlan(FakeSmokeProvider):
            def profile(self):
                return {"entitled": False, "data_plan": "Deactive"}
        out = smoke.run("DHAN", make=lambda n: FreePlan())
        self.assertFalse(out["ok"])
        names = [c["name"] for c in out["checks"]]
        self.assertEqual(names, ["Credentials", "Login", "Entitlement", "Data checks"])        # no misleading errors
        ent = out["checks"][2]
        self.assertEqual(ent["status"], "fail")
        self.assertIn("free plan covers trading only", ent["detail"])
        self.assertEqual(netio.classify("DHAN", 401, None, "This API requires a Data APIs Plan. Current plan: Free Plan")[0],
                         "not_entitled")

    def test_a_rate_limited_candle_warns_but_a_broken_one_fails(self):
        # 2 Dec 2026: Angel One's very first getCandleData answered HTTP 403 "exceeding access rate" while login,
        # entitlement, quote and book passed (a known SmartAPI issue): the provider is usable, candles fall back
        class Throttled(FakeSmokeProvider):
            def history(self, s, tf, days):
                raise netio.DataError("ANGEL", "throttled", "ANGEL throttled on /rest/secure/angelbroking/historical/v1/"
                                      "getCandleData (HTTP 403)", status=403)
        out = smoke.run("ANGEL", make=lambda n: Throttled())
        self.assertTrue(out["ok"], out["checks"])
        c = next(x for x in out["checks"] if x["name"] == "Closed candle")
        self.assertEqual((c["status"], c.get("throttled"), out.get("candles")), ("warn", True, "throttled"))
        self.assertIn("falls back to FYERS", c["detail"])

        class Broken(FakeSmokeProvider):
            def history(self, s, tf, days):
                raise netio.DataError("ANGEL", "bad_request", "AG8004 Invalid API Key", status=400)
        self.assertFalse(smoke.run("ANGEL", make=lambda n: Broken())["ok"])


class ChartStatus(unittest.TestCase):
    def test_fresh_stale_archived(self):
        bar_t = DAY.replace(hour=10, minute=45).timestamp()
        with mock.patch.object(service, "session", lambda now: {"status": "Open"}), \
                mock.patch.object(service.time, "time", lambda: bar_t + 900 + 30):
            self.assertEqual(service.chart_status("15m", {"t": bar_t})["status"], "Fresh")
        with mock.patch.object(service, "session", lambda now: {"status": "Open"}), \
                mock.patch.object(service.time, "time", lambda: bar_t + 900 * 4):
            self.assertEqual(service.chart_status("15m", {"t": bar_t})["status"], "Stale")
        with mock.patch.object(service, "session", lambda now: {"status": "Closed"}):
            self.assertEqual(service.chart_status("15m", {"t": bar_t})["status"], "Archived")
        self.assertEqual(service.chart_status("1d", {"t": bar_t, "method": "quote_sampling"})["method"], "quote_sampling")

    def test_bars_from_before_the_last_session_are_marked_old(self):
        # 22 Dec 2026: HDFCBANK's 5-minute chart showed its 25 November bars as "last close", with a BUY beside them
        def at(month, day, hour, minute=0):
            return datetime(2026, month, day, hour, minute, tzinfo=IST).timestamp()

        def behind(interval, bar, now):
            with mock.patch.object(service.time, "time", lambda: now):
                return service.chart_status(interval, {"t": bar})["behind"]
        for interval in ("30s", "1m", "5m", "15m", "1h"):
            self.assertTrue(behind(interval, at(11, 25, 15), at(12, 22, 11)), interval)
            self.assertFalse(behind(interval, at(12, 21, 15), at(12, 22, 9, 20)), interval)   # today's first bars are not due yet
            self.assertTrue(behind(interval, at(12, 21, 15), at(12, 22, 16)), interval)       # today's session is over
            self.assertFalse(behind(interval, at(12, 22, 15), at(12, 22, 16)), interval)
            self.assertFalse(behind(interval, at(12, 24, 15), at(12, 27, 12)), interval)      # Christmas and the weekend
        self.assertFalse(behind("1d", at(12, 21, 0), at(12, 22, 18)))                          # the evening download is still due
        self.assertTrue(behind("1d", at(12, 21, 0), at(12, 23, 1)))
        self.assertFalse(behind("1wk", at(12, 14, 0), at(12, 22, 16)))


if __name__ == "__main__":
    unittest.main()
