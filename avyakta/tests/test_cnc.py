"""CNC holding rule and adaptive target (AVYAKTA_CNC_HOLD_AND_TARGET_DESIGN.md): the acceptance table, the worked
example, the gate vetoes, the ledger's automatic revision and trailing stop, the research engine and the fleet hook.
Paper only: no broker, no network."""
import asyncio
import json
import math
import sqlite3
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
from india_terminal import cnc, cnc_research, cnc_target, execution  # noqa: E402
from india_terminal import fleet as fleetmod                        # noqa: E402
from india_terminal.fleet import Fleet                              # noqa: E402
from india_terminal.ledger import Ledger                            # noqa: E402
from india_terminal.market import CONFIG, IST                       # noqa: E402

from feature_switches import module_patch                          # noqa: E402
setUpModule, tearDownModule = module_patch()   # the features these tests cover are paused in config since 7 Dec 2026


FRI = datetime(2026, 11, 20, 10, 30, tzinfo=IST)                    # Friday
MON = datetime(2026, 11, 23, 10, 30, tzinfo=IST)                    # next trading Monday
WED = MON + timedelta(days=2)                                       # Tue 24 Nov 2026 is an NSE holiday
APPROVE = {"verdict": "APPROVE", "conviction": 8}


def book(bids, asks, at, lower=50.0, upper=200.0):
    return execution.book({"bids": bids, "asks": asks, "received_at": at.timestamp(), "lower": lower, "upper": upper},
                          received_at=at.timestamp())


def market(at, **kw):
    base = dict(fresh=True, exclusions=[], halted=False, lower=50.0, upper=200.0, sector="Energy", max_correlation=None,
                adv=5e9, multiplier=1.0, short_ok=True, leverage=1.0, book=book([(99.95, 5000)], [(100.0, 5000)], at))
    return {**base, **kw}


def buy_cnc(ledger, at, symbol="BBB", **kw):
    p = dict(symbol=symbol, direction="LONG", entry=100.0, stop=98.0, target=104.0, product="CNC",
             expires=(at + timedelta(days=7)).isoformat(), tier="TREND", strategy="EMA 9/21", confidence=.7, features={},
             bar_time=1, **kw)
    assert ledger.entry(p, APPROVE, market(at), at) == "APPROVED"
    return ledger.positions()[0]


def observe(ledger, at, price, bid=None, ask=None, symbol="BBB"):
    return ledger.observe(symbol, {"price": price, "bid": bid, "ask": ask, "stamp": at.timestamp(), "source": "test"},
                          at, lower=50.0, upper=200.0)


def kinds(ledger, kind):
    with ledger.tx() as db:
        return [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind=?", (kind,))]


class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.dir.name) / "paper.db")
        self.ledger.control("start", FRI - timedelta(days=1))

    def tearDown(self):
        self.dir.cleanup()


# ===================================================================================================== calendar, lots
class HoldingRule(unittest.TestCase):
    def test_release_needs_a_later_nse_trading_date(self):
        self.assertEqual(cnc.next_trading_date(FRI.date()).isoformat(), "2026-11-23")          # weekend skipped
        self.assertEqual(cnc.trading_date(FRI.replace(hour=15, minute=29)), FRI.date())
        self.assertEqual(cnc.next_trading_date(MON.date()).isoformat(), "2026-11-25")          # 24 Nov is a holiday
        with mock.patch.dict(CONFIG["calendar"], {"holidays": CONFIG["calendar"]["holidays"] + ["2026-11-23"]}):
            self.assertEqual(cnc.next_trading_date(FRI.date()).isoformat(), "2026-11-25")      # Monday holiday too
        # a special (Muhurat) session is its own trading date
        self.assertTrue(cnc.is_trading_date("2026-11-08"))
        self.assertEqual(cnc.next_trading_date("2026-11-06").isoformat(), "2026-11-08")

    def test_release_policies_and_settlement_holidays(self):
        nxt = {**cnc.DEFAULTS, "release": "next_session"}
        settled = {**cnc.DEFAULTS, "release": "settled"}
        self.assertEqual(cnc.release_date(FRI.date(), "X", nxt).isoformat(), "2026-11-23")
        self.assertEqual(cnc.release_date(FRI.date(), "X", settled).isoformat(), "2026-11-25")
        held = {**settled, "settlement_holidays": ["2026-11-23"]}
        self.assertEqual(cnc.release_date(FRI.date(), "X", held).isoformat(), "2026-11-26")
        t2t = {**nxt, "delivery_required": ["X"]}                    # e.g. a trade-to-trade stock
        self.assertEqual(cnc.release_date(FRI.date(), "X", t2t).isoformat(), "2026-11-25")

    def test_friday_100_and_monday_40(self):
        p = {"symbol": "X", "product": "CNC", "direction": "LONG", "qty": 140,
             "lots": [cnc.new_lot("F-1", 100, FRI), cnc.new_lot("M-1", 40, MON)]}
        st = cnc.sellable(p, MON.replace(hour=11))
        self.assertEqual((st["sellable"], st["locked"], st["release_date"], st["reason"]), (100, 40, "2026-11-25", None))
        taken = cnc.consume(p, 60, MON.replace(hour=11))
        self.assertEqual(taken, [{"lot_id": "F-1", "qty": 60}])
        with self.assertRaises(ValueError):                           # never from the locked Monday lot
            cnc.consume({**p, "qty": 80}, 41, MON.replace(hour=11))
        self.assertEqual(cnc.sellable({**p, "qty": 80}, WED)["sellable"], 80)
        mis = {"symbol": "X", "product": "MIS", "direction": "LONG", "qty": 10}
        self.assertEqual(cnc.sellable(mis, MON)["sellable"], 10)
        old = {"symbol": "X", "product": "CNC", "direction": "LONG", "qty": 10, "opened": MON.isoformat()}
        self.assertEqual(cnc.sellable(old, MON.replace(hour=14))["locked"], 10)    # reconstructed lot, still locked
        self.assertIn("sellable from 25 Nov 2026", cnc.lock_text(cnc.sellable(old, MON.replace(hour=14))))


# ===================================================================================================== ledger paths
class PurchaseDay(Base):
    def test_stop_breach_is_deferred_and_sells_next_session_even_after_a_recovery(self):
        buy_cnc(self.ledger, FRI)
        self.assertEqual(self.ledger.positions()[0]["lots"][0]["trade_date"], "2026-11-20")
        a = observe(self.ledger, FRI + timedelta(minutes=30), 97.5, bid=97.45, ask=97.5)
        self.assertEqual((a["reason"], a["deferred"], a["deferred_until"]), ("deferred_stop", True, "2026-11-23"))
        for _ in range(3):                                            # retries do not sell and log the lock once
            sim = self.ledger.exit_fill("BBB", book([(97.45, 500)], [(97.5, 500)], FRI + timedelta(minutes=31)),
                                        FRI + timedelta(minutes=31))
            self.assertEqual((sim["status"], sim["reason"]), ("NONE", cnc.LOCK_REASON))
        self.assertEqual(len(kinds(self.ledger, "ExitLocked")), 1)
        self.assertEqual(self.ledger.positions()[0]["qty"], self.ledger.positions()[0]["initial_qty"])
        view = self.ledger.report()["positions"][0]
        self.assertTrue(view["deferred_exit"])
        self.assertIn("deferred", view["why_open"])
        # Monday: the price recovered overnight, the deferred protective exit still has precedence
        a = observe(self.ledger, MON - timedelta(minutes=60), 99.0, bid=98.95, ask=99.0)
        self.assertEqual(a["reason"], "deferred_stop")
        at = MON - timedelta(minutes=59)
        sim = self.ledger.exit_fill("BBB", book([(96.0, 5000)], [(96.05, 5000)], at), at)   # opening book after a gap
        self.assertEqual((sim["status"], sim["price"]), ("FILLED", 96.0))
        t = self.ledger.report()["trades"][0]
        self.assertEqual(t["reason"], "deferred_stop")
        self.assertGreater(t["excess_loss"], 0)                       # loss beyond the planned stressed loss, reported
        self.assertEqual(t["lots_sold"][0]["qty"], t["qty"])

    def test_target_touch_on_purchase_day_is_only_observed(self):
        buy_cnc(self.ledger, FRI)
        self.assertIsNone(observe(self.ledger, FRI + timedelta(minutes=30), 104.2, bid=104.1, ask=104.2))
        self.assertEqual(kinds(self.ledger, "TriggerObserved")[0]["state"], "TARGET_TOUCH_LOCKED")
        self.assertIsNone(self.ledger.positions()[0].get("pending_exit"))
        # Monday below the target: no fictional profit from Friday's touch
        self.assertIsNone(observe(self.ledger, MON, 103.0, bid=102.95, ask=103.0))
        a = observe(self.ledger, MON + timedelta(minutes=5), 104.1, bid=104.05, ask=104.1)
        self.assertEqual(a["reason"], "target")

    def test_manual_close_and_legacy_bar_exit_never_sell_todays_lot(self):
        buy_cnc(self.ledger, FRI)
        at = FRI + timedelta(minutes=10)
        with self.assertRaises(ValueError) as err:
            self.ledger.close_with_book("BBB", book([(99.9, 500)], [(100.0, 500)], at), at)
        self.assertIn("sellable from 23 Nov 2026", str(err.exception))
        with self.assertRaises(ValueError):
            self.ledger.close_now("BBB", 99.9, at)
        self.ledger.quote("BBB", {"t": int(at.timestamp()) + 900, "o": 99, "h": 99.5, "l": 97.0, "c": 97.5}, at,
                          lower=50.0, upper=200.0)
        self.assertEqual(len(self.ledger.positions()), 1)
        self.assertEqual(kinds(self.ledger, "ExitLocked")[0]["path"], "bar")
        self.assertEqual(kinds(self.ledger, "ManualCloseLocked")[0]["locked"], self.ledger.positions()[0]["qty"])

    def test_mis_keeps_its_own_rules(self):
        p = dict(symbol="MMM", direction="LONG", entry=100.0, stop=99.0, target=103.0, product="MIS",
                 expires=(FRI + timedelta(hours=4)).isoformat(), tier="T", strategy="t", confidence=.7, features={}, bar_time=2)
        self.assertEqual(self.ledger.entry(p, APPROVE, market(FRI), FRI), "APPROVED")
        observe(self.ledger, FRI + timedelta(minutes=5), 98.9, bid=98.85, ask=98.9, symbol="MMM")
        at = FRI + timedelta(minutes=6)
        sim = self.ledger.exit_fill("MMM", book([(98.85, 50000)], [(98.9, 500)], at), at)
        self.assertEqual(sim["status"], "FILLED")

    def test_eligible_day_partial_fills_stay_within_the_lots(self):
        buy_cnc(self.ledger, FRI)
        qty = self.ledger.positions()[0]["qty"]
        observe(self.ledger, MON, 97.5, bid=97.45, ask=97.5)
        sim = self.ledger.exit_fill("BBB", book([(97.45, 10)], [(97.5, 500)], MON + timedelta(seconds=1)), MON + timedelta(seconds=1))
        self.assertEqual((sim["status"], sim["qty"]), ("PARTIAL", 10))
        p = self.ledger.positions()[0]
        self.assertEqual((p["qty"], p["lots"][0]["left"]), (qty - 10, qty - 10))
        self.ledger.exit_fill("BBB", book([(97.4, 100000)], [(97.5, 500)], MON + timedelta(seconds=30)), MON + timedelta(seconds=30))
        self.assertEqual(self.ledger.positions(), [])
        self.assertEqual(sum(t["qty"] for t in self.ledger.report()["trades"]), qty)


class FleetLock(Base):
    def test_fleet_skips_locked_exits_and_explains_manual_closes(self):
        buy_cnc(self.ledger, FRI)
        observe(self.ledger, FRI + timedelta(minutes=30), 97.5, bid=97.45, ask=97.5)
        broker = mock.Mock()
        f = Fleet(self.ledger, broker, judge=lambda p: APPROVE, clock=lambda: FRI + timedelta(minutes=40))
        with mock.patch.object(f, "try_exit", side_effect=AssertionError("must not try a locked exit")):
            asyncio.run(f.cutoff_exits(FRI + timedelta(minutes=40), self.ledger.positions()))
        sim = asyncio.run(f.try_exit("BBB", FRI + timedelta(minutes=41)))
        self.assertEqual(sim["reason"], cnc.LOCK_REASON)
        msg = asyncio.run(fleetmod.manual_close(f, {"payload": {"symbol": "BBB"}, "actor": "admin"}))
        self.assertTrue(msg.startswith("Not closed"))
        broker.depth.assert_not_called()                               # no book is read for a locked close


# ===================================================================================================== adaptive target
def synthetic(now, sessions=21, last_volume=1500, rise=0.2133, sign=1):
    """21 prior flat sessions (TR 1.2 every bar) and today's steady rise to 103.70 at 13:00 IST: ATR exactly 1.2,
    efficiency 1, close above VWAP and above the close ten bars back, relative volume 1.5 at the 12:45 slot."""
    bars, day = [], now.date()
    d = day
    days = []
    while len(days) < sessions:
        d -= timedelta(days=1)
        if cnc.is_trading_date(d):
            days.append(d)
    start = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST)
    n = int((now - start).total_seconds() // 900)
    last = 103.70 if sign > 0 else 96.30
    base = round(last - sign * rise * (n - 1), 4)                # flat at today's first close: every true range is 1.2
    for d in sorted(days):
        start = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        for i in range(25):
            c = base
            bars.append({"t": int((start + timedelta(minutes=15 * i)).timestamp()), "o": c, "h": c + .6, "l": c - .6, "c": c, "v": 1000.0})
    start = datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST)
    n = int((now - start).total_seconds() // 900)
    for i in range(n):
        c = round(last - sign * rise * (n - 1 - i), 4)
        bars.append({"t": int((start + timedelta(minutes=15 * i)).timestamp()), "o": c - sign * rise / 2, "h": c + .6, "l": c - .6, "c": c,
                     "v": float(last_volume if i == n - 1 else 1000)})
    return bars


def flat_bench(bars):
    return [{"t": b["t"], "c": 100.0} for b in bars]


def study(verdict="ADOPT_CANDIDATE", n=1000, hits=800):
    pol = {"verdict": verdict, "holdout": {"n": 400, "mean_delta_bps": 7.0, "ci90": [2.0, 13.0]}, "deflated_sharpe": .99}
    prof = {"live_edge": {"n": n, "hits": hits}, "policies": {"adaptive_extension": pol, "chandelier_trail_capped": pol}}
    return {**prof, "intraday": prof}


class AdaptiveTarget(unittest.TestCase):
    def setUp(self):
        self.now = MON.replace(hour=13, minute=0, second=2)
        self.bars = synthetic(self.now)
        self.p = {"symbol": "SYN", "product": "CNC", "direction": "LONG", "qty": 100, "entry": 100.0, "stop": 98.0,
                  "target": 104.0, "initial_stop": 98.0, "initial_target": 104.0, "mark": 103.7, "status": "OPEN",
                  "opened": FRI.isoformat(), "expires": (WED + timedelta(days=3)).isoformat(), "position_id": "P1",
                  "lots": [cnc.new_lot("P1-E-1", 100, FRI)], "revision_version": 0}
        self.bk = {**book([(103.70, 1000)], [(103.75, 1000)], self.now, 80.0, 120.0)}

    def decide(self, policy="extension", p=None, bk="default", **kw):
        cfg = {"mode": "shadow", "policy": policy, **kw.pop("cfg", {})}
        return cnc_target.decide(p or self.p, self.now, kw.pop("bars", self.bars), self.bk if bk == "default" else bk,
                                 bench=kw.pop("bench", flat_bench(self.bars)), study=kw.pop("study", study()), cfg=cfg, **kw)

    def test_the_worked_example(self):
        self.assertAlmostEqual(cnc_target.brackets.wilder_atr(self.bars, 14), 1.2, places=6)
        rec = self.decide()
        self.assertEqual(rec["action"], "extend", rec["gates"])
        self.assertEqual((rec["proposal"]["target"], rec["proposal"]["stop"]), (104.90, 102.50))
        self.assertEqual(sorted(g for g in rec["gates"]["independent_families"]["value"]), ["relative_strength", "trend"])
        e = rec["economics"]
        self.assertTrue(0 < e["break_even"] < 1)
        self.assertGreater(e["p_empirical_lower"], e["break_even"])

    def test_bounded_trail_moves_the_target_to_its_ceiling(self):
        rec = self.decide("bounded_trail")
        self.assertEqual(rec["action"], "extend")
        self.assertEqual((rec["proposal"]["target"], rec["proposal"]["stop"], rec["proposal"]["trail_k"]), (108.0, 102.5, 2.5))

    def test_no_edge_keeps_the_target_but_records_the_design_rule(self):
        rec = self.decide(study={})
        self.assertEqual(rec["action"], "hold")
        self.assertTrue(rec["design_rule"])
        self.assertFalse(rec["edge_rule"])
        rec = self.decide(study=study(verdict="INSUFFICIENT_EVIDENCE"))
        self.assertEqual(rec["action"], "hold")

    def test_vetoes(self):
        cases = {
            "opposing SELL": dict(lab=[{"strategy": "Donchian breakout", "side": "SELL", "bar_end": self.bars[-1]["t"] + 900}]),
            "one family only": dict(bench=[]),
            "stale book": dict(bk={**self.bk, "received_at": self.now.timestamp() - 60}),
            "thin book": dict(bk={**self.bk, "bids": [(103.70, 20)]}),
            "observation gap": dict(continuous=False),
            "wide spread": dict(bk={**self.bk, "asks": [(104.0, 1000)]}),
            "weak volume": dict(bars=synthetic(self.now, last_volume=1000)),
            "too few comparable sessions": dict(bars=synthetic(self.now, sessions=12)),
        }
        for why, kw in cases.items():
            with self.subTest(why):
                self.assertNotEqual(self.decide(**kw)["action"], "extend")

    def test_exits_first_purchase_day_and_caps(self):
        self.assertEqual(self.decide(p={**self.p, "pending_exit": {"reason": "stop"}, "status": "EXIT_PENDING"})["action"], "exit_first")
        self.assertEqual(self.decide(bk={**self.bk, "bids": [(104.05, 1000)], "asks": [(104.1, 1000)]})["action"], "exit_first")
        bought_today = {**self.p, "opened": self.now.isoformat(), "lots": [cnc.new_lot("L", 100, self.now - timedelta(hours=2))]}
        self.assertEqual(self.decide(p=bought_today)["action"], "evidence_only")
        two = {**self.p, "target_revisions": [{"at": FRI.isoformat()}, {"at": FRI.isoformat()}]}
        self.assertEqual(self.decide(p=two)["reason"], "revision cap reached")
        consumed = {**self.p, "consumed_signals": [c["id"] for c in cnc_target.family_calls("SYN", self.bars, flat_bench(self.bars))]}
        self.assertNotEqual(self.decide(p=consumed)["action"], "extend")       # the same calls cannot be reused

    def test_maths(self):
        self.assertAlmostEqual(cnc_target.first_passage(100, 98, 104, 0.0, 0.01), 2 / 6)
        self.assertGreater(cnc_target.first_passage(100, 98, 104, 0.001, 0.01), 2 / 6)
        lo, hi = cnc_target.wilson(80, 100, 1.96)
        self.assertAlmostEqual(lo, 0.7111, places=3)
        self.assertAlmostEqual(cnc_target.efficiency([1, 2, 1, 2, 1, 2, 1, 2, 1, 2, 3], 10), 0.2)
        self.assertAlmostEqual(cnc_target.efficiency(list(range(20, 9, -1)), 10), -1.0)
        daily = [{"o": 100, "c": 100}] * 5 + [{"o": 50, "c": 50}] + [{"o": 99 if i % 2 else 101, "c": 100} for i in range(60)]
        self.assertAlmostEqual(cnc_target.overnight_gap_stress(daily), 0.01)    # the 50 % split artefact ignored
        self.assertEqual(cnc_target.family_of("EMA 9/21"), "trend")


class Intraday(unittest.TestCase):
    """Intraday (MIS) positions: the same gates, mirrored for shorts; intraday_mode off / shadow / active."""

    def setUp(self):
        self.now = MON.replace(hour=13, minute=0, second=2)
        self.sq = MON.replace(hour=15, minute=0)

    def test_modes(self):
        cfg = {**cnc_target.DEFAULTS, "mode": "active", "intraday_mode": "shadow"}
        self.assertEqual(cnc_target.mode_for({"product": "CNC", "direction": "LONG"}, cfg), "active")
        self.assertEqual(cnc_target.mode_for({"product": "MIS", "direction": "SHORT"}, cfg), "shadow")
        self.assertEqual(cnc_target.mode_for({"product": "CNC", "direction": "SHORT"}, cfg), "off")
        with mock.patch.dict(CONFIG, {"cnc": {"adaptive_target": {"intraday_mode": "active"}}}):
            self.assertEqual(cnc_target.settings()["intraday_mode"], "active")              # owner, 2 Dec 2026
        with mock.patch.dict(CONFIG, {"cnc": {"adaptive_target": {"intraday_mode": "always"}}}):
            self.assertEqual(cnc_target.settings()["intraday_mode"], "shadow")              # anything unknown: shadow

    def test_intraday_long_uses_the_intraday_study_and_no_gap_stress(self):
        bars = synthetic(self.now)
        p = {"symbol": "SYN", "product": "MIS", "direction": "LONG", "qty": 100, "entry": 100.0, "stop": 98.0,
             "target": 104.0, "initial_stop": 98.0, "initial_target": 104.0, "mark": 103.7, "status": "OPEN",
             "opened": MON.replace(hour=9, minute=30).isoformat(), "expires": self.sq.isoformat(), "position_id": "M1"}
        bk = book([(103.70, 1000)], [(103.75, 1000)], self.now, 80.0, 120.0)
        rec = cnc_target.decide(p, self.now, bars, bk, bench=flat_bench(bars), study=study(),
                                cfg={"policy": "extension", "intraday_mode": "shadow"},
                                daily=[{"o": 50, "c": 100}] * 40)
        self.assertEqual((rec["action"], rec["mode"], rec["product"]), ("extend", "shadow", "MIS"), rec["gates"])
        self.assertEqual((rec["proposal"]["target"], rec["proposal"]["stop"]), (104.90, 102.50))
        self.assertEqual(rec["economics"]["study_policy"]["profile"], "intraday")
        self.assertIsNone(rec["economics"]["gap_stress"] or None)                           # no overnight risk intraday
        late = cnc_target.decide(p, self.sq - timedelta(minutes=30), bars, bk, bench=flat_bench(bars), study=study(),
                                 cfg={"policy": "extension"})
        self.assertNotEqual(late["action"], "extend")                                       # too close to square-off

    def test_intraday_short_mirrors_every_rule(self):
        bars = synthetic(self.now, sign=-1)
        p = {"symbol": "SYN", "product": "MIS", "direction": "SHORT", "qty": 100, "entry": 100.0, "stop": 102.0,
             "target": 96.0, "initial_stop": 102.0, "initial_target": 96.0, "mark": 96.3, "status": "OPEN",
             "opened": MON.replace(hour=9, minute=30).isoformat(), "expires": self.sq.isoformat(), "position_id": "S1"}
        bk = book([(96.25, 1000)], [(96.30, 1000)], self.now, 80.0, 120.0)
        rec = cnc_target.decide(p, self.now, bars, bk, bench=flat_bench(bars), study=study(), cfg={"policy": "extension"})
        self.assertTrue(rec["design_rule"], rec["gates"])
        self.assertEqual(sorted(rec["gates"]["independent_families"]["value"]), ["relative_strength", "trend"])
        self.assertEqual((rec["proposal"]["target"], rec["proposal"]["stop"]), (95.10, 97.50))
        self.assertIsNone(rec["gates"]["statistical_edge"]["ok"])                         # no short-side study
        self.assertEqual(rec["action"], "hold")
        self.assertTrue(cnc_target.near({**p, "mark": 96.3}))
        self.assertFalse(cnc_target.near({**p, "mark": 99.0}))
        covered = cnc_target.decide(p, self.now, bars, book([(95.90, 1000)], [(95.95, 1000)], self.now, 80.0, 120.0),
                                    bench=flat_bench(bars), study=study(), cfg={"policy": "extension"})
        self.assertEqual(covered["action"], "exit_first")                                 # the ask already reaches it


# ===================================================================================================== ledger revision
class LedgerRevision(Base):
    def test_versioned_revision_and_trailing_stop(self):
        buy_cnc(self.ledger, FRI)
        observe(self.ledger, MON, 103.6, bid=103.55, ask=103.6)
        self.assertEqual(self.ledger.auto_revise("BBB", 108.0, 102.5, MON, expected_version=5)["why"], "STALE_VERSION")
        self.assertEqual(self.ledger.auto_revise("BBB", 108.0, 97.0, MON, expected_version=0)["why"], "INVALID_LEVELS")
        ok = self.ledger.auto_revise("BBB", 108.0, 102.5, MON, expected_version=0,
                                     detail={"policy": "bounded_trail", "trail_k": 2.5, "atr": 1.2, "signal_ids": ["a", "b"]})
        self.assertEqual(ok, {"ok": True, "version": 1})
        p = self.ledger.positions()[0]
        self.assertEqual((p["stop"], p["target"], p["initial_stop"], p["initial_target"]), (102.5, 108.0, 98.0, 104.0))
        self.assertEqual(p["consumed_signals"], ["a", "b"])
        self.assertEqual(p["trail"]["k"], 2.5)
        self.assertEqual(len(kinds(self.ledger, "TargetAutoRevised")), 1)
        self.assertEqual(kinds(self.ledger, "ManualModify"), [])
        observe(self.ledger, MON + timedelta(minutes=20), 106.0, bid=105.95, ask=106.0)
        self.assertEqual(self.ledger.trail_update("BBB", 106.4, MON.timestamp() + 1800, MON + timedelta(minutes=20)), 103.4)
        self.assertIsNone(self.ledger.trail_update("BBB", 106.4, MON.timestamp() + 1800, MON + timedelta(minutes=21)))
        self.assertIsNone(self.ledger.trail_update("BBB", 104.0, MON.timestamp() + 2700, MON + timedelta(minutes=35)))
        self.assertEqual(self.ledger.positions()[0]["stop"], 103.4)                      # never lowered
        self.ledger.auto_revise("BBB", 109.0, 103.4, MON + timedelta(minutes=40), expected_version=1)
        self.assertEqual(self.ledger.auto_revise("BBB", 110.0, 103.4, MON + timedelta(minutes=50), expected_version=2)["why"],
                         "REVISION_CAP")

    def test_intraday_long_and_short_are_revised_and_trailed(self):
        trail = {"policy": "bounded_trail", "trail_k": 2.5, "atr": 1.2}
        p = dict(symbol="MMM", direction="LONG", entry=100.0, stop=98.0, target=104.0, product="MIS",
                 expires=(MON + timedelta(hours=4)).isoformat(), tier="T", strategy="t", confidence=.7, features={}, bar_time=2)
        self.assertEqual(self.ledger.entry(p, APPROVE, market(MON), MON), "APPROVED")
        observe(self.ledger, MON + timedelta(minutes=5), 103.6, bid=103.55, ask=103.6, symbol="MMM")
        self.assertTrue(self.ledger.auto_revise("MMM", 108.0, 102.5, MON + timedelta(minutes=6), expected_version=0,
                                                detail=trail)["ok"])                       # an MIS long, like CNC
        s = dict(symbol="SSS", direction="SHORT", entry=100.0, stop=102.0, target=96.0, product="MIS",
                 expires=(MON + timedelta(hours=4)).isoformat(), tier="T", strategy="t", confidence=.7, features={}, bar_time=3)
        self.assertEqual(self.ledger.entry(s, APPROVE, market(MON, max_correlation=.1, sector="Other"), MON), "APPROVED")
        observe(self.ledger, MON + timedelta(minutes=5), 96.4, bid=96.35, ask=96.4, symbol="SSS")
        at = MON + timedelta(minutes=6)
        self.assertEqual(self.ledger.auto_revise("SSS", 97.0, 98.0, at, expected_version=0)["why"], "INVALID_LEVELS")
        self.assertEqual(self.ledger.auto_revise("SSS", 92.0, 102.5, at, expected_version=0)["why"], "INVALID_LEVELS")
        self.assertTrue(self.ledger.auto_revise("SSS", 92.0, 97.5, at, expected_version=0, detail=trail)["ok"])
        short = next(x for x in self.ledger.positions() if x["symbol"] == "SSS")
        self.assertEqual((short["target"], short["stop"], short["trail"]["ll"]), (92.0, 97.5, 96.4))
        observe(self.ledger, MON + timedelta(minutes=20), 94.0, bid=93.95, ask=94.0, symbol="SSS")
        end = MON.timestamp() + 1800
        self.assertEqual(self.ledger.trail_update("SSS", 96.0, end, MON + timedelta(minutes=20), 93.6), 96.6)
        self.assertIsNone(self.ledger.trail_update("SSS", 95.5, end + 900, MON + timedelta(minutes=35), 95.0))
        self.assertEqual(next(x for x in self.ledger.positions() if x["symbol"] == "SSS")["stop"], 96.6)  # never raised
        self.assertEqual(len(kinds(self.ledger, "TrailStopLowered")), 1)

    def test_a_pending_exit_wins_the_race(self):
        buy_cnc(self.ledger, FRI)
        observe(self.ledger, MON, 97.5, bid=97.45, ask=97.5)                             # stop armed first
        self.assertEqual(self.ledger.auto_revise("BBB", 108.0, 102.5, MON, expected_version=0)["why"], "EXIT_PENDING")


# ===================================================================================================== research engine
def bar(t, o, h, l, c, v=1000.0):
    return (t, o, h, l, c, v)


class Research(unittest.TestCase):
    def test_bar_walks_are_pessimistic_and_never_invent_an_exit(self):
        bars = [bar(0, 100, 101, 99, 100), bar(1, 96, 97, 95, 96), bar(2, 100, 105, 90, 100)]
        self.assertEqual(cnc_research.walk(bars, 1, 104, 98, horizon=2)["why"], "gap_stop")       # gap fills at the open
        r = cnc_research.walk(bars, 2, 104, 98, horizon=1)
        self.assertEqual((r["why"], r["ambiguous"]), ("stop", True))                           # both touched: stop first
        self.assertEqual(cnc_research.walk(bars, 1, 110, 80, horizon=5)["why"], "open")         # archive ends: unresolved
        self.assertEqual(cnc_research.walk(bars, 1, 110, 80, horizon=2)["why"], "time")
        up = [bar(i, 100 + i, 100.5 + i, 99.5 + i, 100 + i) for i in range(10)] + [bar(10, 109, 109.2, 104, 105)]
        t = cnc_research.trail(up, 1, 95.0, 1.0, k=2.5, horizon=10)
        self.assertEqual(t["why"], "trail_stop")
        self.assertAlmostEqual(t["exit"], (109.5 - 2.5) * (1 - cnc_research.SLIP))          # highs up to the previous bar only
        self.assertEqual(cnc_research.trail(up, 1, 95.0, 1.0, cap=103.0, horizon=10)["exit"], 103.0)

    def test_statistics(self):
        rows = [{"date": f"2026-01-{d:02d}", "delta": 5.0 + (d % 3), "hit": d % 2 == 0, "fixed": 0, "adaptive": 5, "ambiguous": False,
                 "bars": 3, "break_even": .5} for d in range(1, 32)]
        s = cnc_research.summary(rows)
        self.assertEqual((s["n"], s["evidence"]), (31, "OK"))
        self.assertLessEqual(s["ci90"][0], s["mean_delta_bps"])
        self.assertGreaterEqual(s["ci90"][1], s["mean_delta_bps"])
        strong = [1.0 + 0.1 * (i % 5) for i in range(200)]
        self.assertGreater(cnc_research.deflated_sharpe(strong, [0.1, 0.2, 0.15, 0.05]), 0.95)
        noise = [(-1) ** i * 1.0 + 0.01 for i in range(200)]
        self.assertLess(cnc_research.deflated_sharpe(noise, [0.5, 0.6, 0.4, 0.55]), 0.5)

    def test_own_trades_replayed_under_the_rule(self):
        with tempfile.TemporaryDirectory() as d:
            db = sqlite3.connect(str(Path(d) / "c.db"))
            db.execute("CREATE TABLE candles(symbol TEXT, timeframe INT, ts INT, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT)")
            mon = int(MON.replace(hour=9, minute=15).timestamp())
            db.execute("INSERT INTO candles VALUES('KOT',15,?,95,96,94,95.5,1000,'FYERS')", (mon,))
            trades = [{"symbol": "KOT", "product": "CNC", "opened": FRI.isoformat(), "closed": (FRI + timedelta(hours=2)).isoformat(),
                       "reason": "gap_stop", "net": -500.0, "qty": 100, "entry": 100.0, "stop": 98.0, "target": 104.0},
                      {"symbol": "NEW", "product": "CNC", "opened": MON.isoformat(), "closed": (MON + timedelta(hours=1)).isoformat(),
                       "reason": "stop", "net": -100.0, "qty": 10, "entry": 50.0, "stop": 49.0, "target": 52.0},
                      {"symbol": "OLD", "product": "CNC", "opened": FRI.isoformat(), "closed": MON.isoformat(), "reason": "target",
                       "net": 50.0, "qty": 10, "entry": 50.0}]
            out = cnc_research.own_trades(trades, db)
            self.assertEqual(out[0]["lock_exit"], round(95 * (1 - cnc_research.SLIP), 2))     # next session's open
            self.assertLess(out[0]["difference"], 0)
            self.assertTrue(out[1]["under_rule"].startswith("pending"))
            self.assertTrue(out[2]["under_rule"].startswith("unchanged"))
            db.close()

    def test_end_to_end_on_a_small_archive(self):
        with tempfile.TemporaryDirectory() as d:
            db = sqlite3.connect(str(Path(d) / "candles.db"))
            db.execute("CREATE TABLE candles(symbol TEXT, timeframe INT, ts INT, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT)")
            import random
            rnd = random.Random(3)
            for s in ("AAA", "BBB", "CCC"):
                px = 100.0
                for day in range(140):
                    d0 = datetime(2026, 1, 1, 9, 15, tzinfo=IST) + timedelta(days=day)
                    for i in range(25):
                        o = px
                        px = max(10, px * math.exp(rnd.gauss(0.0004, 0.004)))
                        db.execute("INSERT INTO candles VALUES(?,15,?,?,?,?,?,?,?)",
                                   (s, int((d0 + timedelta(minutes=15 * i)).timestamp()), o, max(o, px) * 1.001,
                                    min(o, px) * 0.999, px, 1000 * (1 + rnd.random()), "FYERS"))
            db.commit()
            db.close()
            saved = {}
            with mock.patch.object(cnc_research.service, "write", lambda n, v: saved.update({n: v})), \
                    mock.patch.object(cnc_research.service, "universe", lambda: {"symbols": []}), \
                    mock.patch.object(cnc_research, "MIN_BARS", 1000):
                out = cnc_research.run(runtime=Path(d), limit=3)
            self.assertIn(cnc_research.FILE, saved)
            self.assertEqual(out["data"]["symbols"], 3)
            self.assertGreater(out["data"]["events"], 100)
            self.assertEqual(set(out["policies"]), {"adaptive_extension", "chandelier_trail", "chandelier_trail_capped",
                                                    "half_exit_runner"})
            self.assertEqual(set(out["intraday"]["policies"]), set(out["policies"]))
            self.assertGreater(out["intraday"]["data"]["events"], 50)
            for v in out["policies"].values():
                self.assertIn(v["verdict"], ("ADOPT_CANDIDATE", "NO_EDGE", "INSUFFICIENT_EVIDENCE"))


# ===================================================================================================== fleet hook
class FleetHook(Base):
    def test_shadow_logs_and_active_applies_on_a_later_observation(self):
        buy_cnc(self.ledger, FRI)
        observe(self.ledger, MON.replace(hour=13, minute=0, second=1), 103.7, bid=103.7, ask=103.75)
        now = [MON.replace(hour=13, minute=0, second=10)]
        broker = mock.Mock()
        broker.history.return_value = synthetic(MON.replace(hour=13, minute=0))
        broker.depth.return_value = {"bids": [[103.70, 5000]], "asks": [[103.75, 5000]], "lower": 80.0, "upper": 120.0,
                                     "received_at": now[0].timestamp(), "bid": 103.7, "ask": 103.75}
        f = Fleet(self.ledger, broker, judge=lambda p: APPROVE, clock=lambda: now[0])
        rec = {"action": "extend", "reason": "all gates passed", "gates": {"approach": {"ok": True}}, "version": 0, "mode": "active",
               "proposal": {"policy": "bounded_trail", "target": 108.0, "stop": 102.5, "trail_k": 2.5, "atr": 1.2,
                            "signal_ids": ["x"], "old_target": 104.0, "old_stop": 98.0},
               "economics": {"break_even": .5}, "inputs": {"atr": 1.2}, "signals": [], "at": now[0].isoformat(),
               "design_rule": True, "edge_rule": True}
        with mock.patch.object(cnc_target, "settings", lambda: {**cnc_target.DEFAULTS, "mode": "shadow"}), \
                mock.patch.object(cnc_target, "decide", lambda *a, **k: rec), \
                mock.patch.object(fleetmod.service, "records", lambda *a, **k: []):
            asyncio.run(f.adaptive_targets(now[0]))
        self.assertEqual(len(kinds(self.ledger, "TargetRevisionProposed")), 1)
        self.assertEqual(self.ledger.positions()[0]["target"], 104.0)                    # shadow: nothing changes
        f.cnc_state.clear()
        with mock.patch.object(cnc_target, "settings", lambda: {**cnc_target.DEFAULTS, "mode": "active"}), \
                mock.patch.object(cnc_target, "decide", lambda *a, **k: rec), \
                mock.patch.object(fleetmod.service, "records", lambda *a, **k: []):
            asyncio.run(f.adaptive_targets(now[0]))
            self.assertEqual(self.ledger.positions()[0]["target"], 104.0)                # stored, not yet effective
            now[0] += timedelta(seconds=20)
            observe(self.ledger, now[0], 103.8, bid=103.8, ask=103.85)                     # a later qualifying observation
            asyncio.run(f.adaptive_targets(now[0]))
        p = self.ledger.positions()[0]
        self.assertEqual((p["target"], p["stop"], p["trail"]["k"]), (108.0, 102.5, 2.5))


class IntradayFleet(Base):
    def test_intraday_is_logged_never_applied_and_capped_per_bar(self):
        at = MON.replace(hour=13, minute=0, second=1)
        for sym in ("MA", "MB"):
            p = dict(symbol=sym, direction="LONG", entry=100.0, stop=98.0, target=104.0, product="MIS",
                     expires=MON.replace(hour=15).isoformat(), tier="T", strategy="t", confidence=.7, features={}, bar_time=2)
            m = market(MON.replace(hour=10), max_correlation=.1, sector="Sector " + sym)
            self.assertEqual(self.ledger.entry(p, APPROVE, m, MON.replace(hour=10)), "APPROVED")
            observe(self.ledger, at, 103.7, bid=103.7, ask=103.75, symbol=sym)
        now = MON.replace(hour=13, minute=0, second=10)
        broker = mock.Mock()
        broker.history.return_value = synthetic(MON.replace(hour=13, minute=0))
        broker.depth.return_value = {"bids": [[103.70, 5000]], "asks": [[103.75, 5000]], "lower": 80.0, "upper": 120.0,
                                     "received_at": now.timestamp(), "bid": 103.7, "ask": 103.75}
        f = Fleet(self.ledger, broker, judge=lambda p: APPROVE, clock=lambda: now)
        seen = []

        def decide(p, *a, **k):
            seen.append(p["symbol"])
            return {"action": "extend", "reason": "ok", "gates": {"approach": {"ok": True}}, "version": 0, "mode": "shadow",
                    "proposal": {"policy": "bounded_trail", "target": 108.0, "stop": 102.5, "trail_k": 2.5, "atr": 1.2},
                    "economics": {}, "inputs": {"atr": 1.2}, "signals": [], "at": now.isoformat(), "design_rule": True,
                    "edge_rule": True, "product": "MIS", "direction": "LONG"}
        cfg = {**cnc_target.DEFAULTS, "mode": "active", "intraday_mode": "shadow", "intraday_max_per_bar": 1}
        with mock.patch.object(cnc_target, "settings", lambda: cfg), mock.patch.object(cnc_target, "decide", decide), \
                mock.patch.object(fleetmod.service, "records", lambda *a, **k: []), \
                mock.patch.object(self.ledger, "auto_revise", side_effect=AssertionError("intraday must never be revised")):
            asyncio.run(f.adaptive_targets(now))
        self.assertEqual(len(seen), 1)                                                   # the per-bar cap
        ev = kinds(self.ledger, "TargetRevisionProposed")
        self.assertEqual((len(ev), ev[0]["product"]), (1, "MIS"))
        self.assertFalse(any(st.get("proposal") for st in f.cnc_state.values()))         # nothing stored to apply
        self.assertEqual({p["target"] for p in self.ledger.positions()}, {104.0})

    def test_active_intraday_short_is_applied_then_trails_the_lowest_low(self):
        p = dict(symbol="MS", direction="SHORT", entry=100.0, stop=102.0, target=96.0, product="MIS",
                 expires=MON.replace(hour=15).isoformat(), tier="T", strategy="t", confidence=.7, features={}, bar_time=2)
        self.assertEqual(self.ledger.entry(p, APPROVE, market(MON.replace(hour=10)), MON.replace(hour=10)), "APPROVED")
        observe(self.ledger, MON.replace(hour=13, minute=0, second=1), 96.3, bid=96.25, ask=96.3, symbol="MS")
        now = [MON.replace(hour=13, minute=0, second=10)]
        broker = mock.Mock()
        broker.history.return_value = synthetic(MON.replace(hour=13, minute=0), sign=-1)
        broker.depth.return_value = {"bids": [[96.25, 5000]], "asks": [[96.30, 5000]], "lower": 80.0, "upper": 120.0,
                                     "received_at": now[0].timestamp(), "bid": 96.25, "ask": 96.3}
        f = Fleet(self.ledger, broker, judge=lambda p: APPROVE, clock=lambda: now[0])
        rec = {"action": "extend", "reason": "all gates passed", "gates": {"approach": {"ok": True}}, "version": 0,
               "mode": "active", "proposal": {"policy": "bounded_trail", "target": 92.0, "stop": 97.5, "trail_k": 2.5,
                                              "atr": 1.2, "signal_ids": ["s1"], "old_target": 96.0, "old_stop": 102.0},
               "economics": {}, "inputs": {"atr": 1.2}, "signals": [], "at": now[0].isoformat(), "design_rule": True,
               "edge_rule": True, "product": "MIS", "direction": "SHORT"}
        cfg = {**cnc_target.DEFAULTS, "mode": "active", "intraday_mode": "active"}
        with mock.patch.object(cnc_target, "settings", lambda: cfg), mock.patch.object(cnc_target, "decide", lambda *a, **k: rec), \
                mock.patch.object(fleetmod.service, "records", lambda *a, **k: []):
            asyncio.run(f.adaptive_targets(now[0]))
            self.assertEqual(self.ledger.positions()[0]["target"], 96.0)                 # stored, not yet effective
            now[0] += timedelta(seconds=20)
            observe(self.ledger, now[0], 96.2, bid=96.15, ask=96.2, symbol="MS")          # inside the mirrored window
            asyncio.run(f.adaptive_targets(now[0]))
            pos = self.ledger.positions()[0]
            self.assertEqual((pos["target"], pos["stop"], pos["trail"]["ll"]), (92.0, 97.5, 96.2))
            t0 = int(MON.replace(hour=13, minute=0).timestamp())
            broker.history.return_value = [{"t": t0, "o": 96.3, "h": 96.4, "l": 93.6, "c": 94.0, "v": 1000.0}]
            now[0] = MON.replace(hour=13, minute=15, second=10)
            observe(self.ledger, now[0], 94.0, bid=93.95, ask=94.0, symbol="MS")
            asyncio.run(f.adaptive_targets(now[0]))
        self.assertEqual(self.ledger.positions()[0]["stop"], 96.6)                       # 93.6 + 2.5 x 1.2
        self.assertEqual(len(kinds(self.ledger, "TrailStopLowered")), 1)


class IntradayResearch(unittest.TestCase):
    def test_room_to_square_off(self):
        day = datetime(2026, 11, 25, 9, 15, tzinfo=IST)
        bars = [(int((day + timedelta(minutes=15 * i)).timestamp()), 100, 101, 99, 100, 1000.0) for i in range(25)]
        f = cnc_research.Features(bars, {})
        room = cnc_research.intraday_room(f)
        slot = {f.slot[i]: room[i] for i in range(25)}
        self.assertEqual((slot["13:45"], slot["14:00"], slot["14:45"], slot["15:15"]), (4, 3, 0, 0))


if __name__ == "__main__":
    unittest.main()
