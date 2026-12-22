"""The Big Player Paper Bot's engine (bigbot.py): entries, exits, money, limits, restarts and isolation. No network, no
credential, no real file of the site: every test has its own temporary folder."""
import ast
import json
import re
import sqlite3
import sys
import tempfile
import threading
import unittest
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import bigbot as B          # noqa: E402
from india_terminal import bigbot_rules as R    # noqa: E402
from india_terminal.market import IST           # noqa: E402

DAY = "2026-12-23"
PKG = Path(__file__).resolve().parent.parent / "india_terminal"
SETTINGS = {**B.suggested(), "rule": "follow_a", "opening_balance": "500000"}


def at(h, m, s=0, day=DAY):
    return datetime.fromisoformat(f"{day}T{h:02d}:{m:02d}:{s:02d}").replace(tzinfo=IST).timestamp()


class Checks:
    """Stands in for the site's control files; a test can block the market or one stock."""
    def __init__(self):
        self.stop, self.bad = None, {}

    def market(self, now):
        return self.stop

    def symbol(self, symbol, now):
        return self.bad.get(symbol)


class Bench(unittest.TestCase):
    """Snapshots at :02 and :32; an alert whose bar closed at 10:30 and that was first seen at 10:30:05."""
    settings = SETTINGS

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.store = B.Store(Path(self.dir.name) / "bigbot.db", fast=True)
        self.checks = Checks()
        self.engine = B.Engine(self.store, self.checks)
        self.sid = self.store.start(self.settings, at(9, 0))
        self.seq = 0

    def event(self, symbol="AAA", direction="UP", h=10, m=30, seen=5, tier="big", now=None, **kw):
        self.seq += 1
        end = at(h, m)
        ev = {"event_id": f"{symbol}:{int(end - 900)}", "seq": self.seq, "symbol": symbol, "direction": direction, "tier": tier, "bar_start": end - 900, "bar_end": end,
              "first_seen": end + seen, "captured_at": end + seen + 1, "residual_bps": 150.0, "z": 9.0, "rvol": 7.0, "close": 100.0,
              "clues": json.dumps({"open": 98.0, "close": 100.0, "vwap": 99.5, "atr": 0.03}), **kw}
        self.engine.on_event(self.sid, ev, ev["captured_at"] + 1 if now is None else now)
        return ev

    def snap(self, t, price=None, symbol="AAA", now=None, late=1.5, lag=0.5, active=300, half="0.02", qty=100000, trade_age=1.0, books=None, **kw):
        """One snapshot at t; price None: the stock is missing from it."""
        received = t + late
        quotes = {}
        for sym, px in ((books or {}).items() if books else [(symbol, price)]):
            if px is None:
                continue
            p, h = D(str(px)), D(half)
            quotes[sym] = B.Quote(sym, received, p, [(p - h, qty)] if qty else [], [(p + h, qty)] if qty else [], received - trade_age if trade_age is not None else None, D(80), D(120), D("0.01"))
            for k, v in kw.items():
                setattr(quotes[sym], k, v)
        s = B.Snap(t, received, 317, active, quotes)
        self.engine.on_snapshot(self.sid, s, received + lag if now is None else now)
        return s

    def rows(self, table, where="1=1", *args):
        with self.store.reading() as db:
            return [dict(r) for r in db.execute(f"SELECT * FROM {table} WHERE {where}", args)]

    def pos(self, rule="follow_a", symbol="AAA"):
        rows = self.rows("positions", "experiment=? AND symbol=? ORDER BY id DESC", rule, symbol)
        return rows[0] if rows else None

    def decision(self, rule="follow_a", symbol="AAA"):
        return self.rows("decisions", "experiment=? AND symbol=? ORDER BY rowid DESC", rule, symbol)[0]

    def enter(self, direction="UP"):
        self.event(direction=direction)
        self.snap(at(10, 30, 32), 100)
        return self.pos()


class Entries(Bench):
    def test_the_first_later_quote_fills_at_the_side_it_must_cross(self):
        self.event()
        self.assertEqual((self.pos()["status"], self.decision()["decision"]), ("pending", "WAIT"))
        self.snap(at(10, 30, 2), 100)                                      # earlier than the alert: not an entry
        self.assertEqual(self.pos()["status"], "pending")
        self.snap(at(10, 30, 32), 100)
        p = self.pos()
        self.assertEqual((p["status"], p["entry"], p["stop"], p["target"]), ("open", "100.05", "99.74", "101.06"))    # ask 100.02 + 2 bp -> 100.05; levels away from the entry
        self.assertEqual((p["entry_at"], p["entry_quote_t"], p["deadline"]), (at(10, 30, 34), at(10, 30, 32), at(11, 30, 32)))   # stamped when the bot acted, never at the alert
        self.assertEqual((self.pos("reverse_a")["side"], self.pos("reverse_a")["entry"]), (-1, "99.96"))               # bid 99.98 - 2 bp -> 99.96
        self.assertEqual(self.decision()["decision"], "LONG")
        self.assertEqual(self.decision("reverse_b")["decision"], "SHORT")

    def test_big_down_goes_short_for_follow_and_long_for_reverse(self):
        p = self.enter("DOWN")
        self.assertEqual((p["side"], p["entry"], p["stop"], p["target"]), (-1, "99.96", "100.26", "98.96"))
        self.assertEqual(self.pos("reverse_a")["side"], 1)
        self.assertEqual(self.decision("fade_stretch")["code"], "not_its_side")

    def test_nothing_within_45_seconds_means_no_trade(self):
        self.event()
        self.snap(at(10, 31, 2), 100)
        self.assertIsNone(self.pos())
        self.assertEqual((self.decision()["decision"], self.decision()["code"]), ("SKIP", "no_quote"))

    def test_a_silent_feed_expires_the_entry_too(self):
        self.event()
        self.engine.tick(at(10, 31, 0))
        self.assertEqual(self.pos()["status"], "pending")
        self.engine.tick(at(10, 31, 20))
        self.assertEqual(self.decision()["code"], "no_quote")

    def test_only_a_valid_quote_can_enter(self):
        cases = {"the spread": dict(half="0.06"), "visible on the thinner side": dict(qty=100), "no sellers": dict(asks=[]), "no buyers": dict(bids=[]), "not below": dict(bids=[(D("100.03"), 100000)]),
                 "last traded": dict(trade_age=61), "no last-trade time": dict(trade_age=None), "clocks disagree": dict(trade_age=-5), "tick size is missing": dict(tick=None),
                 "do not fit": dict(tick=D("0.05")), "looks halted": dict(active=50), "after it arrived": dict(lag=11), "from its scheduled time": dict(late=29), "without a bid and ask": dict(estimated=True)}
        for text, kw in cases.items():
            with self.subTest(text):
                self.setUp()
                self.event()
                self.snap(at(10, 30, 32), 100, **kw)
                p = self.pos()
                self.assertEqual(p["status"], "pending")
                self.assertIn(text, p["waiting"])
                self.engine.tick(at(10, 31, 20))
                self.assertIn(text, self.decision()["reason"])             # the reason shows what stood in the way
                self.assertEqual(self.rows("fills"), [])

    def test_a_refusal_keeps_what_was_measured_and_the_limit(self):
        for kw, want in ((dict(half="0.06"), ("spread", "12.0", "10")), (dict(qty=100), ("depth", None, None)), (dict(active=50), ("activity", None, None))):
            with self.subTest(want[0]):
                self.setUp()
                self.event()
                self.snap(at(10, 30, 32), 100, **kw)
                self.engine.tick(at(10, 31, 20))
                d = self.decision()
                self.assertEqual((d["decision"], d["code"]), ("SKIP", want[0]))
                self.assertIsNotNone(d["measured"])
                self.assertIsNotNone(d["limit_value"])
                if want[1]:
                    self.assertEqual((D(d["measured"]), D(d["limit_value"])), (D(want[1]), D(want[2])))
                self.assertIn("within 45 s", d["reason"])

    def test_a_missing_quote_or_a_price_band_blocks(self):
        self.event()
        self.snap(at(10, 30, 32), None)
        self.assertIn("no quote", self.pos()["waiting"])
        self.setUp()
        self.event()
        self.snap(at(10, 30, 32), 100, upper=D("100.9"))
        self.assertEqual(self.decision()["code"], "band")
        self.setUp()
        self.event(close=40.0)
        self.snap(at(10, 30, 32), 40, lower=D(30), upper=D(50))
        self.assertEqual(self.decision()["code"], "price")                 # the site's Rs 50 minimum

    def test_alerts_that_may_not_be_traded(self):
        for code, kw in {"late_alert": dict(seen=61), "tier_unproven": dict(captured_at=at(10, 32)), "future": dict(first_seen=at(10, 40)), "bot_late": dict(now=at(10, 31)),
                         "other_day": dict(bar_start=at(10, 15, day="2026-12-22"))}.items():
            with self.subTest(code):
                self.setUp()
                self.event(**kw)
                self.assertEqual((self.decision()["code"], self.pos()), (code, None))
        self.setUp()
        self.event(h=10, m=30, seen=-2)
        self.assertEqual(self.decision()["code"], "late_alert")            # recorded before its bar closed: clocks disagree
        self.setUp()
        self.event(captured_at=at(8, 0), first_seen=at(8, 0))
        self.assertEqual(self.decision()["code"], "before_start")

    def test_watch_alerts_are_counted_and_never_traded(self):
        self.event(tier="watch")
        self.assertEqual((len(self.rows("events")), self.rows("decisions"), self.rows("positions")), (1, [], []))

    def test_an_alert_is_judged_once_for_ever(self):
        ev = self.event()
        for seq in (ev["seq"], ev["seq"] + 5):                              # read again, and written again under a new number
            self.engine.on_event(self.sid, {**ev, "seq": seq}, at(10, 30, 8))
        self.assertEqual(len(self.rows("positions")), 5)                    # four baseline rules and Fresh run
        self.assertEqual(len(self.rows("events")), 1)
        self.snap(at(10, 30, 32), 100)
        again = self.snap(at(10, 30, 32), 100)
        self.engine.on_snapshot(self.sid, again, at(10, 30, 40))
        self.assertEqual(len(self.rows("fills")), 5)

    def test_one_position_per_stock_and_no_reversal(self):
        self.enter()
        self.event(direction="DOWN", h=10, m=45)
        self.assertEqual(self.decision()["code"], "occupied")
        self.assertEqual(len(self.rows("positions", "experiment='follow_a'")), 1)

    def test_a_blocked_market_or_stock(self):
        self.checks.stop = B.Reason("master_halt", "The site's master halt is on")
        self.event()
        self.assertEqual(self.decision()["code"], "master_halt")
        self.checks.stop, self.checks.bad = None, {"BBB": B.Reason("surveillance", "NSE has the stock under surveillance")}
        self.event("BBB")
        self.assertEqual(self.decision(symbol="BBB")["code"], "surveillance")
        self.event("CCC")
        self.checks.stop = B.Reason("market_halt", "halt")                  # the halt comes between the alert and the quote
        self.snap(at(10, 30, 32), 100, "CCC")
        self.assertEqual(self.pos(symbol="CCC")["status"], "pending")


class ResearchRules(Bench):
    def test_fresh_run_uses_the_stocks_own_range_and_has_no_target(self):
        self.enter()
        p = self.pos("fresh_run")
        self.assertEqual((p["entry"], p["stop"], p["target"], p["deadline"]), ("100.05", "98.54", None, None))       # half of 3 % below the entry
        self.snap(at(10, 31, 2), 104)                                       # far beyond the baseline's target: it stays
        self.assertEqual((self.pos("fresh_run")["status"], self.pos()["status"]), ("open", "closed"))
        for m in range(32, 60):
            self.snap(at(10, m, 2), 103)
        self.snap(at(14, 59, 32), 103)
        self.assertEqual(self.pos("fresh_run")["status"], "open")
        self.snap(at(15, 0, 2), 103)
        p = self.pos("fresh_run")
        self.assertEqual((p["status"], p["trigger_kind"]), ("closed", "square-off"))
        self.assertGreater(D(p["net"]), 0)

    def test_its_condition_and_its_inputs(self):
        self.event(clues=json.dumps({"open": 98, "close": 100, "vwap": 98.8, "atr": 0.03}))
        d = self.decision("fresh_run")
        self.assertEqual((d["code"], d["limit_value"]), ("vwap_atr", "0.4"))
        for lost in ("vwap", "atr"):
            self.event(f"X{lost}".upper(), clues=json.dumps({"open": 98, "close": 100, "vwap": 99.5, "atr": 0.03, lost: None}))
            self.assertEqual(self.decision("fresh_run", f"X{lost}".upper())["code"], "clue_missing")
            self.assertEqual(self.decision(symbol=f"X{lost}".upper())["decision"], "WAIT")           # the baseline does not need them
        self.event("OLD", clues=None)
        self.assertEqual(self.decision("fresh_run", "OLD")["code"], "clue_missing")

    def test_fade_stretch_sells_only_a_big_candle(self):
        self.event()
        self.assertEqual(self.decision("fade_stretch")["code"], "move_atr")
        self.event("BBB", clues=json.dumps({"open": 97, "close": 100, "vwap": 98, "atr": 0.03}))
        self.snap(at(10, 30, 32), 100, "BBB")
        p = self.pos("fade_stretch", "BBB")
        self.assertEqual((p["side"], p["stop"], p["target"], p["deadline"]), (-1, "102.96", None, at(11, 30, 32)))


    def test_smooth_run_follows_only_a_steady_candle(self):
        clues = {"open": 98, "close": 100, "vwap": 98, "atr": 0.03, "buying": .1}
        for name, direction, smooth, code in (("UPOK", "UP", .8, None), ("UPNO", "UP", .5, "smooth"), ("EDGE", "UP", .57, None), ("DNOK", "DOWN", -.8, None), ("DNNO", "DOWN", .8, "smooth"), ("LOST", "UP", None, "clue_missing")):
            self.event(name, direction, clues=json.dumps({**clues, "smooth": smooth}))
            d = self.decision("smooth_run", name)
            self.assertEqual((d["decision"], d["code"]), ("SKIP", code) if code else ("WAIT", d["code"]), name)
        d = self.decision("smooth_run", "UPNO")
        self.assertEqual((float(d["measured"]), d["limit_value"]), (.5, "0.57"))
        self.snap(at(10, 30, 32), books={"UPOK": 100, "DNOK": 100})
        up, down = self.pos("smooth_run", "UPOK"), self.pos("smooth_run", "DNOK")
        self.assertEqual((up["side"], up["entry"], up["stop"], up["target"], up["deadline"]), (1, "100.05", "98.54", None, None))      # half of 3 % below the entry, no target
        self.assertEqual((down["side"], down["stop"]), (-1, "101.46"))
        self.assertEqual(self.decision("smooth_run", "UPOK")["decision"], "LONG")

    def test_the_owner_cannot_choose_a_rule_that_is_only_compared(self):
        self.store.end(at(9, 1))
        for rule in ("smooth_run", "fade_stretch", "reverse_a", "reverse_b", "nonsense"):
            with self.assertRaises(B.Refused):
                self.store.start({**self.settings, "rule": rule}, at(9, 2))
        self.assertEqual({r["experiment"]: r["role"] for r in self.rows("portfolios", "session_id=?", self.sid)},
                         {**{k: "shadow" for k in R.BASELINE}, **{k: "research" for k in R.RESEARCH}, "follow_a": "primary"})


class Exits(Bench):
    def test_a_stop_fills_at_the_other_side_and_shows_the_slip(self):
        self.enter()
        self.snap(at(10, 31, 2), 99.74)                                     # exactly the stop
        p = self.pos()
        self.assertEqual((p["status"], p["trigger_kind"], p["exit_price"]), ("closed", "stop", "99.70"))              # bid 99.72 - 2 bp -> 99.70
        fees = json.loads(p["charges"])["total"]
        self.assertEqual(D(p["gross"]), p["qty"] * (D("99.70") - D("100.05")))
        self.assertAlmostEqual(float(D(p["net"])), float(D(p["gross"]) - D(fees)), places=2)

    def test_a_gap_through_the_stop_is_not_filled_at_the_stop(self):
        self.enter()
        self.snap(at(10, 31, 2), 97)
        self.assertEqual(self.pos()["exit_price"], "96.96")

    def test_short_stop_and_target(self):
        self.enter("DOWN")
        self.snap(at(10, 31, 2), 100.26)
        self.assertEqual((self.pos()["trigger_kind"], self.pos()["exit_price"]), ("stop", "100.31"))
        self.setUp()
        self.enter("DOWN")
        self.snap(at(10, 31, 2), 98.90)
        self.assertEqual((self.pos()["trigger_kind"], self.pos()["exit_price"]), ("target", "98.96"))
        self.assertGreater(D(self.pos()["net"]), 0)

    def test_a_target_that_is_only_touched_is_not_a_fill(self):
        self.enter()
        self.snap(at(10, 31, 2), 101.06)                                    # a trade exactly at the limit; the best buyer is at 101.04
        p = self.pos()
        self.assertEqual((p["status"], p["touched_at"]), ("open", at(10, 31, 2)))
        self.snap(at(10, 31, 32), 99.70)                                    # and it turns: the stop counts, not the touch
        self.assertEqual((self.pos()["trigger_kind"], self.pos()["touched_at"]), ("stop", at(10, 31, 2)))

    def test_a_trade_beyond_the_target_or_a_buyer_at_it_fills_the_limit(self):
        self.enter()
        self.snap(at(10, 31, 2), 101.07)
        self.assertEqual((self.pos()["trigger_kind"], self.pos()["exit_price"]), ("target", "101.06"))                # the limit's price, never better
        self.setUp()
        self.enter()
        self.snap(at(10, 31, 2), 101.0, bids=[(D("101.06"), 100000)], asks=[(D("101.08"), 100)])
        self.assertEqual(self.pos()["trigger_kind"], "target")

    def test_a_thin_book_fills_the_target_in_parts(self):
        self.enter()
        q = self.pos()["qty"]
        self.snap(at(10, 31, 2), 101.0, bids=[(D("101.06"), 100), (D("101.00"), 100000)], asks=[(D("101.08"), 100)])
        p = self.pos()
        self.assertEqual((p["status"], p["open_qty"]), ("open", q - 100))
        with self.store.reading() as db:                                    # what it is worth now: the sold part at its price, the rest at the mark, charges on every leg
            gross, cost = self.engine.open_parts(db, p, D("101.00"))
        self.assertEqual(gross, 100 * (D("101.06") - D("100.05")) + (q - 100) * (D("101.00") - D("100.05")))
        fees = B.mis_charges("BUY", D("100.05"), q)["total"] + B.mis_charges("SELL", D("101.06"), 100)["total"] + B.mis_charges("SELL", D("101.00"), q - 100)["total"]
        self.assertAlmostEqual(float(cost), float(fees), places=2)
        self.snap(at(10, 31, 32), 101.5)
        p = self.pos()
        self.assertEqual((p["status"], len(self.rows("fills", "position_id=? AND leg='exit'", p["id"]))), ("closed", 2))
        self.assertEqual(D(p["gross"]), R.paise(q * (D("101.06") - D("100.05"))))

    def test_the_hour(self):
        self.enter()
        for k in range(1, 120):
            self.snap(at(10, 30, 32) + 30 * k, 100.2)
        self.assertEqual(self.pos()["status"], "open")
        self.snap(at(11, 30, 32), 100.2)
        p = self.pos()
        self.assertEqual((p["trigger_kind"], p["exit_at"]), ("time", at(11, 30, 34)))
        self.setUp()
        self.enter()
        self.snap(at(11, 30, 32), 99.0)                                     # stop and time together: the level is tested first
        self.assertEqual(self.pos()["trigger_kind"], "stop")
        self.setUp()
        self.enter()
        self.snap(at(11, 30, 32), 101.5)
        self.assertEqual(self.pos()["trigger_kind"], "target")

    def test_a_price_from_before_the_entry_cannot_stop_it(self):
        self.enter()
        self.snap(at(10, 31, 2), 99.0, trade_age=60, bids=[(D("99.98"), 100000)], asks=[(D("100.02"), 100000)])       # last trade 10:30:03
        self.assertEqual(self.pos()["status"], "open")

    def test_no_price_no_exit(self):
        self.enter()
        self.snap(at(10, 31, 2), 99.0, bids=[])
        p = self.pos()
        self.assertEqual((p["status"], p["waiting"]), ("exiting", "nobody on the other side of the order book"))
        self.snap(at(10, 31, 32), None)
        self.assertEqual(self.pos()["waiting"], "no quote for the stock")
        self.snap(at(10, 32, 2), 98.5, trade_age=130)
        self.assertIn("looks halted", self.pos()["waiting"])
        self.snap(at(10, 32, 32), 98.4)
        p = self.pos()
        self.assertEqual((p["status"], p["exit_price"], p["trigger_at"]), ("closed", "98.36", at(10, 31, 4)))         # the price of the quote that finally came

    def test_seen_late_triggers_but_fills_only_on_a_fresh_quote(self):
        self.enter()
        self.snap(at(10, 40, 2), 99.0, now=at(10, 55))                      # read 15 minutes later, after a restart
        p = self.pos()
        self.assertEqual((p["status"], p["trigger_late"], p["waiting"]), ("exiting", 1, "waiting for a fresh quote"))
        self.snap(at(10, 55, 2), 99.4)
        self.assertEqual(self.pos()["exit_price"], "99.36")
        self.setUp()
        self.enter()
        self.snap(at(10, 40, 2), 103, now=at(10, 55))                       # a target passed while nobody watched is never credited
        p = self.pos()
        self.assertEqual((p["status"], p["missed_at"]), ("open", at(10, 40, 2)))
        self.assertTrue(any("No fill is assumed" in j["text"] for j in self.rows("journal")))

    def test_the_square_off_and_the_unresolved_state(self):
        self.enter()
        self.snap(at(15, 0, 2), None)
        self.assertEqual((self.pos()["status"], self.pos()["trigger_kind"]), ("exiting", "time"))
        self.engine.tick(at(15, 31, 30))
        self.assertEqual((self.pos()["status"], self.store.active()["status"]), ("unresolved", "unresolved"))
        with self.assertRaisesRegex(B.Refused, "without an exit price"):
            self.store.start(self.settings, at(16, 0))
        for bad in ("", "abc", "60", "NaN"):
            with self.assertRaises(B.Refused):
                self.store.reconcile("AAA", bad, at(16, 0))
        self.assertEqual(self.store.reconcile("AAA", "100.40", at(16, 0)), 5)
        self.assertIsNone(self.store.active())
        self.assertEqual({f["kind"] for f in self.rows("fills", "leg='exit'")}, {"reconciled"})
        self.assertTrue(self.store.start(self.settings, at(16, 1)))

    def test_ending_and_closing_by_hand(self):
        self.enter()
        p = self.pos()
        with self.assertRaisesRegex(B.Refused, "own rules"):
            self.store.close(self.pos("follow_b")["id"], at(10, 31))
        self.store.close(p["id"], at(10, 31))
        self.store.close(p["id"], at(10, 31, 1))                            # a second click changes nothing
        self.assertEqual(self.pos()["status"], "open")                      # no price yet
        self.snap(at(10, 31, 2), 100.1)
        self.assertEqual(self.pos()["trigger_kind"], "closed by the owner")
        with self.assertRaises(B.Refused):
            self.store.close(p["id"], at(10, 32))
        self.store.end(at(10, 32))
        with self.assertRaises(B.Refused):
            self.store.end(at(10, 32, 1))
        self.event("BBB", h=10, m=45)
        self.assertEqual(self.decision(symbol="BBB")["code"], "ended")
        self.snap(at(10, 45, 32), 100.1)
        self.assertIsNone(self.store.active())
        self.assertEqual(self.rows("positions", "status<>'closed'"), [])


class MoneyAndLimits(Bench):
    def test_each_rule_has_its_own_money(self):
        self.enter()
        self.snap(at(10, 31, 2), 99.7)
        with self.store.reading() as db:
            s = db.execute("SELECT * FROM sessions").fetchone()
            m = {f["experiment"]: self.engine._funds(db, s, f) for f in db.execute("SELECT * FROM portfolios")}
        self.assertEqual(m["follow_a"]["realised"], D(self.pos()["net"]))
        self.assertEqual((m["follow_b"]["realised"], m["follow_b"]["count"]), (0, 1))
        self.assertEqual(m["fade_stretch"]["available"], D(500000))
        for x in m.values():
            self.assertEqual(x["available"], x["opening"] + x["realised"] - x["committed"])

    def test_the_allocation_the_exposure_and_the_number_of_trades(self):
        for i in range(7):
            self.event(f"S{i}")
        books = {f"S{i}": 100 for i in range(7)}
        self.snap(at(10, 30, 32), books=books)
        mine = self.rows("positions", "experiment='follow_a'")
        self.assertEqual(len(mine), 5)
        self.assertEqual(self.decision(symbol="S5")["code"], "positions")
        for p in mine:
            self.assertLessEqual(p["qty"] * D(p["entry"]), D(100000))
        self.assertLessEqual(sum(p["qty"] * D(p["entry"]) for p in mine), D(500000))

    def test_the_same_rupee_is_never_used_twice(self):
        self.store.end(at(9, 1))
        self.sid = self.store.start({**self.settings, "opening_balance": "10000", "max_alloc_pct": "60", "risk_pct": "5", "daily_loss_pct": "5"}, at(9, 2))
        self.event("AAA")
        self.event("BBB")
        self.assertEqual(self.decision(symbol="BBB")["decision"], "WAIT")    # what the first one left
        self.snap(at(10, 30, 32), books={"AAA": 100, "BBB": 100})
        a, b = self.pos(symbol="AAA"), self.pos(symbol="BBB")
        self.assertLessEqual(a["qty"] * D(a["entry"]) + b["qty"] * D(b["entry"]), D(10000))
        self.event("CCC", h=10, m=45, close=9000.0)
        self.assertRegex(self.decision(symbol="CCC")["code"], "^size_")

    def test_the_daily_loss_limit_freezes_entries_and_keeps_watching(self):
        self.store.end(at(9, 1))
        self.sid = self.store.start({**self.settings, "daily_loss_pct": "0.25"}, at(9, 2))
        self.event("AAA")
        self.event("BBB")
        self.snap(at(10, 30, 32), books={"AAA": 100, "BBB": 100})
        self.snap(at(10, 31, 2), books={"AAA": 98.5, "BBB": 100})
        f = self.rows("portfolios", "session_id=? AND experiment='follow_a'", self.sid)[0]
        self.assertIsNotNone(f["frozen_at"])
        self.event("CCC", h=10, m=45)
        self.assertEqual(self.decision(symbol="CCC")["code"], "loss_limit")
        self.assertEqual(self.pos(symbol="BBB")["status"], "open")
        self.snap(at(10, 45, 32), books={"BBB": 99})
        self.assertEqual(self.pos(symbol="BBB")["trigger_kind"], "stop")
        self.assertIsNone(self.rows("portfolios", "session_id=? AND experiment='fade_stretch'", self.sid)[0]["frozen_at"])         # each rule has its own limit

    def test_a_missing_mark_is_missing_and_not_zero(self):
        self.enter()
        self.snap(at(10, 31, 2), None)
        e = self.rows("equity", "experiment='follow_a' ORDER BY t DESC")[0]
        self.assertEqual((e["equity"], e["unrealised"], e["missing"]), (None, None, 1))
        self.assertEqual(self.pos()["mark_ok"], 0)

    def test_the_equity_adds_up(self):
        self.enter()
        self.snap(at(10, 31, 2), 100.3)
        e = self.rows("equity", "experiment='follow_a' ORDER BY t DESC")[0]
        p = self.pos()
        cost = B.mis_charges("BUY", D(p["entry"]), p["qty"])["total"] + B.mis_charges("SELL", D("100.28"), p["qty"])["total"]
        self.assertAlmostEqual(float(D(e["equity"])), float(500000 + p["qty"] * (D("100.28") - D(p["entry"])) - cost), places=1)


class Sessions(Bench):
    def test_the_settings_must_be_given_and_stay_inside_the_sites_limits(self):
        good = {**SETTINGS}
        self.assertEqual(B.validate(good)["max_positions"], 5)
        for bad in ({"rule": None}, {"rule": "reverse_a"}, {"rule": "fade_stretch"}, {"opening_balance": None}, {"opening_balance": "0"}, {"max_spread_bps": "11"}, {"cutoff": "15:15"}, {"cutoff": "3pm"},
                    {"max_positions": "2.5"}, {"risk_pct": "-1"}, {"risk_pct": "NaN"}, {"risk_pct": True}, {"direction": "up"}, {"full_hour": "yes"}, {"max_alloc_pct": "50", "max_exposure_pct": "40"},
                    {"daily_loss_pct": "0.1", "risk_pct": "0.2"}, {"broker": "FYERS"}):
            with self.subTest(bad), self.assertRaises(B.Refused):
                B.validate({**good, **bad})
        self.assertEqual(B.validate({**good, "rule": "fresh_run", "opening_balance": "5,00,000"})["opening_balance"], "500000")
        for missing in good:
            with self.subTest(missing), self.assertRaises(B.Refused):
                B.validate({k: v for k, v in good.items() if k != missing})

    def test_the_day_it_belongs_to(self):
        w = B.trading_window(at(9, 0), SETTINGS)
        self.assertEqual((w["day"], B.hm(w["last_entry"]), B.hm(w["square_off"])), (DAY, "14:00", "15:00"))
        self.assertEqual(B.trading_window(at(14, 1), SETTINGS)["day"], "2026-12-24")
        self.assertEqual(B.trading_window(at(10, 0, day="2026-12-25"), SETTINGS)["day"], "2026-12-28")       # Christmas, then a weekend
        self.assertEqual(B.hm(B.trading_window(at(9, 0), {**SETTINGS, "full_hour": False})["last_entry"]), "14:45")
        short = {"open": "09:15", "close": "13:00", "date": DAY, "status": "Open"}
        with mock.patch.object(B, "session", lambda now: short):
            w = B.trading_window(at(9, 0), SETTINGS)
        self.assertEqual((B.hm(w["square_off"]), B.hm(w["last_entry"])), ("12:45", "11:45"))
        with mock.patch.object(B, "session", lambda now: {"open": None, "date": "x", "status": "Closed"}), self.assertRaises(B.Refused):
            B.trading_window(at(9, 0), SETTINGS)

    def test_after_the_last_entry_time_and_outside_the_direction(self):
        self.event(h=14, m=0)
        self.assertEqual(self.decision()["code"], "cutoff")
        self.store.end(at(14, 1))
        self.sid = self.store.start({**self.settings, "direction": "short"}, at(9, 1))
        self.event("BBB")
        self.assertEqual(self.decision(symbol="BBB")["code"], "direction")
        self.event("CCC", "DOWN")
        self.assertEqual((self.decision(symbol="CCC")["decision"], self.pos("reverse_a", "CCC")["side"]), ("WAIT", 1))  # the comparisons see the same alerts

    def test_pause_and_resume(self):
        self.event("AAA")
        self.store.pause(at(10, 30, 20))
        self.assertEqual(self.decision()["code"], "paused")
        self.event("BBB", now=at(10, 30, 30))
        self.assertEqual(self.decision(symbol="BBB")["code"], "paused")
        self.store.resume(at(10, 30, 25))
        self.event("CCC", now=at(10, 30, 30))                               # recorded during the pause
        self.assertEqual(self.decision(symbol="CCC")["code"], "paused")
        self.event("DDD", h=10, m=45)
        self.assertEqual(self.decision(symbol="DDD")["decision"], "WAIT")
        with self.assertRaises(B.Refused):
            self.store.resume(at(10, 50))

    def test_only_one_session_even_when_two_tabs_start_at_once(self):
        self.store.end(at(9, 1))
        done, refused, gate = [], [], threading.Barrier(6)

        def go():
            gate.wait()
            try:
                done.append(B.Store(self.store.path).start(SETTINGS, at(9, 2)))
            except B.Refused:
                refused.append(1)
        threads = [threading.Thread(target=go) for _ in range(6)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual((len(done), len(refused)), (1, 5))

    def test_two_workers_cannot_book_the_same_thing_twice(self):
        engines, gate = [B.Engine(B.Store(self.store.path), self.checks) for _ in range(4)], threading.Barrier(4)
        ev = {"event_id": "AAA:1", "seq": 1, "symbol": "AAA", "direction": "UP", "tier": "big", "bar_start": at(10, 15), "bar_end": at(10, 30), "first_seen": at(10, 30, 5), "captured_at": at(10, 30, 6),
              "residual_bps": 150.0, "z": 9.0, "rvol": 7.0, "close": 100.0, "clues": None}
        q = B.Quote("AAA", at(10, 30, 33), D(100), [(D("99.98"), 100000)], [(D("100.02"), 100000)], at(10, 30, 32), D(80), D(120), D("0.01"))
        stop = B.Quote("AAA", at(10, 31, 3), D(99), [(D("98.98"), 100000)], [(D("99.02"), 100000)], at(10, 31, 2), D(80), D(120), D("0.01"))
        errors = []

        def go(e):
            try:
                gate.wait()
                e.on_event(self.sid, ev, at(10, 30, 7))
                e.on_snapshot(self.sid, B.Snap(at(10, 30, 32), at(10, 30, 33), 317, 300, {"AAA": q}), at(10, 30, 34))
                e.on_snapshot(self.sid, B.Snap(at(10, 31, 2), at(10, 31, 3), 317, 300, {"AAA": stop}), at(10, 31, 4))
            except Exception as exc:                                        # noqa: BLE001
                errors.append(exc)
        threads = [threading.Thread(target=go, args=(e,)) for e in engines]
        [t.start() for t in threads]
        [t.join() for t in threads]
        self.assertEqual(errors, [])
        with self.store.reading() as db:
            legs = dict(db.execute("SELECT leg, count(*) FROM fills f JOIN positions p ON p.id=f.position_id WHERE p.experiment='follow_a' GROUP BY leg").fetchall())
        self.assertEqual(legs, {"entry": 1, "exit": 1})

    def test_a_restart_in_the_middle_changes_nothing(self):
        def run(restart):
            self.setUp()
            steps = [lambda: self.event(), lambda: self.snap(at(10, 30, 32), 100), lambda: self.snap(at(10, 31, 2), 99.0, bids=[]), lambda: self.snap(at(10, 31, 32), 98.9)]
            for step in steps:
                step()
                if restart:                                                 # a new process: everything is read back from the file
                    self.store = B.Store(self.store.path)
                    self.engine = B.Engine(self.store, self.checks)
            keep = ("experiment", "status", "qty", "entry", "exit_price", "net", "trigger_kind", "trigger_at", "exit_at")
            return [{k: p[k] for k in keep} for p in self.rows("positions")]
        self.assertEqual(run(False), run(True))

    def test_a_crash_inside_a_step_leaves_no_half_trade(self):
        self.event()
        with mock.patch.object(B, "decide", side_effect=RuntimeError("power cut")), self.assertRaises(RuntimeError):
            self.snap(at(10, 30, 32), 100)
        self.assertEqual((self.pos()["status"], self.rows("fills"), self.store.active()["snap_t"]), ("pending", [], 0))
        self.snap(at(10, 30, 32), 100)
        self.assertEqual(self.pos()["status"], "open")


class SiteControls(unittest.TestCase):
    """LiveChecks: a control that is missing, old or unreadable blocks entries."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.rt = Path(self.dir.name)
        (self.rt / "india").mkdir()
        self.now = at(10, 30, 10)
        self.db(0)
        self.exchange()

    def db(self, halted):
        with sqlite3.connect(self.rt / "india_terminal.db") as db:
            db.execute("CREATE TABLE IF NOT EXISTS controls(id INTEGER PRIMARY KEY, halted INTEGER)")
            db.execute("INSERT OR REPLACE INTO controls VALUES(1,?)", (halted,))
        db.close()

    def exchange(self, day="2026-12-22", available=True, **row):
        doc = {"session_date": day, "surveillance_available": available, "symbols": {"AAA": {"surveillance": False, "series": "EQ", "turnover": 9e8, **row}}}
        (self.rt / "india" / "exchange.json").write_text(json.dumps(doc))

    def symbol(self, mis=("AAA",), sym="AAA"):
        from india_terminal import leverage
        with mock.patch.object(leverage, "status", lambda: {"status": "ready" if mis else "missing"}), mock.patch.object(leverage, "table", lambda st=None: {s: 5 for s in mis}):
            why = B.LiveChecks(self.rt).symbol(sym, self.now)
        return why and why.code

    def test_the_market(self):
        self.assertIsNone(B.LiveChecks(self.rt).market(self.now))
        self.db(1)
        self.assertEqual(B.LiveChecks(self.rt).market(self.now).code, "master_halt")
        self.db(0)
        (self.rt / "india" / "controls.json").write_text(json.dumps({"session_date": DAY, "market_halt": True}))
        self.assertEqual(B.LiveChecks(self.rt).market(self.now).code, "market_halt")
        self.assertEqual(B.LiveChecks(self.rt).market(at(16, 0)).code, "closed")
        self.assertEqual(B.LiveChecks(self.rt).market(at(10, 0, day="2026-12-25")).code, "closed")
        (self.rt / "india_terminal.db").unlink()
        self.assertEqual(B.LiveChecks(self.rt).market(self.now).code, "halt_unknown")

    def test_the_stock(self):
        self.assertIsNone(self.symbol())
        self.assertEqual(self.symbol(mis=()), "mis_unknown")
        self.assertEqual(self.symbol(mis=("BBB",)), "mis")
        self.assertEqual(self.symbol(sym="ZZZ"), "surveillance")            # not on the list at all
        for code, kw in {"surveillance": dict(surveillance=True), "series": dict(series="BE"), "turnover": dict(turnover=1e8)}.items():
            self.exchange(**kw)
            self.assertEqual(self.symbol(), code)
        self.exchange(day="2026-12-18")
        self.assertEqual(self.symbol(), "surveillance_unknown")
        self.exchange(available=False)
        self.assertEqual(self.symbol(), "surveillance_unknown")
        (self.rt / "india" / "exchange.json").write_text("{broken")
        self.assertEqual(self.symbol(), "surveillance_unknown")


class Worker(unittest.TestCase):
    """The separate process: stream in, ledger out, only while a session is open."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        self.rt = Path(self.dir.name)

    def test_nothing_runs_without_a_session(self):
        self.assertFalse(B.supervise(at(10, 0), self.rt))
        self.assertFalse(B.db_path(self.rt).exists())                       # asking does not even create the file
        store = B.Store(B.db_path(self.rt))
        self.assertFalse(B.supervise(at(10, 0), self.rt))
        store.start(SETTINGS, at(8, 0))
        self.assertFalse(B.supervise(at(8, 30), self.rt))
        self.assertTrue(B.supervise(at(9, 1), self.rt))
        self.assertTrue(B.supervise(at(15, 14), self.rt))
        self.assertFalse(B.supervise(at(15, 40), self.rt))                  # settled by the web server when no process was there
        self.assertIsNone(store.active())

    def test_it_ends_at_once_when_nothing_is_open(self):
        B.main(self.rt, clock=lambda: at(10, 0), sleep=lambda s: self.fail("it should not wait"))
        self.assertIsNone(json.loads(B.worker_file(self.rt).read_text())["pid"])

    def test_the_whole_way_from_the_recorder_to_the_ledger(self):
        from india_terminal import bigbot_tap as tap
        store = B.Store(B.db_path(self.rt))
        sid = store.start(SETTINGS, at(9, 0))

        def got(px, t):
            return {f"NSE:{s}-EQ": {"received_at": t + 1, "exchange_trade_at": t, "exchange_feed_at": None, "ltp": px, "bids": [(px - .02, 100000)], "asks": [(px + .02, 100000)], "lower": 80, "upper": 120,
                                    "tick": .01, "cumulative_volume": 1e6, "source": "UPSTOX", "provider_meta": {"average_price": 99.5}} for s in ("AAA", "BBB")}
        card = {"event_id": f"AAA:{int(at(10, 15))}", "symbol": "AAA", "bar_start": int(at(10, 15)), "first_seen": at(10, 30, 4), "direction": "UP", "strength": "big", "residual_bps": 150, "z": 9, "rvol": 7,
                "open": 98, "close": 100, "high": 100}
        engine, stream = B.Engine(store, Checks()), B.Stream(self.rt)
        tap.set_enabled(True, self.rt)
        with mock.patch.object(tap.time, "time", lambda: at(10, 30, 5)):
            self.assertTrue(tap.quotes(got(100, at(10, 30, 2)), at(10, 30, 2), 2, self.rt)["ok"])
            self.assertEqual(tap.events({"alerts": [card], "rules": {}}, got(100, at(10, 30, 2)), at(10, 30, 2), self.rt)["big"], 1)
        self.assertTrue(B.run_once(store, stream, engine, lambda: at(10, 30, 6)))
        with mock.patch.object(tap.time, "time", lambda: at(10, 30, 34)):
            tap.quotes(got(100, at(10, 30, 32)), at(10, 30, 32), 2, self.rt)
        for _ in range(3):                                                  # polled every second: the same rows are read once
            B.run_once(store, stream, engine, lambda: at(10, 30, 35))
        with store.reading() as db:
            rows = db.execute("SELECT experiment, status, entry FROM positions WHERE session_id=? ORDER BY experiment", (sid,)).fetchall()
        self.assertEqual([tuple(r) for r in rows], [("follow_a", "open", "100.05"), ("follow_b", "open", "100.05"), ("reverse_a", "open", "99.96"), ("reverse_b", "open", "99.96")])


class PaperOnly(unittest.TestCase):
    """There is no way from this bot to a real order, another paper account or the network, and none into it from them."""
    OURS = ("bigbot.py", "bigbot_rules.py", "bigbot_tap.py", "bigbot_view.py", "bigbot_research.py", "bigbot_ideas.py")

    def imports(self, name):
        found = set()
        for node in ast.walk(ast.parse((PKG / name).read_text())):
            if isinstance(node, ast.Import):
                found |= {a.name for a in node.names}
            elif isinstance(node, ast.ImportFrom):
                found |= {node.module or a.name for a in node.names} if node.module else {a.name for a in node.names}
        return found

    def test_it_imports_nothing_that_trades_or_connects(self):
        allowed = {"bigbot", "bigbot_rules", "bigbot_tap", "bigbot_research", "bigbot_ideas", "market", "leverage", "datafeed", "bigplayer", "peakwatch"}
        ours = {p.stem for p in PKG.glob("*.py")}
        for name in self.OURS:
            used = {x.split(".")[0] for x in self.imports(name)}
            self.assertEqual(used & ours - allowed, set(), name)
            self.assertEqual(used & {"socket", "ssl", "http", "urllib", "requests", "websocket", "websockets", "httpx", "subprocess", "fyers_apiv3"}, set(), name)
        self.assertNotIn("bigplayer", self.imports("bigbot.py") | self.imports("bigbot_rules.py") | self.imports("bigbot_view.py"))
        self.assertEqual(re.findall(r"datafeed import (\w+)", "".join((PKG / n).read_text() for n in self.OURS)), ["single_instance"] * 2)
        # the research can read the radar's peak watch; the bot itself can read neither the research nor the peak watch
        self.assertEqual([n for n in self.OURS if "peakwatch" in self.imports(n)], ["bigbot_ideas.py"])
        self.assertEqual(set(re.findall(r"peakwatch\.(\w+)", (PKG / "bigbot_ideas.py").read_text())), {"minute_bars", "episodes", "CONFIRM"})
        for name in ("bigbot.py", "bigbot_rules.py", "bigbot_tap.py"):
            self.assertEqual(self.imports(name) & {"bigbot_research", "bigbot_ideas", "bigbot_view"}, set(), name)

    def test_it_names_no_order_route_and_no_credential(self):
        for name in self.OURS:
            text = (PKG / name).read_text()
            self.assertIsNone(re.search(r"place_order|modify_order|cancel_order|convert_position|/orders|access_token|getenv|environ|load_dotenv", text, re.I), name)

    def test_no_trading_module_and_no_radar_code_reads_it(self):
        for p in PKG.glob("*.py"):
            if p.name in self.OURS or p.name in ("__main__.py", "radarfeed.py"):
                continue
            self.assertNotIn("bigbot", p.read_text(), p.name)
        text = (PKG / "radarfeed.py").read_text()
        self.assertEqual(set(re.findall(r"bigbot\w*(?:\.\w+)?", text)), {"bigbot_tap", "bigbot_tap.quotes", "bigbot_tap.events"})

    def test_it_writes_only_its_own_files(self):
        """A full session in a folder that holds the site's databases: their bytes stay the same."""
        with tempfile.TemporaryDirectory() as folder:
            rt = Path(folder)
            for name in ("india_terminal.db", "radar_live.db", "nse_daily.db", "candles.db"):
                with sqlite3.connect(rt / name) as db:
                    db.execute("CREATE TABLE controls(id INTEGER PRIMARY KEY, halted INTEGER)")
                    db.execute("INSERT INTO controls VALUES(1,0)")
                db.close()
            before = {p.name: p.read_bytes() for p in rt.iterdir()}
            store = B.Store(B.db_path(rt))
            store.start(SETTINGS, at(9, 0))
            checks = B.LiveChecks(rt)
            checks.market(at(10, 0))
            B.supervise(at(15, 40), rt)
            self.assertEqual({k: (rt / k).read_bytes() for k in before}, before)
            self.assertEqual({p.name for p in rt.iterdir()} - set(before), {"bigbot.db"})


if __name__ == "__main__":
    unittest.main()
