"""Closing values of the shares held overnight. Run: python -m unittest india_terminal.test_overnight"""
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import bhav_history, overnight, rustcore, service
from .ledger import Ledger
from .market import CONFIG, IST
from .test_rust_ledger import REQUIRE, dump

NOON = datetime(2026,12,29,12,40,tzinfo=IST)


def position(symbol, mark, at=NOON, **more):
    return {"symbol":symbol,"product":"CNC","qty":11,"entry":mark,"buy_fee":20.0,"mark":mark,"opened":(at-timedelta(hours=1)).isoformat(),
            "last_bar":at.timestamp(),"stop":mark*.99,"target":mark*1.02,"expires":"2027-01-05T11:38:44+05:30","sector":"Pharma",**more}


class Overnight(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.books = [Ledger(Path(folder.name)/name) for name in ("python.db","rust.db")]

    def hold(self, *positions):
        for book in self.books:
            with book.tx() as db:
                for p in positions:
                    db.execute("INSERT INTO positions VALUES(?,?)",(p["symbol"],json.dumps(p)))

    def both(self, closes, at):
        python,rust = self.books
        rustcore._failure = None
        expected,got = python.python_revalue(closes,at),rust.revalue(closes,at)
        self.assertEqual(expected,got)
        if REQUIRE:
            self.assertEqual(rustcore.status(),"loaded")
        self.assertEqual(dump(python.path),dump(rust.path))
        return expected

    def test_values_all_shares_in_one_step(self):
        self.hold(position("DIVISLAB",13220.0),position("TCS",3000.0),position("DAY",500.0,product="MIS"),position("SPLIT",1000.0),
                  position("NEWER",200.0,NOON+timedelta(days=1)),position("UNKNOWN",50.0))
        at = overnight.end_of(NOON.date())
        done = self.both({"DIVISLAB":13253.0,"TCS":2950.5,"DAY":505.0,"SPLIT":200.0,"NEWER":210.0},at)
        self.assertEqual(done,["DIVISLAB","TCS"])            # not the intraday one, a split, newer prices or a share without a close
        held = {p["symbol"]:p for p in self.books[1].positions()}
        self.assertEqual((held["DIVISLAB"]["mark"],held["DIVISLAB"]["last_bar"]),(13253.0,at.timestamp()))
        self.assertEqual([held[s]["mark"] for s in ("DAY","SPLIT","NEWER","UNKNOWN")],[500.0,1000.0,200.0,50.0])
        with self.books[1].tx() as db:
            day,_,last,_,_ = db.execute("SELECT * FROM equity").fetchone()
        self.assertEqual(day,"2026-12-29")                   # the row belongs to the session, not to the moment of the update
        self.assertAlmostEqual(last,CONFIG["risk"]["initial_nav"]-6*20+11*(33-49.5))
        self.assertEqual(self.both({"DIVISLAB":13000.0},at),[])      # once a session

    def test_a_stop_is_left_to_the_next_session(self):
        self.hold(position("TCS",3000.0))
        self.assertEqual(self.both({"TCS":2900.0},overnight.end_of(NOON.date())),["TCS"])
        self.assertEqual(len(self.books[1].positions()),1)

    def test_halves_of_an_update_never_halt(self):
        """One share fell by far more than the daily limit allows, another rose as much: the account lost nothing."""
        self.hold(position("FELL",1000.0,qty=300),position("ROSE",1000.0,qty=300))
        self.both({"FELL":900.0,"ROSE":1100.0},overnight.end_of(NOON.date()))
        self.assertFalse(self.books[1].controls()["halted"])

    def test_a_real_loss_still_halts(self):
        self.hold(position("FELL",1000.0,qty=300))
        self.both({"FELL":900.0},overnight.end_of(NOON.date()))
        self.assertTrue(self.books[1].controls()["halted"])

    def step(self, now, bars):
        asked = []
        with (patch.object(bhav_history,"catch_up",lambda symbols,now,fetch: asked.append(symbols)),
              patch.object(service,"records",lambda symbol,interval,limit,now: bars.get(symbol,[]))):
            return overnight.step(self.books[1],now),asked

    def test_every_missed_session_in_order(self):
        self.hold(position("DIVISLAB",13220.0))
        at = lambda day: datetime(2026,12,day,tzinfo=IST).timestamp()
        bars = {"DIVISLAB":[{"t":at(28),"c":13100.0},{"t":at(29),"c":13253.0},{"t":at(30),"c":13300.0},{"t":at(31),"c":13350.0}]}
        done,asked = self.step(datetime(2027,1,1,8,tzinfo=IST),bars)
        self.assertEqual(done,{"2026-12-29":["DIVISLAB"],"2026-12-30":["DIVISLAB"],"2026-12-31":["DIVISLAB"]})
        self.assertEqual(asked,[["DIVISLAB"]])
        with self.books[1].tx() as db:
            self.assertEqual([r[0] for r in db.execute("SELECT day FROM equity ORDER BY day")],["2026-12-29","2026-12-30","2026-12-31"])
        self.assertEqual(self.step(datetime(2027,1,1,8,15,tzinfo=IST),bars),({},[]))      # nothing left to do, and NSE isn't asked again

    def test_waits_while_the_fleet_has_newer_prices(self):
        self.hold(position("A",100.0),position("B",100.0,NOON+timedelta(days=1)))
        self.assertEqual(self.step(NOON+timedelta(days=1),{}),({},[]))

    def test_nothing_held(self):
        self.assertEqual(self.step(NOON,{}),({},[]))

    def test_the_close_counts_from_its_own_time(self):
        self.assertEqual(overnight.end_of(date(2026,12,29)).isoformat(),"2026-12-29T15:35:00+05:30")


if __name__=="__main__":
    unittest.main()
