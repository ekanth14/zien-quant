"""Long-term rules for the delivery (CNC) book (owner, 8 Dec 2026; india_terminal/longterm.py): a momentum portfolio
ranked by Clenow's adjusted slope, reviewed monthly, with a weekly trend exit and a disaster stop. The rules, the
data they read, the plan, the ledger's sizing of their buys, their exits, and the fleet's orders. Paper only; no
network."""
import asyncio
import json
import math
import sqlite3
import sys
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_paper_directions as T                                        # noqa: E402
from india_terminal import cnc_target, fleet as fleetmod, longterm as LT  # noqa: E402
from india_terminal.fleet import Event, Fleet                             # noqa: E402
from india_terminal.ledger import Ledger                                  # noqa: E402
from india_terminal.market import CONFIG, IST                             # noqa: E402

CFG = {**LT.DEFAULTS, "mode": "paper", "trend_tier": "mis"}


def rows_of(*specs):
    """Ranked universe rows: (symbol, sector) best first."""
    return [{"symbol": s, "sector": sec, "score": 1.0 - i / 100} for i, (s, sec) in enumerate(specs)]


# ============================================================================================ the rules
class Score(unittest.TestCase):
    def test_the_score_is_the_yearly_regression_slope_times_r2(self):
        rng = np.random.default_rng(7)
        c = 100 * np.exp(0.002 * np.arange(90) + rng.normal(0, 0.01, 90))
        b, a = np.polyfit(np.arange(90), np.log(c), 1)
        r2 = np.corrcoef(np.arange(90), np.log(c))[0, 1] ** 2
        score, slope, rr = LT.regression_momentum(c)
        self.assertAlmostEqual(slope, math.exp(250 * b) - 1, places=9)
        self.assertAlmostEqual(rr, r2, places=9)
        self.assertAlmostEqual(score, (math.exp(250 * b) - 1) * r2, places=9)

    def test_columns_are_stocks_and_a_missing_close_gives_no_score(self):
        c = np.column_stack([100 * np.exp(0.003 * np.arange(90)), 50 * np.exp(-0.001 * np.arange(90))])
        c[40, 1] = np.nan
        score, _, r2 = LT.regression_momentum(c)
        self.assertAlmostEqual(score[0], math.exp(0.75) - 1, places=6)     # a perfect line: R^2 = 1
        self.assertAlmostEqual(r2[0], 1.0, places=9)
        self.assertTrue(math.isnan(score[1]))

    def test_a_steady_rise_ranks_above_a_jumpy_one_with_the_same_slope(self):
        steady = 100 * np.exp(0.002 * np.arange(90))
        jumpy = steady * np.where(np.arange(90) % 2, 1.04, 0.96)
        self.assertGreater(LT.regression_momentum(steady)[0], LT.regression_momentum(jumpy)[0])

    def test_the_largest_one_day_move(self):
        c = np.array([100, 101, 121.2, 120, 119.0])                      # +20 % on one day
        self.assertAlmostEqual(LT.largest_move(c), 0.2, places=9)
        self.assertAlmostEqual(LT.largest_move(np.array([100, 80.0])), 0.25, places=9)   # a fall, on the log scale


class Plan(unittest.TestCase):
    def test_a_monthly_review_sells_low_ranks_and_failed_filters_and_fills_the_slots(self):
        universe = rows_of(*[(f"S{i}", f"X{i}") for i in range(30)])
        holdings = {"S2": {"sector": "X2"}, "S27": {"sector": "X27"}, "GONE": {"sector": "Y", "why_not": "closed below its 100-day average"}}
        out = LT.plan(universe, holdings, CFG, rebalance=True)
        self.assertEqual(out["sell"], {"S27": "rank 28 (keeps only the top 24)", "GONE": "closed below its 100-day average"})
        self.assertEqual(out["buy"], [f"S{i}" for i in (0, 1, 3, 4, 5, 6, 7, 8, 9, 10, 11)])   # 12 slots, S2 stays
        self.assertEqual(out["rank"]["S2"], 3)

    def test_three_per_sector_and_the_book_s_other_positions_take_slots(self):
        universe = rows_of(("A", "IT"), ("B", "IT"), ("C", "IT"), ("D", "IT"), ("E", "Banks"), ("F", "Pharma"))
        out = LT.plan(universe, {}, {**CFG, "holdings": 4}, rebalance=True, others=["IT"], skip=["E"])
        self.assertEqual(out["buy"], ["A", "B", "F"])                    # IT full at 3 (one held otherwise); E held already

    def test_only_the_top_ranks_are_bought_and_nothing_between_reviews(self):
        universe = rows_of(*[(f"S{i}", f"X{i % 20}") for i in range(40)])
        held = {f"S{i}": {"sector": f"X{i % 20}"} for i in range(12)}
        self.assertEqual(LT.plan(universe, held, CFG, rebalance=False), {"sell": {}, "buy": [], "rank": LT.plan(universe, held, CFG, rebalance=False)["rank"]})
        out = LT.plan(universe, {**held, "S30": {"sector": "X10"}}, CFG, rebalance=True)
        self.assertEqual(list(out["sell"]), ["S30"])
        self.assertEqual(out["buy"], [])                                 # S0-S11 fill the 12 slots
        out = LT.plan(rows_of(*[(f"S{i}", f"X{i}") for i in range(30)]), {}, {**CFG, "holdings": 40}, rebalance=True)
        self.assertEqual(len(out["buy"]), 24)                            # never below rank 24 (keep_rank)

    def test_no_buys_while_paused(self):
        out = LT.plan(rows_of(("A", "IT")), {}, CFG, rebalance=True, paused=True)
        self.assertEqual(out["buy"], [])


def snap(as_of, ranked, rows_extra=None):
    rows = {r["symbol"]: {**r, "close": 110.0, "sma": 100.0, "turnover20": 5e9, "why_not": None} for r in ranked}
    rows.update(rows_extra or {})
    for i, r in enumerate(ranked):
        r["rank"] = i + 1
    return {"as_of": as_of, "rows": rows, "ranked": ranked, "regime": {"nifty": 1, "sma200": 1, "above": False},
            "universe_size": len(ranked)}


class Build(unittest.TestCase):
    NOW = datetime(2026, 12, 8, 19, 0, tzinfo=IST)

    def test_the_first_build_queues_the_best_for_the_free_slots(self):
        ranked = rows_of(*[(f"S{i}", f"X{i}") for i in range(30)])
        carried = [{"symbol": "S0", "sector": "X0", "product": "CNC"}, {"symbol": "OLD", "sector": "Y", "product": "CNC"}]
        p = LT.build(snap("2026-12-08", ranked), carried, CFG, {}, self.NOW)
        self.assertEqual((p["for"], p["rebalance"], p["why"], p["review_month"]), ("2026-12-09", True, "first build", "2026-12"))
        self.assertEqual([q["symbol"] for q in p["queue"]], [f"S{i}" for i in range(1, 11)])   # 12 - 2 carried; S0 held
        self.assertEqual(p["sell"], [])
        self.assertAlmostEqual(p["weight"], 0.95 / 12)
        json.dumps(p, allow_nan=False)                                   # service.write refuses NaN

    def test_between_reviews_the_queue_waits_and_drops_what_fails_a_filter(self):
        ranked = rows_of(*[(f"S{i}", f"X{i}") for i in range(30)])
        first = LT.build(snap("2026-12-08", ranked), [], CFG, {}, self.NOW)
        first["queue"][0]["status"] = "bought"
        later = [r for r in rows_of(*[(f"S{i}", f"X{i}") for i in range(30)]) if r["symbol"] != "S5"]   # S5 failed a filter
        held = [{"symbol": "S0", "sector": "X0", "product": "CNC", "exit_policy": "longterm"}]
        p = LT.build(snap("2026-12-09", later), held, CFG, first, self.NOW)
        self.assertFalse(p["rebalance"])
        self.assertEqual([q["symbol"] for q in p["queue"]], [f"S{i}" for i in range(1, 12) if i != 5])

    def test_retry_is_history_when_a_candidate_moves_to_a_new_session(self):
        ranked = rows_of(("AAA", "IT"), ("BBB", "Banks"))
        first = LT.build(snap("2026-12-08", ranked), [], CFG, {}, self.NOW)
        at = datetime(2026, 12, 9, 12, 17, tzinfo=IST).timestamp()
        for row, reason in zip(first["queue"], ("MARKET_CONTROLS", "NO_FRESH_QUOTE")):
            row.update(status="retry", note=reason, tries=4, first_try=at-90, at=at, spread_bps=4.6)
        new = LT.build(snap("2026-12-11", ranked), [], CFG, first, self.NOW)
        self.assertEqual(new["for"], "2026-12-14")
        for current, previous in zip(new["queue"], first["queue"]):
            self.assertEqual((current["status"], current["note"]), ("queued", None))
            self.assertEqual(current["tries"], 4)
            self.assertNotIn("at", current)
            self.assertNotIn("spread_bps", current)
            self.assertEqual(current["previous_attempt"]["note"], previous["note"])
            self.assertEqual(current["previous_attempt"]["at"], at)
            self.assertEqual(previous["status"], "retry")

    def test_the_next_review_is_the_first_session_of_next_month_or_unknown(self):
        ranked = rows_of(("A", "IT"))
        p = LT.build(snap("2026-11-20", ranked), [], CFG, {}, datetime(2026, 11, 20, 19, 0, tzinfo=IST))
        self.assertEqual((p["for"], p["next_review"]), ("2026-11-23", "2026-12-01"))
        # Until the NSE calendar covers next month the page says so, never a wrong date (8 Dec: 2027 not loaded yet).
        with mock.patch.object(LT, "next_month_start", return_value=None):
            p = LT.build(snap("2026-12-08", ranked), [], CFG, {}, self.NOW)
        self.assertIsNone(p["next_review"])

    def test_a_new_month_is_a_review_and_a_weekly_close_below_the_average_sells(self):
        ranked = rows_of(*[(f"S{i}", f"X{i}") for i in range(30)])
        prev = {"review_month": "2026-11", "checked_week": "2026-W49", "queue": [{"symbol": "S29", "status": "queued"}]}
        held = [{"symbol": s, "sector": "X", "product": "CNC", "exit_policy": "longterm"} for s in ("S1", "S26", "WEAK")]
        weak = {"WEAK": {"symbol": "WEAK", "close": 90.0, "sma": 100.0, "why_not": "closed below its 100-day average"}}
        p = LT.build(snap("2026-11-30", ranked, weak), held, CFG, prev, datetime(2026, 11, 30, 19, 0, tzinfo=IST))
        self.assertEqual((p["for"], p["rebalance"], p["why"], p["weekly_check"]), ("2026-12-01", True, "monthly review", False))
        self.assertEqual({s["symbol"]: s["code"] for s in p["sell"]}, {"S26": "lt_rank", "WEAK": "lt_filter"})
        self.assertNotIn("S29", [q["symbol"] for q in p["queue"]])        # a review replaces the old queue
        # the week's last session: a holding below its average is sold even between reviews
        p2 = LT.build(snap("2026-12-04", ranked, weak), held, CFG, {**p, "sell": []}, datetime(2026, 12, 4, 19, 0, tzinfo=IST))
        self.assertEqual((p2["for"], p2["rebalance"], p2["weekly_check"]), ("2026-12-07", False, True))
        self.assertEqual([(s["symbol"], s["code"]) for s in p2["sell"]], [("WEAK", "lt_trend")])

    def test_a_sell_waits_until_filled_and_ends_when_the_holding_is_gone(self):
        ranked = rows_of(("A", "IT"))
        prev = {"review_month": "2026-12", "checked_week": "2026-W50",
                "sell": [{"symbol": "Z", "code": "lt_rank", "why": "rank 30", "status": "armed"},
                         {"symbol": "Y", "code": "lt_rank", "why": "rank 31", "status": "pending"}]}
        held = [{"symbol": "Z", "sector": "IT", "product": "CNC", "exit_policy": "longterm"}]
        p = LT.build(snap("2026-12-08", ranked), held, CFG, prev, self.NOW)
        self.assertEqual([(s["symbol"], s["status"]) for s in p["sell"]], [("Z", "armed")])


# ============================================================================================ data
def write_archive(path, last=date(2026, 12, 8), n=320):
    """A small candle archive: NIFTY and seven stocks over n weekdays ending at `last`."""
    days, d = [], last
    while len(days) < n:
        if d.weekday() < 5:
            days.append(d)
        d -= timedelta(days=1)
    days.reverse()
    rng = np.random.default_rng(3)
    con = sqlite3.connect(path)
    con.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT)")

    def put(sym, closes, vol, gap_open=False):
        prev = closes[0]
        for day, c in zip(days, closes):
            ts = int(datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST).timestamp())
            o = c if gap_open else prev                                  # gap_open: the day opens at its close
            con.execute("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)",
                        (sym, 1440, ts, o, max(o, c) * 1.002, min(o, c) * 0.998, c, vol, "TEST"))
            prev = c
    i = np.arange(n)
    put("NSE:NIFTY50-INDEX", 20000 * np.exp(0.0004 * i), 0)
    put("UP1", 100 * np.exp(0.003 * i), 3e6)
    put("UP2", 100 * np.exp(0.002 * i + rng.normal(0, 0.015, n)), 3e6)
    split = 100 * np.exp(0.0025 * i)
    split[n - 50:] /= 2                                                  # a 1:2 split 50 sessions ago
    put("SPLIT", split, 3e6, gap_open=True)                              # the split shows at the open, as on NSE
    jump = 100 * np.exp(0.002 * i)
    jump[n - 30:] *= 1.2                                                 # +20 % in one day, 30 sessions ago
    put("JUMP", jump, 3e6)
    put("DOWN", 300 * np.exp(-0.002 * i), 3e6)
    put("THIN", 100 * np.exp(0.003 * i), 1e4)                            # Rs 10 lakh a day: too thin
    put("NOSEC", 100 * np.exp(0.004 * i), 3e6)
    con.commit()
    con.close()
    return days


SECTORS = {"UP1": "IT", "UP2": "Banks", "SPLIT": "Pharma", "JUMP": "Metals", "DOWN": "Energy", "THIN": "IT", "NOSEC": None}


class Data(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.db = Path(self.tmp.name) / "candles.db"
        self.days = write_archive(self.db)

    def test_the_ranking_from_the_archive(self):
        panel = LT.load_daily(datetime(2026, 12, 8, 19, 0, tzinfo=IST), self.db)
        self.assertEqual(panel["cal"][-1], date(2026, 12, 8))
        self.assertEqual(len(panel["cal"]), 320)
        s = LT.snapshot(panel, CFG, SECTORS)
        self.assertEqual([r["symbol"] for r in s["ranked"]], ["UP1", "SPLIT", "UP2"])
        self.assertEqual(sorted(s["rows"]), ["DOWN", "JUMP", "SPLIT", "UP1", "UP2"])   # THIN too thin, NOSEC no sector
        # the filter is symmetric on the log scale: +15 % or about -13 % (research lab, 15 Dec 2026)
        self.assertEqual(s["rows"]["JUMP"]["why_not"], "a one-day rise of 15 % or fall of 13 % or more in 90 sessions")
        self.assertIn("below its 100-day average", s["rows"]["DOWN"]["why_not"])
        self.assertAlmostEqual(s["rows"]["UP1"]["r2"], 1.0, places=6)
        self.assertEqual(s["as_of"], "2026-12-08")
        self.assertTrue(s["regime"]["above"])

    def test_a_split_is_back_adjusted_not_read_as_a_crash(self):
        panel = LT.load_daily(datetime(2026, 12, 8, 19, 0, tzinfo=IST), self.db)
        c = panel["c"][:, panel["symbols"].index("SPLIT")]
        self.assertLess(LT.largest_move(c[-120:]), 0.01)
        self.assertAlmostEqual(c[-1], 100 * math.exp(0.0025 * 319) / 2, places=6)

    def test_a_holding_outside_the_liquid_universe_is_still_ranked(self):
        panel = LT.load_daily(datetime(2026, 12, 8, 19, 0, tzinfo=IST), self.db)
        s = LT.snapshot(panel, {**CFG, "universe": 1}, SECTORS, held=["UP2"])
        self.assertEqual([r["symbol"] for r in s["ranked"]], ["UP1", "UP2"])
        self.assertFalse(s["rows"]["UP2"]["universe"])

    def test_the_plan_waits_for_the_session_s_candles_then_is_made_once(self):
        store = {}
        ledger = mock.Mock()
        ledger.report.return_value = {"positions": [{"symbol": "OLD", "product": "CNC", "sector": "IT"}]}
        with mock.patch.dict(CONFIG, {"longterm": {"mode": "paper"}}), mock.patch.object(LT, "sectors", lambda: SECTORS):
            late = datetime(2026, 12, 9, 19, 0, tzinfo=IST)               # 9 Dec closed, but the archive ends on 8 Dec
            out = LT.refresh(ledger, late, read=lambda n, d: store.get(n, d), write=store.__setitem__, path=self.db)
            self.assertIn("Waiting for the 09 Dec daily candles", out["waiting"])
            self.assertNotIn("for", store[LT.STATE])
            now = datetime(2026, 12, 8, 19, 0, tzinfo=IST)
            out = LT.refresh(ledger, now, read=lambda n, d: store.get(n, d), write=store.__setitem__, path=self.db)
            self.assertEqual((out["as_of"], out["for"], out["why"]), ("2026-12-08", "2026-12-09", "first build"))
            self.assertEqual([q["symbol"] for q in out["queue"]], ["UP1", "SPLIT", "UP2"])
            self.assertIn("First build for 2026-12-09", out["log"][-1]["text"])
            again = LT.refresh(ledger, now + timedelta(minutes=5), read=lambda n, d: store.get(n, d),
                               write=lambda *a: self.fail("made twice"), path=self.db)
            self.assertEqual(again["made_at"], out["made_at"])


# ============================================================================================ the ledger
NOW = datetime(2026, 11, 23, 10, 30, tzinfo=IST)                         # a Monday session


def lt_proposal(symbol="RELIANCE", price=1000.0, **kw):
    return {**T.long_proposal(symbol=symbol, entry=price, stop=price * 0.75, target=price * 10, product="CNC",
                              expires=(NOW + timedelta(days=3650)).isoformat(), tier="LONGTERM", strategy=LT.STRATEGY,
                              bar_time=f"lt-{symbol}"), "exit_policy": "longterm", "weight": 0.95 / 12, **kw}


class LedgerBase(unittest.TestCase):
    def setUp(self):
        p = mock.patch.dict(CONFIG, {"books": {**(CONFIG.get("books") or {}), "enabled": True,
                                               "since": "2026-11-20T00:00:00+05:30"},
                                     "long_rules": {"enabled": False}})
        p.start()
        self.addCleanup(p.stop)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Ledger(Path(self.tmp.name) / "paper.db")
        self.ledger.control("start", NOW)

    def held(self, symbol):
        return next(p for p in self.ledger.report()["positions"] if p["symbol"] == symbol)

    def closed(self):
        with self.ledger.tx() as db:
            return self.ledger.rows(db, "closed")


class LedgerSizing(LedgerBase):
    BAND = dict(lower=900.0, upper=1100.0, max_correlation=0.1)

    def test_a_rules_buy_is_its_share_of_the_book_with_a_disaster_stop_outside_the_band(self):
        self.assertEqual(self.ledger.entry(lt_proposal(), T.APPROVE, T.market(**self.BAND), NOW), "APPROVED")
        p = self.held("RELIANCE")
        self.assertEqual((p["qty"], p["book"], p["exit_policy"], p["stop"], p["target"]), (79, "delivery", "longterm", 750.0, 10000.0))
        # an ordinary delivery buy with the same levels: still checked against the band and sized by risk
        self.assertIn("BAND_OR_BRACKET", self.ledger.entry({**lt_proposal(symbol="TCS"), "exit_policy": None}, T.APPROVE,
                                                           T.market(**self.BAND, sector="IT"), NOW))

    def test_a_half_size_buy_since_15_dec(self):
        self.assertEqual(self.ledger.entry(lt_proposal(weight=0.95 / 12 / 2), T.APPROVE, T.market(**self.BAND), NOW), "APPROVED")
        self.assertEqual(self.held("RELIANCE")["qty"], 39)               # 3.96 % of Rs 10 lakh at Rs 1,000

    def test_the_book_s_caps_still_apply(self):
        res = self.ledger.entry(lt_proposal(weight=0.5), T.APPROVE, T.market(**self.BAND), NOW)
        self.assertEqual(res, "APPROVED")
        self.assertEqual(self.held("RELIANCE")["qty"], 100)              # 10 % of the book at most, not 50 %

    def test_an_intraday_rule_about_past_losses_does_not_block_it(self):
        with self.ledger.tx() as db:
            for k in range(5):
                at = NOW - timedelta(days=2, hours=k)
                db.execute("INSERT INTO closed(data) VALUES(?)", (json.dumps({
                    "symbol": "RELIANCE", "product": "MIS", "direction": "LONG", "net": -100.0, "gross": -100.0, "charges": 0.0,
                    "reason": "stop", "opened": (at - timedelta(minutes=30)).isoformat(), "closed": at.isoformat(), "qty": 1,
                    "entry": 100.0, "exit": 99.0, "strategy": "x", "tier": "LIQUID", "status": "CLOSED"}),))
        self.assertEqual(self.ledger.entry(lt_proposal(), T.APPROVE, T.market(**self.BAND), NOW), "APPROVED")
        self.assertIn("LOW_PROFIT", self.ledger.entry(T.long_proposal(symbol="RELIANCE", product="CNC", bar_time=9, stop=985.0),
                                                      T.APPROVE, T.market(max_correlation=0.1), NOW + timedelta(days=1)))

    def test_a_rules_sell_is_recorded_with_its_reason(self):
        self.assertEqual(self.ledger.entry(lt_proposal(), T.APPROVE, T.market(**self.BAND), NOW), "APPROVED")
        later = datetime(2026, 11, 25, 10, 30, tzinfo=IST)               # 24 Nov 2026 is an NSE holiday
        bk = fleetmod.execution.book({"bid": 1050.0, "ask": 1050.5, "depth": 1e9, "spread": 0.0005, "lower": 900.0,
                                      "upper": 1200.0}, received_at=later.timestamp())
        sim = self.ledger.close_with_book("RELIANCE", bk, later, "lt_trend", "longterm", "LongTermExit")
        self.assertEqual(sim["qty"], 79)
        t = self.closed()[-1]
        self.assertEqual((t["reason"], t["exit_policy"], t["book"]), ("lt_trend", "longterm", "delivery"))
        with self.ledger.tx() as db:
            ev = db.execute("SELECT detail FROM events WHERE kind='LongTermExit'").fetchone()
        self.assertEqual(json.loads(ev[0])["reason"], "lt_trend")

    def test_the_adaptive_target_and_the_trail_leave_its_holdings_alone(self):
        self.assertFalse(cnc_target.applies_to({"product": "CNC", "exit_policy": "longterm"}))
        self.assertTrue(cnc_target.applies_to({"product": "CNC"}))
        self.assertTrue(LT.managed({"exit_policy": "longterm"}))


# ============================================================================================ the fleet
class FakeBroker:
    def __init__(self):
        self.asked = []

    def depth(self, ticker):
        self.asked.append(ticker)
        return {"bid": 999.9, "ask": 1000.1, "spread": .0002, "depth": 1e9, "imbalance": 0.0, "lower": 800.0, "upper": 1200.0}

    def quotes(self, tickers):
        return {t: {"stamp": self.now.timestamp(), "price": 1000.0} for t in tickers}

    def halted(self):
        return False


class FleetOrders(LedgerBase):
    def setUp(self):
        super().setUp()
        self.broker = FakeBroker()
        self.clock = NOW
        self.broker.now = NOW
        self.fleet = Fleet(self.ledger, self.broker, judge=lambda p: {"verdict": "APPROVE", "conviction": 8}, clock=lambda: self.clock)
        self.store = {"controls.json": {"session_date": NOW.date().isoformat(),
                                        "symbols": {s: {"surveillance": False, "circuit_locked": False} for s in ("AAA", "BBB", "CCC", "OLD")}}}
        for target, value in ((fleetmod.service, "read"), (fleetmod.service, "write")):
            pass
        patches = [mock.patch.object(fleetmod.service, "read", lambda name, default=None: self.store.get(name, default)),
                   mock.patch.object(fleetmod.service, "write", lambda name, value: self.store.__setitem__(name, json.loads(json.dumps(value)))),
                   mock.patch.object(fleetmod.observations, "max_correlation", lambda s, held: 0.1),
                   mock.patch.dict(CONFIG, {"longterm": {**CFG}})]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def queue(self, *symbols, day=None):
        return [{"symbol": s, "rank": i + 1, "score": 1.0, "sector": f"X{i}", "turnover20": 5e9, "status": "queued"}
                for i, s in enumerate(symbols)]

    def run_orders(self):
        asyncio.run(fleetmod.longterm_orders(self.fleet, self.clock))
        return self.store[LT.STATE]

    def test_sells_first_then_the_queue_by_rank(self):
        self.clock = self.broker.now = NOW - timedelta(days=3)           # Friday 20 Nov: an earlier buy of the rules
        self.assertEqual(self.ledger.entry(lt_proposal(symbol="OLD"), T.APPROVE, T.market(max_correlation=0.1, sector="Y"), self.clock), "APPROVED")
        self.clock = self.broker.now = NOW
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 12,
                                "sell": [{"symbol": "OLD", "code": "lt_rank", "why": "rank 30", "status": "pending"}],
                                "queue": self.queue("AAA", "BBB")}
        plan = self.run_orders()
        self.assertEqual([s["status"] for s in plan["sell"]], ["done"])
        self.assertEqual([q["status"] for q in plan["queue"]], ["bought", "bought"])
        held = {p["symbol"]: p for p in self.ledger.report()["positions"]}
        self.assertEqual(sorted(held), ["AAA", "BBB"])
        self.assertEqual((held["AAA"]["exit_policy"], held["AAA"]["strategy"], held["AAA"]["longterm"]["rank"]), ("longterm", LT.STRATEGY, 1))
        self.assertAlmostEqual(held["AAA"]["stop"], 1000.1 * 0.75, places=6)
        self.assertEqual(self.closed()[-1]["reason"], "lt_rank")
        self.assertEqual([x["text"].split()[0] for x in plan["log"]], ["Sold", "Bought", "Bought"])

    def test_the_book_s_daily_cap_makes_the_rest_wait(self):
        books = json.loads(json.dumps(CONFIG["books"]))
        books["delivery"]["daily_cap"] = 1
        with mock.patch.dict(CONFIG, {"books": books}):
            self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 12, "sell": [],
                                    "queue": self.queue("AAA", "BBB")}
            plan = self.run_orders()
        self.assertEqual([q["status"] for q in plan["queue"]], ["bought", "queued"])
        self.assertIn("BOOK_DAILY_CAP", plan["buys_wait"])

    def test_a_wide_spread_waits_and_is_tried_again(self):
        # research lab (15 Dec 2026): no long-term buy into a wide or broken book; it is retried, never dropped
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 24, "sell": [],
                                "queue": self.queue("AAA", "BBB")}
        wide = {"bid": 995.0, "ask": 1000.1, "spread": .005, "depth": 1e9, "imbalance": 0.0, "lower": 800.0, "upper": 1200.0}
        with mock.patch.object(self.broker, "depth", lambda ticker: dict(wide)):
            plan = self.run_orders()
        self.assertEqual([(q["status"], q["note"]) for q in plan["queue"]], [("retry", "WIDE_SPREAD")] * 2)
        self.assertAlmostEqual(plan["queue"][0]["spread_bps"], 51.1, places=1)
        self.assertEqual(self.ledger.report()["positions"], [])
        for broken in ({**wide, "bid": 1000.2}, {**wide, "bid": None}):            # crossed, one-sided
            self.assertIsNone(fleetmod.lt_spread_bps(broken))
        first = plan["queue"][0]["first_try"]
        self.clock = self.broker.now = NOW + timedelta(seconds=40)
        plan = self.run_orders()
        self.assertEqual([q["status"] for q in plan["queue"]], ["bought", "bought"])
        self.assertEqual((plan["queue"][0]["first_try"], plan["queue"][0]["spread_bps"]), (first, 2.0))
        self.assertEqual(self.held("AAA")["qty"], 39)                    # half size: 3.96 % of Rs 10 lakh

    def test_a_quote_stamped_when_it_arrived_is_fresh(self):
        # 16 Dec 2026: Upstox, the lead quote provider, stamps a quote with the moment it arrived, after the pass's
        # clock reading, and every buy failed NO_FRESH_QUOTE all day. Here the clock moves on 2 s with every reading
        # and a book takes 6 s to arrive: both buys go through, none is refused as stale.
        ticks = {"n": 0}

        def moving(steps=1):
            ticks["n"] += steps
            return NOW + timedelta(seconds=2 * ticks["n"])
        book = self.broker.depth

        def slow_depth(ticker):
            moving(3)
            return book(ticker)
        self.fleet.clock = moving
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 24, "sell": [],
                                "queue": self.queue("AAA", "BBB")}
        with mock.patch.object(self.broker, "quotes", lambda tickers: {t: {"stamp": moving().timestamp(), "price": 1000.0} for t in tickers}), \
                mock.patch.object(self.broker, "depth", slow_depth):
            plan = self.run_orders()
        self.assertEqual([(q["status"], q.get("note")) for q in plan["queue"]], [("bought", None)] * 2)
        self.assertEqual(sorted(p["symbol"] for p in self.ledger.report()["positions"]), ["AAA", "BBB"])
        # a quote that really is old still waits
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 24, "sell": [],
                                "queue": self.queue("CCC")}
        with mock.patch.object(self.broker, "quotes", lambda tickers: {t: {"stamp": moving().timestamp() - 40, "price": 1000.0} for t in tickers}):
            plan = self.run_orders()
        self.assertEqual([(q["status"], q["note"]) for q in plan["queue"]], [("retry", "NO_FRESH_QUOTE")])

    def test_new_attempt_replaces_old_check_detail_and_keeps_real_vetoes(self):
        self.store[LT.STATE] = {"for": "2026-11-23", "weight": 0.95 / 24, "queue": self.queue("AAA")}
        controls = self.store["controls.json"]["symbols"]["AAA"]
        controls["surveillance"] = True
        row = self.run_orders()["queue"][0]
        self.assertEqual((row["note"], row["check_detail"]), ("MARKET_CONTROLS", "Surveillance flag active"))
        controls["surveillance"] = False                                 # a flagged stock is not asked for a quote at all
        self.clock = self.broker.now = NOW + timedelta(seconds=40)
        with mock.patch.object(self.broker, "quotes", return_value={}):
            row = self.run_orders()["queue"][0]
        self.assertEqual((row["note"], row["check_detail"]), ("NO_FRESH_QUOTE", "Quote unavailable"))
        self.assertNotIn("spread_bps", row)
        self.assertFalse(self.ledger.report()["positions"])
        self.clock = self.broker.now = NOW + timedelta(seconds=80)
        row = self.run_orders()["queue"][0]
        self.assertEqual(row["status"], "bought")
        self.assertNotIn("check_detail", row)

    def test_a_stock_under_surveillance_waits_without_any_request(self):
        # 22 Dec 2026: three flagged stocks were asked about 1,365 times (1,442 of the day's 1,506 FYERS requests)
        self.store[LT.STATE] = {"for": "2026-11-23", "weight": 0.95 / 24, "queue": self.queue("AAA", "BBB")}
        flag = self.store["controls.json"]["symbols"]["AAA"]
        flag["surveillance"] = True
        asked = []
        for name in ("quotes", "depth"):
            real = getattr(self.broker, name)
            patch = mock.patch.object(self.broker, name, lambda x, name=name, real=real: asked.append((name, str(x))) or real(x))
            patch.start()
            self.addCleanup(patch.stop)
        with self.ledger.tx() as db:
            before = db.execute("SELECT count(*) FROM events").fetchone()[0]
        for i in range(1, 4):
            plan = self.run_orders()
            self.clock = self.broker.now = NOW + timedelta(seconds=30 * i)
        self.assertEqual([(q["symbol"], q["status"]) for q in plan["queue"]], [("AAA", "retry"), ("BBB", "bought")])
        self.assertEqual((plan["queue"][0]["note"], plan["queue"][0]["check_detail"], plan["queue"][0]["tries"]),
                         ("MARKET_CONTROLS", "Surveillance flag active", 3))
        self.assertFalse([a for a in asked if "AAA" in a[1]])
        with self.ledger.tx() as db:
            rows = db.execute("SELECT count(*), sum(symbol='AAA') FROM events").fetchone()
        self.assertGreater(rows[0], before)                              # BBB's order is on record, nothing for AAA
        self.assertFalse(rows[1])
        # yesterday's list says nothing about today: the usual checks run (and refuse, as the list is not fresh)
        self.store["controls.json"]["session_date"] = "2026-11-20"
        plan = self.run_orders()
        self.assertIn("MARKET_CONTROLS", plan["queue"][0]["note"])
        self.assertEqual(plan["queue"][0]["check_detail"].split(" · ")[0], "Exchange checks missing for this session")
        # the flag is lifted: bought on the next pass
        self.store["controls.json"]["session_date"] = "2026-11-23"
        flag["surveillance"] = False
        self.clock = self.broker.now = NOW + timedelta(seconds=150)
        self.assertEqual(self.run_orders()["queue"][0]["status"], "bought")

    def test_a_one_sided_book_waits_and_is_tried_again(self):
        # 22 Dec 2026, 11:35: one moment without sellers dropped RATNAVEER from the queue until the next review
        for text in ("One-sided or crossed FYERS order book", "One-sided or crossed Upstox order book"):
            with self.subTest(text=text):
                self.store[LT.STATE] = {"for": "2026-11-23", "weight": 0.95 / 24, "queue": self.queue("CCC")}
                with mock.patch.object(self.broker, "depth", side_effect=ValueError(text)):
                    plan = self.run_orders()
                self.assertEqual((plan["queue"][0]["status"], plan["queue"][0]["note"]), ("retry", "WIDE_SPREAD"))
                self.assertFalse(plan.get("log"))
        self.clock = self.broker.now = NOW + timedelta(seconds=40)
        self.assertEqual(self.run_orders()["queue"][0]["status"], "bought")

    def test_a_blend_plan_tags_its_buys(self):
        # 15 Dec 2026: buys from a blend plan are momentum_v2, so P&L can tell them from Clenow's (momentum_v1)
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 24, "sell": [],
                                "rule": "momentum_v2", "ranking": "blend", "queue": self.queue("AAA")}
        self.run_orders()
        lt = self.held("AAA")["longterm"]
        self.assertEqual((lt["rule"], lt["ranking"], lt["rank"]), ("momentum_v2", "blend", 1))

    def test_buys_only_from_today_s_plan(self):
        self.store[LT.STATE] = {"for": "2026-11-20", "as_of": "2026-11-19", "sell": [], "queue": self.queue("AAA")}
        asyncio.run(fleetmod.longterm_orders(self.fleet, self.clock))
        self.assertEqual(self.ledger.report()["positions"], [])

    def test_a_stock_held_intraday_is_retried_and_a_failed_check_is_dropped(self):
        self.assertEqual(self.ledger.entry(T.long_proposal(symbol="AAA", bar_time=5), T.APPROVE,
                                           T.market(leverage=5.0, max_correlation=0.1, sector="Z"), NOW), "APPROVED")
        self.store["controls.json"]["symbols"]["BBB"]["surveillance"] = True        # under surveillance today
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 12, "sell": [],
                                "queue": self.queue("AAA", "BBB", "CCC")}
        plan = self.run_orders()
        self.assertEqual([(q["symbol"], q["status"]) for q in plan["queue"]], [("AAA", "retry"), ("BBB", "retry"), ("CCC", "bought")])
        self.assertIn("ALREADY_LONG", plan["queue"][0]["note"])
        self.assertIn("MARKET_CONTROLS", plan["queue"][1]["note"])

    def test_fyers_not_answering_is_tried_again_not_dropped(self):
        # 9 Dec 2026, 10:28: one FYERS outage dropped the whole first build, and the book stayed in cash for days
        for exc in (ValueError("FYERS did not answer twice (unreachable: network) on data/quotes"),
                    ValueError("FYERS HTTP 503 on data/quotes"), ValueError("FYERS HTTP 429 on data/depth"),
                    TimeoutError("timed out")):
            with self.subTest(exc=str(exc)):
                self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 12, "sell": [],
                                        "queue": self.queue("AAA", "BBB")}
                with mock.patch.object(self.broker, "quotes", side_effect=exc):
                    plan = self.run_orders()
                # The pass stops at the outage: BBB is not tried (and not dropped) while FYERS is not answering.
                self.assertEqual([(q["status"], q.get("note")) for q in plan["queue"]], [("retry", "NETWORK"), ("queued", None)])
                self.assertEqual(plan["log"], [])
        plan = self.run_orders()                                         # FYERS answers again: both are bought
        self.assertEqual([q["status"] for q in plan["queue"]], ["bought", "bought"])

    def test_any_other_failure_still_drops_the_buy(self):
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "weight": 0.95 / 12, "sell": [],
                                "queue": self.queue("AAA", "BBB")}
        with mock.patch.object(self.broker, "quotes", side_effect=ValueError("FYERS HTTP 400 on data/quotes")):
            plan = self.run_orders()
        self.assertEqual([q["status"] for q in plan["queue"]], ["dropped", "dropped"])
        self.assertEqual(plan["log"][-1]["text"], "Dropped BBB from the buy queue: ERROR FYERS HTTP 400 on data/quotes")

    def test_nothing_is_ordered_in_shadow_mode(self):
        self.store[LT.STATE] = {"for": "2026-11-23", "as_of": "2026-11-20", "sell": [], "queue": self.queue("AAA")}
        with mock.patch.dict(CONFIG, {"longterm": {**CFG, "mode": "shadow"}}), \
                mock.patch.object(LT, "refresh", lambda ledger, now: self.store[LT.STATE]):
            asyncio.run(fleetmod.longterm_step(self.fleet, {}))
        self.assertEqual(self.ledger.report()["positions"], [])


# ============================================================================================ 15 Dec 2026: the research lab
class ResearchLab(unittest.TestCase):
    """The owner's CNC research lab (15 Dec 2026), live, nothing in shadow: half-size holdings, a plan only from
    complete daily candles, missing data never sells, and (FleetOrders) a spread check on buys."""

    def test_half_size_is_half_of_95_percent_over_12(self):
        self.assertAlmostEqual(LT.weight({**CFG, "size_scale": 0.5}), 0.95 / 12 / 2)
        self.assertAlmostEqual(LT.weight({**CFG, "size_scale": 0.5}) * 1_000_000, 39583.33, places=2)
        self.assertAlmostEqual(LT.weight(CFG), 0.95 / 12)                    # the default stays full size
        self.assertAlmostEqual(LT.weight({k: v for k, v in CFG.items() if k != "size_scale"}), 0.95 / 12)

    def test_unusable_settings_fall_back_to_the_defaults(self):
        for bad in (0, -0.5, 1.5, "half", None, float("nan")):
            with self.subTest(bad=bad), mock.patch.dict(CONFIG, {"longterm": {"size_scale": bad, "min_coverage": bad}}):
                s = LT.settings()
                self.assertEqual((s["size_scale"], s["min_coverage"]), (1.0, 0.9))
        for bad in (0, -1, "wide", None, float("inf")):
            with self.subTest(bad=bad), mock.patch.dict(CONFIG, {"longterm": {"max_spread_bps": bad}}):
                self.assertEqual(LT.settings()["max_spread_bps"], 20.0)
        with mock.patch.dict(CONFIG, {"longterm": {"size_scale": 0.5, "min_coverage": 0.8, "max_spread_bps": 15}}):
            s = LT.settings()
            self.assertEqual((s["size_scale"], s["min_coverage"], s["max_spread_bps"]), (0.5, 0.8, 15.0))
        for bad, want in (("magic", "clenow"), (None, "clenow"), ("blend", "blend"), ("clenow", "clenow")):
            with self.subTest(ranking=bad), mock.patch.dict(CONFIG, {"longterm": {"ranking": bad}}):
                self.assertEqual(LT.settings()["ranking"], want)
                self.assertEqual(LT.rule_for(), "momentum_v2" if want == "blend" else "momentum_v1")

    def test_a_holding_with_missing_closes_is_never_sold_and_keeps_its_slot(self):
        ranked = rows_of(*[(f"S{i}", f"X{i}") for i in range(30)])
        held = [{"symbol": s, "sector": sec, "product": "CNC", "exit_policy": "longterm"}
                for s, sec in (("GAP", "X1"), ("NOROW", "Y"), ("S26", "X26"))]
        gap = {"GAP": {"symbol": "GAP", "sector": "X1", "close": None, "sma": None,
                       "why_not": "missing closes in the last 90 sessions"}}
        p = LT.build(snap("2026-11-30", ranked, gap), held, CFG, {"review_month": "2026-11", "checked_week": "2026-W49"},
                     datetime(2026, 11, 30, 19, 0, tzinfo=IST), coverage={"share": 0.97})
        self.assertEqual((p["why"], p["coverage"]), ("monthly review", {"share": 0.97}))
        self.assertEqual({s["symbol"]: s["code"] for s in p["sell"]}, {"S26": "lt_rank"})   # a rank still sells
        self.assertEqual([q["symbol"] for q in p["queue"]], [f"S{i}" for i in range(10)])    # GAP, NOROW keep slots
        info = {h["symbol"]: (h["data_gap"], h["why_not"]) for h in p["holdings"]}
        self.assertEqual(info["GAP"], (True, "missing closes in the last 90 sessions"))
        self.assertEqual(info["NOROW"], (True, "no daily candles"))
        self.assertEqual(info["S26"], (False, None))
        json.dumps(p, allow_nan=False)

    def test_coverage_measures_the_session_against_a_usual_day(self):
        days = [date(2026, 8, 3) + timedelta(days=i) for i in range(80)]
        c = np.ones((80, 100))
        c[60:65, 10:] = np.nan                                         # five broken days: 10 of 100 stocks
        c[-1, 50:] = np.nan                                            # the last day: 50 of 100
        cov = LT.coverage({"cal": days, "c": c})
        self.assertEqual((cov["day"], cov["bars"], cov["usual"], cov["share"]), (days[-1].isoformat(), 50, 100, 0.5))
        self.assertEqual(LT.coverage({"cal": days, "c": c}, t=78)["share"], 1.0)    # broken days never lower the bar
        self.assertEqual(LT.coverage({"cal": days, "c": c}, t=62)["share"], 0.1)
        self.assertIsNone(LT.coverage({"cal": days[:1], "c": c[:1]})["share"])      # no history: no verdict
        # the last 5 sessions: the least complete one, the earliest on a tie
        five = LT.coverage({"cal": days, "c": c}, t=66, days=5)
        self.assertEqual((five["day"], five["share"]), (days[62].isoformat(), 0.1))
        self.assertEqual(LT.coverage({"cal": days, "c": c}, t=78, days=5)["share"], 1.0)
        self.assertEqual(LT.coverage({"cal": days, "c": c}, days=5)["share"], 0.5)

    def test_the_plan_waits_for_complete_candles_and_never_trades_on_a_partial_day(self):
        # 11 and 14 Dec 2026: the evening download stopped after about 140 of the usual 1,227 stocks
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "candles.db"
        write_archive(db)
        ts = int(datetime(2026, 12, 8, 9, 15, tzinfo=IST).timestamp())
        keep = ("NSE:NIFTY50-INDEX", "UP1", "UP2")
        con = sqlite3.connect(db)
        gone = con.execute("SELECT * FROM candles WHERE ts=? AND symbol NOT IN (?,?,?)", (ts, *keep)).fetchall()
        con.execute("DELETE FROM candles WHERE ts=? AND symbol NOT IN (?,?,?)", (ts, *keep))
        con.commit()
        con.close()
        store, ledger = {}, mock.Mock()
        ledger.report.return_value = {"positions": []}
        LT._COVERAGE_WAIT.clear()
        self.addCleanup(LT._COVERAGE_WAIT.clear)
        read, now = (lambda n, d: store.get(n, d)), datetime(2026, 12, 8, 19, 0, tzinfo=IST)
        with mock.patch.dict(CONFIG, {"longterm": {"mode": "paper"}}), mock.patch.object(LT, "sectors", lambda: SECTORS):
            out = LT.refresh(ledger, now, read=read, write=store.__setitem__, path=db)
            self.assertIn("Waiting for complete daily candles: 2 stocks have the 08 Dec close, a usual day has 7 (29 %",
                          out["waiting"])
            self.assertNotIn("for", store[LT.STATE])                     # no plan: no review, no queue, no sale
            self.assertEqual(store[LT.STATE]["coverage"]["bars"], 2)
            ledger.report.assert_not_called()
            with mock.patch.object(LT, "load_daily", side_effect=AssertionError("reloaded within 5 minutes")):
                again = LT.refresh(ledger, now + timedelta(minutes=2), read=read, write=store.__setitem__, path=db)
            self.assertEqual(again["waiting"], out["waiting"])
            con = sqlite3.connect(db)
            con.executemany("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", gone)
            con.commit()
            con.close()
            out = LT.refresh(ledger, now + timedelta(minutes=6), read=read, write=store.__setitem__, path=db)
        self.assertEqual((out["for"], out["why"], out["waiting"]), ("2026-12-09", "first build", None))
        self.assertEqual((out["coverage"]["bars"], out["coverage"]["share"]), (7, 1.0))
        self.assertEqual([q["symbol"] for q in out["queue"]], ["UP1", "SPLIT", "UP2"])

    def test_an_earlier_session_still_filling_also_holds_the_plan(self):
        # the evening run can bring today's close for every stock while 11 / 14 Dec are still missing: a hole in the
        # last 90 closes would keep most stocks out of the ranking, so the plan waits for those sessions too
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "candles.db"
        write_archive(db)
        keep = ("NSE:NIFTY50-INDEX", "UP1", "UP2")
        con = sqlite3.connect(db)
        ts = sorted(r[0] for r in con.execute("SELECT DISTINCT ts FROM candles WHERE symbol=?", (keep[0],)))[-3]
        gone = con.execute("SELECT * FROM candles WHERE ts=? AND symbol NOT IN (?,?,?)", (ts, *keep)).fetchall()
        con.execute("DELETE FROM candles WHERE ts=? AND symbol NOT IN (?,?,?)", (ts, *keep))
        con.commit()
        con.close()
        store, ledger = {}, mock.Mock()
        ledger.report.return_value = {"positions": []}
        LT._COVERAGE_WAIT.clear()
        self.addCleanup(LT._COVERAGE_WAIT.clear)
        read, now = (lambda n, d: store.get(n, d)), datetime(2026, 12, 8, 19, 0, tzinfo=IST)
        with mock.patch.dict(CONFIG, {"longterm": {"mode": "paper"}}), mock.patch.object(LT, "sectors", lambda: SECTORS):
            out = LT.refresh(ledger, now, read=read, write=store.__setitem__, path=db)
            self.assertIn("2 stocks have the 04 Dec close, a usual day has 7 (29 %; a plan needs 90 % on each of the last "
                          "5 sessions)", out["waiting"])
            self.assertNotIn("for", store[LT.STATE])
            con = sqlite3.connect(db)
            con.executemany("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", gone)
            con.commit()
            con.close()
            out = LT.refresh(ledger, now + timedelta(minutes=6), read=read, write=store.__setitem__, path=db)
        self.assertEqual((out["for"], out["why"], out["waiting"]), ("2026-12-09", "first build", None))
        self.assertEqual([q["symbol"] for q in out["queue"]], ["UP1", "SPLIT", "UP2"])


    # ---------------------------------------------------------------------- 15 Dec 2026: the blend goes live
    def test_percentile_is_the_midrank(self):
        np.testing.assert_allclose(LT.percentile([2, 1, 2]), [2.5 / 3, 1 / 3, 2.5 / 3])     # the lab's own check
        np.testing.assert_allclose(LT.percentile([3.0, 1.0, 2.0]), [1, 1 / 3, 2 / 3])          # rank / n

    def test_the_blend_ranks_by_the_lab_formula(self):
        n, syms = 300, ["A", "B", "C", "D", "GAP", "NEW"]
        rng = np.random.default_rng(7)
        c = 100 * np.exp(np.cumsum(rng.normal(0, 0.012, (n, 6)) + [0.004, 0.001, 0.003, 0.002, 0.003, 0.003], axis=0))
        c[:, 3] = c[:, 2]                                   # D: the same closes and score as C, a tie
        c[n - 200, 4] = np.nan                              # GAP: one close missing 200 sessions ago
        c[:n - 260, 5] = np.nan                             # NEW: listed 260 sessions ago
        panel = {"cal": [date(2025, 1, 1) + timedelta(days=i) for i in range(n)], "symbols": syms, "c": c}
        clenow = {"A": 2.0, "B": 0.5, "C": 1.5, "D": 1.5, "GAP": 3.0, "NEW": 2.5}
        rows = {s: {"symbol": s, "score": clenow[s], "why_not": None} for s in syms}
        ranked = sorted(rows.values(), key=lambda r: -r["score"])
        for i, r in enumerate(ranked):
            r["rank"] = i + 1
        snap = LT.blend({"rows": rows, "ranked": ranked}, panel)
        # the formula written out: 0.50 P(Clenow) + 0.25 P(M6) + 0.25 P(M12), Mk = log(C[t-21]/C[t-21-k]) / max(.08, vol)
        ok = ["A", "B", "C", "D"]
        logp = np.log(c[-274:, [syms.index(x) for x in ok]])
        vol = np.maximum(np.diff(logp[:-21], axis=0).std(axis=0, ddof=1) * np.sqrt(252), 0.08)
        m6, m12 = (logp[-22] - logp[-148]) / vol, (logp[-22] - logp[-274]) / vol
        want = 0.5 * LT.percentile([clenow[x] for x in ok]) + 0.25 * LT.percentile(m6) + 0.25 * LT.percentile(m12)
        order = [ok[i] for i in sorted(range(4), key=lambda i: (-want[i], ok[i]))]
        self.assertEqual([r["symbol"] for r in snap["ranked"]], order)
        self.assertEqual([r["rank"] for r in snap["ranked"]], [1, 2, 3, 4])
        self.assertEqual(order.index("D"), order.index("C") + 1)                   # a tie goes by the symbol
        for i, x in enumerate(ok):
            self.assertAlmostEqual(rows[x]["score"], want[i], delta=1e-6)
            self.assertAlmostEqual(rows[x]["m12"], m12[i], delta=1e-4)
            self.assertAlmostEqual(rows[x]["r6"], math.expm1(logp[-22, i] - logp[-148, i]), delta=1e-4)
            self.assertEqual(rows[x]["clenow"], clenow[x])
        # a gap is missing data (a holding keeps its slot); a shorter listing is a rule (not ranked)
        self.assertEqual((rows["GAP"]["rank"], rows["GAP"]["score"], rows["GAP"]["why_not"], LT.is_data_gap(rows["GAP"])),
                         (None, None, "missing closes in the last 274 sessions", True))
        self.assertEqual((rows["NEW"]["rank"], LT.is_data_gap(rows["NEW"])), (None, False))
        self.assertTrue(rows["NEW"]["why_not"].startswith("under 274 sessions of history"))
        self.assertEqual(rows["GAP"]["clenow"], 3.0)
        # under 274 sessions in the archive: nothing can be ranked
        short = {"cal": panel["cal"][-200:], "symbols": syms, "c": c[-200:]}
        rows2 = {x: {"symbol": x, "score": 1.0, "why_not": None, "rank": 1} for x in ("A", "B")}
        self.assertEqual(LT.blend({"rows": rows2, "ranked": list(rows2.values())}, short)["ranked"], [])

    def test_a_blend_plan_ranks_its_queue_by_the_blend(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        db = Path(tmp.name) / "candles.db"
        write_archive(db)
        store, ledger = {}, mock.Mock()
        ledger.report.return_value = {"positions": []}
        LT._COVERAGE_WAIT.clear()
        self.addCleanup(LT._COVERAGE_WAIT.clear)
        read, now = (lambda n, d: store.get(n, d)), datetime(2026, 12, 8, 19, 0, tzinfo=IST)
        with mock.patch.dict(CONFIG, {"longterm": {"mode": "paper", "ranking": "blend"}}), \
                mock.patch.object(LT, "sectors", lambda: SECTORS):
            out = LT.refresh(ledger, now, read=read, write=store.__setitem__, path=db)
            panel = LT.load_daily(now, db)
            want = LT.blend(LT.snapshot(panel, LT.settings(), SECTORS), panel)["ranked"]
        self.assertEqual((out["rule"], out["ranking"], out["why"]), ("momentum_v2", "blend", "first build"))
        self.assertEqual([q["symbol"] for q in out["queue"]], [r["symbol"] for r in want][:12])
        self.assertEqual([t["symbol"] for t in out["top"]], [r["symbol"] for r in want])
        top = out["top"][0]
        self.assertTrue(0 < top["score"] <= 1 and top["clenow"] > 0 and top["m6"] is not None and top["r12"] is not None)
        self.assertEqual(out["queue"][0]["score"], top["score"])
        json.dumps(out, allow_nan=False)


class Routing(unittest.TestCase):
    def test_trend_tier_longs_follow_the_setting(self):
        for route, product in (("mis", "MIS"), ("cnc", "CNC"), ("off", None)):
            with mock.patch.dict(CONFIG, {"longterm": {"trend_tier": route}}):
                self.assertEqual(LT.signal_product({"tier": "TREND"}), product)
                self.assertEqual(LT.signal_product({"tier": "POTENTIAL"}), "MIS")

    def test_the_shipped_rules_fit_the_long_term_book(self):
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "india.json").read_text())
        lt, book = cfg["longterm"], cfg["books"]["delivery"]
        self.assertEqual((lt["mode"], lt["trend_tier"]), ("paper", "mis"))
        self.assertEqual((lt["holdings"], lt["sector_cap"]), (book["open_cap"], book["sector_cap"]))
        self.assertLessEqual(min(lt["weight_cap"], lt["invest"] / lt["holdings"]), book["position_cap"])
        self.assertLessEqual(lt["invest"], book["max_exposure"])
        # 15 Dec 2026, the owner after the CNC research lab: half size, complete candles, a spread check
        self.assertEqual((lt["size_scale"], lt["min_coverage"], lt["max_spread_bps"]), (0.5, 0.9, 20))
        # later the same day: "Make blend live"
        self.assertEqual((lt["ranking"], LT.rule_for({**LT.DEFAULTS, **lt})), ("blend", "momentum_v2"))
        self.assertAlmostEqual(LT.weight({**LT.DEFAULTS, **lt}), 0.95 / 12 / 2)


if __name__ == "__main__":
    unittest.main()
