"""No new buys while the market's daily candles are behind. On 30 Nov 2026 the evening candle refresh had failed, only
ICICIBANK had current candles, and the bot bought it as the 'best' of one. Now the stock choice waits until most of
the most-traded stocks are up to date, the System checks show it, and START ALL / BACKFILL CANDLES bring them up to
date. No broker, no network."""
import asyncio
import os
import sqlite3
import sys
import tempfile
import time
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
from india_terminal import __main__ as M                                     # noqa: E402
from india_terminal import fleet as fleetmod                                 # noqa: E402
from india_terminal import live_trading, service, startup                    # noqa: E402
from india_terminal.fleet import Event, Fleet                                # noqa: E402
from india_terminal.ledger import Ledger                                     # noqa: E402
from india_terminal.market import CONFIG, IST                                # noqa: E402

MONDAY = datetime(2026, 11, 30, 11, 0, tzinfo=IST)                             # last close: Friday 27 Nov


def candle_db(path, bars):
    """bars: {symbol: [dates]} -> a candle archive with daily candles stamped 09:15 IST, as FYERS stamps them."""
    with sqlite3.connect(path) as db:
        db.execute("CREATE TABLE candles (symbol TEXT NOT NULL, timeframe INTEGER NOT NULL, ts INTEGER NOT NULL, o REAL NOT NULL,"
                   " h REAL NOT NULL, l REAL NOT NULL, c REAL NOT NULL, v REAL NOT NULL, source TEXT NOT NULL,"
                   " PRIMARY KEY (symbol, timeframe, ts))")
        for sym, days in bars.items():
            for d in days:
                ts = int(datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp())
                db.execute("INSERT INTO candles VALUES (?,1440,?,100,101,99,100,1e6,'FYERS')", (sym, ts))


class Coverage(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.syms = [f"S{i:03d}" for i in range(200)]
        self.patches = [mock.patch.object(service, "RUNTIME", Path(self.tmp.name)),
                        mock.patch.object(service, "universe", lambda: {"symbols": [{"symbol": s} for s in self.syms]}),
                        mock.patch.dict(CONFIG["scanner"], {"min_history_share": 0.8, "depth_sweep": 150})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def cover(self, bars, now=MONDAY):
        candle_db(Path(self.tmp.name) / "candles.db", bars)
        return service.history_coverage(now)

    def test_most_traded_stocks_up_to_the_last_close_allow_new_buys(self):
        fri, thu = datetime(2026, 11, 27).date(), datetime(2026, 11, 26).date()
        bars = {s: [thu, fri] for s in self.syms[:130]}
        bars.update({s: [thu] for s in self.syms[130:140]})                    # behind: the 27 Nov candle is missing
        bars.update({s: [thu] for s in self.syms[150:]})                       # beyond the 150 most-traded: not counted
        cov = self.cover(bars)                                                 # S140-S149: no candles at all
        self.assertEqual((cov["top"], cov["needed"], cov["current"], cov["ok"]), (150, 120, 130, True))
        self.assertEqual((cov["behind"], cov["missing"]), (self.syms[130:140], self.syms[140:150]))
        self.assertEqual(service.history_text(cov), "130 of the 150 most-traded stocks have daily candles up to 27 Nov (needs 120)")

    def test_a_failed_evening_refresh_pauses_new_buys(self):
        thu = datetime(2026, 11, 26).date()
        bars = {s: [thu] for s in self.syms}
        bars["S000"] = [thu, datetime(2026, 11, 27).date()]                    # the 30 Nov morning: one stock current
        cov = self.cover(bars)
        self.assertEqual((cov["current"], cov["ok"]), (1, False))

    def test_todays_unfinished_candle_does_not_count(self):
        thu, mon = datetime(2026, 11, 26).date(), datetime(2026, 11, 30).date()
        cov = self.cover({s: [thu, mon] for s in self.syms})
        self.assertEqual((cov["current"], len(cov["behind"]), cov["ok"]), (0, 150, False))

    def test_no_universe_or_no_archive(self):
        self.syms = []
        cov = service.history_coverage(MONDAY)
        self.assertFalse(cov["ok"])
        self.assertIn("universe", service.history_text(cov))
        self.syms = ["A", "B"]
        cov = service.history_coverage(MONDAY)                               # no candle archive at all
        self.assertEqual((cov["current"], cov["missing"], cov["ok"]), (0, ["A", "B"], False))


OK = {"ok": True, "as_of": "2026-11-27", "top": 150, "needed": 120, "current": 139}
BEHIND = {"ok": False, "as_of": "2026-11-27", "top": 150, "needed": 120, "current": 1}
ROWS = [{"symbol": s, "tier": "POTENTIAL", "reasons": [], "sector": "X", "log_turnover": 22.0, "price": 100.0}
        for s in ("ICICIBANK", "AAA", "BBB")]


class FleetWaits(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [MONDAY.replace(hour=9, minute=39)]
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.fleet = Fleet(self.ledger, broker=None, judge=lambda p: {"verdict": "REJECT"}, clock=lambda: self.now[0])
        self.store = {"watchlist.json": {"pinned": [], "picks": 5}, "backfill.json": {}, "rotation.json": {"stamp": 1.0}}
        self.coverage, self.checks, self.sweeps = BEHIND, [], []

        def coverage(now):
            self.checks.append(now)
            return self.coverage
        self.patches = [
            mock.patch.object(fleetmod.service, "read", lambda name, default=None: self.store.get(name, default)),
            mock.patch.object(fleetmod.service, "write", lambda name, value: self.store.__setitem__(name, value)),
            mock.patch.object(fleetmod.service, "STATE", Path(self.tmp.name)),
            mock.patch.object(fleetmod.service, "scan", lambda: {"rows": ROWS}),
            mock.patch.object(fleetmod.service, "history_coverage", coverage),
            mock.patch.object(fleetmod.observations, "refresh", lambda broker, now, **kw: self.sweeps.append(now)),
            mock.patch.object(self.ledger, "report", lambda: {"positions": [], "fills": [], "cash": 1_000_000.0, "nav": 1_000_000.0})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def rotate(self, **delta):
        self.now[0] = self.now[0] + timedelta(**delta)
        asyncio.run(self.fleet.rotate(None))
        return [r["symbol"] for r in self.fleet.selected]

    def alerts(self):
        with self.ledger.tx() as db:
            return db.execute("SELECT count(*) FROM events WHERE kind='SystemAlert'").fetchone()[0]

    def test_nothing_is_chosen_until_enough_candles_are_current(self):
        self.fleet.selected = [ROWS[0]]                                       # e.g. yesterday's picks in a fleet left running
        self.assertEqual(self.rotate(), [])
        self.assertEqual(self.sweeps, [])                                     # no market sweep: no FYERS data spent
        waiting = self.store["rotation.json"]
        self.assertIn("New buys paused: 1 of the 150 most-traded stocks", waiting["waiting"])
        self.assertEqual((waiting["stamp"], waiting["picks"]), (1.0, 0))      # the last real choice is kept
        self.assertEqual(self.alerts(), 1)
        self.rotate(seconds=60)
        self.assertEqual(len(self.checks), 1)                                 # checked again only every two minutes
        self.rotate(seconds=65)
        self.assertEqual((len(self.checks), self.sweeps, self.alerts()), (2, [], 1))   # one alert an hour
        self.coverage = OK                                                    # the candle backfill caught up
        self.assertEqual(self.rotate(seconds=125), ["ICICIBANK", "AAA", "BBB"])
        self.assertEqual(len(self.sweeps), 1)                                 # at once, not at the next 30-minute slot
        self.assertNotIn("waiting", self.store["rotation.json"])

    def test_an_unreadable_archive_also_waits(self):
        def broken(now):
            raise sqlite3.OperationalError("database is locked")
        with mock.patch.object(fleetmod.service, "history_coverage", broken):
            self.assertEqual(self.rotate(), [])
        self.assertEqual(self.sweeps, [])
        self.assertIn("OperationalError", self.store["rotation.json"]["waiting"])


class RiskVeto(unittest.TestCase):
    """Belt and braces: the risk check itself refuses a new entry while the candle history is behind."""
    def test_history_incomplete_is_an_exclusion(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        ledger = Ledger(Path(tmp.name) / "p.db")
        now = MONDAY

        class Broker:
            def depth(self, ticker):
                return {"bid": 999.9, "ask": 1000.1, "spread": .0002, "depth": 1e7, "lower": 900.0, "upper": 1100.0, "imbalance": 0.}

            def quotes(self, tickers):
                return {t: {"price": 1000.1, "stamp": now.timestamp(), "change": .1} for t in tickers}

            def halted(self):
                return False
        fleet = Fleet(ledger, Broker(), judge=lambda p: {"verdict": "APPROVE"}, clock=lambda: now)
        seen = []
        store = {"controls.json": {"session_date": now.date().isoformat(),
                                   "symbols": {"RELIANCE": {"surveillance": False, "circuit_locked": False}}}}
        proposal = {"symbol": "RELIANCE", "direction": "LONG", "entry": 1000.1, "stop": 990.0, "target": 1030.0,
                    "product": "MIS", "features": {"multiplier": 1.0}, "bar_time": 1}
        with mock.patch.object(ledger, "entry", lambda p, d, market, at: seen.append(market["exclusions"]) or "MARKET_CONTROLS"), \
                mock.patch.object(fleetmod.service, "read", lambda name, default=None: store.get(name, default)), \
                mock.patch.object(fleetmod.observations, "max_correlation", lambda *a: None), \
                mock.patch.object(fleetmod, "short_allowed", lambda s: True), \
                mock.patch.object(fleetmod, "paper_leverage", lambda s: 1.0):
            for history in (None, OK, BEHIND):
                fleet.history = history
                row = {"tier": "LIQUID", "sector": "Energy", "reasons": [], "log_turnover": 22.0}
                asyncio.run(fleet.risk(Event("DebateResult", "RELIANCE", {"proposal": dict(proposal), "row": row,
                                                                          "decision": {"verdict": "APPROVE"}})))
        self.assertEqual(seen, [[], [], ["HISTORY_INCOMPLETE"]])


class CheckRow(unittest.TestCase):
    def row(self, cov, backfill=None):
        store = {"backfill.json": backfill or {}}
        with mock.patch.object(service, "history_coverage", lambda now=None: cov), \
                mock.patch.object(service, "read", lambda name, default=None: store.get(name, default)):
            return startup.candle_history(MONDAY)

    def test_ok_with_the_stocks_fyers_has_no_history_for(self):
        text = self.row({**OK, "missing": ["GROWW", "MEESHO", "SWIGGY", "LENSKART"]})
        self.assertIn("139 of the 150 most-traded stocks have daily candles up to 27 Nov (needs 120)", text)
        self.assertIn("4 have no FYERS daily history (GROWW, MEESHO, SWIGGY, …)", text)

    def test_behind_is_a_warning_that_names_the_button_and_the_running_backfill(self):
        with self.assertRaises(ValueError) as err:
            self.row({**BEHIND, "missing": []}, {"running": True, "done": 40, "total": 1211, "at": time.time()})
        self.assertIn("no new buys until then; BACKFILL CANDLES", str(err.exception))
        self.assertIn("candle backfill running (40 of 1,211 stocks)", str(err.exception))
        with self.assertRaises(ValueError) as err:                            # a stale 'running' flag is not shown
            self.row({**BEHIND, "missing": []}, {"running": True, "done": 40, "total": 1211, "at": time.time() - 3600})
        self.assertNotIn("running", str(err.exception))


class StartAll(unittest.TestCase):
    def start(self, behind=True, token=True, running=False):
        started = []

        def job(**kw):
            if running:
                raise ValueError("The universe refresh is already running")
            started.append(kw)
        exp = time.time() + (3600 if token else -10)
        with mock.patch.object(live_trading, "token_expiry_from_env", lambda: exp), \
                mock.patch.object(M, "daily_history_behind", lambda now: behind), \
                mock.patch.object(M, "universe_job", job):
            return M.backfill_if_behind(MONDAY), started

    def test_start_all_starts_the_candle_backfill_only_when_needed(self):
        self.assertEqual(self.start(), (True, [{"catch_up": True}]))
        self.assertEqual(self.start(behind=False), (False, []))
        self.assertEqual(self.start(token=False), (False, []))                # no FYERS login yet: nothing to fetch with
        self.assertEqual(self.start(running=True), (False, []))               # never stops START ALL

    def test_catch_up_rule_is_the_buying_rule(self):
        for cov, behind in ((BEHIND, True), (OK, False), ({"top": 0, "ok": False}, False)):
            with mock.patch.object(service, "history_coverage", lambda now, c=cov: c):
                self.assertIs(M.daily_history_behind(MONDAY), behind)


class RefreshAlreadyRunning(unittest.TestCase):
    def test_a_backfill_left_running_by_a_restarted_server_is_not_started_twice(self):
        store = {}
        with mock.patch.object(M, "UNIVERSE_WORKER", None), \
                mock.patch.object(service, "read", lambda name, default=None: store.get(name, default)):
            self.assertFalse(M.universe_running())
            store["backfill.json"] = {"running": True, "at": time.time() - 60}
            self.assertTrue(M.universe_running())
            with self.assertRaises(ValueError):
                M.universe_job(catch_up=True)
            store["backfill.json"] = {"running": True, "at": time.time() - 3600}   # its worker died long ago
            self.assertFalse(M.universe_running())
            store["backfill.json"] = {"running": False, "at": time.time()}
            self.assertFalse(M.universe_running())


class CandleBackfillJob(unittest.TestCase):
    """BACKFILL CANDLES / the catch-up: daily candles (what the stock choice ranks) come first, and NSE being
    unreachable does not stop it."""
    def run_job(self, catch_up, build_fails=False, market_hours=False):
        from india_terminal import fyers_limits, providers, universe
        calls = []

        def build():
            calls.append("build")
            if build_fails:
                raise ValueError("No NSE bhavcopy could be loaded")
            return {}
        broker = mock.Mock(realtime=True)
        env = {"AVYAKTA_CATCH_UP": "1"} if catch_up else {}
        with mock.patch.dict(os.environ, env), mock.patch.object(sys, "argv", ["india_terminal", "universe"]), \
                mock.patch.object(fyers_limits, "set_process_priority", lambda p: None), \
                mock.patch.object(fyers_limits, "trading_hours", lambda now=None: market_hours), \
                mock.patch.object(universe, "build", build), \
                mock.patch.object(providers, "build", lambda: (broker, None)), \
                mock.patch.object(providers, "write_status", lambda *a: None), \
                mock.patch.object(universe, "backfill_intraday", lambda b, top: calls.append("15m") or {}), \
                mock.patch.object(universe, "backfill", lambda b, catch_up, limit=None: calls.append(f"daily:{limit or 'all'}") or {"quota_deferred": False}), \
                mock.patch("builtins.print"):
            M.main()
        return calls

    def test_catch_up_does_daily_candles_first_and_survives_an_nse_outage(self):
        self.assertEqual(self.run_job(True), ["build", "daily:all", "15m"])
        self.assertEqual(self.run_job(True, build_fails=True), ["build", "daily:all", "15m"])

    def test_in_market_hours_the_catch_up_only_brings_the_ranked_stocks(self):
        self.assertEqual(self.run_job(True, market_hours=True), ["build", "daily:150"])  # the rest: the evening refresh

    def test_the_full_refresh_still_needs_the_nse_reports(self):
        with self.assertRaises(ValueError):
            self.run_job(False, build_fails=True)


if __name__ == "__main__":
    unittest.main()
