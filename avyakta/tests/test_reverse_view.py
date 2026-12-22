"""The Intraday panel's SAME / REVERSE switch (owner, 15 Dec 2026), as the owner's display review of 17 Dec 2026 asks
(Option 1, "REVERSE · same fills, before charges", applied 18 Dec 2026): the reverse view is the exact mirror of the
book as traded, worked out from the same report. The same fills the other way round; the P&L before charges is SAME's
with the sign changed, over SAME's own opening value and starting capital; the charges, the book value and the risk
stay as recorded. Nothing the fleet or the ledger does changes. Paper ledger only, no network."""
import json
import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from feature_switches import module_patch                                # noqa: E402
from india_terminal import directions, execution, reverse_view as rv     # noqa: E402
from india_terminal.ledger import Ledger                                 # noqa: E402
from india_terminal.market import CONFIG, IST                            # noqa: E402

setUpModule, tearDownModule = module_patch()     # the same switches as the paper-fill tests the entry flow comes from

T0 = datetime(2026, 11, 23, 10, 30, tzinfo=IST)                          # a Monday inside the continuous session
APPROVE = {"verdict": "APPROVE", "conviction": 8}
STARTED = {"enabled": True, "since": "2026-11-23T00:00:00+05:30"}
CAPITAL = 200000.0

# The ICICIBANK intraday short of 15 Dec 2026, as recorded (abridged): sold at the bid, stopped out at the ask.
ICICI = {"symbol": "ICICIBANK", "direction": "SHORT", "product": "MIS", "qty": 96, "entry": 1663.0, "exit": 1673.0,
         "stop": 1672.978, "target": 1653.022, "reason": "stop", "entry_fee": 69.48, "exit_fee": 34.43,
         "charges": 103.91, "gross": -960.0, "net": -1063.91, "position_id": "f6abc46852c3413f",
         "opened": "2026-12-15T11:15:58.443951+05:30", "closed": "2026-12-15T13:16:23.130483+05:30"}

# The review, page 2: the ten intraday exits of 17 Dec 2026 to 14:00 as recorded (all shorts; ITC bought back in two
# parts): stock, quantity, entry, exit. SAME's opening value that day.
EXITS_17DEC = [("ITC", 50, 294.9168, 293.15), ("ITC", 476, 294.9168, 293.15), ("HDFCBANK", 91, 866.5, 871.8),
               ("PATANJALI", 179, 309.35, 304.7), ("BHARTIARTL", 78, 2002.1936, 2014.7026),
               ("ETERNAL", 204, 403.85, 406.45), ("LICI", 382, 412.25, 414.9), ("BEL", 375, 422.0, 425.0449),
               ("RELIANCE", 128, 1233.5, 1241.6), ("APOLLO", 366, 416.0604, 418.7)]
OPENING_17DEC = 189657.2413


def positive_zero(x):
    return x == 0 and math.copysign(1.0, x) == 1.0


def same_book(**k):
    """A SAME intraday book (Ledger.book_view's dict) with what the mirror reads, plus some of the paper account."""
    return {"name": "intraday", "capital": CAPITAL, "opening": CAPITAL, "net_before_charges": 0.0,
            "today_before_charges": 0.0, "gross": 0.0, "gross_unrealised": 0.0, "positions": [], "nav": CAPITAL,
            "net": 0.0, "today": 0.0, "charges_paid": 0.0, "charges_today": 0.0, **k}


class Mirror(unittest.TestCase):
    """The rules (review, pages 4-5): REVERSE gross = -1 x SAME gross; its return over SAME's opening value (today) and
    the starting capital (since the start); one magnitude for both signs; no negative zero; no base, no return."""

    def test_a_gain_day_shows_as_a_loss_of_the_same_size_on_the_same_opening(self):
        r = rv.book(same_book(today_before_charges=1000.0, net_before_charges=1000.0))
        self.assertEqual((r["today_before_charges"], r["opening"]), (-1000.0, CAPITAL))
        self.assertEqual(rv.ratio(1000.0, CAPITAL), 0.005)                              # SAME +0.50 %
        self.assertEqual(r["today_before_charges_pct"], -0.005)                          # REVERSE -0.50 %
        self.assertEqual((r["net_before_charges"], r["capital"], r["net_before_charges_pct"]), (-1000.0, CAPITAL, -0.005))

    def test_each_period_has_its_own_denominator(self):
        r = rv.book(same_book(opening=184442.13, today_before_charges=-3692.54, net_before_charges=-14845.20))
        self.assertEqual(r["today_before_charges_pct"], 3692.54 / 184442.13)            # today: the day's opening value
        self.assertEqual(r["net_before_charges_pct"], 14845.20 / CAPITAL)               # since the start: the capital

    def test_a_flat_day_is_flat_on_both_sides(self):
        for flat in (0.0, -0.0, 0):
            r = rv.book(same_book(today_before_charges=flat, net_before_charges=flat, gross=flat, gross_unrealised=flat))
            for k in ("today_before_charges", "net_before_charges", "gross", "gross_unrealised",
                      "today_before_charges_pct", "net_before_charges_pct"):
                self.assertTrue(positive_zero(r[k]), (flat, k, r[k]))

    def test_one_magnitude_for_both_signs(self):
        for x in (4383.7463, -4383.7463, 0.125, 0.005, -0.285, 1e-9, 123456789.123456):
            m = rv.mirror(x)
            self.assertEqual((m, abs(m), m + x), (-x, abs(x), 0.0))

    def test_paired_returns_sum_to_zero(self):
        for x in (4383.7463, -3692.54, 0.01):
            for base in (OPENING_17DEC, 184442.13, CAPITAL):
                self.assertEqual(rv.ratio(x, base) + rv.ratio(rv.mirror(x), base), 0.0)

    def test_no_opening_value_no_return(self):
        for opening in (0, 0.0, -5.0, None, float("nan"), float("inf"), "x", True):
            r = rv.book(same_book(opening=opening, today_before_charges=500.0))
            self.assertEqual(r["today_before_charges"], -500.0, opening)               # the amount is still shown
            self.assertIsNone(r["today_before_charges_pct"], opening)

    def test_missing_base_figures_stay_missing(self):
        r = rv.book({"capital": CAPITAL, "opening": CAPITAL})
        for k in ("net_before_charges", "today_before_charges", "gross", "gross_unrealised",
                  "net_before_charges_pct", "today_before_charges_pct"):
            self.assertIsNone(r[k], k)
        self.assertEqual(r["positions"], [])
        for bad in (None, float("nan"), float("-inf"), "", "abc", True, [1]):
            self.assertIsNone(rv.mirror(bad), bad)

    def test_nothing_of_the_paper_account_is_mirrored(self):
        r = rv.book(same_book(nav=194784.88, net=-5215.12, today=-5215.12, charges_paid=831.37, charges_today=831.37,
                              today_before_charges=-4383.75))
        for k in ("nav", "net", "today", "cash", "margin", "charges", "charges_paid", "charges_today", "drawdown",
                  "peak", "win_rate", "wins", "stop_exits", "marks", "equity", "limits", "room", "paused"):
            self.assertNotIn(k, r)
        self.assertEqual((r["reverse"], r["label"]), (True, "REVERSE · same fills, before charges"))
        self.assertEqual(r["same"]["today_before_charges"], -4383.75)


class Replay17Dec(unittest.TestCase):
    """The review's screenshot at 14:00 on 17 Dec 2026: SAME -4,383.75 (-2.31 %) on 1,89,657.24. The repriced view of
    the time showed +3,446.43 (+1.72 %) on its own 2,00,047.54; the exact mirror is +4,383.75 (+2.31 %) on 1,89,657.24."""

    def setUp(self):
        self.rows = [directions.sign("SHORT") * (exit_ - entry) * qty for _, qty, entry, exit_ in EXITS_17DEC]
        self.same = sum(self.rows)                            # SAME's figure for the day: the trades added first
        self.rev = rv.book(same_book(opening=OPENING_17DEC, today_before_charges=self.same))

    def test_the_mirror_of_the_day(self):
        self.assertAlmostEqual(self.same, -4383.7463, places=4)
        self.assertAlmostEqual(self.rev["today_before_charges"], 4383.7463, places=4)
        self.assertEqual(self.rev["opening"], OPENING_17DEC)                             # not 2,00,047.54
        self.assertEqual(round(self.rev["today_before_charges_pct"] * 100, 4), 2.3114)
        self.assertEqual(round(rv.ratio(self.same, OPENING_17DEC) * 100, 4), -2.3114)

    def test_paired_amounts_and_returns_sum_to_zero(self):
        self.assertEqual(self.rev["today_before_charges"] + self.same, 0.0)
        self.assertEqual(self.rev["today_before_charges_pct"] + rv.ratio(self.same, OPENING_17DEC), 0.0)

    def test_added_first_and_rounded_once(self):
        self.assertEqual(round(self.rev["today_before_charges"], 2), 4383.75)
        self.assertEqual(round(-sum(round(x, 2) for x in self.rows), 2), 4383.74)   # rounding each row first: a paisa off

    def test_each_part_of_itc_counts_once(self):
        self.assertEqual([q for s, q, *_ in EXITS_17DEC if s == "ITC"], [50, 476])
        self.assertAlmostEqual(self.rows[0] + self.rows[1], (294.9168 - 293.15) * 526, places=6)


class Positions(unittest.TestCase):
    """Open positions the other way round at the same fill and mark (review, page 4: long 100 at 500 marked at 502 is
    +200, +0.40 %; mirrored, a short at -200, -0.40 %)."""
    LONG = {"symbol": "AAA", "position_id": "p1", "direction": "LONG", "product": "MIS", "book": "intraday", "qty": 100,
            "entry": 500.0, "mark": 502.0, "stop": 495.0, "target": 510.0, "entry_fee": 20.5, "leverage": 5.0,
            "margin": 10000.0, "opened": "2026-12-17T10:02:29+05:30", "status": "OPEN", "gross_unrealised": 200.0,
            "unrealised": 179.5, "estimated_liquidation_net": 150.0, "stressed_loss": 600.0}

    def test_a_long_is_shown_short_at_the_same_fill_and_mark(self):
        m = rv.position(self.LONG)
        self.assertEqual((m["direction"], m["entry_side"], m["exit_side"]), ("SHORT", "SELL", "BUY"))
        self.assertEqual((m["symbol"], m["qty"], m["entry"], m["mark"], m["opened"]),
                         ("AAA", 100, 500.0, 502.0, "2026-12-17T10:02:29+05:30"))
        self.assertEqual(m["gross_unrealised"], -200.0)
        move = (m["entry"] - m["mark"]) / m["entry"]               # the page's direction-adjusted move, for a short
        self.assertEqual(move, -((self.LONG["mark"] - self.LONG["entry"]) / self.LONG["entry"]))
        self.assertEqual(round(move * 100, 2), -0.4)
        self.assertEqual(m["same"], {"direction": "LONG", "gross_unrealised": 200.0})

    def test_its_orders_and_margin_are_the_paper_account_s(self):
        m = rv.position(self.LONG)
        self.assertEqual((m["stop"], m["target"], m["margin"], m["leverage"], m["status"]), (495.0, 510.0, 10000.0, 5.0, "OPEN"))
        for k in ("unrealised", "estimated_liquidation_net", "entry_fee", "stressed_loss"):
            self.assertNotIn(k, m)                                  # its figures after charges stay with the account

    def test_a_short_is_shown_long(self):
        m = rv.position({**self.LONG, "direction": "SHORT", "gross_unrealised": -200.0})
        self.assertEqual((m["direction"], m["entry_side"], m["exit_side"], m["gross_unrealised"]), ("LONG", "BUY", "SELL", 200.0))

    def test_a_record_from_before_directions_is_a_long(self):
        old = {k: v for k, v in self.LONG.items() if k != "direction"}
        self.assertEqual(rv.position(old)["direction"], "SHORT")

    def test_a_partly_closed_position_keeps_only_its_open_quantity(self):
        itc = {**self.LONG, "symbol": "ITC", "direction": "SHORT", "qty": 476, "initial_qty": 526, "entry": 294.9168,
               "mark": 293.15, "gross_unrealised": (294.9168 - 293.15) * 476}       # 50 of 526 bought back already
        m = rv.position(itc)
        self.assertEqual((m["qty"], m["initial_qty"], m["direction"]), (476, 526, "LONG"))
        self.assertEqual(m["gross_unrealised"], -itc["gross_unrealised"])

    def test_the_order_of_the_positions_is_kept(self):
        r = rv.book(same_book(positions=[{**self.LONG, "symbol": "BBB", "direction": "SHORT"}, self.LONG]))
        self.assertEqual([(p["symbol"], p["direction"]) for p in r["positions"]], [("BBB", "LONG"), ("AAA", "SHORT")])


class BeforeCharges(unittest.TestCase):
    """directions.charges_paid: what a book paid since its start and on one day; an entry fee is paid when the position
    opens, an exit fee when it closes."""
    D1, D2 = "2026-12-14", "2026-12-15"

    def test_a_trade_carried_overnight_pays_its_entry_fee_on_one_day_and_its_exit_fee_on_the_next(self):
        t = {**ICICI, "opened": "2026-12-14T15:10:00+05:30", "closed": "2026-12-15T09:20:00+05:30"}
        self.assertEqual(directions.charges_paid([t], [], self.D2), {"total": 103.91, "today": 34.43})
        self.assertEqual(directions.charges_paid([t], [], self.D1), {"total": 103.91, "today": 69.48})

    def test_parts_of_one_position_share_its_entry_fee(self):
        first = {**ICICI, "qty": 48, "entry_fee": 34.74, "exit_fee": 17.22, "charges": 51.96, "status": "PARTIAL_EXIT"}
        rest = {**ICICI, "qty": 48, "entry_fee": 34.74, "exit_fee": 17.21, "charges": 51.95}
        paid = directions.charges_paid([first, rest], [], self.D2)
        self.assertAlmostEqual(paid["total"], 69.48 + 34.43, places=2)
        self.assertAlmostEqual(paid["today"], paid["total"], places=9)

    def test_an_open_position_counts_its_entry_fee_on_the_day_it_opened(self):
        held = [{"symbol": "AAA", "entry_fee": 40.0, "opened": "2026-12-15T10:00:00+05:30"},
                {"symbol": "BBB", "buy_fee": 25.0, "opened": "2026-12-14T10:00:00+05:30"}]     # an older record's name
        self.assertEqual(directions.charges_paid([], held, self.D2), {"total": 65.0, "today": 40.0})

    def test_a_time_in_another_zone_counts_on_its_ist_day(self):
        self.assertEqual(directions.ist_day("2026-12-14T19:00:00+00:00"), "2026-12-15")        # 00:30 IST
        self.assertEqual(directions.ist_day("2026-12-15T09:20:00+05:30"), "2026-12-15")
        self.assertEqual(directions.ist_day(None), "")


class Ledger_(unittest.TestCase):
    """The real paper flow: a short entered at the bid, stopped out at the ask, then the report with the reverse view."""

    def setUp(self):
        p = mock.patch.dict(CONFIG, {"books": {**(CONFIG.get("books") or {}), **STARTED}, "long_rules": {"enabled": False}})
        p.start()
        self.addCleanup(p.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        e = mock.patch("india_terminal.ledger.ENTRIES", Path(self.dir.name) / "entries.json")   # not the live switches
        e.start()
        self.addCleanup(e.stop)
        self.ledger = Ledger(Path(self.dir.name) / "paper.db")
        self.ledger.control("start", T0)

    def at(self, seconds):
        return T0 + timedelta(seconds=seconds)

    def book(self, bids, asks, at):
        return execution.book({"bids": bids, "asks": asks, "received_at": at.timestamp(), "lower": 50.0, "upper": 200.0},
                              received_at=at.timestamp())

    def observe(self, seconds, price, bid, ask):
        now = self.at(seconds)
        return self.ledger.observe("AAA", {"price": price, "bid": bid, "ask": ask, "stamp": now.timestamp(), "source": "test"},
                                   now, lower=50.0, upper=200.0)

    def report_at(self, when):
        """The report with its reverse view as the page gets it, with the ledger's clock at `when`."""
        class At(datetime):
            @classmethod
            def now(cls, tz=None):
                return when.astimezone(tz) if tz else when
        with mock.patch("india_terminal.ledger.datetime", At):
            return rv.attach(self.ledger.report())

    def short_open(self):
        with self.ledger.tx() as db:        # an earlier mark, so the entry step also writes one just before its fill
            self.ledger.breakers(db, T0 - timedelta(minutes=2), force_mark=True)
        p = dict(symbol="AAA", direction="SHORT", entry=100.0, stop=101.0, target=97.0, product="MIS",
                 expires=(T0 + timedelta(hours=4)).isoformat(), tier="T", strategy="test", confidence=.7, features={}, bar_time=1)
        mkt = dict(fresh=True, exclusions=[], halted=False, lower=50.0, upper=200.0, sector="Energy", max_correlation=None,
                   adv=5e9, multiplier=1.0, short_ok=True, leverage=5.0, book=self.book([(100.0, 10)], [(100.05, 500)], T0))
        self.assertEqual(self.ledger.entry(p, APPROVE, mkt, T0), "APPROVED")
        self.assertIsNone(self.observe(90, 100.5, 100.45, 100.55))         # a minute mark with the short open

    def short_then_stop(self):
        self.short_open()
        self.assertEqual(self.observe(150, 101.0, 100.9, 101.4)["reason"], "stop")
        self.ledger.exit_fill("AAA", self.book([(100.9, 50)], [(101.4, 10)], self.at(151)), self.at(151))

    def test_the_stopped_short_is_mirrored_at_its_recorded_fills(self):
        self.short_then_stop()
        rep = self.report_at(self.at(200))                                  # the same session, after the stop
        same, rev, t = rep["books"]["intraday"], rep["books"]["intraday"]["reverse"], rep["trades"][0]
        self.assertEqual((t["direction"], t["entry"], t["exit"], t["reason"]), ("SHORT", 100.0, 101.4, "stop"))
        for k, want in (("charges_paid", t["charges"]), ("charges_today", t["charges"]),
                        ("net_before_charges", t["gross"]), ("today_before_charges", t["gross"])):
            self.assertAlmostEqual(same[k], want, places=2, msg=k)
        self.assertLess(same["today_before_charges"], 0)                     # the stopped short lost before charges
        for k in ("net_before_charges", "today_before_charges", "gross"):
            self.assertEqual(rev[k], -same[k], k)                            # reversed: a long that won as much
        self.assertTrue(positive_zero(rev["gross_unrealised"]))              # nothing open
        self.assertEqual((rev["opening"], rev["capital"], rev["positions"]), (same["opening"], same["capital"], []))
        self.assertEqual(rev["today_before_charges_pct"] + same["today_before_charges"] / same["opening"], 0.0)
        self.assertEqual(rev["net_before_charges_pct"] + same["net_before_charges"] / same["capital"], 0.0)

    def test_the_next_session_is_flat_on_both_sides(self):
        self.short_then_stop()
        later = self.report_at(self.at(200) + timedelta(days=1))
        same, rev = later["books"]["intraday"], later["books"]["intraday"]["reverse"]
        self.assertEqual((same["charges_today"], same["today"], same["today_before_charges"]), (0.0, 0.0, 0.0))
        self.assertTrue(positive_zero(rev["today_before_charges"]))
        self.assertTrue(positive_zero(rev["today_before_charges_pct"]))
        self.assertEqual(rev["net_before_charges"], -same["net_before_charges"])   # since the start carries on

    def test_an_open_short_is_mirrored_as_a_long_at_the_same_fill_and_mark(self):
        self.short_open()
        rep = self.report_at(self.at(100))
        same, rev = rep["books"]["intraday"], rep["books"]["intraday"]["reverse"]
        p, m = same["positions"][0], rev["positions"][0]
        self.assertEqual((p["direction"], m["direction"], m["entry_side"], m["exit_side"]), ("SHORT", "LONG", "BUY", "SELL"))
        for k in ("symbol", "qty", "entry", "mark", "opened", "stop", "target", "margin"):
            self.assertEqual(m[k], p[k], k)
        self.assertAlmostEqual(p["gross_unrealised"], (100.0 - 100.5) * p["qty"], places=2)    # sold at 100, marked 100.5
        self.assertEqual(m["gross_unrealised"], -p["gross_unrealised"])
        for k in ("gross_unrealised", "net_before_charges", "today_before_charges"):
            self.assertEqual(rev[k], -same[k], k)
        self.assertAlmostEqual(same["net_before_charges"], same["gross_unrealised"], places=2)

    def test_one_report_for_both_views(self):
        # Worked out from the report's own SAME book: the mirror follows the figure the report holds, and the ledger is
        # not read again (a missing ledger path changes nothing).
        self.short_then_stop()
        rep = self.ledger.report()
        rep["books"]["intraday"]["today_before_charges"] = 123.45
        rv.attach(rep, Path(self.dir.name) / "missing" / "paper.db")
        self.assertEqual(rep["books"]["intraday"]["reverse"]["today_before_charges"], -123.45)

    def test_the_report_is_unchanged_apart_from_the_reverse_view(self):
        self.short_then_stop()
        before = self.ledger.report()
        after = rv.attach(self.ledger.report())
        rev = after["books"]["intraday"].pop("reverse")
        self.assertNotIn("error", rev)
        for r in (before, after):                     # computed a moment apart: the per-position mark ages differ
            for p in r["positions"]:
                p.pop("mark_age_s", None)
        self.assertEqual(json.dumps(before, sort_keys=True, default=str), json.dumps(after, sort_keys=True, default=str))
        self.assertNotIn("reverse", after["books"]["delivery"])        # delivery is never reversed

    def test_a_failure_leaves_the_report_and_says_why(self):
        self.short_then_stop()
        with mock.patch.object(rv, "book", side_effect=ValueError("bad book")):
            rep = rv.attach(self.ledger.report())
        self.assertEqual(rep["books"]["intraday"]["reverse"], {"error": "ValueError: bad book"})
        self.assertIn("nav", rep["books"]["intraday"])

    def test_nothing_before_the_books_start(self):
        with mock.patch.dict(CONFIG, {"books": {**CONFIG["books"], "since": "2099-01-01T00:00:00+05:30"}}):
            rep = rv.attach(self.ledger.report())
        self.assertNotIn("reverse", (rep.get("books") or {}).get("intraday") or {})

    def test_the_ledger_is_only_read(self):
        self.short_then_stop()
        snapshot = lambda: [r for r in __import__("sqlite3").connect(self.ledger.path).iterdump()]
        was = snapshot()
        rv.attach(self.ledger.report())
        self.assertEqual(snapshot(), was)


if __name__ == "__main__":
    unittest.main()
