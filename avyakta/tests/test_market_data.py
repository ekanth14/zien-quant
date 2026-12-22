"""Multi-provider market data, part 1 (AVYAKTA_MULTI_PROVIDER_MARKET_DATA_PLAN.md): the shared quota, the observation
contract, the observation store, the request layer (allowlist, error classes, redaction), the stdlib WebSocket client
and the Dhan / Angel One feed parsers. No network: fake clocks, fake openers, a loopback socket server."""
import base64
import io
import json
import os
import re
import socket
import sqlite3
import struct
import sys
import tempfile
import threading
import time
import unittest
from datetime import datetime, timedelta
from email.message import Message
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import feeds, netio, quota, wsclient            # noqa: E402
from india_terminal import marketdata as md                         # noqa: E402
from india_terminal.candle_archive import CandleArchive             # noqa: E402
from india_terminal.market import IST                               # noqa: E402
from india_terminal.obsstore import Store                           # noqa: E402

DAY = datetime(2026, 11, 25, 10, 0, tzinfo=IST)                      # a Wednesday session, 10:00 IST
T0 = DAY.timestamp()


class Clock:
    def __init__(self, t):
        self.t = t

    def __call__(self):
        return self.t

    def sleep(self, s):
        self.t += max(0.0, s)


# ===================================================================================================== quota
class Quota(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = Path(self.tmp.name)
        self.clock = Clock(T0)

    def tearDown(self):
        self.tmp.cleanup()

    def take(self, lane="quote", n=1, provider="DHAN", **kw):
        out = []
        for _ in range(n):
            out.append(quota.acquire(provider, lane, runtime=self.rt, clock=self.clock, sleep=self.clock.sleep, **kw))
        return out

    def test_even_spacing_and_minute_window(self):
        stamps = self.take(n=46)
        self.assertTrue(all(b - a >= 1.15 - 1e-6 for a, b in zip(stamps, stamps[1:])))     # >= 1.15 s apart
        self.assertGreaterEqual(stamps[45] - stamps[0], 60.0)                              # 45 a minute at most

    def test_a_slot_too_far_away_reserves_nothing(self):
        self.take()
        with self.assertRaises(quota.QuotaBusy) as err:
            self.take(max_wait=0.5)
        self.assertGreater(err.exception.retry_at, self.clock.t)
        self.assertEqual(quota.snapshot("DHAN", runtime=self.rt, clock=self.clock)["lanes"]["quote"]["minute"]["used"], 1)
        self.assertTrue(issubclass(quota.QuotaBusy, quota.fyers_limits.FyersDataBusy))      # existing handlers apply

    def test_bulk_work_never_takes_the_reserve(self):
        cfg = {"lanes": {"DHAN:quote": {"day": 4, "reserve": 0.5, "minute": 100}}}
        self.take(n=2, priority="backfill", cfg=cfg)
        with self.assertRaises(quota.QuotaExhausted) as err:
            self.take(priority="shadow", cfg=cfg)
        self.assertIn("bulk share", str(err.exception))
        self.take(n=2, priority="mark", cfg=cfg)                                           # urgent work still gets 2
        with self.assertRaises(quota.QuotaExhausted):
            self.take(priority="exit", cfg=cfg)

    def test_published_limits_are_hard_ceilings(self):
        lim = quota.lane_limits("DHAN:quote", {"lanes": {"DHAN:quote": {"spacing": 0.1}}})
        self.assertEqual(lim["spacing"], 1.0)                                              # Dhan quote: 1 a second
        lim = quota.lane_limits("DHAN:history", {"lanes": {"DHAN:history": {"day": 500000}}})
        self.assertEqual(lim["day"], 20000)                                                # stricter published value
        self.assertEqual(quota.lane_limits("ANGEL:quote")["spacing"], 1.15)

    def test_a_throttle_pauses_every_priority_and_slows_the_day(self):
        self.take()
        pause = quota.note_throttled("DHAN", "quote", runtime=self.rt, clock=self.clock)
        self.assertAlmostEqual(pause, 61.0, delta=0.01)
        with self.assertRaises(quota.QuotaBusy):
            self.take(priority="exit", max_wait=10)
        snap = quota.snapshot("DHAN", runtime=self.rt, clock=self.clock)["lanes"]["quote"]
        self.assertEqual(snap["minute"]["limit"], 36)                                     # 45 x 0.8 after a strike
        self.assertGreater(snap["paused_s"], 60)
        pause = quota.note_throttled("DHAN", "quote", retry_after=200, runtime=self.rt, clock=self.clock)
        self.assertGreaterEqual(pause, 199.9)                                              # server's Retry-After wins
        when = self.take()[0]
        self.assertGreaterEqual(when, T0 + 200)

    def test_a_clock_stepping_back_does_not_block_the_lane(self):
        self.clock.t = T0 + 100
        self.take()
        self.clock.t = T0                                                                  # wall clock stepped back 100 s
        when = self.take()[0]
        self.assertLess(when, T0 + 5)                                                      # not T0 + 101.15

    def test_reservations_are_atomic_across_threads(self):
        cfg = {"lanes": {"TEST:lane": {"spacing": 0.002, "minute": 100000, "hour": None, "day": 100000, "reserve": 0}}}
        def work():
            for _ in range(15):
                quota.acquire("TEST", "lane", runtime=self.rt, cfg=cfg)
        threads = [threading.Thread(target=work) for _ in range(4)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        with sqlite3.connect(str(quota.db_path(self.rt))) as db:
            stamps = sorted(r[0] for r in db.execute("SELECT at FROM quota_slots WHERE provider='TEST'"))
        self.assertEqual(len(stamps), 60)
        self.assertTrue(all(b - a >= 0.002 - 1e-6 for a, b in zip(stamps, stamps[1:])))

    def test_snapshot_counts_per_endpoint(self):
        self.take(endpoint="/v2/marketfeed/quote")
        quota.count("DHAN", "/v2/marketfeed/quote", "cached", 3, runtime=self.rt, clock=self.clock)
        quota.note_health("DHAN", True, "/v2/marketfeed/quote", runtime=self.rt)
        snap = quota.snapshot("DHAN", runtime=self.rt, clock=self.clock)
        self.assertEqual(snap["endpoints"]["/v2/marketfeed/quote"], {"charged": 1, "cached": 3})
        self.assertEqual(snap["counter"], "app")
        self.assertIsNotNone(snap["health"]["last_ok_at"])


# ===================================================================================================== contract
def q(source, ltp, received, **kw):
    return md.quote(source, "test", "NSE:RELIANCE-EQ", ltp=ltp, received_at=received, **kw)


class Contract(unittest.TestCase):
    def test_identities_keep_indices_apart(self):
        self.assertEqual(md.instrument_id("NSE:RELIANCE-EQ"), "NSE:CM:EQ:RELIANCE")
        self.assertEqual(md.instrument_id("RELIANCE"), "NSE:CM:EQ:RELIANCE")
        self.assertEqual(md.instrument_id("NSE:NIFTY50-INDEX"), "NSE:IDX:NIFTY50")
        self.assertEqual(md.ticker_of("NSE:CM:EQ:RELIANCE"), "NSE:RELIANCE-EQ")
        self.assertEqual(md.ticker_of("NSE:IDX:NIFTY50"), "NSE:NIFTY50-INDEX")

    def test_unknowns_stay_none(self):
        o = q("FYERS", "2450.5", T0)
        self.assertIsNone(o["exchange_trade_at"])
        self.assertIsNone(o["bid"])
        self.assertEqual(o["ltp"], 2450.5)
        ok, flags, why = md.validate(o, T0 + 1, "mark", open_session=True)
        self.assertTrue(ok)
        self.assertIn("receipt_time_only", flags)

    def test_validation_rejects_bad_observations(self):
        now = T0 + 1
        cases = {
            "non_positive_price": q("X", 0, T0),
            "future_timestamp": q("X", 100, T0, exchange_trade_at=T0 + 60),
            "outside_band": q("X", 130, T0, lower=90, upper=110),
            "stale": q("X", 100, T0 - 100),
        }
        for want, obs in cases.items():
            ok, _, why = md.validate(obs, now, "mark", open_session=True)
            self.assertFalse(ok, want)
            self.assertEqual(why, want)
        crossed = md.book(q("X", 100, T0), [(100.1, 5)], [(100.0, 5)])
        self.assertEqual(md.validate(crossed, now, "book", open_session=True)[2], "crossed_book")
        self.assertEqual(md.validate(q("X", 100, T0), now, "exit", open_session=True)[2], "missing_book")
        stale_feed = q("X", 100, T0, exchange_feed_at=T0 - 600)
        self.assertEqual(md.validate(stale_feed, now, "mark", open_session=True)[2], "stale_feed")

    def test_flags_without_rejection(self):
        o = q("X", 100.03, T0, tick=0.05)
        ok, flags, _ = md.validate(o, T0 + 1, "mark", open_session=True)
        self.assertTrue(ok)
        self.assertIn("off_tick", flags)
        bk = md.book(q("X", 100, T0), [(99.95, None)], [(100.05, None)])
        ok, flags, _ = md.validate(bk, T0 + 1, "book", open_session=True)
        self.assertTrue(ok)
        self.assertEqual(bk["evidence_kind"], "BEST_PRICE_SIZE_UNKNOWN")
        self.assertIn("size_unknown", flags)

    def test_clock_basis_is_decided_from_the_data(self):
        cb = md.ClockBasis()
        received = T0
        for i in range(4):
            t, flag = cb.convert(received + md.IST_SHIFT - 2, received)            # IST wall clock written as epoch
            self.assertIsNone(t)
            self.assertEqual(flag, "clock_unverified")
        t, flag = cb.convert(received + md.IST_SHIFT - 2, received)
        self.assertEqual(cb.basis, "ist_wallclock")
        self.assertAlmostEqual(t, received - 2)
        utc = md.ClockBasis(votes_needed=2)
        utc.convert(T0 - 1, T0)
        t, _ = utc.convert(T0 - 3, T0)
        self.assertEqual((utc.basis, t), ("utc", T0 - 3))
        self.assertEqual(md.ClockBasis(fixed="ist_wallclock").convert(T0 + md.IST_SHIFT, T0)[0], T0)

    def test_compare_like_with_like(self):
        a = q("FYERS", 100.0, T0)
        b = q("DHAN", 100.05, T0 + 1, tick=0.05)
        c = md.compare(a, b)
        self.assertTrue(c["comparable"])
        self.assertTrue(c["agree"])                                                  # 0.05 <= max(0.10, 0.05)
        self.assertEqual(c["basis"], "receipt_time")
        far = md.compare(a, q("DHAN", 100.5, T0 + 1))
        self.assertFalse(far["agree"])
        late = md.compare(a, q("DHAN", 100.0, T0 + 4))
        self.assertFalse(late["comparable"])
        self.assertIsNone(late["agree"])
        same_trade = md.compare(q("ANGEL", 100, T0, exchange_trade_at=T0 - 30), q("DHAN", 100, T0 + 9, exchange_trade_at=T0 - 29.5))
        self.assertEqual((same_trade["basis"], same_trade["comparable"]), ("exchange_trade_time", True))
        self.assertAlmostEqual(md.threshold(2000, 0.1, [0.3, 0.5]), 1.0)              # 5 bps of 2,000

    def test_selector_prefers_sized_books_and_resists_flapping(self):
        sel = md.Selector(["FYERS", "DHAN"], hysteresis=30)
        fy = lambda t: q("FYERS", 100, t)
        dh = lambda t: q("DHAN", 100, t)
        best, _ = sel.choose("I", [fy(T0), dh(T0)], "mark", T0 + 1)
        self.assertEqual(best["source"], "FYERS")
        best, why = sel.choose("I", [fy(T0 - 100), dh(T0 + 9)], "mark", T0 + 10)    # FYERS went stale
        self.assertEqual((best["source"], why["FYERS"]), ("DHAN", "stale"))
        best, _ = sel.choose("I", [fy(T0 + 19), dh(T0 + 19)], "mark", T0 + 20)      # FYERS back: not yet
        self.assertEqual(best["source"], "DHAN")
        best, _ = sel.choose("I", [fy(T0 + 54), dh(T0 + 54)], "mark", T0 + 55)      # healthy 35 s: switch back
        self.assertEqual(best["source"], "FYERS")
        sized = md.book(q("DHAN", 100, T0), [(99.95, 10)], [(100.05, 10)])
        unsized = md.book(q("FYERS", 100, T0), [(99.95, None)], [(100.05, None)])
        best, _ = md.Selector(["FYERS", "DHAN"]).choose("J", [unsized, sized], "exit", T0 + 1)
        self.assertEqual(best["source"], "DHAN")

    def test_volume_only_within_one_continuous_sequence(self):
        v = md.VolumeTracker()
        self.assertEqual(v.delta("I", "DHAN", "d1", 100, 1), (None, "rebaseline:first"))
        self.assertEqual(v.delta("I", "DHAN", "d1", 150, 1), (50, None))
        self.assertEqual(v.delta("I", "DHAN", "d1", 160, 2), (None, "rebaseline:reconnect"))
        self.assertEqual(v.delta("I", "ANGEL", "d1", 170, 2), (None, "rebaseline:source_change"))
        self.assertEqual(v.delta("I", "ANGEL", "d2", 5, 2), (None, "rebaseline:new_session"))
        self.assertEqual(v.delta("I", "ANGEL", "d2", 3, 2), (None, "rebaseline:exchange_reset"))

    def test_legacy_shapes(self):
        o = q("ANGEL", 100, T0, exchange_feed_at=T0 - 1, bid=99.95, ask=100.05)
        leg = md.to_legacy(o)
        self.assertEqual((leg["price"], leg["stamp"], leg["received_at"], leg["provider"]), (100, T0 - 1, T0, "ANGEL"))
        self.assertEqual((leg["bid"], leg["ask"], leg["source"]), (99.95, 100.05, "Angel One"))
        back = md.from_legacy("FYERS", "quotes", "NSE:RELIANCE-EQ", {"price": 101, "stamp": T0, "provider_stamp": 1})
        self.assertEqual((back["received_at"], back["exchange_trade_at"]), (T0, None))        # FYERS tt is metadata
        self.assertEqual(back["provider_meta"], {"provider_stamp": 1})
        d = md.to_depth(md.book(o, [(99.95, 10), (99.9, 20)], [(100.05, 5)]))
        self.assertEqual((d["bid"], d["ask"], d["bids"][1], d["provider"]), (99.95, 100.05, [99.9, 20], "ANGEL"))
        with self.assertRaises(ValueError):
            md.to_depth(md.book(o, [(99.95, 10)], []))


# ===================================================================================================== store
class StoreTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.st = Store(path=Path(self.tmp.name) / "obs.db")

    def tearDown(self):
        self.tmp.cleanup()

    def test_observations_are_immutable_and_idempotent(self):
        o = q("DHAN", 100, T0)
        a = self.st.record(o)
        b = self.st.record(dict(o, observation_id=None))
        self.assertEqual(a, b)
        with sqlite3.connect(str(self.st.path)) as db:
            with self.assertRaises(sqlite3.DatabaseError):
                db.execute("UPDATE observations SET ltp=1")
            self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone()[0], 1)
        self.assertEqual(self.st.get(a)["ltp"], 100)

    def test_latest_view_is_monotonic(self):
        iid = md.instrument_id("RELIANCE")
        self.st.record(q("DHAN", 100, T0))
        self.st.record(q("DHAN", 99, T0 - 5))                              # an older message arrives late
        self.assertEqual(self.st.latest([iid])[iid][0]["ltp"], 100)
        self.st.publish_latest([q("DHAN", 101, T0 + 1)])
        self.assertEqual(self.st.latest([iid])[iid][0]["ltp"], 101)
        self.st.record(q("ANGEL", 102, T0, exchange_feed_at=T0, sequence=5))
        self.st.record(q("ANGEL", 103, T0 + 1, exchange_feed_at=T0, sequence=4))  # same feed time, older sequence
        self.assertEqual([r["ltp"] for r in self.st.latest([iid], sources=["ANGEL"])[iid]], [102])

    def test_bar_revisions_for_as_of_replay(self):
        b0 = md.bar("DHAN", "RELIANCE", 15, int(T0), 100, 101, 99, 100.5, 1000, known_at=T0 + 1000)
        self.assertEqual(self.st.record_bar(b0), 0)
        self.assertEqual(self.st.record_bar(dict(b0)), 0)                    # identical: no new revision
        b1 = dict(b0, close=100.6, known_at=T0 + 2000)
        self.assertEqual(self.st.record_bar(b1), 1)
        iid = md.instrument_id("RELIANCE")
        self.assertEqual(self.st.bars_asof(iid, 15, "DHAN", T0 + 1500)[0]["close"], 100.5)
        self.assertEqual(self.st.bars_asof(iid, 15, "DHAN", T0 + 2500)[0]["close"], 100.6)

    def test_canonical_projection_never_downgrades_a_broker_candle(self):
        arc = CandleArchive(str(Path(self.tmp.name) / "candles.db"))
        t1, t2, t3 = int(T0), int(T0) + 900, int(T0) + 1800
        row = lambda t, c: [{"t": t, "o": 100, "h": 101, "l": 99, "c": c, "v": 10, "closed": True}]
        arc.archive_closed_candles("RELIANCE", 15, row(t1, 100), source="Yahoo chart OHLC (adjustment basis unverified)")
        arc.archive_closed_candles("RELIANCE", 15, row(t2, 100), source="FYERS")
        bar = lambda t, c: md.bar("DHAN", "RELIANCE", 15, t, 100, 101, 99, c, 10)
        self.assertTrue(self.st.publish(bar(t1, 100.2), arc))               # replaces the unverified Yahoo candle
        self.assertFalse(self.st.publish(bar(t2, 100.2), arc))              # the FYERS candle stays
        self.assertTrue(self.st.publish(bar(t3, 100.2), arc))               # repairs a missing one
        self.assertTrue(self.st.publish(bar(t3, 100.3), arc))               # the same source may correct itself
        self.assertFalse(self.st.publish(dict(bar(t3, 100), complete=False), arc))
        with sqlite3.connect(arc.db_path) as db:
            rows = dict(db.execute("SELECT ts, source FROM candles WHERE symbol='RELIANCE'").fetchall())
        self.assertEqual(rows, {t1: "DHAN", t2: "FYERS", t3: "DHAN"})

    def test_repeated_disagreement_suspends_entries_until_an_agreement(self):
        iid = md.instrument_id("RELIANCE")
        bad = md.compare(q("FYERS", 100, T0), q("DHAN", 101, T0 + 1))
        self.assertIsNone(self.st.record_comparison(bad, at=T0))
        self.assertIsNotNone(self.st.record_comparison(bad, at=T0 + 60))
        self.assertEqual(self.st.suspended(iid)["b_source"], "DHAN")
        good = md.compare(q("FYERS", 100, T0), q("DHAN", 100, T0 + 1))
        self.st.record_comparison(good, at=T0 + 120)
        self.assertIsNone(self.st.suspended(iid))
        summary = self.st.agreement(since=T0 - 1)
        pair = summary["pairs"][0]
        self.assertEqual((pair["matched"], pair["agree"]), (3, 1))
        self.assertIsNone(self.st.record_comparison(bad, at=T0 + 200, track=False))
        self.assertIsNone(self.st.suspended(iid))

    def test_complete_shadow_sessions(self):
        good = md.compare(q("FYERS", 100, T0), q("DHAN", 100, T0 + 1))
        for i in range(60):
            self.st.record_comparison(good, at=T0 - 3600 + i * 360)          # 09:00 -> 14:54 IST
        for i in range(60):
            self.st.record_comparison(good, at=T0 + 86400 + i)               # a one-minute burst: not a session
        self.assertEqual(self.st.shadow_sessions(), {"DHAN": 1})

    def test_prune_keeps_observations_cited_by_fills(self):
        old = time.time() - 40 * 86400
        keep = self.st.record(q("DHAN", 100, old))
        self.st.record(q("DHAN", 101, old + 1))
        self.st.pin(keep, "exit fill")
        self.assertEqual(self.st.prune(keep_days=14), 1)
        self.assertIsNotNone(self.st.get(keep))


# ===================================================================================================== netio
class FakeReply(io.BytesIO):
    def __init__(self, data, headers=None):
        super().__init__(data)
        self.headers = headers or {}

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def http_error(code, body, retry=None):
    hdrs = Message()
    if retry:
        hdrs["Retry-After"] = str(retry)
    return HTTPError("https://api.dhan.co/v2/marketfeed/quote", code, "err", hdrs, io.BytesIO(body))


class Requests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.rt = Path(self.tmp.name)
        self.p = mock.patch.object(netio.quota, "acquire", lambda *a, **k: 0.0)
        self.p.start()

    def tearDown(self):
        self.p.stop()
        self.tmp.cleanup()

    def test_only_market_data_and_login_endpoints(self):
        ok = [("DHAN", "POST", "https://api.dhan.co/v2/marketfeed/quote"), ("DHAN", "POST", "https://api.dhan.co/v2/charts/intraday"),
              ("DHAN", "GET", "https://api.dhan.co/v2/profile"), ("DHAN", "GET", "https://api.dhan.co/v2/RenewToken"),
              ("DHAN", "WSS", "wss://api-feed.dhan.co?version=2&token=t&clientId=c&authType=2"),
              ("ANGEL", "POST", netio.ANGEL_API + "/rest/secure/angelbroking/market/v1/quote/"),
              ("ANGEL", "POST", netio.ANGEL_API + "/rest/auth/angelbroking/user/v1/loginByPassword"),
              ("ANGEL", "GET", "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json")]
        bad = [("DHAN", "POST", "https://api.dhan.co/v2/orders"), ("DHAN", "POST", "https://api.dhan.co/v2/super/orders"),
               ("DHAN", "GET", "https://api.dhan.co/v2/positions"), ("DHAN", "POST", "https://api.dhan.co/v2/ip/setIP"),
               ("ANGEL", "POST", netio.ANGEL_API + "/rest/secure/angelbroking/order/v1/placeOrder"),
               ("ANGEL", "POST", netio.ANGEL_API + "/rest/secure/angelbroking/order/v1/getLtpData"),
               ("DHAN", "GET", "https://api.dhan.co/v2/marketfeed/quote"), ("FYERS", "GET", "https://api-t1.fyers.in/data/quotes")]
        for args in ok:
            self.assertTrue(netio.allowed(*args), args)
        for args in bad:
            self.assertFalse(netio.allowed(*args), args)
        with self.assertRaises(netio.DataError) as err:
            netio.request("DHAN", "POST", "https://api.dhan.co/v2/orders", lane="quote", runtime=self.rt,
                          opener=lambda *a, **k: self.fail("must not connect"))
        self.assertEqual(err.exception.kind, "refused")

    def test_secrets_never_reach_a_message(self):
        jwt = "eyJhbGciOiJIUzUxMiJ9.eyJleHAiOjE3OTk5OTk5OTl9.c2lnbmF0dXJlLXNpZ25hdHVyZQ"
        text = f'access-token: {jwt} "password":"1234" pin=9876 totp=ABCDEF clientcode=X123 my-secret-key leaked'
        out = netio.redact(text, ["my-secret-key"])
        for s in (jwt, "1234", "9876", "ABCDEF", "X123", "my-secret-key"):
            self.assertNotIn(s, out)
        self.assertEqual(netio.redact_url("https://x/y?token=abc"), "https://x/y?[query redacted]")

    def test_error_classes_keep_throttles_apart_from_logins(self):
        c = netio.classify
        self.assertEqual(c("ANGEL", 403, None, "Access denied because of exceeding access rate")[0], "throttled")
        self.assertEqual(c("ANGEL", 403, {"errorcode": "AG8001", "message": "Invalid Token"})[0], "auth_required")
        self.assertEqual(c("ANGEL", 200, {"status": False, "errorcode": "AB1009", "message": "Symbol Not Found"})[0], "mapping")
        self.assertEqual(c("DHAN", 400, {"errorCode": "DH-904"})[0], "throttled")
        self.assertEqual(c("DHAN", 400, {"errorCode": "806"})[0], "not_entitled")
        self.assertEqual(c("DHAN", 401, {"errorCode": "807"})[0], "auth_required")
        self.assertEqual(c("DHAN", 400, {"errorCode": "813"})[0], "mapping")
        self.assertEqual(c("DHAN", 429, None)[0], "throttled")
        self.assertEqual(c("DHAN", 503, None)[0], "server")

    def test_a_throttle_reply_pauses_the_lane(self):
        def opener(*a, **k):
            raise http_error(429, b'{"errorCode":"DH-904","errorMessage":"Too many requests"}', retry=120)
        with self.assertRaises(netio.DataError) as err:
            netio.request("DHAN", "POST", "https://api.dhan.co/v2/marketfeed/quote", lane="quote", body={},
                          runtime=self.rt, opener=opener, secrets=["tok"])
        self.assertEqual((err.exception.kind, err.exception.code, err.exception.retry_after), ("throttled", "DH-904", 120.0))
        self.assertGreater(quota.paused("DHAN", runtime=self.rt), 100)
        self.assertEqual(quota.snapshot("DHAN", runtime=self.rt)["health"]["last_error_kind"], "throttled")

    def test_replies_and_failures(self):
        good = lambda *a, **k: FakeReply(b'{"status":"success","data":{"NSE_EQ":{}}}')
        self.assertEqual(netio.request("DHAN", "POST", "https://api.dhan.co/v2/marketfeed/quote", lane="quote", body={},
                                       runtime=self.rt, opener=good)["status"], "success")
        bad = lambda *a, **k: FakeReply(b'{"status":false,"message":"Invalid Token secret-123","errorcode":"AG8001"}')
        with self.assertRaises(netio.DataError) as err:
            netio.request("ANGEL", "POST", netio.ANGEL_API + "/rest/secure/angelbroking/market/v1/quote/", lane="quote",
                          body={}, runtime=self.rt, opener=bad, secrets=["secret-123"])
        self.assertEqual(err.exception.kind, "auth_required")
        self.assertNotIn("secret-123", str(err.exception))

        def down(*a, **k):
            raise TimeoutError("timed out")
        with self.assertRaises(netio.DataError) as err:
            netio.request("DHAN", "GET", "https://api.dhan.co/v2/profile", lane="auth", runtime=self.rt, opener=down)
        self.assertEqual(err.exception.kind, "network")

    def test_jwt_expiry(self):
        payload = base64.urlsafe_b64encode(json.dumps({"exp": 1799999999}).encode()).decode().rstrip("=")
        self.assertEqual(netio.jwt_expiry(f"x.{payload}.y"), 1799999999)
        self.assertIsNone(netio.jwt_expiry("not-a-jwt"))


# ===================================================================================================== websocket
def server_frame(op, payload, fin=True):
    return wsclient.encode_frame(op, payload, mask=False, fin=fin)


def read_client_frame(conn):
    head = conn.recv(2)
    n = head[1] & 0x7F
    if n == 126:
        n = struct.unpack(">H", conn.recv(2))[0]
    key = conn.recv(4)
    data = b""
    while len(data) < n:
        data += conn.recv(n - len(data))
    return head[0] & 0x0F, bytes(b ^ key[i % 4] for i, b in enumerate(data))


class WebSocketClient(unittest.TestCase):
    def test_handshake_frames_ping_fragments_timeouts_and_close(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)
        port = srv.getsockname()[1]
        log, gate = {}, threading.Event()

        def serve():
            conn, _ = srv.accept()
            req = b""
            while b"\r\n\r\n" not in req:
                req += conn.recv(1024)
            log["headers"] = req.decode()
            key = re.search(r"Sec-WebSocket-Key: (\S+)", req.decode()).group(1)
            conn.sendall(("HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                          f"Sec-WebSocket-Accept: {wsclient.accept_key(key)}\r\n\r\n").encode())
            op, data = read_client_frame(conn)
            conn.sendall(server_frame(op, data))                                     # echo
            conn.sendall(server_frame(wsclient.OP_PING, b"p1"))
            log["pong"] = read_client_frame(conn)
            conn.sendall(server_frame(wsclient.OP_BINARY, b"ab", fin=False) + server_frame(wsclient.OP_CONT, b"cd"))
            whole = server_frame(wsclient.OP_TEXT, b"slow message")
            conn.sendall(whole[:3])
            gate.wait(5)
            conn.sendall(whole[3:])
            conn.sendall(server_frame(wsclient.OP_CLOSE, struct.pack(">H", 1000) + b"bye"))
            time.sleep(0.2)
            conn.close()

        th = threading.Thread(target=serve, daemon=True)
        th.start()
        ws = wsclient.WebSocket(f"ws://127.0.0.1:{port}/feed?x=1", {"x-api-key": "k"}).connect()
        self.assertIn("GET /feed?x=1 HTTP/1.1", log["headers"])
        self.assertIn("x-api-key: k", log["headers"])
        ws.send("hello")
        self.assertEqual(ws.recv(), "hello")
        self.assertEqual(ws.recv(), b"abcd")                                   # ping answered, fragments joined
        self.assertEqual(log["pong"], (wsclient.OP_PONG, b"p1"))
        ws.settimeout(0.3)
        with self.assertRaises(OSError):                                       # half a frame: a timeout, nothing lost
            ws.recv()
        gate.set()
        ws.settimeout(5)
        self.assertEqual(ws.recv(), "slow message")
        with self.assertRaises(wsclient.ConnectionClosed) as err:
            ws.recv()
        self.assertEqual((err.exception.code, err.exception.reason), (1000, "bye"))
        ws.close()
        srv.close()

    def test_bad_handshake_is_refused(self):
        srv = socket.socket()
        srv.bind(("127.0.0.1", 0))
        srv.listen(1)

        def serve():
            conn, _ = srv.accept()
            conn.recv(4096)
            conn.sendall(b"HTTP/1.1 403 Forbidden\r\n\r\n")
            conn.close()
        threading.Thread(target=serve, daemon=True).start()
        with self.assertRaises(wsclient.WebSocketError):
            wsclient.WebSocket(f"ws://127.0.0.1:{srv.getsockname()[1]}/").connect()
        srv.close()


# ===================================================================================================== feeds
def dhan_full(sid=2885, ltp=2450.05, ltt=0, seg=1):
    depth = b"".join(struct.pack("<IIHHff", 100 + i, 75 + i, 2, 1, 2450.0 - 0.05 * i, 2450.1 + 0.05 * i) for i in range(5))
    return struct.pack("<BHBIfHIfIIIIIIffff", 8, 162, seg, sid, ltp, 5, ltt, 2449.0, 1000, 2500, 3000, 0, 0, 0,
                       2430, 2440, 2465, 2425) + depth


def angel_snap(token="2885", ltp_paise=245050, ex_ms=None, ltt=None):
    b = bytearray(379)
    b[0], b[1] = 3, 1
    b[2:2 + len(token)] = token.encode()
    struct.pack_into("<qqq", b, 27, 77, ex_ms or int(T0 * 1000), ltp_paise)
    struct.pack_into("<qqq", b, 51, 10, 245000, 123456)
    struct.pack_into("<dd", b, 75, 5000.0, 6000.0)
    struct.pack_into("<qqqq", b, 91, 243000, 246500, 242500, 244000)
    struct.pack_into("<q", b, 123, ltt or int(T0))
    for i in range(5):
        struct.pack_into("<HqqH", b, 147 + 20 * i, 1, 100 + i, 245000 - 5 * i, 3)          # buy levels
        struct.pack_into("<HqqH", b, 147 + 20 * (i + 5), 0, 200 + i, 245100 + 5 * i, 4)  # sell levels
    struct.pack_into("<qq", b, 347, 269500, 220500)
    return bytes(b)


class FakeDhan:
    def security(self, kind, sym):
        return ("NSE_EQ", "2885", {"id": "2885"}) if sym == "RELIANCE" else ("IDX_I", "13", {"id": "13"})


class FakeAngel:
    def token(self, kind, sym):
        return "2885"


class Feeds(unittest.TestCase):
    def test_dhan_packets_follow_the_sdk_layout(self):
        tick = struct.pack("<BHBIfI", 2, 16, 1, 2885, 2450.5, 1700000000)
        quote_ = struct.pack("<BHBIfHIfIIIffff", 4, 50, 1, 2885, 2450.5, 10, 1700000000, 2445.5, 1234567, 450000,
                             500000, 2430, 2440, 2465, 2425)
        got = feeds.dhan_packets(tick + quote_)                                       # two packets in one message
        self.assertEqual([p["kind"] for p in got], ["ticker", "quote"])
        self.assertEqual((got[0]["segment"], got[0]["security_id"], round(got[0]["ltp"], 2)), ("NSE_EQ", "2885", 2450.5))
        self.assertEqual((got[1]["volume"], got[1]["ltq"]), (1234567, 10))
        full = feeds.dhan_packets(dhan_full())[0]
        self.assertEqual(full["kind"], "full")
        self.assertEqual(full["bids"][0][1], 100)
        self.assertAlmostEqual(full["asks"][4][0], 2450.3, places=2)
        bye = feeds.dhan_packets(struct.pack("<BHBIH", 50, 10, 1, 0, 807))[0]
        self.assertEqual((bye["kind"], bye["reason"]), ("disconnect", 807))
        msgs = feeds.dhan_subscriptions([("NSE_EQ", str(i)) for i in range(250)])
        self.assertEqual([json.loads(m)["InstrumentCount"] for m in msgs], [100, 100, 50])
        self.assertEqual(json.loads(msgs[0])["RequestCode"], 21)

    def test_angel_snap_quote_in_paise_with_buy_flag_1(self):
        p = feeds.angel_packet(angel_snap())
        self.assertEqual((p["token"], p["ltp"], p["sequence"]), ("2885", 2450.5, 77))
        self.assertEqual(p["bids"][0], (2450.0, 100))
        self.assertEqual(p["asks"][0], (2451.0, 200))
        self.assertEqual((p["upper"], p["lower"]), (2695.0, 2205.0))
        sub = json.loads(feeds.angel_subscription(["2885"]))
        self.assertEqual((sub["action"], sub["params"]["mode"], sub["params"]["tokenList"][0]["exchangeType"]), (1, 3, 1))
        self.assertEqual(feeds.epoch_seconds(1764567000123), 1764567000.123)

    def test_dhan_stream_trusts_exchange_times_only_after_the_clock_vote(self):
        got = []
        s = feeds.DhanStream(FakeDhan(), got.append)
        s.want(["NSE:RELIANCE-EQ"])
        for _ in range(5):
            out = s.handle(dhan_full(ltt=int(time.time() + md.IST_SHIFT) - 1))
        self.assertEqual(s.clock.basis, "ist_wallclock")
        self.assertAlmostEqual(out[0]["exchange_trade_at"], time.time() - 1, delta=3)
        self.assertEqual((out[0]["kind"], out[0]["evidence_kind"]), ("book", "QUOTE_BOOK"))
        with self.assertRaises(feeds.Fatal):
            s.handle(struct.pack("<BHBIH", 50, 10, 1, 0, 807))

    def test_angel_stream_observation(self):
        s = feeds.AngelStream(FakeAngel(), lambda o: None)
        s.want(["NSE:RELIANCE-EQ"])
        now = time.time()
        out = s.handle(angel_snap(ex_ms=int(now * 1000), ltt=int(now) - 2))
        self.assertEqual((out[0]["ltp"], out[0]["bids"][0], out[0]["sequence"]), (2450.5, (2450.0, 100), 77))
        self.assertAlmostEqual(out[0]["exchange_feed_at"], now, delta=1)
        self.assertEqual(s.handle("pong"), [])

    def test_stream_subscribes_in_batches_and_recovers_after_reconnect(self):
        sent, got = [], []

        class FakeWS:
            def __init__(self):
                self.msgs = [dhan_full()]

            def settimeout(self, s):
                pass

            def send(self, m):
                sent.append(m)

            def ping(self):
                pass

            def recv(self):
                if self.msgs:
                    return self.msgs.pop(0)
                raise wsclient.ConnectionClosed(1006, "gone")

            def close(self):
                pass

        prov = FakeDhan()
        prov._ensure_token = lambda: None
        prov._token, prov.client_id = "tok", "cid"
        s = feeds.DhanStream(prov, got.append, connect=lambda url, h: FakeWS())
        s.want(["NSE:RELIANCE-EQ"])
        with self.assertRaises(wsclient.ConnectionClosed):
            s._session()
        self.assertEqual(len(sent), 1)
        self.assertEqual(len(got), 1)
        self.assertEqual(s.recovering, set())
        with self.assertRaises(wsclient.ConnectionClosed):              # reconnect: resubscribed, recovered by a message
            s._session()
        self.assertEqual((len(sent), s.connection), (2, 2))


if __name__ == "__main__":
    unittest.main()
