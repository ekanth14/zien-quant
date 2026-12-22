"""Two separately funded paper books (owner, 8 Dec 2026): intraday (MIS, Rs 2 lakh, Zerodha leverage) and long-term
delivery (CNC, Rs 10 lakh, cash only). Each sizes from its own value and cash and has its own caps, stop guard and loss
limits; trades closed before the books started count in neither. Paper ledger only, no network."""
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_paper_directions as T                                        # noqa: E402
from india_terminal import books                                         # noqa: E402
from india_terminal import ledger as ledgermod                           # noqa: E402
from india_terminal.ledger import Ledger                                 # noqa: E402
from india_terminal.market import CONFIG, IST                            # noqa: E402

OPEN = T.OPEN                                                            # 23 Nov 2026 10:30, a session day
STARTED = {"enabled": True, "since": "2026-11-23T00:00:00+05:30"}


class Base(unittest.TestCase):
    since = STARTED["since"]

    def setUp(self):
        live = CONFIG.get("books") or {}
        fresh = {n: {**live[n], "peak_from": None} for n in ("intraday", "delivery") if n in live}    # not the owner's own re-base
        p = mock.patch.dict(CONFIG, {"books": {**live, **fresh, **STARTED, "since": self.since},
                                     "long_rules": {"enabled": False}})
        p.start()
        self.addCleanup(p.stop)
        self.dir = tempfile.TemporaryDirectory()
        self.addCleanup(self.dir.cleanup)
        g = mock.patch.object(ledgermod, "ENTRIES", Path(self.dir.name) / "entries.json")   # the STOP GUARD switch: ON
        g.start()
        self.addCleanup(g.stop)
        self.ledger = Ledger(Path(self.dir.name) / "paper.db")
        self.ledger.control("start", OPEN)

    def enter(self, proposal, mkt=None, now=OPEN):
        return self.ledger.entry(proposal, T.APPROVE, mkt or T.market(leverage=5.0, max_correlation=0.1), now)

    def closed_trade(self, product, net, at, reason="target", symbol="OLD"):
        with self.ledger.tx() as db:
            db.execute("INSERT INTO closed(data) VALUES(?)", (json.dumps({
                "symbol": symbol, "product": product, "direction": "LONG", "net": net, "gross": net, "charges": 0.0,
                "reason": reason, "opened": (at - timedelta(minutes=30)).isoformat(), "closed": at.isoformat(), "qty": 1,
                "entry": 100.0, "exit": 100.0, "strategy": "x", "tier": "LIQUID", "status": "CLOSED"}),))

    def book(self, name):
        return self.ledger.report()["books"][name]

    def held(self, symbol):
        return next(p for p in self.ledger.report()["positions"] if p["symbol"] == symbol)


class Config(unittest.TestCase):
    def test_the_shipped_books_and_a_fleet_wide_latch_wider_than_both(self):
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "india.json").read_text())
        b, r = cfg["books"], cfg["risk"]
        self.assertTrue(b["enabled"])
        self.assertEqual((b["intraday"]["capital"], b["delivery"]["capital"]), (200000, 1000000))
        self.assertTrue(b["intraday"]["leverage"])
        self.assertFalse(b["delivery"]["leverage"])
        total = b["intraday"]["capital"] + b["delivery"]["capital"]
        # one book's own limits act before the halt latch that stops the whole fleet. The day's loss: each book on its
        # own since 15 Dec 2026 (owner, testing phase: intraday 5 %, the halt kept at 3 %); both together before.
        self.assertGreaterEqual(r["loss_limit"] * total, max(b[n]["loss_limit"] * b[n]["capital"] for n in books.ORDER))
        self.assertGreaterEqual(r["drawdown_limit"] * total, sum(b[n]["drawdown_limit"] * b[n]["capital"] for n in books.ORDER))

    def test_a_position_s_book_is_its_product(self):
        self.assertEqual((books.book_of("MIS"), books.book_of("CNC"), books.book_of({"product": "MIS"})), ("intraday", "delivery", "intraday"))


class Sizing(Base):
    def test_an_intraday_trade_risks_half_a_percent_of_2_lakh_and_blocks_a_fifth(self):
        self.assertEqual(self.enter(T.long_proposal()), "APPROVED")      # entry 1000, stop 990: Rs 10 a share at risk
        p, b = self.held("RELIANCE"), self.book("intraday")
        self.assertEqual((p["qty"], p["leverage"], p["book"]), (100, 5.0, "intraday"))     # Rs 1,000 / Rs 10
        self.assertAlmostEqual(p["margin"], 20_000)                                       # Rs 1 lakh of shares at 5x
        self.assertAlmostEqual(b["cash"], 200_000 - 20_000 - p["entry_fee"])
        self.assertAlmostEqual(b["exposure"], 100_000)
        self.assertAlmostEqual(b["leverage_used"], 100_000 / b["nav"])
        self.assertAlmostEqual(self.book("delivery")["cash"], 1_000_000)                  # the other book is untouched

    def test_a_short_is_sized_from_the_intraday_book_too(self):
        self.assertEqual(self.enter(T.short_proposal()), "APPROVED")      # stop 1010 above 1000
        self.assertEqual((self.held("RELIANCE")["qty"], self.held("RELIANCE")["book"]), (100, "intraday"))

    def test_leverage_is_capped_at_4x_the_book_in_shares(self):
        # stop 0.6 % below: Rs 1,000 at risk buys 166 shares (Rs 1.66 lakh); four of them hold Rs 6.64 lakh
        for i in range(4):
            self.assertEqual(self.enter(T.long_proposal(symbol=f"S{i}", stop=994.0, bar_time=i),
                                        T.market(leverage=5.0, sector=f"X{i}", max_correlation=0.1)), "APPROVED")
        self.assertEqual(self.enter(T.long_proposal(symbol="S4", stop=994.0, bar_time=4),
                                    T.market(leverage=5.0, sector="X4", max_correlation=0.1)), "APPROVED")
        self.assertEqual(self.held("S4")["qty"], 135)                    # only the room left under Rs 8 lakh
        self.assertLessEqual(self.book("intraday")["exposure"], 800_000)
        res = self.enter(T.long_proposal(symbol="S5", stop=994.0, bar_time=5), T.market(leverage=5.0, sector="X5", max_correlation=0.1))
        self.assertIn("BOOK_EXPOSURE_CAP", res)

    def test_a_delivery_buy_is_cash_only_and_at_most_a_tenth_of_10_lakh(self):
        self.assertEqual(self.enter(T.long_proposal(product="CNC", stop=985.0)), "APPROVED")
        p, b = self.held("RELIANCE"), self.book("delivery")
        self.assertEqual((p["qty"], p["leverage"], p["book"]), (100, 1.0, "delivery"))    # Rs 1 lakh, not Rs 5,000 / 15
        self.assertAlmostEqual(p["margin"], 100_000)
        self.assertAlmostEqual(b["cash"], 1_000_000 - 100_000 - p["entry_fee"])
        self.assertAlmostEqual(self.book("intraday")["cash"], 200_000)


class Caps(Base):
    def wide(self, symbol, i, product="MIS", sector=None):                # a 5 % stop: 20 shares, Rs 20,000
        return self.enter(T.long_proposal(symbol=symbol, stop=950.0, target=1100.0, bar_time=i, product=product),
                          T.market(leverage=5.0, sector=sector or f"X{i}", max_correlation=0.1))

    def test_the_intraday_book_holds_at_most_6_and_the_delivery_book_still_buys(self):
        for i in range(6):
            self.assertEqual(self.wide(f"S{i}", i), "APPROVED")
        self.assertIn("BOOK_OPEN_CAP", self.wide("S6", 6))
        self.assertEqual(self.wide("D1", 7, "CNC"), "APPROVED")

    def test_two_per_sector_in_the_intraday_book(self):
        self.assertEqual(self.wide("A", 1, sector="Banks"), "APPROVED")
        self.assertEqual(self.wide("B", 2, sector="Banks"), "APPROVED")
        self.assertIn("BOOK_SECTOR_CAP", self.wide("C", 3, sector="Banks"))

    def test_the_delivery_book_buys_at_most_4_new_holdings_a_day(self):
        for i in range(4):
            self.assertEqual(self.wide(f"D{i}", i, "CNC"), "APPROVED")
        self.assertIn("BOOK_DAILY_CAP", self.wide("D4", 4, "CNC"))
        self.assertEqual(self.wide("M1", 5), "APPROVED")                 # intraday has its own count

    def test_the_stop_guard_counts_one_book_only(self):
        for k in range(3):
            self.closed_trade("MIS", -900.0, OPEN - timedelta(minutes=10 + k), reason="stop", symbol=f"L{k}")
        self.assertIn("STOP_GUARD", self.wide("M1", 1))
        self.assertEqual(self.wide("D1", 2, "CNC"), "APPROVED")
        self.assertIn("STOP_GUARD", self.ledger.pre_vetoes("M2", OPEN, "MIS"))
        self.assertNotIn("STOP_GUARD", self.ledger.pre_vetoes("D2", OPEN, "CNC"))


class LossLimits(Base):
    def test_a_bad_intraday_day_pauses_intraday_entries_only(self):
        # just over the intraday book's day loss limit (5 % of Rs 2 lakh since 15 Dec 2026; 2.5 % before)
        loss = -(books.settings()["intraday"]["loss_limit"] * 200_000 + 200.0)
        self.closed_trade("MIS", loss, OPEN - timedelta(minutes=20))
        res = self.enter(T.long_proposal(symbol="M1", stop=950.0, target=1100.0))
        self.assertIn("BOOK_LOSS_LIMIT", res)
        self.assertEqual(self.enter(T.long_proposal(symbol="D1", product="CNC", stop=985.0, bar_time=2)), "APPROVED")
        self.assertIn("BOOK_LOSS_LIMIT", self.ledger.pre_vetoes("M2", OPEN, "MIS"))
        self.assertNotIn("BOOK_LOSS_LIMIT", self.ledger.pre_vetoes("D2", OPEN, "CNC"))
        self.assertAlmostEqual(self.book("intraday")["realised"], loss)
        rows = self.ledger.report()
        self.assertEqual(rows["start_capital"], 1_200_000)
        self.assertFalse(self.ledger.controls()["halted"])                 # the fleet-wide latch is not touched

    def test_a_drawdown_pause_holds_until_the_peak_is_rebased(self):
        early = {**CONFIG["books"], "since": "2026-11-01T00:00:00+05:30"}
        with mock.patch.dict(CONFIG, {"books": early}):
            self.closed_trade("MIS", -21_000.0, OPEN - timedelta(days=3))  # 20 Nov: 10.5 % below the Rs 2 lakh start
            with self.ledger.tx() as db:
                db.execute("INSERT INTO book_equity VALUES(?,?,?,?,?,?)", ("2026-11-20", "intraday", 200_000, 179_000, 179_000, 200_000))
            res = self.enter(T.long_proposal(symbol="M1", stop=950.0, target=1100.0))
            self.assertIn("BOOK_DRAWDOWN", res)                             # today opened on 179,000: no daily loss
            self.assertNotIn("BOOK_LOSS_LIMIT", res)
        books_cfg = {**early, "intraday": {**early["intraday"], "peak_from": OPEN.date().isoformat()}}
        with mock.patch.dict(CONFIG, {"books": books_cfg}):                 # the owner re-bases after a review
            self.assertEqual(self.enter(T.long_proposal(symbol="M2", stop=950.0, target=1100.0, bar_time=2)), "APPROVED")


class Start(Base):
    def test_trades_before_the_start_count_in_neither_book(self):
        self.closed_trade("MIS", -10_082.0, OPEN - timedelta(days=5))     # the old single pot
        self.closed_trade("CNC", 5_045.0, OPEN - timedelta(days=5), symbol="OLD2")
        r = self.ledger.report()
        self.assertAlmostEqual(r["nav"], 1_200_000)
        self.assertAlmostEqual(r["realised"], 0.0)
        self.assertEqual((r["legacy"]["trades"], round(r["legacy"]["net"])), (2, -5_037))
        self.assertAlmostEqual(r["books"]["intraday"]["nav"], 200_000)
        self.assertAlmostEqual(r["books"]["delivery"]["nav"], 1_000_000)
        self.assertTrue(r["books"]["active"])
        # On the page and in the export, those trades are labelled as such, never put in a book.
        self.assertEqual({t["symbol"]: t["book"] for t in r["trades"]}, {"OLD": "before the books", "OLD2": "before the books"})
        self.closed_trade("MIS", 120.0, OPEN, symbol="NEW")
        self.assertEqual(next(t["book"] for t in self.ledger.report()["trades"] if t["symbol"] == "NEW"), "intraday")

    def test_the_first_books_day_opens_on_their_capital(self):
        with self.ledger.tx() as db:                                       # the old pot's last close
            db.execute("INSERT INTO equity VALUES('2026-11-20',1005923.7,993236.7,991294.8,1006754.4)")
        self.assertEqual(self.enter(T.long_proposal()), "APPROVED")
        day = next(e for e in self.ledger.report()["equity"] if e["day"] == OPEN.date().isoformat())
        self.assertAlmostEqual(day["opening"], 1_200_000)

    def test_a_first_day_row_from_the_old_fleet_is_rebased(self):
        with self.ledger.tx() as db:                                       # START ALL pressed late: the old code
            db.execute("INSERT INTO equity VALUES('2026-11-20',1005923.7,993236.7,991294.8,1006754.4)")
            db.execute("INSERT INTO equity VALUES(?,993236.7,991000.0,990500.0,993236.7)", (OPEN.date().isoformat(),))
        self.assertEqual(self.enter(T.long_proposal()), "APPROVED")
        day = next(e for e in self.ledger.report()["equity"] if e["day"] == OPEN.date().isoformat())
        self.assertAlmostEqual(day["opening"], 1_200_000)
        self.assertGreater(day["low"], 1_190_000)                          # no old-basis low left behind
        self.assertFalse(self.ledger.controls()["halted"])


class BeforeTheStart(Base):
    since = "2026-12-09T00:00:00+05:30"                                   # after the test clock

    def test_before_the_start_the_single_pot_still_trades(self):
        self.assertEqual(self.enter(T.long_proposal()), "APPROVED")
        self.assertEqual(self.held("RELIANCE")["qty"], 150)               # 15 % of Rs 10 lakh, as before
        self.assertNotIn("book", self.ledger.positions()[0])            # the record carries no book
        self.assertIsNone(self.ledger.books_room(OPEN))


if __name__ == "__main__":
    unittest.main()
