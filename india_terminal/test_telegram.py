"""Telegram group bot. Run: python -m unittest india_terminal.test_telegram"""
import io
import json
import tempfile
import unittest
import urllib.error
from pathlib import Path
from unittest.mock import patch

from . import telegram_bot as T
from .ledger import Ledger
from .tests import clock

GROUP, ME, FRIEND, STRANGER_CHAT = -100123, 111, 222, -100999


class FakeAPI:
    def __init__(self, updates=()):
        self.sent, self.updates = [], list(updates)

    def __call__(self, method, **p):
        if method == "sendMessage":
            self.sent.append((p["chat_id"], p["text"]))
            return {"message_id": len(self.sent)}
        if method == "getUpdates":
            out = [u for u in self.updates if u["update_id"] >= p.get("offset", 0)]
            return out
        if method == "getMe":
            return {"username": "zillers_india_bot"}
        raise AssertionError(method)


def msg(uid, text, chat=GROUP, user=ME, kind="supergroup"):
    return {"update_id": uid, "message": {"chat": {"id": chat, "type": kind, "title": "ZILLERS"},
                                          "from": {"id": user, "first_name": "Ekanth" if user == ME else "Friend"}, "text": text}}


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.dir = Path(self.tmp.name)
        self.book = Ledger(self.dir / "j.db")
        self.now = clock()
        self.files = {}
        patcher = patch.multiple(T.service, read=lambda n, d=None: self.files.get(n, d),
                                 write=lambda n, v: self.files.__setitem__(n, v),
                                 potential=lambda: {"rows": [{"symbol": "ACME", "score": 1.23, "high52": .97}]})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.api = FakeAPI()
        self.bot = T.Bot(self.api, GROUP, {ME}, ledger=self.book, state_path=self.dir / "state.json",
                         clock=lambda: self.now, sleep=lambda s: None, token_expiry=lambda: self.token_exp)
        self.token_exp = None

    def open_position(self):
        self.book.control("start", self.now)
        intent = {"symbol": "ACME", "product": "MIS", "entry": 100, "stop": 99, "target": 102, "tier": "SHORT_TERM",
                  "bar_time": 123, "expires": clock(at="15:00").isoformat(), "strategy": "EMA 9/21"}
        market = {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": "Energy",
                  "adv": 1e9, "multiplier": 1.0}
        self.assertEqual(self.book.entry(intent, {"verdict": "APPROVE", "conviction": 10, "meta": {}}, market, self.now), "APPROVED")


class Commands(Base):
    def test_only_the_group_and_only_commands(self):
        self.assertIsNone(self.bot.handle(msg(1, "/status", chat=STRANGER_CHAT)))      # other chats ignored
        self.assertIsNone(self.bot.handle(msg(2, "/status", chat=ME, kind="private")))  # private chat ignored
        self.assertIsNone(self.bot.handle(msg(3, "hello bot")))                          # plain chat ignored
        self.assertEqual(self.api.sent, [])
        for cmd in ("/status", "/pnl", "/positions", "/top@zillers_india_bot", "/help"):
            self.assertEqual(self.bot.handle(msg(4, cmd, user=FRIEND)), cmd.split("@")[0])
        self.assertTrue(all(chat == GROUP for chat, _ in self.api.sent))
        self.assertIn("ACME", self.api.sent[3][1])
        self.assertIn("97% of 52-week high", self.api.sent[3][1])

    def test_admin_commands_are_admin_only_and_never_release(self):
        self.open_position()
        self.bot.handle(msg(1, "/halt", user=FRIEND))
        self.assertFalse(self.book.controls()["halted"])
        self.assertIn("Only the administrator", self.api.sent[-1][1])
        self.bot.handle(msg(2, "/pause"))
        self.assertTrue(self.files["entries.json"]["paused"])
        self.bot.handle(msg(3, "/resume"))
        self.assertFalse(self.files["entries.json"]["paused"])
        self.bot.handle(msg(4, "/halt"))
        self.assertTrue(self.book.controls()["halted"])
        self.assertIsNone(self.bot.handle(msg(5, "/release")))                           # no such command
        self.assertTrue(self.book.controls()["halted"])

    def test_poll_keeps_the_offset(self):
        self.api.updates = [msg(10, "/help"), msg(11, "/status")]
        self.assertEqual(self.bot.poll(), 2)
        self.assertEqual(self.bot.poll(), 0)                                             # never replayed
        self.assertEqual(json.loads((self.dir / "state.json").read_text())["offset"], 12)


class Alerts(Base):
    def test_trades_and_safety_events(self):
        self.assertEqual(self.bot.alerts(), 0)                                           # first run: cursor only
        self.open_position()
        self.book.close_now("ACME", 101.5, clock(at="11:00"), "manual_close", "admin")
        self.book.control("halt", self.now)
        self.bot.alerts()
        texts = [t for _, t in self.api.sent]
        self.assertTrue(any("BUY ACME" in t and "EMA 9/21" in t for t in texts), texts)
        self.assertTrue(any("SELL ACME" in t and "Net ₹" in t and "manual_close" in t for t in texts), texts)
        self.assertTrue(any("HALT" in t for t in texts), texts)
        n = len(self.api.sent)
        self.assertEqual(self.bot.alerts(), 0)                                           # nothing twice
        self.assertEqual(len(self.api.sent), n)

    def test_failed_checks_and_schedule(self):
        self.files["startup.json"] = {"verdict": "NOT on board · Quote", "running": False}
        self.assertEqual(self.bot.health(), 1)
        self.assertEqual(self.bot.health(), 0)                                           # same verdict once
        self.now = clock(at="09:05")
        self.assertEqual(self.bot.scheduled(), 1)                                        # morning picks
        self.now = clock(at="15:50")
        self.assertEqual(self.bot.scheduled(), 1)                                        # daily summary
        self.assertEqual(self.bot.scheduled(), 0)                                        # once a day
        self.now = clock("2026-11-22", "15:50")                                          # Sunday
        self.assertEqual(self.bot.scheduled(), 0)
        self.assertIn("Morning picks", self.api.sent[1][1])
        self.assertIn("Daily summary", self.api.sent[2][1])


class TokenReminder(Base):
    def test_one_reminder_per_trading_day_when_expired(self):
        self.token_exp = self.now.timestamp() + 7200                                     # still valid
        self.assertEqual(self.bot.health(), 0)
        self.token_exp = self.now.timestamp() - 60                                       # expired
        self.assertEqual(self.bot.health(), 1)
        self.assertIn("FYERS login needed", self.api.sent[-1][1])
        self.assertEqual(self.bot.health(), 0)                                           # once a day
        self.now = clock("2026-11-22", "10:00")                                          # Sunday: no reminder
        self.assertEqual(self.bot.health(), 0)


class Setup(unittest.TestCase):
    def test_setup_links_group_and_admin(self):
        with tempfile.TemporaryDirectory() as tmp:
            env = Path(tmp) / ".env"
            env.write_text("FYERS_APP_ID=x\nINDIA_TELEGRAM_BOT_TOKEN=secret\nINDIA_TELEGRAM_GROUP_ID=\n")
            api = FakeAPI([msg(1, "/setup", chat=STRANGER_CHAT, user=FRIEND, kind="private"), msg(2, "/setup@zillers_india_bot")])
            real_write = T._write_env
            with patch.object(T, "_write_env", lambda u: real_write(u, env)), patch("builtins.print"):
                out = T.setup(api, wait=30)
            self.assertEqual(out, {"group": GROUP, "admin": ME})
            text = env.read_text()
            self.assertIn("FYERS_APP_ID=x", text)                                        # everything else kept
            self.assertIn(f"INDIA_TELEGRAM_GROUP_ID={GROUP}", text)
            self.assertIn(f"INDIA_TELEGRAM_ADMIN_IDS={ME}", text)
            self.assertEqual(text.count("INDIA_TELEGRAM_GROUP_ID"), 1)
            cfg = T.config({l.split("=")[0]: l.split("=", 1)[1] for l in text.splitlines() if "=" in l})
            self.assertEqual((cfg["group"], cfg["admins"]), (GROUP, {ME}))

    def test_rupees_and_no_token_in_errors(self):
        self.assertEqual(T.rupees(1234567.891), "₹12,34,567.89")
        self.assertEqual(T.rupees(-950), "-₹950.00")
        err = urllib.error.HTTPError("https://api.telegram.org/botSECRET123/sendMessage", 401, "x", {}, io.BytesIO(b'{"description":"Unauthorized"}'))
        with patch("urllib.request.urlopen", side_effect=err):
            with self.assertRaises(T.TelegramError) as ctx:
                T.http_api("SECRET123")("sendMessage", chat_id=1, text="x")
        self.assertNotIn("SECRET123", str(ctx.exception))
        self.assertIn("401", str(ctx.exception))


if __name__ == "__main__":
    unittest.main()
