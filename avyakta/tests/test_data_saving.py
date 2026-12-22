"""1 Dec 2026: FYERS refused data requests seven times (more than three refusals in a day can block the data API for the
rest of it). The app now asks FYERS for much less, and never lets a FYERS pause stop the fleet watching its positions:
  * spreads come from each quote's best bid and ask; an order book is read only for the stocks about to be chosen,
    for a breakout's confirmation and before every entry (not for the 150 most-traded at every scan, or every bar);
  * while FYERS pauses its data, the held stocks are checked with fresh Yahoo prices and nothing waits for FYERS;
  * the Desk's 30-second chart is built from Yahoo quotes;
  * daily candles come from NSE's own bhavcopy (one download a session) instead of one FYERS request per stock.
No broker, no network."""
import asyncio
import collections
import json
import sys
import tempfile
import time
import types
import unittest
from datetime import date, datetime, timedelta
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
from india_terminal import chartfeed, exchange, fyers_limits, universe   # noqa: E402
from india_terminal import fleet as fleetmod                              # noqa: E402
from india_terminal.fleet import Event, Fleet                             # noqa: E402
from india_terminal.ledger import Ledger                                  # noqa: E402
from india_terminal.market import IST                                     # noqa: E402

DAY = datetime(2026, 11, 25, tzinfo=IST)          # a Wednesday session
BOOK = {"bid": 99.95, "ask": 100.05, "spread": .001, "depth": 1e7, "imbalance": .1, "lower": 90.0, "upper": 110.0}


class Broker:
    """FYERS-like: quotes carry the best bid and ask. busy=True: every request raises FyersDataBusy, as the shared
    limiter does for the fleet's main loop during a FYERS rate-limit pause."""
    name = "FYERS"

    def __init__(self, clock):
        self.clock, self.busy, self.price = clock, False, 100.0
        self.calls = collections.Counter()

    def _check(self, kind):
        if self.busy:
            raise fyers_limits.FyersDataBusy("paused")
        self.calls[kind] += 1

    def quotes(self, tickers):
        self._check("quotes")
        return {t: {"price": self.price, "stamp": self.clock().timestamp(), "bid": self.price - .05,
                    "ask": self.price + .05} for t in tickers}

    def depth(self, ticker):
        self._check("depth")
        return dict(BOOK)

    def history(self, symbol, tf, days, fresh=False):
        self._check("history")
        last_close = int(self.clock().timestamp() // 900) * 900
        return [{"t": c - 900, "o": 100, "h": 101, "l": 99, "c": 100, "v": 1000, "closed": True}
                for c in range(last_close - 900 * 60, last_close + 1, 900)]

    def halted(self):
        self._check("halted")
        return False


class Yahoo:
    def __init__(self, clock, age=20, price=99.0):
        self.clock, self.age, self.price, self.asked = clock, age, price, []

    def quotes(self, tickers):
        self.asked.append(tuple(tickers))
        return {t: {"price": self.price, "stamp": self.clock().timestamp() - self.age, "change": None, "volume": 5000}
                for t in tickers}


class FleetHarness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [DAY.replace(hour=10, minute=0, second=6)]
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.ledger.control("start", self.now[0])
        self.broker = Broker(lambda: self.now[0])
        self.fleet = Fleet(self.ledger, self.broker, judge=lambda p: {"verdict": "REJECT"}, clock=lambda: self.now[0])
        self.fleet.backup = Yahoo(lambda: self.now[0])
        self.fleet.selected = [{"symbol": s, "tier": "LIQUID", "reasons": [], "sector": "X", "log_turnover": 22.0}
                               for s in ("AAA", "BBB")]
        self.sent = []

        async def capture(event):
            self.sent.append(event)
        self.fleet.bus.send = capture
        self.held, self.store, self.wait = [], {}, 0.0
        self.patches = [mock.patch.object(fleetmod.paperbots, "snapshot", lambda ledger: []),
                        mock.patch.object(fleetmod.service, "read", lambda name, default=None: self.store.get(name, default)),
                        mock.patch.object(fleetmod.fyers_limits, "snapshot",
                                          lambda: {"remaining": 4000, "wait": self.wait}),
                        mock.patch.object(self.ledger, "report", lambda: {"positions": [
                            {"symbol": s, "mark": 100.0, "stop": 95.0, "target": 105.0} for s in self.held],
                            "fills": [], "cash": 1_000_000.0, "nav": 1_000_000.0}),
                        mock.patch.object(self.ledger, "positions", lambda: [      # the position monitor's view
                            {"symbol": s, "mark": 100.0, "stop": 95.0, "target": 105.0} for s in self.held])]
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

    def alerts(self):
        with self.ledger.tx() as db:
            return [json.loads(r[0])["reason"] for r in db.execute("SELECT detail FROM events WHERE kind='SystemAlert'")]


class NewBars(FleetHarness):
    def test_the_quote_gives_the_entry_prices_and_no_book_is_read(self):
        self.poll()
        self.assertEqual(self.broker.calls, {"history": 2, "quotes": 1})
        updates = [e for e in self.sent if e.kind == "MarketUpdate"]
        self.assertEqual(len(updates), 2)
        depth = updates[0].values["depth"]
        self.assertEqual((depth["bid"], depth["ask"]), (99.95, 100.05))
        self.assertAlmostEqual(depth["spread"], .1 / 100.0)

    def test_a_fyers_pause_skips_new_bars_until_it_ends(self):
        self.wait = 61.0
        self.poll()
        self.assertEqual(sum(self.broker.calls.values()), 0)
        self.wait = 0.0
        self.broker.busy = True                                         # a pause that starts during the request
        self.poll()
        self.assertEqual(self.sent, [])
        self.broker.busy = False
        self.poll(self.now[0] + timedelta(seconds=21))                  # asked again 20 s later
        self.assertEqual(len([e for e in self.sent if e.kind == "MarketUpdate"]), 2)


class Breakout(FleetHarness):
    def bars(self, breakout):
        out, t0 = [], int(self.now[0].timestamp()) - 60 * 900
        for i in range(60):
            wide = i < 40
            o = 100.0
            h, l = (o * 1.02, o * .98) if wide else (o * 1.001, o * .999)
            out.append({"t": t0 + i * 900, "o": o, "h": h, "l": l, "c": o, "v": 1000})
        if breakout:
            out[-1] = {**out[-1], "c": 103.0, "h": 103.5}
        return out

    def event(self, breakout, depth=None):
        return Event("MarketUpdate", "AAA", {"bars": self.bars(breakout), "row": {"tier": "LIQUID"},
                                             "depth": depth or {"bid": 99.95, "ask": 100.05, "spread": .001}})

    def test_the_book_is_read_only_for_a_breakout(self):
        asyncio.run(self.fleet.quant(self.event(False)))
        self.assertEqual(self.broker.calls["depth"], 0)
        asyncio.run(self.fleet.quant(self.event(True)))
        self.assertEqual(self.broker.calls["depth"], 1)
        self.assertEqual([(e.kind, e.values["strategy"]) for e in self.sent], [("Signal", "Volatility breakout")])

    def test_a_known_imbalance_or_a_paused_fyers_reads_nothing(self):
        asyncio.run(self.fleet.quant(self.event(True, depth={**BOOK, "imbalance": -.2})))
        self.assertEqual((self.broker.calls["depth"], self.sent), (0, []))   # sellers lead: no long breakout
        self.broker.busy = True
        asyncio.run(self.fleet.quant(self.event(True)))
        self.assertEqual(self.sent, [])                                     # no confirmation: no signal


class PositionsDuringAPause(FleetHarness):
    def setUp(self):
        super().setUp()
        self.fleet.selected = []
        self.held = ["AAA"]

    def bars_sent(self):
        return [e for e in self.sent if e.kind == "Quote"]

    def test_yahoo_prices_check_the_positions_while_fyers_pauses(self):
        self.poll()                                                     # FYERS: the price and the day's band
        self.assertEqual(self.broker.calls, {"quotes": 1, "depth": 1})
        self.broker.busy = True
        self.poll(self.now[0] + timedelta(seconds=20))
        bars = self.bars_sent()
        self.assertEqual(len(bars), 2)
        self.assertEqual(bars[-1].values["quote"]["price"], 99.0)             # Yahoo's price
        self.assertEqual((bars[-1].values["lower"], bars[-1].values["upper"]), (90.0, 110.0))   # the known band
        self.assertEqual(self.fleet.backup.asked, [("NSE:AAA-EQ",)])
        self.assertEqual(len(self.alerts()), 1)
        self.poll(self.now[0] + timedelta(seconds=20))
        self.assertEqual(len(self.alerts()), 1)                         # said once, not every poll

    def test_a_stale_yahoo_price_is_not_used(self):
        self.fleet.backup.age = 200
        self.broker.busy = True
        self.poll()
        self.assertEqual(self.bars_sent(), [])

    def test_without_a_known_band_nse_s_band_from_the_last_sweep_is_used(self):
        self.broker.busy = True
        self.store["controls.json"] = {"session_date": DAY.date().isoformat(),
                                       "symbols": {"AAA": {"lower": 88.0, "upper": 112.0}}}
        self.poll()
        self.assertEqual([(b.values["lower"], b.values["upper"]) for b in self.bars_sent()], [(88.0, 112.0)])
        self.assertNotIn("AAA", self.fleet.bands)                       # the broker's band is read once FYERS resumes

    def test_a_trade_stamped_a_moment_ahead_still_counts(self):
        self.fleet.backup.age = -3                                      # Yahoo's clock a little ahead of the Mac's
        self.broker.busy = True
        self.store["controls.json"] = {"session_date": DAY.date().isoformat(),
                                       "symbols": {"AAA": {"lower": 88.0, "upper": 112.0}}}
        self.poll()
        self.assertEqual([b.values["quote"]["stamp"] for b in self.bars_sent()], [self.now[0].timestamp()])
        self.fleet.backup.age = -60                                     # far ahead: not trusted
        self.poll(self.now[0] + timedelta(seconds=20))
        self.assertEqual(len(self.bars_sent()), 1)

    def test_the_main_loop_never_waits_long_for_fyers(self):
        seen = []

        def probe():
            seen.append(fyers_limits.MAX_WAIT.get())
            return 1
        self.assertEqual(asyncio.run(self.fleet.fast(probe)), 1)
        self.assertEqual(seen, [fleetmod.MAIN_WAIT])
        self.assertIsNone(fyers_limits.MAX_WAIT.get())


class EntryDuringAPause(FleetHarness):
    def test_no_entry_without_the_live_book(self):
        self.broker.busy = True
        proposal = {"symbol": "AAA", "direction": "LONG", "entry": 100.05, "stop": 99.0, "target": 103.0}
        e = Event("DebateResult", "AAA", {"proposal": proposal, "row": {"reasons": []}, "decision": {}})
        asyncio.run(self.fleet.risk(e))
        self.assertEqual([(x.kind, x.values["decision"]) for x in self.sent], [("DecisionAudit", "DATA_PAUSED")])
        self.assertEqual(self.ledger.report()["positions"], [])


class FirstChoiceAfterStartAll(FleetHarness):
    def test_the_checks_sweep_is_used_not_repeated(self):
        sweeps, rows = [], [{"symbol": "AAA", "tier": "LIQUID", "reasons": [], "sector": "X", "log_turnover": 22.0}]
        self.now[0] = DAY.replace(hour=10, minute=31)
        self.store.update({"watchlist.json": {"pinned": [], "picks": 5}, "backfill.json": {},
                           "controls.json": {"session_date": DAY.date().isoformat(), "stamp": time.time() - 60}})
        with mock.patch.object(fleetmod.service, "write", lambda name, value: None), \
                mock.patch.object(fleetmod.service, "STATE", Path(self.tmp.name)), \
                mock.patch.object(fleetmod.service, "scan", lambda: {"rows": rows}), \
                mock.patch.object(fleetmod.service, "history_coverage", lambda now: {"ok": True}), \
                mock.patch.object(fleetmod.observations, "refresh", lambda broker, now, **kw: sweeps.append(now)):
            asyncio.run(self.fleet.rotate(None))
            self.assertEqual((sweeps, [r["symbol"] for r in self.fleet.selected]), ([], ["AAA"]))
            self.store["controls.json"]["stamp"] = time.time() - 600          # older: a new sweep
            self.now[0] = DAY.replace(hour=10, minute=50)
            asyncio.run(self.fleet.rotate(None))
            self.assertEqual(len(sweeps), 1)


class LimiterBusy(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def test_a_pause_raises_busy_without_using_a_request(self):
        fyers_limits.note_rate_limited(self.root)
        self.assertGreater(fyers_limits.snapshot(self.root)["wait"], 55)
        token = fyers_limits.MAX_WAIT.set(15)
        try:
            with self.assertRaises(fyers_limits.FyersDataBusy):
                fyers_limits.acquire_data_api_slot(self.root, priority="normal")
        finally:
            fyers_limits.MAX_WAIT.reset(token)
        self.assertEqual(fyers_limits.snapshot(self.root)["used"], 0)

    def test_no_pause_no_wait(self):
        token = fyers_limits.MAX_WAIT.set(15)
        try:
            fyers_limits.acquire_data_api_slot(self.root, priority="normal")
        finally:
            fyers_limits.MAX_WAIT.reset(token)
        snap = fyers_limits.snapshot(self.root)
        self.assertEqual(snap["used"], 1)
        self.assertLess(snap["wait"], 2.0)

    def test_forty_a_minute_by_default(self):
        with mock.patch.dict("os.environ", {}, clear=False):
            import os
            os.environ.pop("FYERS_DATA_REQ_PER_MINUTE", None)
            self.assertEqual(fyers_limits._limits()["rpm"], 40)


class QuotesKeepBidAsk(unittest.TestCase):
    def test_bid_and_ask_only_when_two_sided(self):
        from india_terminal import broker
        gw = broker.Fyers.__new__(broker.Fyers)
        reply = {"s": "ok", "d": [
            {"n": "NSE:AAA-EQ", "s": "ok", "v": {"lp": 100.0, "tt": "1796000000", "chp": .5, "volume": 10, "bid": 99.95, "ask": 100.05}},
            {"n": "NSE:BBB-EQ", "s": "ok", "v": {"lp": 50.0, "tt": "1796000000", "chp": 5.0, "volume": 10, "bid": 50.0, "ask": 0}}]}
        with mock.patch.object(gw, "call", lambda path, query=None: reply, create=True):
            got = gw.quotes(["NSE:AAA-EQ", "NSE:BBB-EQ"])
        self.assertEqual((got["NSE:AAA-EQ"]["bid"], got["NSE:AAA-EQ"]["ask"]), (99.95, 100.05))
        self.assertNotIn("bid", got["NSE:BBB-EQ"])                         # one-sided (at its upper band)


class ChartFeed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.patches = [mock.patch.object(chartfeed, "DIR_30S", Path(self.tmp.name)),
                        mock.patch.object(chartfeed, "active", lambda now=None: [{"symbol": "AAA", "interval": "30s", "at": now}]),
                        mock.patch.dict(chartfeed._paused, {"until": 0.0})]
        for p in self.patches:
            p.start()
        self.now = DAY.replace(hour=11).timestamp()
        self.fyers = mock.Mock(name="FYERS")
        self.fyers.name = "FYERS"
        self.fyers.quotes = mock.Mock(return_value={"NSE:AAA-EQ": {"price": 101.0, "stamp": self.now, "volume": 900}})

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def test_30_second_bars_come_from_yahoo_without_fyers_requests(self):
        clock = lambda: datetime.fromtimestamp(self.now, IST)                # noqa: E731
        builders = {}
        chartfeed.step(self.fyers, builders, {}, now=self.now, backup=Yahoo(clock, age=10, price=100.5))
        self.fyers.quotes.assert_not_called()
        self.assertEqual(builders["AAA"].bars[-1]["c"], 100.5)
        bars = chartfeed.read30("AAA", now=self.now + 60)
        self.assertEqual(bars[-1]["source"], "30 s bars sampled from Yahoo quotes")   # method and source labelled
        self.assertEqual(bars[-1]["method"], "quote_sampling")

    def test_fyers_only_when_yahoo_is_not_fresh(self):
        clock = lambda: datetime.fromtimestamp(self.now, IST)                # noqa: E731
        builders = {}
        chartfeed.step(self.fyers, builders, {}, now=self.now, backup=Yahoo(clock, age=300))
        self.fyers.quotes.assert_called_once_with(["NSE:AAA-EQ"])
        self.assertEqual(builders["AAA"].bars[-1]["c"], 101.0)
        self.assertEqual(chartfeed.read30("AAA", now=self.now + 60)[-1]["source"], "30 s bars sampled from FYERS quotes")


BHAV = """SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER
AAA, EQ, {d}, 100.00, 101.00, 104.00, 100.50, 103.10, 103.00, 102.40, 150000, 153.60, 900, 80000, 53.33
AAA, BE, {d}, 100.00, 101.00, 104.00, 100.50, 103.10, 103.00, 102.40, 10, 0.01, 1, 10, 100.00
BBB, EQ, {d}, 50.00, 50.00, 50.00, 50.00, 50.00, 50.00, 50.00, 0, 0.00, 0, -, -
CCC, EQ, {d}, 20.00, 20.50, 21.00, 20.00, 20.90, 20.80, 20.60, 4000, 0.82, 50, 1000, 25.00
"""


def bhav(day):
    return BHAV.format(d=day.strftime("%d-%b-%Y"))


class BhavcopyBars(unittest.TestCase):
    def test_official_ohlcv_of_eq_rows(self):
        d = date(2026, 11, 27)
        bars = exchange.parse_bhav_bars(bhav(d), d)
        self.assertEqual(sorted(bars), ["AAA", "CCC"])                     # BBB did not trade
        self.assertEqual({k: bars["AAA"][k] for k in "ohlcv"}, {"o": 101.0, "h": 104.0, "l": 100.5, "c": 103.0, "v": 150000.0})
        self.assertEqual(bars["AAA"]["t"], int(datetime(2026, 11, 27, 9, 15, tzinfo=IST).timestamp()))
        with self.assertRaises(ValueError):
            exchange.parse_bhav_bars(bhav(d), date(2026, 11, 26))


class Archive:
    def __init__(self):
        self.rows = {}

    def archive_closed_candles(self, symbol, tf, candles, source):
        self.rows.setdefault(symbol, []).extend((tf, b["t"], b["c"], source) for b in candles)
        return len(candles)


class NseTopUp(unittest.TestCase):
    SESSIONS = [date(2026, 11, 27), date(2026, 11, 26), date(2026, 11, 25), date(2026, 11, 24), date(2026, 11, 21),
                date(2026, 11, 20)]

    def stamp(self, d):
        return int(datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp())

    def history(self, last, n=1200):
        start = datetime(2023, 5, 8, 9, 15, tzinfo=IST)
        bars = [{"t": int((start + timedelta(days=i)).timestamp()), "c": 1.0} for i in range(n)]
        return [b for b in bars if b["t"] < self.stamp(last)] + [{"t": self.stamp(last), "c": 1.0}]

    def run_topup(self, archive, histories, published):
        fetched = []

        def fetch(url):
            fetched.append(url.rsplit("_", 1)[-1])
            day = datetime.strptime(url.rsplit("_", 1)[-1][:8], "%d%m%Y").date()
            if day not in published:
                raise OSError("404")
            return bhav(day)
        with mock.patch.object(universe, "sessions", lambda n, end=None: self.SESSIONS[:n]), \
                mock.patch("india_terminal.data.candles", lambda sym, iv: histories[sym]):
            out = universe.nse_topup(list(histories), date(2026, 11, 27), fetch=fetch, archive=archive)
        return out, fetched

    def test_missing_sessions_of_complete_histories_come_from_nse(self):
        archive = Archive()
        histories = {"AAA": self.history(date(2026, 11, 25)), "CCC": self.history(date(2026, 11, 26)),
                     "NEW": self.history(date(2026, 11, 25), n=0)[-30:],          # young: left to the broker
                     "OLD": self.history(date(2026, 10, 1)),                       # too far behind: the broker
                     "BBB": self.history(date(2026, 11, 26)),                      # no trades on the 27th: the broker
                     "CUR": self.history(date(2026, 11, 27))}
        out, fetched = self.run_topup(archive, histories, published=set(self.SESSIONS))
        self.assertEqual(fetched, ["26112026.csv", "27112026.csv"])           # one download per missing session
        self.assertEqual(out["added"], {"AAA": 2, "CCC": 1})
        self.assertEqual([(tf, src) for tf, _, _, src in archive.rows["AAA"]], [(1440, "NSE"), (1440, "NSE")])
        self.assertEqual([t for _, t, _, _ in archive.rows["AAA"]], [self.stamp(date(2026, 11, 26)), self.stamp(date(2026, 11, 27))])

    def test_recent_holes_and_shorter_histories_use_only_missing_exchange_bars(self):
        archive = Archive()
        def bar(day):
            return {"t": self.stamp(day), "c": 101.0}
        latest, previous = self.SESSIONS[:2]
        history = [bar(day) for day in reversed(self.SESSIONS[2:])]
        histories = {"AAA": history + [bar(latest)], "CCC": history + [bar(previous)]}
        out, fetched = self.run_topup(archive, histories, published=set(self.SESSIONS))
        self.assertEqual(fetched, ["26112026.csv", "27112026.csv"])
        self.assertEqual(out["added"], {"AAA": 1, "CCC": 1})
        self.assertEqual(archive.rows["AAA"][0][1], self.stamp(previous))
        self.assertEqual(archive.rows["CCC"][0][1], self.stamp(latest))

    def test_a_session_nse_has_not_published_leaves_the_stock_to_the_broker(self):
        archive = Archive()
        out, _ = self.run_topup(archive, {"AAA": self.history(date(2026, 11, 25))}, published={date(2026, 11, 26)})
        self.assertEqual((out["added"], archive.rows), ({}, {}))

    def test_backfill_asks_the_broker_only_for_what_nse_could_not_give(self):
        calls, written = [], {}

        class P:
            name = "FYERS"

            def history(self, sym, tf, days, fresh=False):
                calls.append((sym, tf))
        last = date(2026, 11, 27)
        histories = {"AAA": self.history(date(2026, 11, 26)), "ZZZ": self.history(date(2026, 11, 26))}

        def candles(sym, iv):
            if iv != "1d":
                return []
            return histories[sym] + written.get(sym, [])

        class A(Archive):
            def archive_closed_candles(self, symbol, tf, bars, source):
                written.setdefault(symbol, []).extend(bars)
                return len(bars)
        with mock.patch.object(universe, "members", lambda: ["AAA", "ZZZ"]), \
                mock.patch.object(universe, "sessions", lambda n, end=None: self.SESSIONS[:n]), \
                mock.patch.object(universe, "settings", lambda: {"intraday_top": 0}), \
                mock.patch("india_terminal.candle_archive.CandleArchive", lambda path: A()), \
                mock.patch("india_terminal.data.candles", candles):
            state = universe.backfill(P(), progress=lambda d: None, fetch=lambda url: bhav(last))
        self.assertEqual([c for c in calls if not c[0].startswith("NSE:")], [("ZZZ", 1440)])   # not in NSE's file
        self.assertEqual((state["nse"], state["nse_days"], state["skipped"]), (1, ["2026-11-27"], 1))


class StartupWording(unittest.TestCase):
    def test_pending_books_are_explained(self):
        from india_terminal import startup
        rows = [{"symbol": f"S{i}", "reasons": [], "book_pending": i < 40} for i in range(60)]
        with mock.patch.object(startup.service, "scan", lambda: {"rows": rows}):
            text = startup.tradeable_stocks(DAY.replace(hour=11))
        self.assertTrue(text.startswith("60 of 60 stocks pass every check; the order book's depth is read when"))

    def test_the_rate_limited_warning_fits_the_check_row(self):
        from india_terminal import startup
        snap = {"used": 1323, "cap": 4500, "remaining": 3177, "strikes": 7, "per_minute": 15}
        with mock.patch.object(fyers_limits, "snapshot", lambda: snap):
            with self.assertRaises(ValueError) as err:
                startup.data_allowance(types.SimpleNamespace(name="FYERS"))
        self.assertLessEqual(len(str(err.exception)), 200)
        self.assertIn("Yahoo", str(err.exception))


if __name__ == "__main__":
    unittest.main()
