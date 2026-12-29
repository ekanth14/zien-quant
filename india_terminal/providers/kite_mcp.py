"""Zerodha Kite through Zerodha's own hosted MCP server (https://mcp.kite.trade): live prices, order books and candles without the CLI.

Sign in with `python -m india_terminal kite-mcp`. That opens Kite's page in the browser, and only that page sees the password.
ZILLERS keeps the access token it gets back in the runtime folder, which is never committed.

Read only: the server has no read-only access. Its sign-in also covers tools that place orders, triggers and alerts. So the limit is here:
Talk.read() asks for nothing but the pairs in READS, and test_kite_mcp.py checks that.

Limits: it shares the CLI's pace, because both count towards the same Kite account. It sends no ticks, so the fast desk needs the CLI.
Zerodha made this server for AI assistants and does not say whether other programs may use it all day. It is therefore never chosen by AUTO,
and it serves best as a backup, which is asked only when the first provider fails.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import secrets
import threading
import time
import urllib.error
import urllib.request
import webbrowser
from datetime import datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.parse import parse_qs, urlencode, urlsplit

from ..market import IST, RUNTIME
from ..mcp_client import Conversation
from .base import Provider, ProviderError, SignedOut
from .kite import Kite, last_reset, parse_time

HOST = "https://mcp.kite.trade"
READS = {("market", "quote"), ("market", "historical"), ("session", "status"), ("session", "logout")}
FILE = "kite_mcp.json"
COMMAND = r"work\india-venv\Scripts\python.exe -m india_terminal kite-mcp"
SIGN_IN = f"run `{COMMAND}` in ZILLERS' folder"
CLIENT = "Local market data reader"                      # what Kite's page calls this program
WAIT = 300                                               # seconds for the sign-in in the browser


class _Stay(urllib.request.HTTPRedirectHandler):
    """urllib would send the token on to wherever a redirect points."""

    def redirect_request(self, *_):
        return None


class Ended(ProviderError):
    """The conversation is over, though not the login: a new one can start."""


def _open(request: urllib.request.Request, timeout: float):
    try:
        return urllib.request.build_opener(_Stay).open(request, timeout=timeout)
    except urllib.error.HTTPError as exc:
        exc.close()
        if exc.code == 401:
            raise SignedOut("Kite MCP is signed out: " + SIGN_IN) from None
        raise (Ended if exc.code == 404 else ProviderError)(f"Kite MCP refused the request (HTTP {exc.code})") from None
    except OSError as exc:
        raise ProviderError(f"Kite MCP did not answer ({type(exc).__name__})") from None


class Talk(Conversation):
    who, limit, timeout = "Kite MCP", 20_000_000, 20

    def __init__(self, token: str):
        self.token = token
        super().__init__(HOST + "/mcp")

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": "Bearer " + self.token}

    def _open(self, request):
        return _open(request, self.timeout)

    def read(self, name: str, mode: str, **arguments: Any) -> Dict[str, Any]:
        if (name, mode) not in READS:
            raise ProviderError("ZILLERS only reads market data from Kite")
        try:
            result = self.tool(name, {**arguments, "mode": mode})
            text = result["content"][0]["text"]
            if result.get("isError"):
                if "authenticate via" in text:
                    raise SignedOut("Kite MCP is signed out: " + SIGN_IN)
                raise ProviderError("Kite MCP: " + text[:100])
            answer = json.loads(text)
        except ProviderError:
            raise
        except (OSError, ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ProviderError("Kite MCP returned an unreadable response") from None
        if not isinstance(answer, dict):
            raise ProviderError("Kite MCP returned an unreadable response")
        return answer


# ------------------------------------------------------------------------------------------------- the login on this computer
def keep(runtime: Path, token: str, ends: float) -> None:
    path = Path(runtime) / FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    new = path.with_suffix(".tmp")
    new.unlink(missing_ok=True)
    with os.fdopen(os.open(new, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as f:
        json.dump({"token": token, "ends": ends}, f)
    new.replace(path)


def kept(runtime: Path) -> Optional[Dict[str, Any]]:
    try:
        login = json.loads((Path(runtime) / FILE).read_text(encoding="utf-8"))
        return {"token": str(login["token"]), "ends": float(login["ends"])}
    except (OSError, ValueError, KeyError, TypeError):
        return None


class KiteMcp(Kite):
    name = "KITE_MCP"
    source = "KITE"                      # the same exchange data from the same broker
    prompt_bars = False                  # how soon its candles are final has not been measured
    ticks = None

    def __init__(self, *a, **kw):
        Provider.__init__(self, *a, **kw)                # not Kite's own start, which looks for the CLI
        self._names, self._talk, self._lock = {}, None, threading.Lock()
        self._login()

    def _login(self) -> Dict[str, Any]:
        login = kept(self.runtime)
        if not login:
            raise SignedOut("Kite MCP is not connected: " + SIGN_IN)
        if login["ends"] <= time.time():
            raise SignedOut("Kite MCP's session has ended: " + SIGN_IN)
        return login

    def _ask(self, kind: str, mode: str, **arguments: Any) -> Any:
        def ask():
            token = self._login()["token"]               # read anew each time, so that a new sign-in counts at once
            for again in (False, True):
                with self._lock:
                    if self._talk is None or self._talk.token != token:
                        self._talk = Talk(token)
                    talk = self._talk
                try:
                    return talk.read("market", mode, **arguments)["data"]
                except Ended:
                    with self._lock:
                        self._talk = None if self._talk is talk else self._talk
                    if again:
                        raise
                except KeyError:
                    raise ProviderError("Kite MCP returned an unreadable response") from None
        return self._paced(kind, ask)

    def _quote_rows(self, names: List[str]) -> Dict[str, Any]:
        return self._ask("quote", "quote", instruments=names)

    def _candle_rows(self, token: int, interval: str, since: str, until: str) -> List[list]:
        rows = self._ask("candles", "historical", instrument_token=token, interval=interval, from_date=since, to_date=until) or []
        return [[r.get(k) for k in ("date", "open", "high", "low", "close", "volume")] for r in rows]

    def status(self) -> Dict[str, Any]:
        return {**super().status(), "expires": self._login()["ends"]}


# ------------------------------------------------------------------------------------------------- signing in and out
class _Page(BaseHTTPRequestHandler):
    """Kite's page sends the browser back here with a one-time code."""
    timeout = 10

    def log_message(self, *_):
        pass

    def do_GET(self):
        parts, back = urlsplit(self.path), self.server
        q = {k: v[0] for k, v in parse_qs(parts.query).items()}
        ours = parts.path == "/callback" and hmac.compare_digest(q.get("state", "").encode(), back.state.encode())
        if ours and back.answer is None:
            back.answer = q
        text = b"Kite has answered. You can close this page and go back to your terminal." if ours else b"This page is not for you."
        self.send_response(200 if ours else 400)
        for name, value in (("Content-Type", "text/plain; charset=utf-8"), ("Content-Length", str(len(text))), ("Cache-Control", "no-store"),
                            ("Referrer-Policy", "no-referrer"), ("Connection", "close")):
            self.send_header(name, value)
        self.end_headers()
        self.wfile.write(text)
        if ours:
            back.came.set()


def _post(path: str, body: bytes, kind: str) -> Dict[str, Any]:
    request = urllib.request.Request(HOST + path, body, {"Content-Type": kind, "Accept": "application/json", "User-Agent": "mcp-client/1.0"})
    with _open(request, 20) as response:
        raw = response.read(100_000)
    try:
        reply = json.loads(raw)
    except ValueError:
        reply = None
    if not isinstance(reply, dict):
        raise ProviderError("Kite MCP returned an unreadable response")
    return reply


def _ends(token: str) -> float:
    """When the session ends: with Kite's daily access, or with the whole grant when Kite lets the server renew that."""
    status = Talk(token).read("session", "status")
    ends = parse_time(status.get("expires_at" if status.get("refresh_available") else "kite_session_expires_at"))
    return ends or (last_reset(datetime.now(IST)) + timedelta(days=1)).timestamp()


def connect(runtime: Path = RUNTIME, show: Callable[[str], Any] = webbrowser.open, say: Callable[[str], Any] = print, wait: float = WAIT) -> float:
    """Signs in through Kite's own page (OAuth with PKCE) and returns when the session ends."""
    state, verifier = secrets.token_urlsafe(24), secrets.token_urlsafe(48)
    proof = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    with ThreadingHTTPServer(("127.0.0.1", 0), _Page) as back:
        back.daemon_threads, back.state, back.answer, back.came = True, state, None, threading.Event()
        address, target = f"http://127.0.0.1:{back.server_port}/callback", HOST + "/mcp"
        client = _post("/register", json.dumps({"client_name": CLIENT, "redirect_uris": [address]}).encode(), "application/json").get("client_id")
        if not client:
            raise ProviderError("Kite MCP did not accept this program")
        page = HOST + "/authorize?" + urlencode({"response_type": "code", "client_id": client, "redirect_uri": address, "code_challenge": proof,
                                                 "code_challenge_method": "S256", "state": state, "resource": target})
        threading.Thread(target=back.serve_forever, kwargs={"poll_interval": .1}, daemon=True).start()
        try:
            say(f"Kite's page opens in your browser. It asks whether \"{CLIENT}\" may use all of Kite's tools, because Kite has no read-only access.\n"
                "ZILLERS itself only reads prices, order books and candles.\n\nIf no page opens, copy this address into your browser:\n" + page)
            show(page)
            until = time.monotonic() + wait
            while not back.came.wait(.1) and time.monotonic() < until:       # short waits, so that Ctrl+C works on Windows
                pass
        finally:
            back.shutdown()
        answer = back.answer
    if answer is None:
        raise ProviderError("Nobody signed in in time")
    if "code" not in answer:
        raise ProviderError("The sign-in was declined on Kite's page")
    token = _post("/token", urlencode({"grant_type": "authorization_code", "code": answer["code"], "redirect_uri": address, "client_id": client,
                                       "code_verifier": verifier, "resource": target}).encode(), "application/x-www-form-urlencoded").get("access_token")
    if not token:
        raise ProviderError("Kite MCP gave no access")
    ends = _ends(token)
    keep(runtime, token, ends)
    return ends


def forget(runtime: Path = RUNTIME) -> bool:
    """Ends the session at Kite and deletes it here. False when Kite did not confirm it."""
    login, done = kept(runtime), True
    if login:
        try:
            Talk(login["token"]).read("session", "logout")
        except SignedOut:
            pass
        except ProviderError:
            done = False
    (Path(runtime) / FILE).unlink(missing_ok=True)
    return done


def main(leave: bool = False) -> int:
    try:
        if leave:
            print("Signed out of Kite MCP." if forget() else "The login is deleted here, but Kite did not confirm it. Its session ends by itself within 7 days.")
        else:
            print(f"\nConnected until {datetime.fromtimestamp(connect(), IST):%A %d %B, %H:%M} IST. On the System page, choose \"Zerodha Kite (Kite MCP)\" "
                  "as the backup or as the provider.")
    except KeyboardInterrupt:
        print("Stopped. Nothing was saved.")
        return 1
    except ProviderError as exc:
        print(exc)
        return 1
    return 0
