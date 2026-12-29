"""Offline tests of the Kite MCP provider: a pretend server on this computer answers in the form of Zerodha's own source code
(github.com/zerodha/kite-mcp-server). No login and nothing leaves the computer.

Run: python -m unittest india_terminal.test_kite_mcp
"""
import base64
import hashlib
import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from . import logins, providers
from .market import IST
from .providers import base, kite, kite_mcp
from .test_kite import MASTER, NIFTY, QUOTE

TOKEN = "pretend-token"
NEVER = "0001-01-01T00:00:00Z"                                  # how the server writes a missing time
RELIANCE = {**QUOTE, "timestamp": "2026-12-22T15:29:59+05:30", "last_trade_time": "2026-12-22T15:29:58+05:30"}
INDEX = {**NIFTY, "timestamp": "2026-12-22T15:30:00+05:30", "last_trade_time": NEVER}


class Server(ThreadingHTTPServer):
    """The parts of Kite's server that ZILLERS uses."""
    daemon_threads = True

    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.address = f"http://127.0.0.1:{self.server_port}"
        self.asked, self.seen, self.forms, self.clients = [], [], [], []
        self.answers = {"quote": {"NSE:RELIANCE": RELIANCE, "NSE:NIFTY 50": INDEX}, "historical": []}
        self.refuse, self.talks, self.ended, self.status = [], 0, set(), {}
        self.challenge = None

    def tool(self, name, args):
        self.asked.append((name, args))
        if self.refuse:
            problem = self.refuse.pop(0)
            if isinstance(problem, int):
                return problem
            return {"content": [{"type": "text", "text": problem}], "isError": True}
        if name == "session":
            answer = self.status if args["mode"] == "status" else {"success": True, "session_id": "kitemcp-1", "status": "logged_out"}
        elif args["mode"] == "quote":
            answer = {"data": {k: v for k, v in self.answers["quote"].items() if k in args["instruments"]}, "meta": {"partial": False}}
        else:
            answer = {"data": self.answers["historical"], "meta": {"timezone": "Asia/Kolkata"}}
        return {"content": [{"type": "text", "text": json.dumps(answer)}], "structuredContent": answer}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def send(self, status, payload=b"", **headers):
        payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        for k, v in {"Content-Length": str(len(payload)), **headers}.items():
            self.send_header(k.replace("_", "-"), v)
        self.end_headers()
        self.wfile.write(payload)

    def do_GET(self):
        self.server.seen.append((self.path, self.headers.get("Authorization")))
        self.send(200, {})

    def do_POST(self):
        net, raw = self.server, self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        net.seen.append((self.path, self.headers.get("Authorization")))
        if self.path == "/register":
            net.clients.append(json.loads(raw))
            return self.send(201, {"client_id": "client-1"})
        if self.path == "/token":
            form = {k: v[0] for k, v in parse_qs(raw).items()}
            net.forms.append(form)
            proof = base64.urlsafe_b64encode(hashlib.sha256(form["code_verifier"].encode()).digest()).rstrip(b"=").decode()
            if form["code"] != "code-1" or proof != net.challenge:
                return self.send(400, {"error": "invalid_grant"})
            return self.send(200, {"access_token": TOKEN, "token_type": "Bearer", "expires_in": 604800})
        if self.path != "/mcp" or self.headers.get("Authorization") != "Bearer " + TOKEN:
            return self.send(401, {"error": "invalid_token"})
        body = json.loads(raw)
        if body["method"] == "initialize":
            net.talks += 1
            return self.send(200, {"jsonrpc": "2.0", "id": body["id"], "result": {}}, Mcp_Session_Id=f"talk-{net.talks}")
        if self.headers.get("Mcp-Session-Id") in net.ended:
            return self.send(404)
        if "id" not in body:
            return self.send(202)
        result = net.tool(body["params"]["name"], body["params"]["arguments"])
        if isinstance(result, int):
            return self.send(result, b"", **({"Location": net.address + "/elsewhere"} if 300 <= result < 400 else {}))
        text = "event: message\ndata: " + json.dumps({"jsonrpc": "2.0", "id": body["id"], "result": result}) + "\n\n"
        self.send(200, text.encode(), Content_Type="text/event-stream")


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.runtime, self.net = Path(tmp.name), Server()
        threading.Thread(target=self.net.serve_forever, kwargs={"poll_interval": .02}, daemon=True).start()
        self.addCleanup(self.net.server_close)
        self.addCleanup(self.net.shutdown)
        for p in (patch.object(kite_mcp, "HOST", self.net.address), patch.object(kite, "download", return_value=MASTER.encode()),
                  patch.object(kite.time, "sleep"), patch.object(kite, "find", return_value=None)):      # it works without the CLI
            p.start()
            self.addCleanup(p.stop)

    def kite(self, ends=None):
        kite_mcp.keep(self.runtime, TOKEN, ends or time.time() + 7200)
        return kite_mcp.KiteMcp(runtime=self.runtime)


class ReadOnly(Base):
    def test_nothing_but_these_reads_can_be_asked(self):
        """Kite's sign-in gives access to every tool, also to those that place orders. So the limit is here."""
        self.assertEqual(kite_mcp.READS, {("market", "quote"), ("market", "historical"), ("session", "status"), ("session", "logout")})
        talk = kite_mcp.Talk(TOKEN)
        for tool, mode in (("orders", "place"), ("orders", "list"), ("gtt", "place"), ("alerts", "create"), ("portfolio", "holdings"),
                           ("market", "search"), ("mutual_funds", "place")):
            with self.assertRaisesRegex(base.ProviderError, "only reads market data"):
                talk.read(tool, mode)
        self.assertEqual(self.net.asked, [])

    def test_a_mode_cannot_be_replaced_by_an_argument(self):
        with self.assertRaises(TypeError):
            kite_mcp.Talk(TOKEN).read("market", "quote", **{"mode": "place"})

    def test_a_session_of_the_cli_is_never_used(self):
        source = Path(kite_mcp.__file__).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"subprocess|config\.json|KITE_ACCESS_TOKEN|environ")

    def test_the_token_never_follows_a_redirect(self):
        for code in (302, 307):                          # urllib itself follows the first of these, and takes the token along
            with self.subTest(code):
                self.net.refuse = [code]
                with self.assertRaisesRegex(base.ProviderError, f"HTTP {code}"):
                    self.kite().quotes(["NSE:RELIANCE-EQ"])
                self.assertNotIn("/elsewhere", [path for path, _ in self.net.seen])

    def test_no_message_holds_the_token(self):
        self.net.refuse = [500, "bad " + "x" * 300]
        k = self.kite()
        for _ in range(2):
            with self.assertRaises(base.ProviderError) as raised:
                k.quotes(["NSE:RELIANCE-EQ"])
            self.assertNotIn(TOKEN, str(raised.exception))
            self.assertLess(len(str(raised.exception)), 130)


class Reading(Base):
    def test_quotes(self):
        got = self.kite().quotes(["NSE:RELIANCE-EQ", "NSE:NIFTY50-INDEX", "NSE:UNKNOWN-EQ"])
        self.assertEqual(self.net.asked, [("market", {"mode": "quote", "instruments": ["NSE:RELIANCE", "NSE:NIFTY 50"]})])
        self.assertEqual(sorted(got), ["NSE:NIFTY50-INDEX", "NSE:RELIANCE-EQ"])
        r = got["NSE:RELIANCE-EQ"]
        self.assertEqual((r["price"], round(r["change"], 6), r["volume"]), (1100.0, 10.0, 5000))
        self.assertEqual(r["stamp"], datetime(2026, 12, 22, 15, 29, 58, tzinfo=IST).timestamp())
        self.assertEqual(got["NSE:NIFTY50-INDEX"]["stamp"], datetime(2026, 12, 22, 15, 30, tzinfo=IST).timestamp())

    def test_the_order_book(self):
        book = self.kite().depth("NSE:RELIANCE-EQ")
        self.assertEqual((book["bid"], book["ask"], book["lower"], book["upper"]), (1099.9, 1100.1, 990.0, 1210.0))

    def test_candles(self):
        opened = datetime(2026, 12, 22, 9, 15, tzinfo=IST)
        self.net.answers["historical"] = [{"date": (opened + timedelta(minutes=15 * i)).isoformat(), "open": 100 + i, "high": 102 + i,
                                           "low": 99 + i, "close": 101 + i, "volume": 1000 + i, "oi": 0} for i in range(3)]
        k = self.kite()
        rows = k._history("EQ", "RELIANCE", 15, opened, opened + timedelta(hours=6))
        self.assertEqual(self.net.asked, [("market", {"mode": "historical", "instrument_token": 738561, "interval": "15minute",
                                                      "from_date": "2026-12-22 09:15:00", "to_date": "2026-12-22 15:15:00"})])
        self.assertEqual(rows[1], {"t": int(opened.timestamp()) + 900, "o": 101, "h": 103, "l": 100, "c": 102, "v": 1001.0})
        self.net.answers["historical"] = self.net.answers["historical"][:1]
        self.assertEqual(k._history("EQ", "RELIANCE", 1440, opened, opened + timedelta(hours=6))[0]["t"], base.daily_stamp(opened.date()))

    def test_one_conversation_serves_many_questions_and_starts_anew_when_it_ends(self):
        k = self.kite()
        for _ in range(3):
            k.quotes(["NSE:RELIANCE-EQ"])
        self.assertEqual(self.net.talks, 1)
        self.net.ended.add("talk-1")
        self.assertTrue(k.quotes(["NSE:RELIANCE-EQ"]))
        self.assertEqual(self.net.talks, 2)

    def test_it_shares_the_pace_of_the_cli(self):
        k = self.kite()
        for _ in range(3):
            k.quotes(["NSE:RELIANCE-EQ"])
        self.assertGreater(kite.time.sleep.call_args_list[2].args[0], 1.5)
        self.assertTrue((self.runtime / "kite.db").exists())

    def test_a_rate_limit_is_tried_again(self):
        self.net.refuse = [429, "Failed to get historical data: Too many requests"]
        self.assertTrue(self.kite().quotes(["NSE:RELIANCE-EQ"]))
        self.assertEqual(len(self.net.asked), 3)

    def test_what_it_is(self):
        k = self.kite()
        self.assertEqual((k.name, k.source, k.realtime, k.quote_batch), ("KITE_MCP", "KITE", True, 500))
        self.assertIsNone(k.ticks)                              # the MCP sends no ticks: the fast desk needs the CLI
        self.assertFalse(k.prompt_bars)                         # nobody has measured how soon its candles are final


class Login(Base):
    def test_no_login_or_an_ended_one(self):
        with self.assertRaisesRegex(base.SignedOut, "kite-mcp"):
            kite_mcp.KiteMcp(runtime=self.runtime)
        with self.assertRaisesRegex(base.SignedOut, "ended"):
            self.kite(ends=time.time() - 1)
        (self.runtime / kite_mcp.FILE).write_text("not JSON")
        with self.assertRaises(base.SignedOut):
            kite_mcp.KiteMcp(runtime=self.runtime)

    def test_every_way_the_server_says_signed_out(self):
        for message in ("not logged into Kite. Please authenticate via the OAuth flow", "session has expired. Please re-authenticate via the OAuth flow",
                        "kite session has expired. Please re-authenticate via the OAuth flow", 401):
            self.net.refuse = [message]
            with self.assertRaises(base.SignedOut):
                self.kite().quotes(["NSE:RELIANCE-EQ"])
        self.net.refuse = ["unable to refresh Kite access right now. Please try again later"]
        with self.assertRaises(base.ProviderError) as raised:
            self.kite().quotes(["NSE:RELIANCE-EQ"])
        self.assertNotIsInstance(raised.exception, base.SignedOut)

    def test_a_new_login_is_used_at_once(self):
        k = self.kite()
        k.quotes(["NSE:RELIANCE-EQ"])
        kite_mcp.keep(self.runtime, "an-older-token", time.time() + 7200)
        with self.assertRaises(base.SignedOut):
            k.quotes(["NSE:RELIANCE-EQ"])
        kite_mcp.keep(self.runtime, TOKEN, time.time() + 7200)
        self.assertTrue(k.quotes(["NSE:RELIANCE-EQ"]))

    def test_status(self):
        ends = time.time() + 7200
        self.assertEqual(self.kite(ends).status(), {"valid": True, "realtime": True, "provider": "KITE_MCP", "expires": ends})

    def browser(self, change=lambda q: q, first=None):
        """Stands in for the user: Kite's page sends the browser back to this computer."""
        def show(url):
            q = {k: v[0] for k, v in parse_qs(urlsplit(url).query).items()}
            self.page, self.net.challenge = q, q["code_challenge"]

            def visit(answer):
                try:
                    with urllib.request.urlopen(q["redirect_uri"] + "?" + answer, timeout=5) as r:
                        return r.status
                except urllib.error.HTTPError as exc:
                    return exc.code
            self.visits = [visit(a) for a in [*([first] if first else []), change("code=code-1&state=" + q["state"])]]
        return show

    def connect(self, **options):
        self.said = []
        return kite_mcp.connect(self.runtime, show=self.browser(**options), say=self.said.append, wait=1)

    def test_signing_in(self):
        now = datetime.now(IST)
        six = now + timedelta(hours=9)
        self.net.status = {"authenticated": True, "expires_at": (now + timedelta(days=7)).isoformat(), "kite_session_expires_at": six.isoformat(),
                           "refresh_available": False}
        self.assertAlmostEqual(self.connect(), six.timestamp(), delta=1)
        back = self.net.clients[0]["redirect_uris"][0]
        self.assertRegex(back, r"^http://127\.0\.0\.1:\d+/callback$")
        self.assertEqual({k: self.page[k] for k in ("response_type", "client_id", "redirect_uri", "code_challenge_method", "resource")},
                         {"response_type": "code", "client_id": "client-1", "redirect_uri": back, "code_challenge_method": "S256",
                          "resource": self.net.address + "/mcp"})
        self.assertEqual(self.net.forms[0]["redirect_uri"], back)
        self.assertEqual(self.visits, [200])
        self.assertEqual(kite_mcp.KiteMcp(runtime=self.runtime).quotes(["NSE:RELIANCE-EQ"])["NSE:RELIANCE-EQ"]["price"], 1100)
        self.assertNotIn(TOKEN, " ".join(map(str, self.said)))
        self.assertNotRegex(json.dumps(self.net.clients).lower(), "zien|ziller")         # nothing about the user or the project

    def test_a_renewable_session_lasts_until_the_grant_ends(self):
        week = datetime.now(IST) + timedelta(days=7)
        self.net.status = {"authenticated": True, "expires_at": week.isoformat(), "kite_session_expires_at": datetime.now(IST).isoformat(),
                           "refresh_available": True}
        self.assertAlmostEqual(self.connect(), week.timestamp(), delta=1)

    def test_a_strange_answer_to_the_browser_is_ignored(self):
        self.net.status = {"authenticated": True, "kite_session_expires_at": (datetime.now(IST) + timedelta(hours=1)).isoformat()}
        self.connect(first="code=stolen&state=wrong")
        self.assertEqual((self.visits, [f["code"] for f in self.net.forms]), ([400, 200], ["code-1"]))

    def test_declined_or_nobody_came(self):
        with self.assertRaisesRegex(base.ProviderError, "declined"):
            self.connect(change=lambda q: q.replace("code=code-1", "error=access_denied"))
        with self.assertRaisesRegex(base.ProviderError, "in time"):
            kite_mcp.connect(self.runtime, show=lambda url: None, say=lambda *_: None, wait=.1)
        self.assertFalse((self.runtime / kite_mcp.FILE).exists())

    def test_disconnecting_ends_the_session_at_kite_too(self):
        self.kite()
        self.assertTrue(kite_mcp.forget(self.runtime))
        self.assertEqual(self.net.asked, [("session", {"mode": "logout"})])
        self.assertFalse((self.runtime / kite_mcp.FILE).exists())
        self.kite()
        self.net.refuse = [500]
        self.assertFalse(kite_mcp.forget(self.runtime))                                  # Kite did not confirm it
        self.assertFalse((self.runtime / kite_mcp.FILE).exists())
        self.assertTrue(kite_mcp.forget(self.runtime))                                   # there is nothing left to end


class Choosing(Base):
    def test_it_is_used_only_when_somebody_chose_it(self):
        self.assertIn("KITE_MCP", providers.CHOICES)
        self.assertIn("KITE_MCP", providers.BACKUPS)
        self.assertIn("Kite MCP", providers.LABELS["KITE_MCP"])
        made = []

        def make(name):
            made.append(name)
            raise base.ProviderError("not set up")
        with patch("india_terminal.env_loader.load_dotenv", return_value={}), patch.object(providers, "_make", make):
            for choice in ("AUTO", "KITE_MCP"):
                with self.assertRaises(base.ProviderError):                              # not even Yahoo answers here
                    providers.build(choice)
        self.assertEqual(made, ["DHAN", "FYERS", "ANGEL", "UPSTOX", "KITE", "YAHOO", "KITE_MCP", "YAHOO"])

    def test_both_ways_to_make_it(self):
        from .providers import core
        for ready in (True, False):
            with patch.object(core, "ready", return_value=ready), patch.object(kite_mcp, "KiteMcp", return_value="made"), \
                    patch.dict(core._CLASSES, {"KITE_MCP": lambda: "made"}):
                self.assertEqual(providers._make("KITE_MCP"), "made")

    def test_the_login_reminder_knows_it(self):
        for chosen, second in (("KITE_MCP", "OFF"), ("DHAN", "KITE_MCP")):
            read = patch.object(logins.service, "read", lambda n, d=None: {"choice": chosen, "backup": second} if n == "provider.json" else d)
            with read, patch.object(logins, "KiteMcp", side_effect=base.SignedOut("ended")):
                self.assertRegex(logins.Reminder()(time.time()), "<b>Kite MCP login needed</b>.*kite-mcp")
            with read, patch.object(logins, "KiteMcp"):
                self.assertIsNone(logins.Reminder()(time.time()))


if __name__ == "__main__":
    unittest.main()
