"""The web server in Rust (rust/src/server.rs), in place of Python's `ThreadingHTTPServer`.

Rust answers the pages, their files and the routes that need only the archive and the ledger. Every other request, and every
change, comes to the terminal's own `Handler`, whose rules for signing in therefore exist once.
Windows only: on macOS and Linux the core runs in a helper process, and Python serves the pages.
"""
import errno
from http.client import HTTPMessage
from io import BytesIO
import json
import os
import sys
import threading
import time
import traceback

from . import potential, rustcore, service
from .market import CONFIG

SHARE_EVERY = 5         # seconds: a calendar that the exchange has changed reaches the core this soon


def ready():
    return sys.platform == "win32" and rustcore.direct()


def _delegated(handler):
    """`handler` for a request that Rust has received: it reads from there and answers there."""
    class Delegated(handler):
        def __init__(self, server, call):                       # no socket: BaseHTTPRequestHandler must not start
            self.server, self.number, self.answered = server, call["request"], False
            self.command, self.path = call["method"], call["target"]
            self.headers = HTTPMessage()
            for key, value in call["headers"]:
                self.headers[key] = value
            self.rfile = BytesIO(call["body"].encode("latin-1"))

        def reply(self, status, raw, mime, cookie=None, location=None):
            if cookie:
                self.server.share()                             # Rust knows a new sign-in before the browser uses it
            rustcore.answer_web({"id": self.server.id, "request": self.number, "status": status, "mime": mime, "cookie": cookie,
                                 "location": location}, raw)
            self.answered = True
    return Delegated


class CoreServer:
    """The parts of `ThreadingHTTPServer` that the terminal uses. `sessions` returns the seconds left of every sign-in."""

    def __init__(self, port, ledger, handler, *, pages, types, assets, headers, sessions):
        self.ledger, self.sessions, self.handler = ledger, sessions, _delegated(handler)
        self.sharing = threading.Lock()
        book = ledger and {"path": os.path.abspath(ledger.path), "risk": CONFIG["risk"], "tax": CONFIG["tax"]}
        reply = rustcore.call("server", op="open", port=port, pages=pages, types=types, assets=str(assets), headers=headers, ledger=book,
                              ranking={"weights": potential.WEIGHTS, "method": potential.__doc__}, **self._live())
        if "failed" in reply:
            raise OSError(errno.EADDRINUSE if reply["failed"] == "in use" else errno.EACCES, f"Port {port} is {reply['failed']}")
        self.id, self.server_port = reply["id"], reply["port"]
        self.server_address = ("127.0.0.1", self.server_port)

    def _live(self):
        return {"state": str(service.STATE), "sessions": self.sessions()}

    def share(self):
        with self.sharing:                                      # an older list of sign-ins must not follow a newer one
            rustcore.call("server", op="configure", id=self.id, **self._live())

    def serve_forever(self):
        shared = time.monotonic()
        while True:
            call = rustcore.next_web(self.id, 250)              # returns now and then, so that Ctrl+C works
            if call == {"closed": True}:
                return
            if call:
                threading.Thread(target=self._answer, args=(call,), name="web-request", daemon=True).start()
            if time.monotonic() - shared > SHARE_EVERY:
                self.share()
                shared = time.monotonic()

    def _answer(self, call):
        request = self.handler(self, call)
        try:
            getattr(request, "do_" + request.command)()
        except Exception:
            traceback.print_exc()
        if not request.answered:
            request.reply(500, json.dumps({"error": "Local data could not be processed"}).encode(), "application/json")

    def shutdown(self):
        rustcore.call("server", op="close", id=self.id)

    server_close = shutdown

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.server_close()
