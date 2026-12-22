"""A small RFC 6455 WebSocket client on the standard library, for the read-only market-data feeds (Dhan live market
feed, Angel One SmartStream). No third-party package is installed for it.

TLS certificates are verified (the official Angel One SDK turns verification off: ssl.CERT_NONE; this client does not).
Client frames are masked, ping is answered with pong, fragmented messages are reassembled, and a message larger than
`max_message` closes the connection instead of filling memory. Request headers (they carry tokens) are never logged.
"""
from __future__ import annotations

import base64
import hashlib
import os
import socket
import ssl
import struct
import time
from typing import Dict, Optional, Tuple
from urllib.parse import urlsplit

GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
OP_CONT, OP_TEXT, OP_BINARY, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA


class WebSocketError(ConnectionError):
    pass


class ConnectionClosed(WebSocketError):
    def __init__(self, code: Optional[int] = None, reason: str = ""):
        super().__init__(f"WebSocket closed ({code}{': ' + reason if reason else ''})")
        self.code, self.reason = code, reason


def accept_key(key: str) -> str:
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def encode_frame(opcode: int, payload: bytes, mask: bool = True, fin: bool = True, mask_key: Optional[bytes] = None) -> bytes:
    head = bytearray([(0x80 if fin else 0) | opcode])
    n = len(payload)
    mbit = 0x80 if mask else 0
    if n < 126:
        head.append(mbit | n)
    elif n < 65536:
        head.append(mbit | 126)
        head += struct.pack(">H", n)
    else:
        head.append(mbit | 127)
        head += struct.pack(">Q", n)
    if not mask:
        return bytes(head) + payload
    key = mask_key or os.urandom(4)
    body = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
    return bytes(head) + key + body


class WebSocket:
    def __init__(self, url: str, headers: Optional[Dict[str, str]] = None, timeout: float = 10.0,
                 max_message: int = 4_000_000, context: Optional[ssl.SSLContext] = None):
        self.url, self.headers, self.timeout, self.max_message = url, dict(headers or {}), timeout, max_message
        self.context = context
        self.sock: Optional[socket.socket] = None
        self.buf = bytearray()
        self.last_pong: Optional[float] = None
        self.last_message: Optional[float] = None
        self.closed = True

    # ---------------------------------------------------------------------------------- connection
    def connect(self) -> "WebSocket":
        u = urlsplit(self.url)
        if u.scheme not in ("ws", "wss"):
            raise WebSocketError("Only ws:// and wss:// URLs")
        port = u.port or (443 if u.scheme == "wss" else 80)
        raw = socket.create_connection((u.hostname, port), timeout=self.timeout)
        if u.scheme == "wss":
            ctx = self.context or ssl.create_default_context()
            raw = ctx.wrap_socket(raw, server_hostname=u.hostname)
        self.sock = raw
        try:
            return self._handshake(u)
        except BaseException:
            self.sock.close()
            self.sock = None
            raise

    def _handshake(self, u) -> "WebSocket":
        key = base64.b64encode(os.urandom(16)).decode()
        path = (u.path or "/") + (("?" + u.query) if u.query else "")
        host = u.hostname + (f":{u.port}" if u.port else "")
        lines = [f"GET {path} HTTP/1.1", f"Host: {host}", "Upgrade: websocket", "Connection: Upgrade",
                 f"Sec-WebSocket-Key: {key}", "Sec-WebSocket-Version: 13", "User-Agent: Avyakta-market-data/1.0"]
        lines += [f"{k}: {v}" for k, v in self.headers.items()]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode())
        head = bytearray()
        while b"\r\n\r\n" not in head:
            chunk = self.sock.recv(4096)
            if not chunk:
                raise WebSocketError("Handshake: connection closed")
            head += chunk
            if len(head) > 32768:
                raise WebSocketError("Handshake: response too large")
        text, _, rest = bytes(head).partition(b"\r\n\r\n")
        status = text.split(b"\r\n", 1)[0].decode("latin-1")
        if " 101 " not in status + " ":
            raise WebSocketError(f"Handshake refused ({status.split(' ', 2)[1] if ' ' in status else status})")
        fields = {}
        for line in text.split(b"\r\n")[1:]:
            k, _, v = line.decode("latin-1").partition(":")
            fields[k.strip().lower()] = v.strip()
        if fields.get("sec-websocket-accept") != accept_key(key):
            raise WebSocketError("Handshake: bad Sec-WebSocket-Accept")
        self.buf = bytearray(rest)
        self.closed = False
        return self

    def close(self, code: int = 1000) -> None:
        if self.sock is None:
            return
        try:
            if not self.closed:
                self.sock.sendall(encode_frame(OP_CLOSE, struct.pack(">H", code)))
        except OSError:
            pass
        try:
            self.sock.close()
        finally:
            self.closed, self.sock = True, None

    # ---------------------------------------------------------------------------------- frames
    def send(self, data, opcode: Optional[int] = None) -> None:
        if self.sock is None or self.closed:
            raise ConnectionClosed(None, "not connected")
        payload = data.encode() if isinstance(data, str) else bytes(data)
        op = opcode if opcode is not None else (OP_TEXT if isinstance(data, str) else OP_BINARY)
        self.sock.sendall(encode_frame(op, payload))

    def ping(self, data: bytes = b"") -> None:
        self.send(data, OP_PING)

    def _fill(self, n: int) -> None:
        """Receive until the buffer holds n bytes. A socket timeout leaves the buffer untouched (no frame is consumed
        half way), so the caller can simply try again."""
        while len(self.buf) < n:
            chunk = self.sock.recv(max(65536, n - len(self.buf)))
            if not chunk:
                self.closed = True
                raise ConnectionClosed(None, "connection lost")
            self.buf += chunk

    def _frame(self) -> Tuple[bool, int, bytes]:
        self._fill(2)
        b0, b1 = self.buf[0], self.buf[1]
        fin, op = bool(b0 & 0x80), b0 & 0x0F
        masked, n = bool(b1 & 0x80), b1 & 0x7F
        at = 2
        if n == 126:
            self._fill(4)
            n, at = struct.unpack(">H", bytes(self.buf[2:4]))[0], 4
        elif n == 127:
            self._fill(10)
            n, at = struct.unpack(">Q", bytes(self.buf[2:10]))[0], 10
        if n > self.max_message:
            self.close(1009)
            raise ConnectionClosed(1009, "message too big")
        total = at + (4 if masked else 0) + n
        self._fill(total)
        key = bytes(self.buf[at:at + 4]) if masked else None
        payload = bytes(self.buf[total - n:total])
        del self.buf[:total]
        if key:
            payload = bytes(b ^ key[i % 4] for i, b in enumerate(payload))
        return fin, op, payload

    def recv(self):
        """The next data message: str for text, bytes for binary. Answers pings, records pongs; a close frame raises
        ConnectionClosed with the peer's code and reason."""
        parts, kind = [], None
        while True:
            fin, op, payload = self._frame()
            if op == OP_PING:
                self.send(payload, OP_PONG)
                continue
            if op == OP_PONG:
                self.last_pong = time.time()
                continue
            if op == OP_CLOSE:
                code = struct.unpack(">H", payload[:2])[0] if len(payload) >= 2 else None
                reason = payload[2:].decode("utf-8", "replace")
                try:
                    self.sock.sendall(encode_frame(OP_CLOSE, payload[:2]))
                except OSError:
                    pass
                self.closed = True
                raise ConnectionClosed(code, reason)
            if op in (OP_TEXT, OP_BINARY):
                kind, parts = op, [payload]
            elif op == OP_CONT and kind is not None:
                parts.append(payload)
            else:
                continue
            if sum(len(p) for p in parts) > self.max_message:
                self.close(1009)
                raise ConnectionClosed(1009, "message too big")
            if fin:
                self.last_message = time.time()
                data = b"".join(parts)
                return data.decode("utf-8", "replace") if kind == OP_TEXT else data

    def settimeout(self, seconds: Optional[float]) -> None:
        if self.sock is not None:
            self.sock.settimeout(seconds)
