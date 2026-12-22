"""Cut-off recovery (owner, 8 Dec 2026): intraday positions left UNRESOLVED_AT_CUTOFF because the app had no prices
(laptop asleep) are settled from 1-minute bars as the paper rules would have settled them. Paper only: temporary
ledgers, synthetic bars, no network."""
import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                       # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import cutoff_recovery as cr                       # noqa: E402
from india_terminal.fleet import Fleet                                 # noqa: E402
from india_terminal.ledger import Ledger                               # noqa: E402
from india_terminal.market import CONFIG, IST                          # noqa: E402
from test_paper_audit import T0, short_10                             # noqa: E402

from feature_switches import module_patch                             # noqa: E402
setUpModule, tearDownModule = module_patch()

DAY = datetime(2026, 12, 7, tzinfo=IST)


def at(hh, mm, ss=0, day=DAY):
    return day.replace(hour=hh, minute=mm, second=ss)


def minute_bars(start, end, price=100.5, day=DAY, special=None):
    """1-minute bars from start to end (inclusive, 'HH:MM'); special = {'HH:MM': (o, h, l, c)}."""
    out, t = [], at(*map(int, start.split(":")), day=day)
    stop = at(*map(int, end.split(":")), day=day)
    while t <= stop:
        o, h, l, c = (special or {}).get(t.strftime("%H:%M"), (price, price + 0.1, price - 0.1, price))
        out.append({"t": int(t.timestamp()), "o": o, "h": h, "l": l, "c": c, "v": 1000.0})
        t += timedelta(minutes=1)
    return out


def position(direction="LONG", **kw):
    p = {"symbol": "AAA", "direction": direction, "product": "MIS", "qty": 10, "entry": 100.0,
         "stop": 99.0 if direction == "LONG" else 101.0, "target": 102.0 if direction == "LONG" else 98.0,
         "opened": at(10, 30).isoformat(), "mark_at": at(14, 44, 13).timestamp(), "last_bid": 100.0, "last_ask": 100.1,
         "status": "UNRESOLVED_AT_CUTOFF", "last_exit_problem": "MISSING_OBSERVATION",
         "pending_exit": {"reason": "square_off", "kind": "market", "limit": None, "triggered_at": at(15, 6, 1).timestamp()}}
    p.update(kw)
    return p


class Replay(unittest.TestCase):
    def setUp(self):
        self.flat = mock.patch.dict(CONFIG["calendar"], {"mis_flat": "15:00"})
        self.flat.start()

    def tearDown(self):
        self.flat.stop()

    def test_nothing_touched_squares_off_at_the_flat_time_across_half_the_spread(self):
        pl = cr.plan(position(), minute_bars("14:30", "15:29"))
        self.assertEqual((pl["outcome"], pl["at"]), ("square_off", at(15, 0).timestamp()))
        self.assertEqual(pl["window"], [at(14, 45).timestamp(), at(15, 0).timestamp()])
        self.assertAlmostEqual(pl["price"], 100.45)                       # 15:00 open 100.5, sold at the bid
        self.assertTrue(pl["action"]["recovered"])

    def test_a_stop_touched_while_asleep_exits_at_the_stop_when_it_happened(self):
        bars = minute_bars("14:30", "15:29", special={"14:50": (100.2, 100.3, 98.9, 99.1)})
        pl = cr.plan(position(), bars)
        self.assertEqual((pl["outcome"], pl["at"]), ("stop", at(14, 50, 30).timestamp()))
        self.assertAlmostEqual(pl["price"], 98.95)                        # stop 99 crossed by half the spread
        self.assertEqual(pl["action"]["trigger_price"], 99.0)

    def test_a_short_target_fills_at_the_target_as_a_resting_limit(self):
        bars = minute_bars("14:30", "15:29", price=99.5, special={"14:52": (99.2, 99.3, 97.9, 98.4)})
        pl = cr.plan(position("SHORT"), bars)
        self.assertEqual((pl["outcome"], pl["price"], pl["action"]["limit"]), ("target", 98.0, 98.0))

    def test_bars_that_do_not_cover_the_window_mean_wait(self):
        self.assertIn("wait", cr.plan(position(), minute_bars("14:30", "14:55")))
        holey = [b for b in minute_bars("14:30", "15:29") if not at(14, 48).timestamp() <= b["t"] <= at(14, 54).timestamp()]
        self.assertIn("wait", cr.plan(position(), holey))

    def test_an_odd_last_book_costs_at_most_25_bp(self):
        pl = cr.plan(position(last_bid=90.0, last_ask=110.0), minute_bars("14:30", "15:29"))
        self.assertAlmostEqual(pl["half_spread"], 100.5 * 25 / 1e4, places=4)

    def test_only_data_gaps_after_the_session_are_recovered(self):
        evening = at(16, 0)
        self.assertIsNone(cr.why_not(position(), evening))
        self.assertIsNone(cr.why_not(position(last_exit_problem=None), evening))     # never tried (after the close)
        self.assertIn("market reason", cr.why_not(position(last_exit_problem="ONE_SIDED_BOOK"), evening))
        self.assertIn("not ended", cr.why_not(position(), at(15, 20)))
        self.assertIsNotNone(cr.why_not(position(product="CNC"), evening))
        self.assertIsNotNone(cr.why_not(position(status="OPEN"), evening))


class Ledgered(unittest.TestCase):
    """End to end on a real (temporary) ledger: the fill, the trade and the audit trail."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.dir.name) / "paper.db")
        self.ledger.control("start", T0)
        self.flat = mock.patch.dict(CONFIG["calendar"], {"mis_flat": "15:00"})
        self.flat.start()
        short_10(self.ledger)                                             # 10 shares short at 100, 23 Nov 10:30
        self.day = T0.replace(hour=0, minute=0)
        self.ledger.unresolved_after_close(T0.replace(hour=15, minute=40))

    def tearDown(self):
        self.flat.stop()
        self.dir.cleanup()

    def test_settle_books_the_square_off_at_its_own_time(self):
        p = self.ledger.positions()[0]
        bars = minute_bars("10:31", "15:29", price=99.6, day=self.day)
        out = cr.settle(self.ledger, p, bars, T0.replace(hour=16))
        self.assertEqual((out["status"], out["qty"]), ("FILLED", 10))
        self.assertEqual(self.ledger.positions(), [])
        t = self.ledger.report()["trades"][-1]
        self.assertEqual((t["reason"], t["closed"][11:19]), ("square_off", "15:00:00"))
        self.assertEqual(t["exit_evidence"]["evidence"], "BAR_PROXY")
        self.assertGreater(t["gross"], 0)                                 # covered below the 100 entry
        with self.ledger.tx() as db:
            ev = db.execute("SELECT detail FROM events WHERE kind='CutoffRecovery'").fetchone()
        self.assertEqual(json.loads(ev[0])["replayed_as"], "square_off")
        self.assertEqual(cr.settle(self.ledger, p, bars, T0.replace(hour=16))["reason"], "NO_POSITION")   # settled once

    def test_the_fleet_recovers_after_the_session_and_paces_its_attempts(self):
        bars = minute_bars("10:31", "15:29", price=99.6, day=self.day)

        class Broker:
            name = "FAKE"
            calls = 0

            def history(self, symbol, tf, days, fresh=False):
                Broker.calls += 1
                return bars if tf == 1 else []
        now = T0.replace(hour=16)
        f = Fleet(self.ledger, Broker(), clock=lambda: now)
        done = asyncio.run(f.cutoff_recovery(now))
        self.assertEqual(len(done), 1)
        self.assertEqual(self.ledger.positions(), [])
        self.assertEqual(asyncio.run(f.cutoff_recovery(now + timedelta(seconds=60))), [])   # paced: every 10 minutes
        self.assertEqual(Broker.calls, 1)

    def test_at_the_next_open_recovery_runs_before_the_first_book_fallback(self):
        bars = minute_bars("10:31", "15:29", price=99.6, day=self.day)

        class Broker:
            name = "FAKE"

            def history(self, symbol, tf, days, fresh=False):
                return bars

            def depth(self, tick):
                raise AssertionError("the open's book must not be read: recovery settled it first")
        opening = (self.day + timedelta(days=2)).replace(hour=9, minute=16)            # 24 Nov is an NSE holiday
        f = Fleet(self.ledger, Broker(), clock=lambda: opening)
        asyncio.run(f.cutoff_exits(opening, self.ledger.positions()))
        self.assertEqual(self.ledger.positions(), [])
        self.assertEqual(self.ledger.report()["trades"][-1]["closed"][:10], self.day.date().isoformat())


if __name__ == "__main__":
    unittest.main()
