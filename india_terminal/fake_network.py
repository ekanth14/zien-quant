"""A stand-in for brokers, Yahoo and Telegram on this computer, for tests.

    with FakeNetwork() as net:
        net.answers = [{"s": "ok"}, 429, "drop", b"not JSON"]     # one per call, in order; or a function of the call
        ...
        net.calls                                                 # what was asked

Inside the block both languages send every call here: Rust reads INDIA_FAKE_NETWORK, and Python's urlopen is redirected. Rust
refuses any address that is not on this computer.
"""
import json
import os
import threading
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest.mock import patch
from urllib.parse import parse_qsl, urlsplit

KEPT = ("authorization", "access-token", "client-id", "accept", "user-agent", "content-type")
_open = urllib.request.urlopen


class _Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_):
        pass

    def _call(self):
        net = self.server.net
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        headers = {k.lower(): v for k, v in self.headers.items() if k.lower() in KEPT or k.lower().startswith("x-")}
        form = "form" in headers.get("content-type", "")
        call = {"method": self.command, "url": "https:/" + self.path, "headers": headers,
                "body": None if not body else dict(parse_qsl(body.decode())) if form else json.loads(body)}
        with net.lock:
            net.calls.append(call)
            answer = net.answers(call) if callable(net.answers) else net.answers.pop(0) if net.answers else 500
        if answer == "drop":
            self.close_connection = True
            self.connection.close()
            return
        status, payload = answer if isinstance(answer, tuple) else (answer, {}) if type(answer) is int else (200, answer)
        payload = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Length", str(len(payload)))
        if 300 <= status < 400:
            self.send_header("Location", f"http://127.0.0.1:{self.server.server_port}/redirected.example/")
        self.end_headers()
        self.wfile.write(payload)

    do_GET = do_POST = _call


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, *_):                                # a dropped connection is part of the test
        pass


class FakeNetwork:
    def __init__(self):
        self.calls, self.answers, self.lock = [], [], threading.Lock()

    def _redirect(self, request, *a, **kw):
        if isinstance(request, str):
            request = urllib.request.Request(request)
        parts = urlsplit(request.full_url)
        if parts.hostname != "127.0.0.1":
            local = self.address + "/" + request.full_url.split("://", 1)[1]
            request = urllib.request.Request(local, data=request.data, headers=dict(request.header_items()),
                                             method=request.get_method())
        return _open(request, *a, **kw)

    def __enter__(self):
        self.server = _Server(("127.0.0.1", 0), _Handler)
        self.server.net = self
        self.address = f"http://127.0.0.1:{self.server.server_port}"
        self.thread = threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": .02}, daemon=True)
        self.thread.start()
        self.patches = [patch.dict(os.environ, {"INDIA_FAKE_NETWORK": self.address}),
                        patch("urllib.request.urlopen", self._redirect),
                        patch("india_terminal.broker.urlopen", self._redirect),
                        patch("india_terminal.providers.base.urlopen", self._redirect)]
        for p in self.patches:
            p.start()
        return self

    def __exit__(self, *_):
        for p in reversed(self.patches):
            p.stop()
        self.server.shutdown()
        self.server.server_close()
