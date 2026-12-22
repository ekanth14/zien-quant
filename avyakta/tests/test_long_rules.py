"""Long-direction entry rules (owner's review of the long trades, 8 Dec 2026): no new long from 13:00 IST, and an
intraday long needs reward:risk >= 1.15. Shorts are never affected. Paper only, no network."""
import asyncio
import json
import sys
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fixes_0112_noon import Harness                              # noqa: E402
from india_terminal import long_rules                                  # noqa: E402
from india_terminal.fleet import Event                                 # noqa: E402
from india_terminal.market import CONFIG, IST                          # noqa: E402

AT = datetime(2026, 12, 8, 11, 0, tzinfo=IST)


class Rules(unittest.TestCase):
    def test_late_longs_and_floor_target_intraday_longs_are_skipped(self):
        late = AT.replace(hour=13, minute=0)
        self.assertIsNone(long_rules.veto("LONG", "MIS", 100.0, 99.2, 101.0, AT))              # 1.25
        self.assertEqual(long_rules.veto("LONG", "MIS", 100.0, 99.4, 100.6, AT), "LONG_MIS_REWARD_RISK")   # 1.0
        self.assertIsNone(long_rules.veto("LONG", "CNC", 100.0, 99.4, 100.6, AT))              # delivery: 2R by design
        self.assertEqual(long_rules.veto("LONG", "CNC", 100.0, 99.0, 102.0, late), "LONG_AFTER_1300")
        self.assertIsNone(long_rules.veto("LONG", "CNC", 100.0, 99.0, 102.0, late.replace(hour=12, minute=59)))

    def test_shorts_are_never_touched(self):
        for t in (AT, AT.replace(hour=14, minute=30)):
            self.assertIsNone(long_rules.veto("SHORT", "MIS", 100.0, 100.6, 99.4, t))

    def test_one_switch_turns_both_off(self):
        with mock.patch.dict(CONFIG, {"long_rules": {"enabled": False}}):
            self.assertIsNone(long_rules.veto("LONG", "MIS", 100.0, 99.4, 100.6, AT.replace(hour=14)))

    def test_config_carries_the_rules_and_leaves_short_rules_alone(self):
        cfg = json.loads((Path(__file__).resolve().parent.parent / "config" / "india.json").read_text())
        self.assertEqual((cfg["long_rules"]["last_entry"], cfg["long_rules"]["mis_min_reward_risk"]), ("13:00", 1.15))
        self.assertTrue(cfg["short_rules"]["enabled"])


def bars(now, spread):
    """15-minute bars around 100 whose high-low range (so ATR) is `spread` rupees."""
    last = int(now.timestamp() // 900) * 900
    return [{"t": c - 900, "o": 100, "h": 100 + spread / 2, "l": 100 - spread / 2, "c": 100, "v": 1000, "closed": True}
            for c in range(last - 900 * 60, last + 1, 900)]


class InTheFleet(Harness):
    def run_signal(self, direction, spread, at):
        self.now[0] = at
        sent = []

        async def capture(ev):
            sent.append(ev)
        self.fleet.bus.send = capture
        e = Event("Signal", "AAA", {"bars": bars(at, spread), "row": {"tier": "LIQUID"}, "strategy": "EMA 9/21",
                                    "depth": {"bid": 99.95, "ask": 100.05}, "confidence": .7, "direction": direction})
        asyncio.run(self.fleet.intent(e))
        with self.ledger.tx() as db:
            rows = [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind='EntryBlocked'")]
        return [ev.kind for ev in sent], [r["primary"] for r in rows]

    def test_a_morning_long_with_room_goes_ahead(self):
        sent, blocked = self.run_signal("LONG", 0.8, AT)                  # ATR 0.8 %: target 1.2 %, stop 0.96 %
        self.assertEqual((sent, blocked), (["TradeIntent"], []))

    def test_a_long_after_13_is_skipped_and_recorded(self):
        sent, blocked = self.run_signal("LONG", 0.8, AT.replace(hour=13, minute=5))
        self.assertEqual((sent, blocked), ([], ["LONG_AFTER_1300"]))

    def test_an_intraday_long_at_reward_risk_one_is_skipped(self):
        sent, blocked = self.run_signal("LONG", 0.3, AT)                  # quiet stock: 0.6 % stop and 0.6 % target
        self.assertEqual((sent, blocked), ([], ["LONG_MIS_REWARD_RISK"]))

    def test_a_short_is_handled_exactly_as_without_the_long_rules(self):
        at = AT.replace(hour=13, minute=5)
        with_rules = self.run_signal("SHORT", 0.3, at)
        with mock.patch.dict(CONFIG, {"long_rules": {"enabled": False}}):
            with self.ledger.tx() as db:
                db.execute("DELETE FROM seen")                                # the same bar may be tried again
            without = self.run_signal("SHORT", 0.3, at)
        self.assertEqual(with_rules[0], without[0])
        self.assertFalse([b for b in with_rules[1] if b.startswith("LONG_")])


if __name__ == "__main__":
    unittest.main()
