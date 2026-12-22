"""The stop guard switch (owner, 17 Dec 2026).
After 3 stop-outs in 4 hours a book takes no new entries; the LIVE page's STOP GUARD switch (entries.json "stop_guard",
ON unless an administrator turned it off) decides whether that applies. It is read on every check, so the fleet, the
server and the P&L page follow a change at once. Paper ledger only, no network."""
import asyncio
import io
import json
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta
from email.message import Message
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_books as B                                                    # noqa: E402
import test_fixes_0112_noon as N                                          # noqa: E402
import test_paper_directions as T                                         # noqa: E402
from india_terminal import __main__ as app                                # noqa: E402
from india_terminal import ledger as ledgermod                            # noqa: E402
from india_terminal import telegram_bot as tb                             # noqa: E402
from india_terminal.ledger import Ledger                                  # noqa: E402


class SwitchFile(unittest.TestCase):
    def test_on_unless_an_administrator_turned_it_off(self):
        with tempfile.TemporaryDirectory() as d:
            f = Path(d) / "entries.json"
            with mock.patch.object(ledgermod, "ENTRIES", f):
                self.assertTrue(ledgermod.stop_guard_on())                       # no file yet
                for text, on in (('{"stop_guard": false}', False), ('{"stop_guard": true}', True), ("{}", True),
                                 ('{"paused": true, "shorts": true}', True), ("{", True), ("[]", True)):
                    f.write_text(text)
                    self.assertEqual(ledgermod.stop_guard_on(), on, text)


class BookChecks(B.Base):
    """The two books (from 9 Dec 2026): 3 intraday stop-outs 10-12 minutes before the entry."""

    def setUp(self):
        super().setUp()
        for k in range(3):
            self.closed_trade("MIS", -900.0, B.OPEN - timedelta(minutes=10 + k), reason="stop", symbol=f"L{k}")

    def wide(self, symbol, i, product="MIS"):
        return self.enter(T.long_proposal(symbol=symbol, stop=950.0, target=1100.0, bar_time=i, product=product),
                          T.market(leverage=5.0, sector=f"X{i}", max_correlation=0.1))

    def switch(self, on):
        ledgermod.ENTRIES.write_text(json.dumps({"shorts": True, "stop_guard": on}))

    def test_on_the_intraday_book_waits(self):
        self.assertEqual(self.ledger.books_room(B.OPEN)["intraday"], ["STOP_GUARD"])
        self.assertIn("STOP_GUARD", self.ledger.pre_vetoes("M1", B.OPEN, "MIS"))
        self.assertIn("STOP_GUARD", self.wide("M1", 1))
        self.assertTrue(self.book("intraday")["stop_guard"])

    def test_off_every_check_lets_the_entry_through_and_on_again_stops_it(self):
        self.switch(False)
        self.assertEqual(self.ledger.books_room(B.OPEN), {"intraday": [], "delivery": []})
        self.assertNotIn("STOP_GUARD", self.ledger.pre_vetoes("M1", B.OPEN, "MIS"))
        self.assertEqual(self.wide("M1", 1), "APPROVED")
        self.assertIs(self.book("intraday")["stop_guard"], False)                # what the P&L panel shows
        self.switch(True)                                                        # read again at the next check
        self.assertIn("STOP_GUARD", self.wide("M2", 2))
        self.assertEqual(self.ledger.books_room(B.OPEN)["intraday"], ["STOP_GUARD"])


class FleetBeforeTheBooks(N.Harness):
    """The fleet's own check (Ledger.stop_guarded), used before the books started."""

    def test_off_the_fleet_reads_new_bars_again(self):
        for sym, ago in (("K", 150), ("P", 149), ("W", 141)):
            N.close(self.ledger, sym, ago)
        asyncio.run(self.fleet.poll(None))
        self.assertEqual(self.calls["history"], 0)                               # on: nothing could be bought
        ledgermod.ENTRIES.write_text('{"stop_guard": false}')
        self.assertFalse(self.ledger.stop_guarded(N.NOW))
        self.assertNotIn("STOP_GUARD", self.ledger.pre_vetoes("AAA", N.NOW))
        asyncio.run(self.fleet.poll(None))
        self.assertEqual(self.calls["history"], 1)                               # off: new bars are read


class BotSwitchApi(unittest.TestCase):
    """POST /api/live/bot guard_on / guard_off: administrator session plus the password typed again, like BOT SHORTS."""

    def post(self, store, **body):
        raw = json.dumps(body).encode()
        h = app.Handler.__new__(app.Handler)
        h.path = "/api/live/bot"
        h.headers = Message()
        for k, v in (("Host", "127.0.0.1:8900"), ("Origin", "http://127.0.0.1:8900"),
                     ("Content-Type", "application/json"), ("Content-Length", str(len(raw)))):
            h.headers[k] = v
        h.rfile = io.BytesIO(raw)
        h.server = SimpleNamespace(ledger=SimpleNamespace(controls=lambda: {"running": 1, "halted": 0}))
        out = []
        h.send = lambda status, payload, *a, **k: out.append((status, payload))
        h.public, h.host_ok, h.allowed, h.signed = (lambda: False), (lambda: True), (lambda: True), (lambda: True)
        h.password_locked, h.password_ok = (lambda: False), (lambda pw: pw == "test-right")
        with mock.patch.object(app.service, "read", lambda n, d=None: json.loads(json.dumps(store.get(n, d)))), \
                mock.patch.object(app.service, "write", lambda n, v: store.__setitem__(n, v)), \
                mock.patch.object(app.service, "markets", lambda: []):
            app.Handler.do_POST(h)
        return out[-1]

    def test_the_password_is_needed_and_the_other_switches_stay(self):
        store = {"entries.json": {"shorts": True, "leverage": False}}
        self.assertEqual(self.post(store, action="guard_off", password="test-wrong")[0], 401)
        self.assertNotIn("stop_guard", store["entries.json"])
        self.assertEqual(self.post(store, action="guard_off", password="test-right"), (200, {"ok": True, "stop_guard": False}))
        self.assertEqual({k: store["entries.json"][k] for k in ("shorts", "leverage", "stop_guard", "by")},
                         {"shorts": True, "leverage": False, "stop_guard": False, "by": "admin"})
        self.assertEqual(self.post(store, action="guard_on", password="test-right"), (200, {"ok": True, "stop_guard": True}))
        self.assertIs(store["entries.json"]["stop_guard"], True)


class TelegramKeepsTheSwitches(unittest.TestCase):
    def test_pause_and_resume_change_only_paused(self):
        d = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, d, True)
        bot = tb.Bot(lambda method, **kw: {}, -100, {1}, ledger=Ledger(d / "p.db"), state_path=d / "state.json",
                     sleep=lambda s: None, token_expiry=lambda: None)
        store = {"entries.json": {"shorts": True, "leverage": False, "stop_guard": False}}
        with mock.patch.object(tb.service, "read", lambda n, default=None: json.loads(json.dumps(store.get(n, default)))), \
                mock.patch.object(tb.service, "write", lambda n, v: store.__setitem__(n, v)):
            for cmd, paused in (("/pause", True), ("/resume", False)):
                bot.handle({"message": {"chat": {"id": -100}, "from": {"id": 1, "first_name": "A"}, "text": cmd}})
                e = store["entries.json"]
                self.assertEqual((e["paused"], e["shorts"], e["leverage"], e["stop_guard"], e["by"]),
                                 (paused, True, False, False, "telegram"))


if __name__ == "__main__":
    unittest.main()
