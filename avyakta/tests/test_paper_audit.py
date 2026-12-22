"""Acceptance tests for the paper-trading audit (AVYAKTA_PAPER_TRADING_AUDIT_AND_UPGRADE_SPEC.json, PAPER-01..10).
Paper only: temporary SQLite ledgers, fake providers, no broker, no network, no orders."""
import asyncio
import csv
import hashlib
import io
import json
import sqlite3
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
from test_fleet_directions import _stub_missing                       # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import execution, paper_context, paper_report, replay, shadow   # noqa: E402
from india_terminal import fleet as fleetmod                          # noqa: E402
from india_terminal.fleet import Event, Fleet                         # noqa: E402
from india_terminal.ledger import Ledger                              # noqa: E402
from india_terminal.market import CONFIG, IST, charges_inr            # noqa: E402

from feature_switches import module_patch                          # noqa: E402
setUpModule, tearDownModule = module_patch()   # the features these tests cover are paused in config since 7 Dec 2026


DAY = datetime(2026, 11, 23, tzinfo=IST)                               # a normal Monday session
T0 = DAY.replace(hour=10, minute=30)
APPROVE = {"verdict": "APPROVE", "conviction": 8}


def market(**kw):
    base = dict(fresh=True, exclusions=[], halted=False, lower=50.0, upper=200.0, sector="Energy", max_correlation=None,
                adv=5e9, multiplier=1.0, short_ok=True, leverage=5.0)
    return {**base, **kw}


def depth(bids, asks, at):
    return {"bids": bids, "asks": asks, "received_at": at.timestamp(), "lower": 50.0, "upper": 200.0}


def book(bids, asks, at):
    return execution.book(depth(bids, asks, at), received_at=at.timestamp())


def short_10(ledger, at=T0, **kw):
    """A paper short of exactly 10 shares at 100 with its stop at 101 (the spec's example)."""
    p = dict(symbol="AAA", direction="SHORT", entry=100.0, stop=101.0, target=97.0, product="MIS",
             expires=(at + timedelta(hours=4)).isoformat(), tier="T", strategy="test", confidence=.7, features={}, bar_time=1, **kw)
    m = market(book=book([(100.0, 10)], [(100.05, 500)], at))
    # The book shows 10 shares at the bid, so the sale fills exactly 10 (the stressed-loss budget allows more).
    with mock.patch.dict(CONFIG["risk"], {"risk_fraction": 20 / CONFIG["risk"]["initial_nav"]}):
        assert ledger.entry(p, APPROVE, m, at) == "APPROVED"
    return ledger.positions()[0]


def long_lot(ledger, at=T0, qty_shown=1000, **kw):
    p = dict(symbol="BBB", direction="LONG", entry=100.0, stop=99.0, target=103.0, product="MIS",
             expires=(at + timedelta(hours=4)).isoformat(), tier="T", strategy="test", confidence=.7, features={}, bar_time=2, **kw)
    m = market(book=book([(99.95, 500)], [(100.0, qty_shown), (100.1, 100000)], at), max_correlation=.1)
    return ledger.entry(p, APPROVE, m, at)


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.dir.name) / "paper.db")
        self.ledger.control("start", T0)

    def tearDown(self):
        self.dir.cleanup()

    def at(self, seconds):
        return T0 + timedelta(seconds=seconds)

    def observe(self, symbol, seconds, price, bid=None, ask=None):
        now = self.at(seconds)
        return self.ledger.observe(symbol, {"price": price, "bid": bid, "ask": ask, "stamp": now.timestamp(), "source": "test"},
                                   now, lower=50.0, upper=200.0)


# ---------------------------------------------------------------------------------------------- PAPER-01
class Isolation(unittest.TestCase):
    class Provider:
        def __init__(self):
            self.calls = []

        def quotes(self, t):
            return {}

        def place_order(self, *a):
            raise AssertionError("an order method was called")

    def test_data_only_view_refuses_order_methods(self):
        view = paper_context.data_only(self.Provider())
        self.assertEqual(view.quotes(["x"]), {})
        for name in ("place_order", "cancel_order", "funds", "anything_else"):
            with self.assertRaises(paper_context.PaperIsolationError):
                getattr(view, name)
        self.assertEqual(paper_context.capabilities(view), set())

    def test_replay_refuses_order_capable_provider_mirror_or_armed_live_trading(self):
        with tempfile.TemporaryDirectory() as d:
            fixture = {"entries": [], "observations": [{"at": T0.isoformat(), "symbol": "AAA", "quote": {"price": 1}}]}
            for kw in ({"provider": self.Provider()}, {"mirror": object()}, {"live_settings": {"armed": True}}):
                with self.assertRaises(paper_context.PaperIsolationError):
                    replay.run_replay(fixture, Path(d) / f"r{len(kw)}.db", **kw)
            # A data-only view passes: no order method is ever reachable.
            replay.run_replay(fixture, Path(d) / "ok.db", provider=paper_context.data_only(self.Provider()))

    def test_the_fleet_only_ever_sees_market_data(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(Path(d) / "p.db")
            captured = {}
            with mock.patch.object(fleetmod, "Fleet", side_effect=lambda l, b: captured.setdefault("broker", b) and (_ for _ in ()).throw(SystemExit)):
                with self.assertRaises(SystemExit):
                    asyncio.run(fleetmod.run(self.Provider(), ledger))
            self.assertIsInstance(captured["broker"], paper_context.DataOnly)

    def test_legacy_import_keeps_every_row_and_never_writes_the_source(self):
        with tempfile.TemporaryDirectory() as d:
            src = Ledger(Path(d) / "src.db")
            src.control("start", T0)
            short_10(src)
            long_lot(src)
            src.observe("BBB", {"price": 103.5, "bid": 103.2, "ask": 103.3, "stamp": T0.timestamp() + 60}, T0 + timedelta(seconds=60), lower=50, upper=200)
            src.exit_fill("BBB", book([(103.2, 100000)], [(103.3, 10)], T0 + timedelta(seconds=61)), T0 + timedelta(seconds=61))
            before = hashlib.sha256((Path(d) / "src.db").read_bytes()).hexdigest()
            out = replay.import_legacy(Path(d) / "src.db", Path(d) / "imported.db")
            self.assertEqual(hashlib.sha256((Path(d) / "src.db").read_bytes()).hexdigest(), before)
            rep = Ledger(Path(d) / "imported.db").report()
            self.assertEqual((out["closed"], out["open"], out["fills"]), (1, 1, 3))
            self.assertEqual({t["run_mode"] for t in rep["trades"]} | {p["run_mode"] for p in rep["positions"]}, {"FORWARD_PAPER"})
            self.assertAlmostEqual(out["realised"], src.report()["realised"], places=2)


# ---------------------------------------------------------------------------------------------- PAPER-02
class ExecutableFills(Base):
    def test_stop_on_ltp_covers_at_the_fresh_ask(self):
        short_10(self.ledger)
        action = self.observe("AAA", 30, 101.0, bid=100.9, ask=101.4)
        self.assertEqual((action["reason"], action["kind"]), ("stop", "market"))
        sim = self.ledger.exit_fill("AAA", book([(100.9, 50)], [(101.4, 10)], self.at(31)), self.at(31))
        self.assertEqual((sim["status"], sim["qty"], sim["price"]), ("FILLED", 10, 101.4))
        t = self.ledger.report()["trades"][0]
        self.assertAlmostEqual(t["gross"], -14.0)
        self.assertAlmostEqual(t["exit_evidence"]["estimated_slippage"], 0.4)
        self.assertEqual((t["reason"], t["evidence"]), ("stop", execution.QUOTE_BOOK))

    def test_four_offered_covers_four_and_six_stay_open(self):
        short_10(self.ledger)
        self.observe("AAA", 30, 101.0, ask=101.4)
        sim = self.ledger.exit_fill("AAA", book([(100.9, 50)], [(101.4, 4)], self.at(31)), self.at(31))
        self.assertEqual((sim["status"], sim["qty"], sim["remaining"]), ("PARTIAL", 4, 6))
        rep = self.ledger.report()
        self.assertEqual((rep["positions"][0]["qty"], rep["positions"][0]["status"]), (6, "PARTIAL"))
        self.assertEqual((rep["trades"][0]["qty"], rep["trades"][0]["status"]), (4, "PARTIAL_EXIT"))
        # The rest covers at the next fresh book; booked fees reconcile per order.
        self.observe("AAA", 50, 101.5, ask=101.6)
        self.ledger.exit_fill("AAA", book([(101.4, 50)], [(101.6, 100)], self.at(51)), self.at(51))
        rep = self.ledger.report()
        self.assertEqual((rep["positions"], [t["qty"] for t in rep["trades"]]), ([], [4, 6]))
        self.assertAlmostEqual(sum(t["charges"] for t in rep["trades"]), sum(f["charges"]["total"] for f in rep["fills"]), places=2)
        self.assertEqual(self.ledger.pre_vetoes("ZZZ", self.at(60)), [])                  # one stopped position, not two

    def test_ltp_without_an_ask_only_marks_and_triggers(self):
        short_10(self.ledger)
        action = self.observe("AAA", 30, 101.0)                                         # no bid / ask in the quote
        self.assertEqual(action["reason"], "stop")
        sim = self.ledger.exit_fill("AAA", None, self.at(31))                           # provider timeout: no book
        self.assertEqual((sim["status"], sim["reason"]), ("NONE", "MISSING_OBSERVATION"))
        p = self.ledger.positions()[0]
        self.assertEqual((p["qty"], p["status"], p["mark"]), (10, "EXIT_PENDING", 101.0))
        self.assertEqual(self.ledger.report()["trades"], [])

    def test_stale_crossed_one_sided_or_pre_trigger_books_never_fill(self):
        short_10(self.ledger)
        self.observe("AAA", 60, 101.0, ask=101.4)
        cases = {"STALE_OBSERVATION": book([(100.9, 9)], [(101.4, 9)], self.at(-30)),
                 "OBSERVATION_BEFORE_ORDER": book([(100.9, 9)], [(101.4, 9)], self.at(59)),
                 "CROSSED_BOOK": book([(101.5, 9)], [(101.4, 9)], self.at(61)),
                 "ONE_SIDED_BOOK": {**book([(100.9, 9)], [(101.4, 9)], self.at(61)), "asks": []}}
        for why, bk in cases.items():
            self.assertEqual(self.ledger.exit_fill("AAA", bk, self.at(62))["reason"], why)
        self.assertEqual(self.ledger.positions()[0]["qty"], 10)

    def test_long_target_needs_the_bid_and_its_size(self):
        self.assertEqual(long_lot(self.ledger), "APPROVED")
        self.assertIsNone(self.observe("BBB", 30, 103.2, bid=102.9, ask=103.0))        # LTP above target, bid below
        self.assertTrue(self.ledger.positions()[0]["target_touched_at"])
        action = self.observe("BBB", 60, 103.2, bid=103.05, ask=103.2)
        self.assertEqual((action["reason"], action["kind"], action["limit"]), ("target", "limit", 103.0))
        qty = self.ledger.positions()[0]["qty"]
        sim = self.ledger.exit_fill("BBB", book([(103.05, 7), (102.9, 10 ** 6)], [(103.2, 9)], self.at(61)), self.at(61))
        self.assertEqual((sim["qty"], sim["price"], sim["remaining"]), (7, 103.05, qty - 7))   # never below the limit

    def test_session_open_gap_is_labelled_apart_from_an_intraday_crossing(self):
        prev = DAY - timedelta(days=3)
        self.ledger = Ledger(Path(self.dir.name) / "gap.db")
        self.ledger.control("start", prev.replace(hour=14))
        p = dict(symbol="BBB", direction="LONG", entry=100.0, stop=99.0, target=103.0, product="CNC", tier="T", strategy="t",
                 confidence=.7, features={}, bar_time=3, expires=(DAY + timedelta(days=5)).isoformat())
        friday = prev.replace(hour=14)
        self.assertEqual(self.ledger.entry(p, APPROVE, market(book=book([(99.9, 9)], [(100.0, 10 ** 6)], friday)), friday), "APPROVED")
        open_ = DAY.replace(hour=9, minute=15, second=5)
        a = self.ledger.observe("BBB", {"price": 97.0, "bid": 96.9, "ask": 97.0, "stamp": open_.timestamp()}, open_, lower=50, upper=200)
        self.assertEqual(a["reason"], "open_gap_stop")

    def test_legacy_rows_keep_their_amounts_and_say_so(self):
        with self.ledger.tx() as db:
            db.execute("INSERT INTO closed(data) VALUES(?)", (json.dumps({"symbol": "OLD", "qty": 10, "entry": 100.0, "exit": 99.0,
                       "net": -12.0, "charges": 2.0, "opened": T0.isoformat(), "closed": T0.isoformat(), "reason": "gap_stop",
                       "product": "MIS", "tier": "T"}),))
        t = self.ledger.report()["trades"][0]
        self.assertEqual((t["evidence"], t["exit"], t["net"]), (execution.LEGACY_PROVENANCE, 99.0, -12.0))
        self.assertNotIn("best_ask", json.dumps(t))


# ---------------------------------------------------------------------------------------------- PAPER-03 / PAPER-04
class FakeBroker:
    name = "FAKE"

    def __init__(self, clock):
        self.clock, self.calls = clock, []

    def quotes(self, tickers):
        self.calls.append(("quotes", time.monotonic()))
        return {t: {"price": 100.2, "bid": 100.15, "ask": 100.2, "stamp": self.clock().timestamp()} for t in tickers}

    def depth(self, ticker):
        self.calls.append(("depth", time.monotonic()))
        return {"bid": 100.15, "ask": 100.2, "spread": .0005, "depth": 1e9, "lower": 50.0, "upper": 200.0,
                "bids": [(100.15, 1000)], "asks": [(100.2, 1000)]}

    def halted(self):
        return False


class Monitoring(Base):
    def test_a_45_second_style_debate_does_not_hold_up_the_position_marks(self):
        short_10(self.ledger)
        now = [self.at(30)]
        broker = FakeBroker(lambda: now[0])
        released = threading.Event()

        def slow_judge(p):                       # stands in for a 45-second debate
            released.wait(5)
            return {"verdict": "REJECT", "conviction": 0}
        f = Fleet(self.ledger, broker, judge=slow_judge, clock=lambda: now[0])
        f.monitoring = f.queue_mode = True
        orig = f.bus.send

        async def only_quotes(e):                # the debate's result is not taken further in this test
            if e.kind == "Quote":
                await orig(e)
        f.bus.send = only_quotes

        async def scenario():
            debate = asyncio.create_task(f.debate(Event("TradeIntent", "CCC", {"proposal": {"symbol": "CCC"}, "lineage": {}})))
            await asyncio.sleep(0.05)
            marks = []
            for i in range(3):                   # the monitor keeps its cadence while the debate is still running
                now[0] = self.at(30 + 25 * i)
                await f.monitor_once()
                marks.append(self.ledger.positions()[0]["mark_at"])
            self.assertFalse(debate.done())
            released.set()
            await debate
            return marks
        with mock.patch.object(fleetmod.paperbots, "snapshot", lambda l: []), \
                mock.patch.object(fleetmod.Fleet, "band", lambda s, sym, px: asyncio.sleep(0, {"lower": 50.0, "upper": 200.0})):
            marks = asyncio.run(scenario())
        self.assertEqual(len(set(marks)), 3)

    def test_stale_candidates_expire_before_analysis_and_before_submit(self):
        f = Fleet(self.ledger, FakeBroker(lambda: self.at(0)), judge=lambda p: APPROVE, clock=lambda: self.at(400))
        f.queue_mode = True
        sent = []

        async def capture(e):
            sent.append(e)
        f.bus.send = capture
        lin = {"bar_start_at": self.at(-1200).timestamp(), "bar_end_at": self.at(-300).timestamp()}
        asyncio.run(f.dispatch(Event("MarketUpdate", "AAA", {"lineage": dict(lin)})))
        asyncio.run(f.analyse_next())
        self.assertEqual(sent, [])                                                    # expired at the analysis stage
        e = Event("DebateResult", "AAA", {"proposal": {"symbol": "AAA", "proposal_id": "p1"}, "row": {}, "lineage": dict(lin),
                                          "decision": APPROVE})
        asyncio.run(f.risk(e))
        self.assertEqual((sent[-1].kind, sent[-1].values["decision"]), ("DecisionAudit", "CANDIDATE_EXPIRED"))

    def test_approval_after_the_mis_cutoff_never_fills(self):
        late = DAY.replace(hour=14, minute=50)
        p = dict(symbol="AAA", direction="LONG", entry=100.0, stop=99.0, target=103.0, product="MIS", tier="T", strategy="t",
                 confidence=.7, features={}, bar_time=9, expires=late.isoformat())
        self.assertIn("SESSION", self.ledger.entry(p, APPROVE, market(book=book([(99.9, 9)], [(100.0, 999)], late)), late))
        self.assertEqual(self.ledger.report()["fills"], [])


class Cutoff(Base):
    def test_no_executable_ask_at_cutoff_leaves_a_visible_unresolved_short(self):
        short_10(self.ledger)
        cut = DAY.replace(hour=15, minute=0, second=10)
        action = self.ledger.observe("AAA", {"price": 105.0, "bid": None, "ask": None, "stamp": cut.timestamp()}, cut, lower=50, upper=200)
        self.assertIn(action["reason"], ("stop", "square_off"))
        upper_circuit = execution.book(depth([(105.0, 9)], [], cut), received_at=cut.timestamp())
        self.ledger.exit_fill("AAA", upper_circuit, cut)
        p = self.ledger.report()["positions"][0]
        self.assertEqual((p["status"], p["qty"], p["margin"] > 0), ("UNRESOLVED_AT_CUTOFF", 10, True))
        self.assertIn("ONE_SIDED_BOOK", p["why_open"])
        # A restart (new ledger object on the same file) retries; the fill happens once, never twice.
        again = Ledger(self.ledger.path)
        later = cut + timedelta(seconds=40)
        again.exit_fill("AAA", book([(104.0, 9)], [(104.5, 100)], later), later)
        self.assertEqual(again.positions(), [])
        with self.assertRaises(sqlite3.IntegrityError):
            with again.tx() as db:
                f = db.execute("SELECT data FROM fills ORDER BY id DESC LIMIT 1").fetchone()[0]
                db.execute("INSERT INTO fills(data) VALUES(?)", (f,))

    def test_after_the_session_an_open_mis_position_is_unresolved_and_retried_next_session(self):
        short_10(self.ledger)
        evening = DAY.replace(hour=15, minute=40)
        self.assertEqual(self.ledger.unresolved_after_close(evening), ["AAA"])
        nxt = (DAY + timedelta(days=2)).replace(hour=9, minute=15, second=5)           # 24 Nov is an NSE holiday
        a = self.ledger.observe("AAA", {"price": 100.0, "bid": 99.9, "ask": 100.05, "stamp": nxt.timestamp()}, nxt, lower=50, upper=200)
        self.assertEqual(a["reason"], "unresolved_recovery")

    def test_pause_blocks_entries_while_positions_stay_monitored(self):
        short_10(self.ledger)
        now = [self.at(30)]
        f = Fleet(self.ledger, FakeBroker(lambda: now[0]), judge=lambda p: APPROVE, clock=lambda: now[0])
        sent = []
        orig = f.bus.send

        async def capture(e):
            sent.append(e.kind)
            if e.kind == "Quote":
                await orig(e)
        f.bus.send = capture
        with mock.patch.object(fleetmod.service, "read", lambda n, d=None: {"paused": True} if n == "entries.json" else d), \
                mock.patch.object(fleetmod.paperbots, "snapshot", lambda l: []), \
                mock.patch.object(fleetmod.Fleet, "band", lambda s, sym, px: asyncio.sleep(0, {"lower": 50.0, "upper": 200.0})):
            asyncio.run(f.monitor_once())
            asyncio.run(f.intent(Event("Signal", "ZZZ", {"strategy": "x", "direction": "LONG", "bars": [{"t": 1}], "row": {}})))
        self.assertIn("Quote", sent)
        self.assertNotIn("TradeIntent", sent)
        self.assertAlmostEqual(self.ledger.positions()[0]["mark"], 100.2)


# ---------------------------------------------------------------------------------------------- PAPER-05 / PAPER-07
class LineageAndSizing(Base):
    def test_every_new_fill_joins_its_order_position_and_proposal(self):
        short_10(self.ledger, proposal_id="prop-1", signal_id="sig-1", run_id="run-1")
        f = self.ledger.report()["fills"][0]
        p = self.ledger.positions()[0]
        self.assertEqual((f["position_id"], f["order_id"], f["proposal_id"], f["signal_id"], f["fill_id"]),
                         (p["position_id"], p["order_id"], "prop-1", "sig-1", p["order_id"] + "-1"))
        self.assertEqual((p["initial_stop"], p["initial_risk_inr"], len(p["config_digest"])), (101.0, 10.0, 12))

    def test_candidate_rows_have_one_terminal_outcome(self):
        ev = lambda kind, d, sym="AAA": {"stamp": T0.isoformat(), "kind": kind, "symbol": sym, "detail": d}
        rows = paper_report.candidates([
            ev("Signal", {"strategy": "EMA 9/21"}),                                               # before lineage
            ev("Signal", {"signal_id": "s1", "strategy": "EMA 9/21"}), ev("TradeIntent", {"signal_id": "s1", "proposal_id": "p1"}),
            ev("DecisionAudit", {"proposal_id": "p1", "decision": "STOP_GUARD,DAILY_CAP", "primary": "STOP_GUARD", "secondary": ["DAILY_CAP"]}),
            ev("Signal", {"signal_id": "s2", "strategy": "Volatility breakout"}),
            ev("CandidateArbitrated", {"signal_id": "s2", "reason": "SAME_BAR_ARBITRATION"})])
        self.assertEqual([(r["outcome"], r["primary"]) for r in rows],
                         [("LEGACY_UNKNOWN", None), ("REJECTED", "STOP_GUARD"), ("SAME_BAR_ARBITRATION", "SAME_BAR_ARBITRATION")])
        self.assertEqual(rows[1]["secondary"], ["DAILY_CAP"])

    def test_leverage_changes_the_margin_not_the_company_size(self):
        out = []
        for lev in (1.0, 5.0):
            with tempfile.TemporaryDirectory() as d:
                led = Ledger(Path(d) / "p.db")
                led.control("start", T0)
                p = dict(symbol="CCC", direction="LONG", entry=100.0, stop=99.0, target=103.0, product="MIS", tier="T", strategy="t",
                         confidence=.7, features={}, bar_time=4, expires=(T0 + timedelta(hours=2)).isoformat())
                led.entry(p, APPROVE, market(leverage=lev, book=book([(99.95, 9)], [(100.0, 10 ** 7)], T0)), T0)
                pos = led.positions()[0]
                out.append((pos["qty"], round(pos["margin"])))
        self.assertEqual(out[0][0], out[1][0])                                               # same shares (notional cap)
        self.assertAlmostEqual(out[0][1] / out[1][1], 5.0, places=2)

    def test_an_entry_never_takes_more_than_the_book_shows(self):
        self.assertEqual(long_lot(self.ledger, qty_shown=40), "APPROVED")                  # 40 at 100.00, then 100.10
        f = self.ledger.report()["fills"][0]
        self.assertGreater(f["qty"], 40)
        self.assertEqual(f["provenance"]["levels_used"][0][:2], [100.0, 40])
        self.assertGreater(self.ledger.positions()[0]["entry"], 100.0)                     # the average of both levels
        thin = Ledger(Path(self.dir.name) / "thin.db")
        thin.control("start", T0)
        p = dict(symbol="DDD", direction="LONG", entry=100.0, stop=99.0, target=103.0, product="MIS", tier="T", strategy="t",
                 confidence=.7, features={}, bar_time=5, expires=(T0 + timedelta(hours=2)).isoformat())
        self.assertIn("NO_LIQUIDITY", thin.entry(p, APPROVE, market(book=book([(99.0, 9)], [(100.5, 9)], T0)), T0))  # beyond the limit


# ---------------------------------------------------------------------------------------------- PAPER-06
class Reporting(unittest.TestCase):
    def test_chronological_drawdown(self):
        self.assertAlmostEqual(execution.drawdown([100, 110, 90, 105])["max_drawdown"], 20 / 110)
        self.assertAlmostEqual(execution.drawdown([100, 110, 90, 105])["max_drawdown"] * 100, 18.18, places=2)

    def test_close_to_close_only_for_daily_rows(self):
        days = [{"day": "d1", "last": 1_010_000}, {"day": "d2", "last": 990_000}, {"day": "d3", "last": 1_000_000}]
        out = paper_report.drawdowns(days, [], [])
        self.assertNotIn("chronological", out)                                           # no minute path is invented
        self.assertAlmostEqual(out["close_to_close"]["max_drawdown"], 20_000 / 1_010_000)

    def trade(self, **kw):
        base = {"symbol": "A", "qty": 10, "entry": 100.0, "exit": 101.0, "gross": 10.0, "charges": 2.0, "net": 8.0, "reason": "target",
                "opened": "2026-11-23T10:00:00+05:30", "closed": "2026-11-23T11:00:00+05:30", "product": "MIS", "tier": "T", "strategy": "EMA 9/21"}
        return {**base, **kw}

    def test_empty_report_has_zero_trades_and_no_win_rate(self):
        c = paper_report.cohorts([])
        self.assertEqual((c["total"]["n"], c["total"]["win_rate"]), (0, None))

    def test_cohorts_add_up_and_filters_keep_their_denominator(self):
        trades = [self.trade(), self.trade(direction="SHORT", net=-5.0, closed="2026-11-24T10:00:00+05:30"),
                  self.trade(closed="2026-11-25T10:00:00+05:30", opened="2026-11-24T10:00:00+05:30", net=20.0)]
        c = paper_report.cohorts(trades)
        self.assertAlmostEqual(sum(v["net"] for v in c["by"]["close_date"].values()), c["total"]["net"])
        self.assertEqual({k: v["n"] for k, v in c["by"]["holding"].items()}, {"overnight": 2, "same_day": 1})
        short = paper_report.cohorts(trades, {"direction": "SHORT"})
        self.assertEqual((short["denominator"]["trades"], short["denominator"]["of_all"], short["total"]["evidence"]),
                         (1, 3, "INSUFFICIENT_EVIDENCE"))

    def test_csv_round_trips_rupees_ist_and_provenance(self):
        rows = [paper_report.trade_view(self.trade(net=1234.56))]
        text = paper_report.to_csv(rows, paper_report.TRADE_COLUMNS)
        back = list(csv.DictReader(io.StringIO(text)))[0]
        self.assertEqual((back["net"], back["closed"], back["evidence"]), ("1234.56", "2026-11-23T11:00:00+05:30", execution.LEGACY_PROVENANCE))


# ---------------------------------------------------------------------------------------------- PAPER-08 / PAPER-10
class ShadowAndReplay(unittest.TestCase):
    def test_bar_proxy_never_uses_the_signal_bar_and_takes_the_stop_first(self):
        bars = [{"t": 0, "o": 100, "h": 110, "l": 90, "c": 100},                          # the signal bar: excluded
                {"t": 900, "o": 100, "h": 104, "l": 98.5, "c": 101}]                        # touches both
        out = execution.bar_path("LONG", 100.0, 99.0, 103.0, bars, 900, 3600)
        self.assertEqual((out["outcome"], out["exit"], out["ambiguous"]), ("stop", 99.0, True))
        gap = execution.bar_path("SHORT", 100.0, 101.0, 97.0, [{"t": 900, "o": 102, "h": 102, "l": 101.5, "c": 101.8}], 900, 3600)
        self.assertEqual((gap["outcome"], gap["exit"]), ("stop", 102))                      # gap fills at the open
        self.assertEqual(execution.bar_path("LONG", 1, 0.5, 2, [], 0, 1)["outcome"], "MISSING_OBSERVATION")

    def test_gates_are_compared_on_the_same_candidates(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(Path(d) / "p.db")
            cdb = sqlite3.connect(Path(d) / "c.db")
            cdb.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT)")
            with led.tx() as db:
                for i, (sym, vetoes) in enumerate([("A", []), ("B", ["DEBATE"]), ("C", ["STOP_GUARD"]), ("D", ["DEBATE", "OPEN_CAP"])]):
                    at = T0 + timedelta(minutes=i)
                    prop = {"symbol": sym, "direction": "LONG", "entry": 100.0, "stop": 99.0, "target": 102.0, "product": "MIS",
                            "expires": (T0 + timedelta(hours=2)).isoformat(), "strategy": "EMA 9/21", "proposal_id": f"p{i}"}
                    led.event(db, at, "TradeIntent", sym, prop)
                    led.event(db, at, "RiskDecision", sym, {"vetoes": vetoes, "proposal_id": f"p{i}"})
                    cdb.execute("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", (sym, 15, int(at.timestamp()) + 900, 100, 102.5, 99.5, 102, 1, "t"))
            cdb.commit()
            out = shadow.evaluate(Path(d) / "p.db", Path(d) / "c.db")
            g = out["gates"]
            self.assertEqual((g["all_decided"]["n"], g["deterministic_gate_passed"]["n"], g["taken"]["n"]), (4, 2, 1))
            self.assertEqual((g["deterministic_passed_llm_approved"]["n"], g["deterministic_passed_llm_rejected"]["n"]), (1, 1))
            self.assertEqual(out["llm_rejected_valid_move_rate"], 1.0)                      # B reached its target
            self.assertEqual(g["all_decided"]["evidence"], "INSUFFICIENT_EVIDENCE")
            self.assertEqual(out["pairing"], {"proposal_id": 4, "nearest_following": 0})

    def test_the_same_fixture_replays_to_the_same_result(self):
        at = T0
        fixture = {"entries": [{"at": at.isoformat(), "decision": APPROVE, "market": {**market(), "book": depth([(99.95, 9)], [(100.0, 10 ** 6)], at)},
                                # 2R: a 1R bracket no longer passes the live net reward/risk gate (1.2, since 2 Dec 2026)
                                "proposal": dict(symbol="EEE", direction="LONG", entry=100.0, stop=99.0, target=102.0, product="MIS",
                                                 tier="T", strategy="t", confidence=.7, features={}, bar_time=7,
                                                 expires=(at + timedelta(hours=2)).isoformat())}],
                   "observations": [{"at": (at + timedelta(seconds=40)).isoformat(), "symbol": "EEE", "lower": 50, "upper": 200,
                                     "quote": {"price": 102.1, "bid": 102.05, "ask": 102.1},
                                     "book": depth([(102.05, 50), (102.0, 10 ** 6)], [(102.1, 9)], at + timedelta(seconds=40))}]}
        with tempfile.TemporaryDirectory() as d:
            a = replay.run_replay(fixture, Path(d) / "a.db")
            b = replay.run_replay(fixture, Path(d) / "b.db")
        strip = lambda r: [(t["qty"], t["entry"], t["exit"], t["reason"], round(t["net"], 2), t["run_mode"]) for t in r["closed"]]
        self.assertEqual(strip(a), strip(b))
        self.assertEqual(strip(a)[0][3:], ("target", strip(a)[0][4], "HISTORICAL_REPLAY"))
        self.assertEqual(a["results"][-1][:2], ("exit", "EEE"))


if __name__ == "__main__":
    unittest.main()
