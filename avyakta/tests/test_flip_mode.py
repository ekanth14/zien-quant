"""Flip mode (owner, 8 Dec 2026): OFF by default; when on, an automatic intraday entry is traded as its exact mirror
image (opposite direction, stop and target levels swapped). Delivery entries and short-rule setups never flip. Paper
only, no network."""
import asyncio
import json
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fixes_0112_noon import Harness                              # noqa: E402
from test_long_rules import AT, bars                                   # noqa: E402
from india_terminal import fleet as fleetmod                           # noqa: E402
from india_terminal import flip_mode                                   # noqa: E402
from india_terminal.fleet import Event                                 # noqa: E402
from india_terminal.market import CONFIG                               # noqa: E402

ON = {"flip_mode": {"enabled": True}}
BOOK = {"bid": 99.95, "ask": 100.05}


class Mirror(unittest.TestCase):
    def test_off_by_default_and_in_the_shipped_config(self):
        self.assertFalse(flip_mode.DEFAULTS["enabled"])
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "india.json").read_text())
        self.assertFalse(cfg["flip_mode"]["enabled"])
        with mock.patch.dict(CONFIG, {"flip_mode": {"enabled": False}}):
            self.assertIsNone(flip_mode.mirror("LONG", "MIS", None, BOOK, 99.4, 101.0))

    def test_a_long_becomes_a_short_with_the_levels_swapped(self):
        with mock.patch.dict(CONFIG, ON):
            self.assertEqual(flip_mode.mirror("LONG", "MIS", None, BOOK, 99.4, 101.0),
                             {"direction": "SHORT", "price": 99.95, "stop": 101.0, "target": 99.4})
            self.assertEqual(flip_mode.mirror("SHORT", "MIS", None, BOOK, 100.6, 99.0),
                             {"direction": "LONG", "price": 100.05, "stop": 99.0, "target": 100.6})

    def test_delivery_setups_and_a_missing_book_never_flip(self):
        with mock.patch.dict(CONFIG, ON):
            self.assertIsNone(flip_mode.mirror("LONG", "CNC", None, BOOK, 99.4, 101.0))
            self.assertIsNone(flip_mode.mirror("SHORT", "MIS", {"rule": "orb5"}, BOOK, 100.6, 99.0))
            self.assertIsNone(flip_mode.mirror("LONG", "MIS", None, {}, 99.4, 101.0))


class InTheFleet(Harness):
    def run_signal(self, direction="LONG", spread=0.8, at=AT):
        self.now[0] = at
        sent = []

        async def capture(ev):
            sent.append(ev)
        self.fleet.bus.send = capture
        e = Event("Signal", "AAA", {"bars": bars(at, spread), "row": {"tier": "LIQUID"}, "strategy": "EMA 9/21",
                                    "depth": dict(BOOK), "confidence": .7, "direction": direction})
        asyncio.run(self.fleet.intent(e))
        return [ev.values["proposal"] for ev in sent if ev.kind == "TradeIntent"]

    def test_switched_off_the_fleet_trades_exactly_as_before(self):
        p = self.run_signal()[0]
        self.assertEqual((p["direction"], p["strategy"]), ("LONG", "EMA 9/21"))
        self.assertNotIn("flipped_from", p)

    def test_switched_on_the_long_is_traded_as_its_mirror(self):
        plain = self.run_signal()[0]
        with self.ledger.tx() as db:
            db.execute("DELETE FROM seen")                                    # the same bar may be tried again
        with mock.patch.dict(CONFIG, ON), mock.patch.object(fleetmod, "short_allowed", lambda s: True):
            p = self.run_signal()[0]
        self.assertEqual((p["direction"], p["strategy"], p["product"]), ("SHORT", "EMA 9/21 (flipped)", "MIS"))
        self.assertEqual((p["entry"], p["stop"], p["target"]), (99.95, plain["target"], plain["stop"]))
        self.assertEqual(p["flipped_from"]["direction"], "LONG")

    def test_a_flipped_short_still_needs_a_shortable_stock(self):
        with mock.patch.dict(CONFIG, ON), mock.patch.object(fleetmod, "short_allowed", lambda s: False):
            self.assertEqual(self.run_signal(), [])
        with self.ledger.tx() as db:
            rows = [json.loads(r[0])["primary"] for r in db.execute("SELECT detail FROM events WHERE kind='EntryBlocked'")]
        self.assertEqual(rows, ["FLIP_SHORT_NOT_ALLOWED"])

    def test_the_long_rules_judge_the_original_entry_before_the_flip(self):
        with mock.patch.dict(CONFIG, ON), mock.patch.object(fleetmod, "short_allowed", lambda s: True):
            self.assertEqual(self.run_signal(at=AT.replace(hour=13, minute=5)), [])   # a late long is skipped, not flipped


if __name__ == "__main__":
    unittest.main()
