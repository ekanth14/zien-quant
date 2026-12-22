"""Tests for the paper simulator's two trade directions. Run from the project folder:

    python -m unittest discover -s tests -v

Everything here is paper: a temporary SQLite ledger, no broker, no network, no orders.
"""
import json
import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from india_terminal import directions                                    # noqa: E402
from india_terminal.ledger import Ledger                                 # noqa: E402
from india_terminal.market import CONFIG, IST, charges_inr               # noqa: E402

NAV0 = CONFIG["risk"]["initial_nav"]
OPEN = datetime(2026, 11, 23, 10, 30, tzinfo=IST)          # a Monday inside the continuous session
APPROVE = {"verdict": "APPROVE", "conviction": 8}


def market(**kw):
    base = dict(fresh=True, exclusions=[], halted=False, lower=50.0, upper=2000.0, sector="Energy", max_correlation=None,
                adv=5e9, multiplier=1.0, short_ok=True)
    return {**base, **kw}


def long_proposal(**kw):
    p = dict(symbol="RELIANCE", entry=1000.0, stop=990.0, target=1030.0, product="MIS", expires=(OPEN + timedelta(hours=4)).isoformat(),
             tier="LIQUID", strategy="test", confidence=.7, features={}, bar_time=1)
    return {**p, **kw}


def short_proposal(**kw):
    p = dict(symbol="RELIANCE", direction="SHORT", entry=1000.0, stop=1010.0, target=970.0, product="MIS",
             expires=(OPEN + timedelta(hours=4)).isoformat(), tier="LIQUID", strategy="test", confidence=.7, features={}, bar_time=1)
    return {**p, **kw}


def bar(t, o, h, l, c):
    return {"t": t, "o": o, "h": h, "l": l, "c": c}


sys.path.insert(0, str(Path(__file__).resolve().parent))
from feature_switches import single_pot                                # noqa: E402

setUpModule, tearDownModule = single_pot()   # one account for every position; the two books are tested in test_books

class Base(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.dir.name) / "paper.db")
        self.ledger.control("start", OPEN)
        self.bar_t = int(OPEN.timestamp())

    def tearDown(self):
        self.dir.cleanup()

    def later(self, minutes=5):
        return OPEN + timedelta(minutes=minutes)

    def enter(self, proposal, **kw):
        return self.ledger.entry(proposal, kw.pop("decision", APPROVE), kw.pop("mkt", market()), kw.pop("now", OPEN))

    def tick(self, o, h, l, c, minutes=5, band=(50.0, 2000.0)):
        self.bar_t += 60
        self.ledger.quote("RELIANCE", bar(self.bar_t, o, h, l, c), self.later(minutes), lower=band[0], upper=band[1])

    def report(self):
        return self.ledger.report()

    def fills(self):
        return self.report()["fills"]


class LongFlow(Base):
    def test_long_buys_first_then_sells_at_target(self):
        self.assertEqual(self.enter(long_proposal()), "APPROVED")
        pos = self.report()["positions"][0]
        self.assertEqual((pos["direction"], pos["entry_side"], pos["exit_side"], pos["status"]), ("LONG", "BUY", "SELL", "OPEN"))
        qty = pos["qty"]
        self.assertGreater(qty, 0)
        self.tick(1005, 1035, 1004, 1030)                                    # the high reaches the target
        rep = self.report()
        self.assertEqual(rep["positions"], [])
        t = rep["trades"][0]
        self.assertEqual((t["reason"], t["exit"], t["direction"], t["status"]), ("target", 1030.0, "LONG", "CLOSED"))
        self.assertAlmostEqual(t["gross"], 30.0 * qty)
        fees = charges_inr("MIS", "BUY", 1000.0, qty)["total"] + charges_inr("MIS", "SELL", 1030.0, qty)["total"]
        self.assertAlmostEqual(t["charges"], fees, places=2)
        self.assertAlmostEqual(t["net"], 30.0 * qty - fees, places=2)
        self.assertEqual([(f["side"], f["leg"]) for f in rep["fills"]], [("BUY", "ENTRY"), ("SELL", "EXIT")])
        self.assertAlmostEqual(rep["nav"], NAV0 + t["net"], places=2)

    def test_long_stop_loss_exits_at_the_stop(self):
        self.enter(long_proposal())
        self.tick(998, 999, 985, 988)
        t = self.report()["trades"][0]
        self.assertEqual((t["reason"], t["exit"]), ("stop", 990.0))
        self.assertLess(t["net"], 0)
        self.assertLess(t["gross"], 0)

    def test_long_gap_down_fills_at_the_open_not_the_stop(self):
        self.enter(long_proposal())
        self.tick(970, 975, 965, 972)
        t = self.report()["trades"][0]
        self.assertEqual((t["reason"], t["exit"]), ("gap_stop", 970.0))

    def test_long_ambiguous_bar_takes_the_stop_first(self):
        self.enter(long_proposal())
        self.tick(1000, 1040, 980, 1000)                                     # touches both stop and target
        self.assertEqual(self.report()["trades"][0]["reason"], "stop")

    def test_long_unchanged_rejections(self):
        self.assertIn("BAND_OR_BRACKET", self.enter(long_proposal(stop=1010.0, target=990.0, bar_time=2)))   # a short's bracket on a long
        self.assertIn("STOP_FLOOR", self.enter(long_proposal(stop=999.0, bar_time=3)))
        self.assertIn("DEBATE", self.enter(long_proposal(bar_time=4), decision={"verdict": "REJECT", "conviction": 9}))
        self.assertEqual(self.report()["positions"], [])


class ShortFlow(Base):
    def test_short_sells_first_then_buys_to_cover_at_target(self):
        self.assertEqual(self.enter(short_proposal()), "APPROVED")
        pos = self.report()["positions"][0]
        self.assertEqual((pos["direction"], pos["entry_side"], pos["exit_side"], pos["status"]), ("SHORT", "SELL", "BUY", "OPEN"))
        qty = pos["qty"]
        self.tick(995, 996, 965, 968)                                        # the low reaches the target
        rep = self.report()
        t = rep["trades"][0]
        self.assertEqual((t["reason"], t["exit"], t["direction"], t["entry_side"], t["exit_side"]), ("target", 970.0, "SHORT", "SELL", "BUY"))
        self.assertAlmostEqual(t["gross"], 30.0 * qty)                       # a falling price is a gain on a short
        sell_fee = charges_inr("MIS", "SELL", 1000.0, qty)
        buy_fee = charges_inr("MIS", "BUY", 970.0, qty)
        self.assertGreater(sell_fee["stt"], 0)                                # STT is charged on the opening sell
        self.assertEqual(sell_fee["stamp"], 0)
        self.assertGreater(buy_fee["stamp"], 0)                               # stamp duty on the covering buy
        self.assertAlmostEqual(t["entry_fee"], sell_fee["total"], places=2)
        self.assertAlmostEqual(t["exit_fee"], buy_fee["total"], places=2)
        self.assertAlmostEqual(t["net"], 30.0 * qty - sell_fee["total"] - buy_fee["total"], places=2)
        self.assertEqual([(f["side"], f["leg"], f["direction"]) for f in rep["fills"]], [("SELL", "ENTRY", "SHORT"), ("BUY", "EXIT", "SHORT")])
        self.assertAlmostEqual(rep["nav"], NAV0 + t["net"], places=2)
        self.assertEqual(rep["positions"], [])

    def test_short_stop_loss_exits_above_the_entry(self):
        self.enter(short_proposal())
        self.tick(1002, 1015, 1001, 1012)
        t = self.report()["trades"][0]
        self.assertEqual((t["reason"], t["exit"]), ("stop", 1010.0))
        self.assertLess(t["gross"], 0)
        self.assertLess(t["net"], t["gross"])                                 # fees make it worse still

    def test_short_gap_up_fills_at_the_open_worse_than_the_stop(self):
        self.enter(short_proposal())
        self.tick(1030, 1035, 1028, 1032)
        t = self.report()["trades"][0]
        self.assertEqual((t["reason"], t["exit"]), ("gap_stop", 1030.0))
        self.assertLess(t["net"], 0)

    def test_short_gap_down_through_the_target_fills_at_the_open(self):
        self.enter(short_proposal())
        self.tick(960, 962, 955, 958)
        t = self.report()["trades"][0]
        self.assertEqual((t["reason"], t["exit"]), ("gap_target", 960.0))
        self.assertGreater(t["gross"], 0)

    def test_short_ambiguous_bar_takes_the_stop_first(self):
        self.enter(short_proposal())
        self.tick(1000, 1020, 960, 1000)
        self.assertEqual(self.report()["trades"][0]["reason"], "stop")

    def test_short_price_between_stop_and_target_stays_open_and_marks(self):
        self.enter(short_proposal())
        self.tick(1000, 1005, 985, 990)
        rep = self.report()
        pos = rep["positions"][0]
        self.assertEqual(pos["status"], "OPEN")
        self.assertAlmostEqual(pos["gross_unrealised"], 10.0 * pos["qty"])
        self.assertAlmostEqual(pos["unrealised"], 10.0 * pos["qty"] - pos["entry_fee"], places=2)
        self.assertEqual(rep["trades"], [])

    def test_short_is_squared_off_at_the_intraday_cutoff(self):
        self.enter(short_proposal())
        self.tick(998, 1002, 995, 997, minutes=270)                           # 15:00 IST, the MIS square-off
        self.assertEqual(self.report()["trades"][0]["reason"], "square_off")

    def test_short_marks_outside_the_circuit_band_do_not_exit(self):
        self.enter(short_proposal())
        self.tick(1000, 1500, 100, 100, band=(950.0, 1050.0))
        self.assertEqual(len(self.report()["positions"]), 1)

    def test_short_collateral_is_reserved_and_released(self):
        self.enter(short_proposal())
        pos = self.report()["positions"][0]
        cash = self.report()["cash"]
        self.assertAlmostEqual(cash, NAV0 - pos["qty"] * 1000.0 - pos["entry_fee"], places=2)
        self.assertAlmostEqual(self.report()["nav"], NAV0 - pos["entry_fee"], places=2)   # nothing gained or lost yet, only the fee
        self.tick(1000, 1001, 999, 1000)
        self.ledger.close_now("RELIANCE", 1000.0, self.later(10))
        self.assertGreater(self.report()["cash"], cash)


class Rejections(Base):
    def test_short_in_delivery_is_rejected(self):
        self.assertIn("SHORT_REQUIRES_MIS", self.enter(short_proposal(product="CNC")))
        self.assertEqual(self.report()["fills"], [])

    def test_short_needs_the_shortable_flag(self):
        self.assertIn("SHORT_NOT_ALLOWED", self.enter(short_proposal(), mkt=market(short_ok=False)))
        self.assertIn("SHORT_NOT_ALLOWED", self.enter(short_proposal(bar_time=2), mkt=market(short_ok=None)))

    def test_short_with_a_long_bracket_is_rejected(self):
        self.assertIn("BAND_OR_BRACKET", self.enter(short_proposal(stop=990.0, target=1030.0)))

    def test_short_stop_inside_the_floor_is_rejected(self):
        self.assertIn("STOP_FLOOR", self.enter(short_proposal(stop=1003.0)))

    def test_short_stop_above_the_circuit_band_is_rejected(self):
        self.assertIn("BAND_OR_BRACKET", self.enter(short_proposal(), mkt=market(upper=1005.0)))

    def test_short_target_below_costs_is_rejected(self):
        self.assertIn("TARGET_BELOW_COSTS", self.enter(short_proposal(target=999.0, stop=1010.0)))

    def test_one_position_per_stock_in_either_direction(self):
        self.assertEqual(self.enter(long_proposal()), "APPROVED")
        self.assertIn("ALREADY_LONG", self.enter(short_proposal(bar_time=2)))
        self.assertIn("ALREADY_LONG", self.enter(long_proposal(bar_time=3)))
        self.ledger.close_now("RELIANCE", 1000.0, self.later())
        self.assertEqual(self.enter(short_proposal(bar_time=4), now=self.later(90)), "APPROVED")
        self.assertIn("ALREADY_SHORT", self.enter(long_proposal(bar_time=5), now=self.later(91)))

    def test_inactive_halted_and_closed_session(self):
        self.ledger.control("halt", OPEN)
        self.assertIn("INACTIVE", self.enter(short_proposal()))
        self.ledger.control("release", OPEN)
        self.assertIn("INACTIVE", self.enter(short_proposal(bar_time=2)))        # released but not started
        self.ledger.control("start", OPEN)
        after_hours = datetime(2026, 11, 23, 16, 30, tzinfo=IST)
        self.assertIn("SESSION", self.enter(short_proposal(bar_time=3), now=after_hours))
        holiday = datetime(2026, 11, 24, 10, 30, tzinfo=IST)
        self.assertIn("SESSION", self.enter(short_proposal(bar_time=4), now=holiday))

    def test_market_controls_and_debate_gate_shorts_too(self):
        self.assertIn("MARKET_CONTROLS", self.enter(short_proposal(), mkt=market(exclusions=["surveillance"])))
        self.assertIn("MARKET_CONTROLS", self.enter(short_proposal(bar_time=2), mkt=market(halted=True)))
        self.assertIn("DEBATE", self.enter(short_proposal(bar_time=3), decision={"verdict": "REJECT", "conviction": 10}))
        self.assertIn("META_LABEL_SKIP", self.enter(short_proposal(bar_time=4), decision={**APPROVE, "meta_veto": True}))

    def test_duplicate_bar_is_ignored(self):
        self.assertEqual(self.enter(short_proposal()), "APPROVED")
        self.assertEqual(self.enter(short_proposal()), "DUPLICATE")

    def test_daily_entry_cap_counts_short_entries(self):
        cap = CONFIG["risk"]["daily_cap"]
        symbols = [f"S{i:02d}" for i in range(cap + 1)]
        done = 0
        for i, sym in enumerate(symbols):
            res = self.enter(short_proposal(symbol=sym, bar_time=i), mkt=market(sector="S%d" % i, adv=5e9), now=OPEN + timedelta(minutes=i))
            if res == "APPROVED":
                done += 1
                self.ledger.close_now(sym, 1000.0, OPEN + timedelta(minutes=i, seconds=30))
        self.assertEqual(done, cap)
        self.assertIn("DAILY_CAP", self.enter(short_proposal(symbol="ZZZ", bar_time=99), mkt=market(sector="Z"), now=OPEN + timedelta(minutes=cap + 5)))


class InvalidData(Base):
    def test_invalid_proposals_are_refused_without_a_fill(self):
        bad = [short_proposal(entry=float("nan")), short_proposal(stop=float("inf")), short_proposal(target=None),
               short_proposal(entry="1000"), short_proposal(direction="SIDEWAYS"), short_proposal(product="NRML"),
               {k: v for k, v in short_proposal().items() if k != "stop"}, short_proposal(symbol="")]
        for p in bad:
            self.assertIn(self.enter(p), ("INVALID_PROPOSAL", "INVALID_DIRECTION"), p)
        self.assertEqual(self.report()["fills"], [])
        self.assertEqual(self.report()["positions"], [])

    def test_bad_bars_never_move_or_close_a_position(self):
        self.enter(short_proposal())
        for o, h, l, c in [(float("nan"), 1, 1, 1), (1000, 990, 1000, 995), (1000, 1010, 990, -5), (0, 0, 0, 0)]:
            self.tick(o, h, l, c)
        rep = self.report()
        self.assertEqual(len(rep["positions"]), 1)
        self.assertEqual(rep["positions"][0]["mark"], 1000.0)                 # untouched
        self.assertEqual(rep["trades"], [])

    def test_stale_or_repeated_bar_is_ignored(self):
        self.enter(short_proposal())
        stale = bar(int(OPEN.timestamp()) - 5, 1000, 1100, 900, 1000)
        self.ledger.quote("RELIANCE", stale, self.later(), lower=50, upper=2000)
        self.assertEqual(len(self.report()["positions"]), 1)

    def test_close_and_modify_validate_their_inputs(self):
        self.enter(short_proposal())
        with self.assertRaises(ValueError):
            self.ledger.close_now("RELIANCE", float("nan"), self.later())
        with self.assertRaises(ValueError):
            self.ledger.close_now("NOSUCH", 1000.0, self.later())
        with self.assertRaises(ValueError):
            self.ledger.close_now("RELIANCE", 1000.0, datetime(2026, 11, 23, 22, 0, tzinfo=IST))   # market closed
        with self.assertRaises(ValueError):
            self.ledger.modify("RELIANCE", 990.0, 1030.0, self.later())       # a long's bracket on a short
        with self.assertRaises(ValueError):
            self.ledger.modify("RELIANCE", float("nan"), 970.0, self.later())
        with self.assertRaises(ValueError):                                # wider than the risk approved at entry
            self.ledger.modify("RELIANCE", 1015.0, 960.0, self.later())
        self.assertEqual(self.ledger.modify("RELIANCE", 1008.0, 960.0, self.later())["stop"], 1008.0)   # tighter: fine

    def test_modify_a_long_keeps_its_original_rule(self):
        self.enter(long_proposal())
        with self.assertRaises(ValueError):
            self.ledger.modify("RELIANCE", 1010.0, 990.0, self.later())
        with self.assertRaises(ValueError):                                # wider than the risk approved at entry
            self.ledger.modify("RELIANCE", 985.0, 1040.0, self.later())
        p = self.ledger.modify("RELIANCE", 992.0, 1040.0, self.later())
        self.assertEqual((p["target"], p["initial_stop"], len(p["stop_changes"])), (1040.0, 990.0, 1))


class Accounting(Base):
    def test_long_and_short_together_net_correctly(self):
        self.assertEqual(self.enter(long_proposal(symbol="AAA", bar_time=1), mkt=market(sector="A")), "APPROVED")
        self.assertEqual(self.enter(short_proposal(symbol="BBB", bar_time=2), mkt=market(sector="B", max_correlation=.2)), "APPROVED")
        rep = self.report()
        self.assertEqual({p["symbol"]: p["direction"] for p in rep["positions"]}, {"AAA": "LONG", "BBB": "SHORT"})
        self.ledger.quote("AAA", bar(self.bar_t + 60, 1000, 1004, 1000, 1004), self.later(), lower=50, upper=2000)
        self.ledger.quote("BBB", bar(self.bar_t + 60, 1000, 1000, 996, 996), self.later(), lower=50, upper=2000)
        self.ledger.close_now("AAA", 1004.0, self.later(10))
        self.ledger.close_now("BBB", 996.0, self.later(10))
        rep = self.report()
        self.assertEqual(rep["positions"], [])
        self.assertAlmostEqual(rep["nav"], NAV0 + sum(t["net"] for t in rep["trades"]), places=2)
        self.assertAlmostEqual(rep["cash"], rep["nav"], places=2)
        self.assertEqual(rep["by"]["direction"].keys(), {"LONG", "SHORT"})
        self.assertEqual(rep["by_direction"]["LONG"]["closed"], 1)
        self.assertEqual(rep["by_direction"]["SHORT"]["closed"], 1)
        for t in rep["trades"]:
            self.assertAlmostEqual(t["net"], t["gross"] - t["charges"], places=2)
            self.assertAlmostEqual(t["charges"], t["entry_fee"] + t["exit_fee"], places=2)

    def test_a_short_loss_that_breaches_the_daily_limit_halts_the_fleet(self):
        self.assertEqual(self.enter(short_proposal(entry=1000.0, stop=1010.0, target=970.0), mkt=market(adv=5e10)), "APPROVED")
        self.tick(1100, 1100, 1100, 1100)                                     # a huge gap up: far beyond the stop
        ctrl = self.ledger.controls()
        trade = self.report()["trades"][0]
        self.assertEqual(trade["reason"], "gap_stop")
        self.assertLess(trade["net"], 0)
        self.assertEqual(bool(ctrl["halted"]), self.report()["nav"] <= NAV0 * (1 - CONFIG["risk"]["loss_limit"]))


class LegacyRecords(Base):
    """Positions, trades and fills saved before directions existed must keep working, as longs."""

    def legacy_rows(self):
        entry_fee = charges_inr("MIS", "BUY", 1000.0, 100)["total"]
        position = dict(symbol="OLDCO", entry=1000.0, stop=990.0, target=1030.0, product="MIS", expires=OPEN.isoformat(), tier="LIQUID",
                        strategy="old", confidence=.7, features={}, bar_time=7, opened=OPEN.isoformat(), qty=100, sector="Energy",
                        buy_fee=entry_fee, mark=1010.0, last_bar=int(OPEN.timestamp()), meta={})
        sell = charges_inr("MIS", "SELL", 1020.0, 80)["total"]
        buy = charges_inr("MIS", "BUY", 1000.0, 80)["total"]
        trade = dict(symbol="DONECO", entry=1000.0, stop=990.0, target=1030.0, product="MIS", tier="LIQUID", qty=80, sector="IT",
                     opened=(OPEN - timedelta(days=1)).isoformat(), buy_fee=buy, exit=1020.0, closed=(OPEN - timedelta(days=1, hours=-1)).isoformat(),
                     reason="target", charges=buy + sell, net=(1020.0 - 1000.0) * 80 - buy - sell)
        fill = dict(symbol="DONECO", side="BUY", product="MIS", price=1000.0, qty=80, charges=charges_inr("MIS", "BUY", 1000.0, 80),
                    time=OPEN.isoformat(), day=OPEN.date().isoformat(), mode="PAPER")
        with self.ledger.tx() as db:
            db.execute("INSERT INTO positions VALUES(?,?)", ("OLDCO", json.dumps(position)))
            db.execute("INSERT INTO closed(data) VALUES(?)", (json.dumps(trade),))
            db.execute("INSERT INTO fills(data) VALUES(?)", (json.dumps(fill),))
        return position, trade, entry_fee

    def test_old_records_read_as_longs_with_the_same_numbers(self):
        position, trade, entry_fee = self.legacy_rows()
        rep = self.report()
        p = rep["positions"][0]
        self.assertEqual((p["direction"], p["entry_side"], p["exit_side"], p["status"]), ("LONG", "BUY", "SELL", "OPEN"))
        self.assertAlmostEqual(p["unrealised"], (1010.0 - 1000.0) * 100 - entry_fee, places=2)        # the formula the old UI used
        t = rep["trades"][0]
        self.assertEqual((t["direction"], t["entry_side"], t["exit_side"], t["status"]), ("LONG", "BUY", "SELL", "CLOSED"))
        self.assertAlmostEqual(t["gross"], 20.0 * 80)
        self.assertAlmostEqual(t["net"], trade["net"], places=6)                                       # saved result untouched
        self.assertAlmostEqual(t["entry_fee"] + t["exit_fee"], t["charges"], places=2)
        f = rep["fills"][0]
        self.assertEqual((f["direction"], f["leg"]), ("LONG", "ENTRY"))

    def test_old_account_maths_is_unchanged(self):
        position, trade, entry_fee = self.legacy_rows()
        rep = self.report()
        expected_cash = NAV0 + trade["net"] - (100 * 1000.0 + entry_fee)
        self.assertAlmostEqual(rep["cash"], expected_cash, places=6)
        self.assertAlmostEqual(rep["nav"], expected_cash + 100 * 1010.0, places=6)

    def test_old_position_still_exits_as_a_long(self):
        self.legacy_rows()
        self.ledger.quote("OLDCO", bar(int(OPEN.timestamp()) + 60, 1010, 1040, 1005, 1035), self.later(), lower=50, upper=2000)
        t = [x for x in self.report()["trades"] if x["symbol"] == "OLDCO"][0]
        self.assertEqual((t["reason"], t["exit"], t["direction"]), ("target", 1030.0, "LONG"))

    def test_old_fills_count_towards_the_daily_cap_by_their_buys(self):
        self.legacy_rows()
        with self.ledger.tx() as db:
            n = db.execute("""SELECT count(*) FROM fills WHERE coalesce(json_extract(data,'$.leg'),CASE json_extract(data,'$.side')
                WHEN 'BUY' THEN 'ENTRY' ELSE 'EXIT' END)='ENTRY'""").fetchone()[0]
        self.assertEqual(n, 1)


class DirectionHelpers(unittest.TestCase):
    def test_sides_and_signs(self):
        self.assertEqual(directions.SIDES["LONG"], {"entry": "BUY", "exit": "SELL"})
        self.assertEqual(directions.SIDES["SHORT"], {"entry": "SELL", "exit": "BUY"})
        self.assertEqual(directions.direction_of({}), "LONG")
        with self.assertRaises(ValueError):
            directions.direction_of({"direction": "FLAT"})
        self.assertEqual(directions.gross({"direction": "SHORT", "entry": 100, "qty": 10}, 90), 100)
        self.assertEqual(directions.gross({"entry": 100, "qty": 10}, 90), -100)

    def test_rules_document_both_directions_from_live_config(self):
        r = directions.rules()
        self.assertTrue(r["paper_only"])
        for d in ("LONG", "SHORT"):
            for key in ("entry", "exit", "stop_loss", "target", "sizing", "risk"):
                self.assertTrue(r[d][key], (d, key))
        self.assertEqual(r["SHORT"]["products"], ["MIS"])
        self.assertTrue(any("Long-only" in s["short_status"] for s in r["strategies"]))
        self.assertIn(CONFIG["calendar"]["mis_flat"], " ".join(r["SHORT"]["exit"]))


if __name__ == "__main__":
    unittest.main()
