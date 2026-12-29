"""The Telegram bot in Rust against the Python version: both work through the same days on equal copies of a ledger, and every
message, saved note and ledger entry must match. Telegram is a stand-in on this computer.

Run: python -m unittest india_terminal.test_rust_telegram
"""
import json
import os
import random
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import logins, rustcore, telegram_bot as T
from .fake_network import FakeNetwork
from .ledger import Ledger
from .market import IST
from .test_telegram import FRIEND, GROUP, ME, STRANGER_CHAT, msg

REQUIRED = sys.platform == "win32" and os.environ.get("ZIEN_REQUIRE_RUST") == "1"      # elsewhere Python does this work


def at(day, clock):
    return datetime.fromisoformat(f"{day}T{clock}").replace(tzinfo=IST)


@unittest.skipUnless(T.CoreBot.ready() or REQUIRED, "The Rust core is not loaded in this process")
class Case(unittest.TestCase):
    maxDiff = 6000

    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.book = Ledger(self.folder / "ledger.db")
        self.files = {}
        for cls in (T.Bot, T.CoreBot):
            (self.folder / cls.__name__ / "india").mkdir(parents=True)

    def trade(self, now, symbol="ACME", price=100, close=None):
        """Buys, after selling what the ledger holds of the stock. The ledger's answer to the order."""
        for held in self.book.positions():
            if held["symbol"] == symbol:
                self.book.close_now(symbol, held["mark"], now, "manual_close", "admin")
        if not self.book.controls()["running"]:
            self.book.control("start", now)
        intent = {"symbol": symbol, "product": "MIS", "entry": price, "stop": price * .99, "target": price * 1.02, "tier": "SHORT_TERM",
                  "bar_time": int(now.timestamp()), "expires": now.replace(hour=15, minute=0).isoformat(), "strategy": "EMA 9/21 <fast>"}
        market = {"fresh": True, "exclusions": [], "halted": False, "lower": price * .9, "upper": price * 1.1, "sector": symbol,
                  "adv": 1e9, "multiplier": 1.0}
        out = self.book.entry(intent, {"verdict": "APPROVE", "conviction": 10, "meta": {}}, market, now)
        if close and out == "APPROVED":
            self.book.close_now(symbol, close, now, "manual_close", "admin")
        return out

    def one(self, cls, now, updates, login, answers, work):
        """One pass of one version, on its own copy of the ledger."""
        folder = self.folder / cls.__name__
        with closing(sqlite3.connect(self.book.path)) as source, closing(sqlite3.connect(folder / "ledger.db")) as copy:
            source.backup(copy)
        for name, content in self.files.items():
            (folder / "india" / name).write_text(json.dumps(content), encoding="utf8")
        if "entries.json" not in self.files:
            (folder / "india" / "entries.json").unlink(missing_ok=True)
        sleeps, real = [], rustcore.run

        def run(name, python, **fields):
            if name != "telegram":
                return real(name, python, **fields)
            reply = real(name, lambda: self.fail("Python answered: " + str(rustcore._failure)), **fields)
            sleeps.extend(int(s) for s in reply.get("held_back", ()))
            return reply

        def answer(call):
            if answers:
                return answers.pop(0)
            return {"ok": True, "result": updates if call["url"].endswith("getUpdates") else {"message_id": 1}}
        ranking = {"rows": self.ranking(folder)}
        with FakeNetwork() as net, patch.dict(os.environ, {"INDIA_TELEGRAM_BOT_TOKEN": " fake-SECRET "}), \
                patch("time.time", return_value=now.timestamp()), patch.object(rustcore, "RUNTIME", folder), \
                patch.object(rustcore, "run", run), patch.object(T.service, "STATE", folder / "india"), \
                patch.object(T.service, "potential", lambda: ranking), patch.dict(T.CoreBot.OPTIONS, {"waiting": 0}):
            net.answers = answer
            bot = cls(T.http_api("fake-SECRET"), GROUP, {ME}, ledger=Ledger(folder / "ledger.db"), state_path=folder / "state.json",
                      clock=lambda: now, sleep=lambda s: sleeps.append(s) if type(s) is int else None, login=lambda now: login)
            try:
                out = work(bot)
            except T.TelegramError as exc:
                self.assertNotIn("SECRET", str(exc))
                out = "TelegramError: " + str(exc)
        with closing(sqlite3.connect(folder / "ledger.db")) as db:
            events = db.execute("SELECT id,substr(stamp,1,16),kind,symbol,detail FROM events ORDER BY id").fetchall()
            controls = db.execute("SELECT * FROM controls").fetchall()
        state, entries = folder / "state.json", folder / "india" / "entries.json"
        return {"out": out, "calls": net.calls, "state": state.read_text() if state.exists() else None, "sleeps": sleeps,
                "entries": json.loads(entries.read_text()) if entries.exists() else None, "events": events, "controls": controls}

    def ranking(self, folder):
        return []

    def step(self, now, updates=(), login=None, answers=(), work=lambda bot: bot.one_pass()):
        old, new = (self.one(cls, now, list(updates), login, list(answers), work) for cls in (T.Bot, T.CoreBot))
        if old["entries"] and "at" in old["entries"]:          # Rust's clock runs on during a pass
            self.assertLess(abs(old["entries"].pop("at") - new["entries"].pop("at")), 120)
        for key in old:
            self.assertEqual(old[key], new[key], key)
        # What the bot did to its copy happened: a halt stays engaged for the next step.
        with closing(sqlite3.connect(self.folder / "Bot" / "ledger.db")) as source, closing(sqlite3.connect(self.book.path)) as copy:
            source.backup(copy)
        return [c["body"]["text"] for c in new["calls"] if c["url"].endswith("sendMessage")]


COMMANDS = ["/status", "/pnl", "/positions", "/top@zillers_bot now", "/help", "/START", "/halt", "/pause", "/resume", "/release",
            "hello", "/", "  /status  ", "/unknown"]


class Passes(Case):
    def test_commands_from_everyone(self):
        now = at("2026-11-20", "10:15")
        self.assertEqual(self.trade(now, "ACME", 100, close=101.5), "APPROVED")
        self.assertEqual(self.trade(now, "M&M", 3100.55), "APPROVED")
        self.files.update({"provider_status.json": {"label": "Dhan <Data>", "realtime": True}, "fleet.json": {"stamp": now.timestamp() - 30},
                           "startup.json": {"verdict": "All passed", "running": True}})
        uid, texts = 0, []
        for user, chat in ((FRIEND, GROUP), (ME, GROUP), (ME, STRANGER_CHAT), (ME, ME)):
            updates = [msg(uid + i, text, chat=chat, user=user) for i, text in enumerate(COMMANDS)]
            updates[0] = {"update_id": uid, "edited_message": updates[0]["message"]}
            updates.append({"update_id": uid + 20, "channel_post": {}})
            uid += 30
            texts += self.step(now, updates)
        self.assertIn("Only the administrator", texts[6])
        self.assertIn("Halt engaged by Ekanth", "".join(texts))
        self.assertTrue(self.book.controls()["halted"])
        self.files = {"provider_status.json": {"active": "YAHOO"}, "entries.json": {"paused": True}, "controls.json": {}}
        self.assertIn("HALTED", self.step(at("2026-11-22", "08:00"), [msg(uid, "/status")])[-1])

    def test_days_of_events(self):
        rng = random.Random(11)
        self.step(at("2026-11-19", "08:00"))                   # the first pass only notes where the events are
        texts = []
        for day, broker in (("2026-11-19", "FYERS"), ("2026-11-20", "KITE"), ("2026-11-22", "FYERS"), ("2026-11-23", "KITE_MCP"), ("2026-11-25", "KITE")):
            for clock in ("08:59", "09:00", "10:30", "11:15", "14:59", "15:44", "15:45", "23:30"):
                now = at(day, clock)
                if 10 <= now.hour < 15 and day != "2026-11-22" and not self.book.controls()["halted"]:
                    price = round(rng.uniform(5, 4000), 2)
                    self.trade(now, rng.choice(["ACME", "M&M", "BETA"]), price, rng.choice([None, round(price * rng.uniform(.995, 1.01), 2)]))
                if rng.random() < .3:
                    with self.book.tx() as db:
                        kind = rng.choice(["EntryPaused", "EntryPaused", "SystemAlert", "HALT", "Veto"])
                        db.execute("INSERT INTO events(stamp,kind,symbol,detail) VALUES(?,?,?,?)", (
                            now.isoformat(), kind, rng.choice(["", "A&B"]), rng.choice(["{}", "", '{"reason": "x < y"}'])))
                if rng.random() < .1:
                    self.book.control(rng.choice(["halt", "stop"]), now)
                elif self.book.controls()["halted"]:
                    self.book.control("release", now)
                self.files["fleet.json"] = {"stamp": now.timestamp() - rng.choice([10, 120, 301, 4000])}
                self.files["startup.json"] = {"verdict": rng.choice(["Not on board · Quote", "All checks passed", None]),
                                              "running": rng.random() < .3}
                login = rng.choice([None, None, *[logins.TEXTS[broker]] * 2])
                with self.subTest(now=str(now)):
                    texts += self.step(now, login=login)
        text = "\n".join(texts)
        for part in ("BUY ", "SELL ", "🔻", "Morning picks", "Daily summary", "System checks", "FYERS login needed", "Kite login needed", "Kite MCP login needed", "heartbeat lost", "HALT",
                     "Paper fleet started", "Entry skipped"):
            self.assertIn(part, text)

    def test_telegram_refusals(self):
        now = at("2026-11-20", "10:15")
        ok, busy = {"ok": True, "result": [msg(5, "/help"), msg(6, "/pnl")]}, (429, {"ok": False, "description": "Too Many Requests"})
        for answers in ([busy], [500], [b"not JSON"], ["drop"], [{"ok": False, "description": "x" * 300}],
                        [ok, busy, busy], [ok, busy, busy, busy], [ok, (403, {"description": "bot was kicked"})],
                        [ok, {"ok": True, "result": {}}, (400, b"")]):
            with self.subTest(answers=str(answers)[:70]):
                for cls in (T.Bot, T.CoreBot):
                    (self.folder / cls.__name__ / "state.json").unlink(missing_ok=True)
                if answers == ["drop"]:                        # the two languages name a lost connection differently
                    for cls in (T.Bot, T.CoreBot):
                        self.assertIn("getUpdates unreachable", self.one(cls, now, [], None, ["drop"] * 2, lambda b: b.one_pass())["out"])
                else:
                    self.step(now, answers=answers)

    def test_one_text(self):
        long = "₹&<" * 3000
        self.assertEqual(self.step(at("2026-11-20", "10:15"), work=lambda bot: bot.send(long)), [long[:4000]])

    def test_python_goes_on_from_the_saved_place(self):
        now = at("2026-11-20", "10:15")
        self.step(now, [msg(7, "/help")])
        folder, asked = self.folder / "CoreBot", []

        def api(method, **p):
            asked.append((method, p.get("offset")))
            return []
        with patch.object(rustcore, "call", side_effect=rustcore.CoreError("broken")), \
                patch.object(T.service, "read", lambda n, d=None: d):
            bot = T.CoreBot(api, GROUP, {ME}, ledger=Ledger(folder / "ledger.db"), state_path=folder / "state.json", clock=lambda: now,
                            login=lambda now: None)
            self.assertEqual(bot.one_pass(), [0, 0, 0, 0])
        self.assertEqual(asked, [("getUpdates", 8)])           # neither the command nor the morning picks again
        rustcore._failure = None


class Ranking(Case):
    """The /top list needs prices: a year of made-up daily bars for a few stocks."""

    def setUp(self):
        super().setUp()
        from .candle_archive import CandleArchive
        rng = random.Random(3)
        names = ["NSE:NIFTY50-INDEX", "M&M", *(f"STOCK{i}" for i in range(39))]          # a ranking needs enough stocks to compare
        archive = CandleArchive(str(self.folder / "candles.db"))
        first = int(at("2025-06-02", "09:15").timestamp())
        for name in names:
            price, bars = 100.0, []
            for d in range(530):
                t = first + 86400 * d
                if datetime.fromtimestamp(t, IST).weekday() < 5:
                    price *= 1 + rng.gauss(.0004, .015)
                    bars.append({"t": t, "o": price, "h": price * 1.01, "l": price * .99, "c": price, "v": 1e6, "closed": True})
            archive.archive_closed_candles(name, 1440, bars, "FYERS")
        for cls in (T.Bot, T.CoreBot):
            folder = self.folder / cls.__name__
            (folder / "india" / "universe.json").write_text(json.dumps({"symbols": [{"symbol": s} for s in names[1:]]}))
            with closing(sqlite3.connect(self.folder / "candles.db")) as source, closing(sqlite3.connect(folder / "candles.db")) as copy:
                source.backup(copy)

    def ranking(self, folder):
        with patch.object(rustcore, "RUNTIME", folder):
            return rustcore.call("potential", now=at("2026-11-13", "10:15").timestamp())["rows"]

    def test_top_and_morning_picks(self):
        for regime in ({}, {"vix": 13.25, "nifty": 26012.5}, {"vix": 0, "nifty": 1}, {"vix": 14.05, "nifty": None}):
            self.files["controls.json"] = {"regime": regime}
            for cls in (T.Bot, T.CoreBot):
                (self.folder / cls.__name__ / "state.json").unlink(missing_ok=True)
            top, picks = self.step(at("2026-11-13", "10:15"), [msg(1, "/top")])
            self.assertIn("Top 10 by ZILLERS potential", top)
            self.assertIn("Morning picks</b>\n<b>Top 5", picks)


if __name__ == "__main__":
    unittest.main()
