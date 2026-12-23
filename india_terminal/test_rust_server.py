"""The web server in Rust against the Python version: the same requests, on the same made-up archive and ledger, must get the same
answers. Everything stays on this computer. Run: python -m unittest india_terminal.test_rust_server
"""
import json
import os
import socket
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

from . import __main__ as terminal, access, core_server, paperbots, potential, rustcore, service
from .ledger import Ledger
from .market import CONFIG
from .passwords import hash_password
from .test_rustcore import make_archive, make_research_archive
from .tests import clock

REQUIRED = sys.platform == "win32" and os.environ.get("ZIEN_REQUIRE_RUST") == "1"      # elsewhere Python does this work

PASSWORD = "a made-up password"
OWN = ["/api/status", "/api/live/controls", "/api/markets", "/api/scanner", "/api/potential", "/api/potential?limit=3", "/api/potential?limit=0",
       "/api/potential?limit=99999", "/api/pnl", "/api/bots"]
SHARED = ["/api/system", "/api/universe", "/api/universe?limit=2", "/api/providers", "/api/live", "/api/lab/engines", "/api/framework",
          "/api/candles?symbol=TREND", "/api/candles?symbol=TREND&limit=x", "/api/markets?a=1", "/api/potential?limit=-1", "/api/potential?limit=x",
          "/api/potential?limit=2&limit=4", "/api/status?symbol=b%20d", "/api/status?interval=7d", "/api/unknown", "/api/live/commands/7",
          "/api/live/commands/x", "/api/portfolio-replay", "/api/sectors?range=y10"]


def talk(port, request, body=b""):
    """Status, headers and body of the answer to these bytes; None when the connection just ends."""
    if isinstance(request, str):
        request = request.replace("\n", "\r\n").replace("{port}", str(port)).encode("latin-1")
    with socket.create_connection(("127.0.0.1", port), timeout=30) as s:
        s.sendall(request + body)
        s.shutdown(socket.SHUT_WR)
        raw = b""
        while part := s.recv(65536):
            raw += part
    if not raw:
        return None
    head, _, content = raw.partition(b"\r\n\r\n")
    first, *lines = head.decode("latin-1").split("\r\n")
    headers = sorted(tuple(line.split(": ", 1)) for line in lines if not line.startswith("Connection"))
    return int(first.split()[1]), headers, content


def content(answer):
    return json.loads(answer[2]) if ("Content-Type", "application/json") in answer[1] else answer[2]


def get(target, cookie=""):
    return f"GET {target} HTTP/1.1\nHost: 127.0.0.1:{{port}}\n" + (f"Cookie: {cookie}\n" if cookie else "") + "\n"


def post(target, body, cookie="", host="127.0.0.1:{port}", origin="http://127.0.0.1:{port}", mime="application/json", length=None):
    body = body if isinstance(body, str) else json.dumps(body)
    return (f"POST {target} HTTP/1.1\nHost: {host}\nOrigin: {origin}\nContent-Type: {mime}\nCookie: {cookie}\n"
            f"Content-Length: {len(body) if length is None else length}\n\n{body}")


@unittest.skipUnless(core_server.ready() or REQUIRED, "The Rust core is not loaded in this process")
class Case(unittest.TestCase):
    maxDiff = 3000
    archive = staticmethod(lambda home: (home / "india").mkdir())

    @classmethod
    def setUpClass(cls):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(folder.cleanup)
        cls.home = Path(folder.name)
        cls.archive(cls.home)
        for patcher in (mock.patch.object(rustcore, "RUNTIME", cls.home), mock.patch.object(service, "RUNTIME", cls.home),
                        mock.patch.object(service, "STATE", cls.home / "india"), mock.patch.dict(terminal.SESSIONS, clear=True),
                        mock.patch.dict(potential._CACHE, {"value": None, "at": 0.0})):
            patcher.start()
            cls.addClassCleanup(patcher.stop)
        for cached in (service._directory, service._scan):
            cached.cache_clear()
            cls.addClassCleanup(cached.cache_clear)
        cls.book = Ledger(cls.home / "ledger.db")
        with cls.book.tx() as db:
            db.execute("INSERT INTO admins VALUES(1,?)", (hash_password(PASSWORD),))
        now = clock()
        cls.book.control("start", now)
        market = {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": "Energy", "adv": 1e9, "multiplier": 1.0}
        for symbol, close in (("ACME", 101.5), ("M&M", None)):
            intent = {"symbol": symbol, "product": "MIS", "entry": 100, "stop": 99, "target": 102, "tier": "SHORT_TERM", "bar_time": 123,
                      "expires": clock(at="15:00").isoformat(), "strategy": "EMA 9/21"}
            assert cls.book.entry(intent, {"verdict": "APPROVE", "conviction": 10, "meta": {}}, market, now) == "APPROVED"
            if close:
                cls.book.close_now(symbol, close, now, "manual_close", "admin")
        paperbots.create(cls.book, "ACME", "SIP", 50000, .01, now, False)
        cls.core = cls.start(terminal.make_server(0, cls.book))
        assert isinstance(cls.core, core_server.CoreServer), rustcore.status()
        cls.python = terminal.Server(("127.0.0.1", 0), terminal.Handler)
        cls.python.ledger = cls.book
        cls.start(cls.python)
        cls.ports = cls.python.server_port, cls.core.server_port

    @classmethod
    def start(cls, server):
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            thread.join(10)
            assert not thread.is_alive()
        cls.addClassCleanup(stop)
        return server

    def setUp(self):
        terminal.SESSIONS.clear()
        terminal.ATTEMPTS.clear()
        self.asked = []                                        # what Rust left to Python
        real = self.core.handler
        patcher = mock.patch.object(self.core, "handler", lambda server, call: self.asked.append(call["target"]) or real(server, call))
        patcher.start()
        self.addCleanup(patcher.stop)

    def sign_in(self, left=3600):
        terminal.SESSIONS["token"] = time.monotonic() + left
        self.core.share()
        return "theme=dark; india_session=token"

    def both(self, request):
        old, new = (talk(port, request) for port in self.ports)
        self.assertEqual(old[0], new[0], request)
        if old[0] == 200:
            self.assertEqual(self.headers(old), self.headers(new), request)
        return old, new

    def headers(self, answer):
        """Without the length, which must be right but depends on the spaces in JSON."""
        self.assertIn(("Content-Length", str(len(answer[2]))), answer[1])
        return [h for h in answer[1] if h[0] != "Content-Length"]

    def same(self, request):
        """Equal answers; numbers may be written differently, and a clock may have moved on."""
        for last in (False, False, True):
            old, new = (talk(port, request) for port in self.ports)
            a, b = content(old), content(new)
            for doc in (a, b):
                if isinstance(doc, dict):
                    doc.pop("as_of" if "weights" in doc else None, None)
            if last or a == b:
                break
        self.assertEqual(a, b, request)
        self.assertEqual((old[0], self.headers(old)), (new[0], self.headers(new)), request)
        return new[0], b


class Routes(Case):
    archive = staticmethod(lambda home: make_archive(home, {"nifty": 26000, "sma50": 25000.5, "vix": 14.2, "breadth": 1.4, "nifty_return_63": .02}))

    def test_every_route(self):
        service.potential()
        service._POTENTIAL["t"].join(30)
        (self.home / "india" / "watchlist.json").write_text('{"pinned": ["TREND"], "picks": 3}')
        (self.home / "india" / "rotation.json").write_text('{"next": 4.5}')
        personal = ["/api/status", "/api/pnl", "/api/bots"]
        for cookie in ("", self.sign_in(), "india_session=wrong", "india_session=", "india_viewer=wrong", 'a={"b":1}; x'):
            for target in OWN:
                with self.subTest(target=target, cookie=cookie):
                    status, _ = self.same(get(target, cookie))
                    self.assertEqual(status, 401 if target in personal[1:] and "token" not in cookie else 200)
            self.assertEqual(self.asked, personal if cookie.startswith(("india_session=", "india_viewer=")) else [])    # only Python knows viewers
            self.asked.clear()
        for target in SHARED:
            with self.subTest(target=target):
                self.same(get(target, self.sign_in()))
        self.assertEqual(len(self.asked), len(SHARED))

    def test_scanner_and_markets_have_rows(self):
        for name in ("markets", "scanner"):
            _, doc = self.same(get("/api/" + name))
            self.assertGreater(len(doc["rows"]), 20)


class Ranking(Case):
    archive = staticmethod(make_research_archive)

    def test_ranking(self):
        service.potential()
        service._POTENTIAL["t"].join(30)
        for target, rows in (("/api/potential", 30), ("/api/potential?limit=3", 3), ("/api/potential?limit=0", 1)):
            _, doc = self.same(get(target))
            self.assertGreaterEqual(len(doc["rows"]), rows)
        self.assertEqual(self.asked, [])


class Pages(Case):
    def test_pages_and_files(self):
        files = [p for p in terminal.ASSETS.rglob("*") if p.is_file()]
        targets = [*terminal.PAGES, "/live/", "//live", "/live?a=1", *("/" + p.relative_to(terminal.ASSETS).as_posix() for p in files)]
        for target in targets:
            with self.subTest(target=target):
                old, new = self.both(get(target))
                self.assertEqual(content(old), content(new))
        self.assertEqual(sum(talk(self.ports[1], get(t))[0] == 200 for t in targets), len(targets) - sum(p.suffix == ".html" for p in files))
        self.assertEqual(self.asked, [])

    def test_paths_that_lead_nowhere(self):
        for target in ("/desk", "/desk.html", "/api", "/api/", "/assets", "/assets/", "/../__main__.py", "/../../.env", "/..%2f..%2f.env", "/%2e%2e/market.py",
                       "/..\\..\\.env", "/assets/..\\..\\passwords.js", "/C:/Windows/win.ini", "/C:\\Windows\\win.ini",
                       "/nul.js", "/con.txt", "/.js", "/a//b.js", "/%00.js", "/\\\\localhost\\c$\\x.js"):
            with self.subTest(target=target):
                old, new = self.both(get(target))
                self.assertEqual((new[0], content(old)), (404, content(new)))
        for target in ("/assets/../desk.js", "/DESK.JS", "/desk.js.", "/desk.js::$DATA"):     # other names of a public file: Python knows them
            self.assertEqual(talk(self.ports[1], get(target))[0], 404, target)

    def test_who_may_ask(self):
        for host in ("localhost:{port}", "127.0.0.1:{port}", "evil.example", "127.0.0.1", "127.0.0.1:1", "evil.example:{port}", ""):
            for target in ("/", "/api/status", "/api/system", "/desk.js"):
                with self.subTest(host=host, target=target):
                    old, new = self.both(f"GET {target} HTTP/1.1\nHost: {host}\n\n")
                    self.assertEqual(new[0], 200 if "{port}" in host and "evil" not in host else 403)
                    self.assertEqual(self.same(f"GET /api/live/controls HTTP/1.1\nHost: {host}\n\n")[0], new[0])
        self.both("GET / HTTP/1.1\n\n")
        self.both("GET / HTTP/1.1\nHost: evil.example\nHost: 127.0.0.1:{port}\n\n")

    def test_broken_requests(self):
        for request in ("NONSENSE\n\n", "GET\n\n", "GET / HTTP/x\n\n", "GET / HTTP/1.1\nHost: 127.0.0.1:{port}\n" + "a: b\n" * 120 + "\n",
                        "GET /" + "a" * 70000 + " HTTP/1.1\n\n", "GET / HTTP/1.1\nHost: 127.0.0.1:{port}\nx: " + "y" * 70000 + "\n\n"):
            with self.subTest(request=request[:40]):
                self.assertIn(talk(self.ports[1], request)[0], (400, 431))
        for method in ("HEAD", "PUT", "DELETE", "OPTIONS", "get"):
            self.both(f"{method} / HTTP/1.1\nHost: 127.0.0.1:{{port}}\n\n")
        self.assertIsNone(talk(self.ports[1], b""))
        self.assertEqual(talk(self.ports[1], b"\x16\x03\x01\x02\x00\x01\xfc\x03\x03")[0], 400)      # a browser that tries https
        self.assertEqual(talk(self.ports[1], get("/"))[0], 200)


class Changes(Case):
    """Signing in and every change go through the Python code; Rust must pass them on unharmed."""

    def test_refusals(self):
        cookie = self.sign_in()
        for request in (post("/api/control", {"action": "stop"}), post("/api/control", {"action": "stop"}, cookie, origin="http://evil.example"),
                        post("/api/control", {"action": "stop"}, cookie, origin=""), post("/api/control", {"action": "stop"}, cookie, host="evil.example"),
                        post("/api/control", {"action": "stop"}, cookie, mime="text/plain"), post("/api/control", "not json", cookie),
                        post("/api/control", "[1]", cookie), post("/api/control", "", cookie), post("/api/control", "é{", cookie),
                        post("/api/control", {"action": "stop"}, cookie, length="x"), post("/api/control", {"action": "stop"}, cookie, length=-5),
                        post("/api/control", {"action": "stop", "pad": "x" * 9000}, cookie), post("/api/control", {"action": "nonsense"}, cookie),
                        post("/api/control", {"action": "start", "mode": "LIVE"}, cookie), post("/api/unknown", {}, cookie),
                        post("/api/live/position", {"password": "wrong"}, cookie), post("/api/control", {"action": "release"}, cookie)):
            with self.subTest(request=request[:200]):
                status, _ = self.same(request)
                self.assertIn(status, (400, 401, 403, 404))
        self.assertTrue(self.book.controls()["running"])

    def test_sign_in_and_out(self):
        port = self.ports[1]
        signed = lambda cookie: json.loads(talk(port, get("/api/status", cookie))[2])["authenticated"]
        self.assertEqual(talk(port, post("/api/login", {"password": "wrong"}))[0], 401)
        status, headers, _ = talk(port, post("/api/login", {"password": PASSWORD}))
        cookie = dict(headers)["Set-Cookie"]
        self.assertEqual(status, 200)
        self.assertRegex(cookie, r"^india_session=[\w-]{43}; HttpOnly; SameSite=Strict; Path=/; Max-Age=3600$")
        cookie = cookie.split(";")[0]
        self.assertTrue(signed(cookie))
        self.assertFalse(signed(cookie + "x"))
        self.assertEqual(talk(port, get("/api/pnl", cookie))[0], 200)
        with mock.patch.object(self.book, "control") as control:
            self.assertEqual(talk(port, post("/api/control", {"action": "halt"}, cookie))[0], 200)
        self.assertEqual(control.call_args[0][0], "halt")
        status, headers, _ = talk(port, post("/api/logout", {}, cookie))
        self.assertEqual((status, "Max-Age=0" in dict(headers)["Set-Cookie"]), (200, True))
        self.assertFalse(signed(cookie))
        self.assertEqual(talk(port, get("/api/pnl", cookie))[0], 401)

    def test_viewers_see_and_change_nothing(self):
        signed = self.sign_in()
        for port in self.ports:
            with self.subTest(port=port):
                status, _, body = talk(port, post("/api/access", {"action": "invite", "name": " A  friend ", "days": 2, "browsers": 1}, signed))
                self.assertEqual(status, 200)
                link = json.loads(body)["link"]
                self.assertRegex(link, r"^/invite/[\w-]{43}$")
                self.assertNotIn(link[8:].encode(), (self.home / "access.db").read_bytes())                   # only its hash is kept
                status, headers, _ = talk(port, get(link))
                headers = dict(headers)
                self.assertEqual((status, headers["Location"]), (303, "/live"))
                self.assertRegex(headers["Set-Cookie"], r"^india_viewer=[\w-]{43}; HttpOnly; SameSite=Strict; Path=/; Max-Age=17\d{4}$")
                cookie = headers["Set-Cookie"].split(";")[0]
                self.assertEqual(talk(port, get(link))[0], 403)                                               # one browser only
                self.assertEqual(talk(port, get(link, cookie))[0], 303)                                       # the same browser again
                for request in (get("/api/pnl", cookie), get("/api/bots", cookie), get("/api/intraday", cookie), get("/api/bigplayer", cookie), get("/api/momentum", cookie),
                                get("/api/pnl/review", cookie)):
                    self.assertEqual(self.same(request)[0], 200)
                _, doc = self.same(get("/api/status", cookie))
                self.assertEqual((doc["authenticated"], doc["viewer"]), (False, "A friend"))
                for target, sent in (("/api/control", {"action": "halt"}), ("/api/access", {"action": "invite", "name": "x"}), ("/api/providers", {"choice": "YAHOO"}),
                                     ("/api/live/position", {"symbol": "ACME"}), ("/api/access", {"action": "remove", "id": 1})):
                    self.assertEqual(self.same(post(target, sent, cookie))[0], 401)
                self.assertEqual(self.same(get("/api/access", cookie))[0], 401)
                self.assertFalse(self.book.controls()["halted"])
                shown = [r for r in self.same(get("/api/access", signed))[1]["links"] if r["name"] == "A friend"]
                self.assertEqual([(r["name"], r["used"], r["browsers"]) for r in shown], [("A friend", 1, 1)])
                self.assertEqual(talk(port, post("/api/access", {"action": "remove", "id": shown[0]["id"]}, signed))[0], 200)
                self.assertEqual(self.same(get("/api/pnl", cookie))[0], 401)
                self.assertIsNone(self.same(get("/api/status", cookie))[1]["viewer"])
                self.assertEqual(self.same(get(link))[0], 403)
        for link in ("/invite/", "/invite/x", "/invite/" + "a" * 43, "/invite/../desk.js", "/invite/%00"):
            self.assertIn(self.both(get(link))[1][0], (403, 404), link)

    def test_a_viewer_can_leave(self):
        store = access.Access(self.home / "access.db")
        cookie = "india_viewer=" + store.accept(store.invite("Bo"))[0]
        self.assertEqual(talk(self.ports[1], get("/api/pnl", cookie))[0], 200)
        status, headers, _ = talk(self.ports[1], post("/api/logout", {}, cookie))
        self.assertEqual((status, dict(headers)["Set-Cookie"].split(";")[0]), (200, "india_viewer="))
        self.assertEqual(talk(self.ports[1], get("/api/pnl", cookie))[0], 401)

    def test_a_sign_in_for_the_day_survives_a_restart(self):
        port = self.ports[1]
        with mock.patch.object(terminal, "lasts_until", lambda now, today: now.timestamp() + (20000 if today else 3600)):
            cookies = []
            for sent, age in (({}, 3600), ({"today": "yes"}, 3600), ({"today": True}, 20000)):
                _, headers, _ = talk(port, post("/api/login", {"password": PASSWORD, **sent}))
                self.assertIn(f"Max-Age={age}", dict(headers)["Set-Cookie"])
                cookies.append(dict(headers)["Set-Cookie"].split(";")[0])
        self.assertLessEqual(max(terminal.SESSIONS.values()), time.monotonic() + 3600)                        # looked up again every hour
        self.assertNotIn(cookies[2].split("=")[1].encode(), (self.home / "access.db").read_bytes())
        terminal.SESSIONS.clear()                                                                            # a restart
        self.core.share()
        self.assertEqual([talk(port, get("/api/pnl", c))[0] for c in cookies], [401, 401, 200])
        self.assertTrue(self.same(get("/api/status", cookies[2]))[1]["authenticated"])
        self.assertEqual(talk(port, post("/api/logout", {}, cookies[2]))[0], 200)
        self.assertEqual(talk(port, get("/api/pnl", cookies[2]))[0], 401)

    def test_a_sign_in_ends(self):
        cookie = self.sign_in(left=.4)
        self.assertEqual(talk(self.ports[1], get("/api/pnl", cookie))[0], 200)
        time.sleep(.5)
        self.assertEqual(talk(self.ports[1], get("/api/pnl", cookie))[0], 401)

    def test_lockout(self):
        for _ in range(5):
            self.assertEqual(talk(self.ports[1], post("/api/login", {"password": "wrong"}))[0], 401)
        self.assertEqual(self.same(post("/api/login", {"password": PASSWORD}))[0], 429)


class Running(Case):
    def test_a_slow_route_holds_up_nobody(self):
        go = threading.Event()
        with mock.patch.object(service, "analytics", lambda symbol: go.wait(20) and {"symbol": symbol}), ThreadPoolExecutor(80) as pool:
            slow = [pool.submit(talk, self.ports[1], get(f"/api/analytics?symbol=S{i}")) for i in range(20)]
            quick = [pool.submit(talk, self.ports[1], get(t)) for t in ["/", "/desk.js", "/api/status", "/api/providers"] * 40]
            self.assertEqual({f.result(20)[0] for f in quick}, {200})
            self.assertFalse(any(f.done() for f in slow))
            go.set()
            self.assertEqual([json.loads(f.result(20)[2])["symbol"] for f in slow], [f"S{i}" for i in range(20)])

    def test_python_errors_become_an_answer(self):
        with mock.patch.object(terminal.Handler, "do_POST", side_effect=RuntimeError("bug")), mock.patch("traceback.print_exc") as shown:
            self.assertEqual(talk(self.ports[1], post("/api/login", {}))[0], 500)
        shown.assert_called_once()

    def test_a_damaged_file_is_left_to_python(self):
        path = self.home / "india" / "entries.json"
        path.write_text("{")
        try:
            self.assertEqual(self.same(get("/api/live/controls"))[0], 422)
        finally:
            path.unlink()

    def test_the_fleets_last_sign_of_life(self):
        path = service.STATE / "fleet.json"
        before = path.read_bytes() if path.exists() else None
        try:
            service.write("fleet.json", {"stamp": 1798024549.6461413})
            self.assertEqual(self.same(get("/api/status"))[1]["beat"], 1798024549.6461413)
            path.unlink()
            self.assertIsNone(self.same(get("/api/status"))[1]["beat"])
        finally:
            if before is not None:
                path.write_bytes(before)

    def test_a_new_calendar_arrives(self):
        with mock.patch.dict(CONFIG, calendar={**CONFIG["calendar"], "years": [1999]}):
            self.core.share()
            _, doc = self.same(get("/api/status"))
        self.core.share()
        self.assertEqual((doc["session"]["status"], doc["next_event"]), ("Calendar unavailable", None))

    def test_one_program_per_port(self):
        with self.assertRaises(OSError):
            terminal.make_server(self.ports[1], self.book)
        with self.assertRaises(OSError):
            terminal.Server(("127.0.0.1", self.ports[1]), terminal.Handler)
        with mock.patch("sys.argv", ["x", "--port", str(self.ports[0])]), mock.patch.object(terminal, "Ledger", lambda: self.book), \
                mock.patch.dict(os.environ, INDIA_UNIVERSE_SCHEDULER="0", INDIA_DISCOVERY_SCHEDULER="0"), self.assertRaises(SystemExit) as stop:
            terminal.main()
        self.assertIn("another program", str(stop.exception))

    def test_python_serves_when_the_core_cannot(self):
        with mock.patch.object(rustcore, "call", side_effect=rustcore.CoreError("broken")):
            server = terminal.make_server(0, self.book)
        self.assertIsInstance(server, terminal.Server)
        server.server_close()

    def test_closing(self):
        go = threading.Event()
        server = terminal.make_server(0, self.book)
        thread = threading.Thread(target=server.serve_forever)
        thread.start()
        with mock.patch.object(service, "analytics", lambda symbol: go.wait(20) and {}), ThreadPoolExecutor(1) as pool:
            waiting = pool.submit(talk, server.server_port, get("/api/analytics"))
            time.sleep(.3)
            server.shutdown()
            self.assertIsNone(waiting.result(5))               # the browser sees the connection end
            thread.join(5)
            self.assertFalse(thread.is_alive())
            go.set()
        again = terminal.make_server(server.server_port, self.book)      # the port is free again
        again.server_close()
        again.server_close()                                   # a second time does nothing


if __name__ == "__main__":
    unittest.main()
