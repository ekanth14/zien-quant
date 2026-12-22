"""Telegram alerts for REAL-money events (fake Telegram API, temporary databases; nothing is sent anywhere)."""
import json
import sqlite3
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet_directions  # noqa: F401,E402  (stubs heavy numeric libraries where absent)
from india_terminal import telegram_bot as tb                              # noqa: E402
from india_terminal.ledger import Ledger                                   # noqa: E402


class LiveAlerts(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.sent = []
        api = lambda method, **kw: self.sent.append(kw.get("text")) or {}
        self.bot = tb.Bot(api, -100, {1}, ledger=Ledger(self.dir / "p.db"), state_path=self.dir / "state.json",
                          sleep=lambda s: None, token_expiry=lambda: None)
        self.db = self.dir / "live.db"
        with sqlite3.connect(self.db) as db:
            db.execute("CREATE TABLE live_events(id INTEGER PRIMARY KEY, time TEXT, kind TEXT, symbol TEXT, detail TEXT)")
            db.execute("INSERT INTO live_events(time,kind,symbol,detail) VALUES('t','ENTRY_FILLED','OLD','{}')")

    def add(self, kind, symbol="", **detail):
        with sqlite3.connect(self.db) as db:
            db.execute("INSERT INTO live_events(time,kind,symbol,detail) VALUES('t',?,?,?)", (kind, symbol, json.dumps(detail)))

    def test_history_is_not_replayed_then_new_events_are_posted(self):
        self.assertEqual(self.bot.live_alerts(self.db), 0)                    # first run: cursor only
        self.add("ENTRY_FILLED", "WIPRO", qty=1, price=187.05)
        self.add("STOP_PLACED", "WIPRO", stop=185.95)                         # routine: not posted
        self.add("CLOSED", "WIPRO", price=188.75, gross=1.7, reason="paper exit")
        self.add("DISARMED", reason="real-money loss today reached the limit", flatten=True)
        self.assertEqual(self.bot.live_alerts(self.db), 3)
        self.assertIn("REAL entry filled · WIPRO", self.sent[0])
        self.assertIn("REAL position closed · WIPRO", self.sent[1])
        self.assertIn("closing every real position", self.sent[2])
        self.assertEqual(self.bot.live_alerts(self.db), 0)                    # nothing twice

    def test_no_database_no_alerts(self):
        self.assertEqual(self.bot.live_alerts(self.dir / "missing.db"), 0)


if __name__ == "__main__":
    unittest.main()
