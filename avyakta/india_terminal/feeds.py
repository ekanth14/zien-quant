"""Live market-data feeds for the data worker (datafeed.py): Dhan live market feed v2 and Angel One SmartStream v2.

Binary layouts follow the official SDKs (little-endian):
  Dhan   DhanHQ-py src/dhanhq/marketfeed.py @ a7b384ab2aa7621fa3c2b9801f62fd9052831858
         header <BHBI (response code, message length, exchange segment, security id); 2 ticker <BHBIfI;
         4 quote <BHBIfHIfIIIffff; 6 previous close; 8 full <BHBIfHIfIIIIIIffff100s with 5 x <IIHHff depth;
         50 disconnect <BHBIH (805 too many connections, 806 data not subscribed, 807 token expired ...).
         Subscribe: JSON {"RequestCode": 15/17/21, "InstrumentCount", "InstrumentList"} in batches of <= 100.
         LTT is IST wall-clock written as epoch (the SDK formats it in UTC to show IST): marketdata.ClockBasis
         confirms that from the data before any exchange time is trusted.
  Angel  smartapi-python SmartApi/smartWebSocketV2.py @ 7f10dad8baad16c4c17d658818cfd574a90cbf53
         mode B, exchange B, token 25s, sequence q, exchange timestamp q (ms), LTP q (paise), ... SNAP_QUOTE adds the
         last trade time, five buy/sell levels (flag 1 = buy) and the circuit limits. Text "ping" heartbeat.
         Limits: 3 connections per client code, 1,000 token-mode subscriptions per connection.

A Stream keeps one connection, subscribes in bounded batches, answers heartbeats, reconnects with backoff, and marks
every subscribed instrument "recovering" after a reconnect until a fresh message arrives. Nothing here can send an
order: the sockets are market-data endpoints only (netio.ALLOW).
"""
from __future__ import annotations

import json
import struct
import threading
import time
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from . import marketdata as md
from . import netio
from .wsclient import ConnectionClosed, WebSocket, WebSocketError

DHAN_WSS = "wss://api-feed.dhan.co"
ANGEL_WSS = "wss://smartapisocket.angelone.in/smart-stream"
DHAN_SEGMENTS = {0: "IDX_I", 1: "NSE_EQ", 2: "NSE_FNO", 3: "NSE_CURRENCY", 4: "BSE_EQ", 5: "MCX_COMM", 7: "BSE_CURRENCY",
                 8: "BSE_FNO"}
DHAN_DISCONNECT = {805: "too many connections", 806: "Data APIs not subscribed", 807: "access token expired",
                   808: "invalid client id", 809: "authentication failed"}
DHAN_MODES = {"ticker": 15, "quote": 17, "full": 21}
ANGEL_MODES = {"ltp": 1, "quote": 2, "snap": 3}


# ------------------------------------------------------------------------------------------- Dhan
def dhan_packets(data: bytes) -> List[Dict[str, Any]]:
    """Parse one Dhan binary message (one or more packets, each sized by its header) into dicts."""
    out, at = [], 0
    while at + 8 <= len(data):
        code, length, seg, sid = struct.unpack_from("<BHBI", data, at)
        size = {2: 16, 4: 50, 5: 12, 6: 16, 7: 8, 8: 162, 50: 10}.get(code)
        if size is None or at + size > len(data):
            break
        p: Dict[str, Any] = {"code": code, "segment": DHAN_SEGMENTS.get(seg, str(seg)), "security_id": str(sid)}
        if code == 2:
            _, _, _, _, ltp, ltt = struct.unpack_from("<BHBIfI", data, at)
            p.update(kind="ticker", ltp=ltp, ltt=ltt)
        elif code == 4:
            v = struct.unpack_from("<BHBIfHIfIIIffff", data, at)
            p.update(kind="quote", ltp=v[4], ltq=v[5], ltt=v[6], atp=v[7], volume=v[8], total_sell=v[9], total_buy=v[10],
                     open=v[11], close=v[12], high=v[13], low=v[14])
        elif code == 8:
            v = struct.unpack_from("<BHBIfHIfIIIIIIffff100s", data, at)
            levels = [struct.unpack_from("<IIHHff", v[18], i * 20) for i in range(5)]
            p.update(kind="full", ltp=v[4], ltq=v[5], ltt=v[6], atp=v[7], volume=v[8], total_sell=v[9], total_buy=v[10],
                     oi=v[11], open=v[14], close=v[15], high=v[16], low=v[17],
                     bids=[(lv[4], lv[0]) for lv in levels if lv[4] > 0], asks=[(lv[5], lv[1]) for lv in levels if lv[5] > 0])
        elif code == 6:
            _, _, _, _, prev, prev_oi = struct.unpack_from("<BHBIfI", data, at)
            p.update(kind="prev_close", prev_close=prev)
        elif code == 50:
            reason = struct.unpack_from("<BHBIH", data, at)[4]
            p.update(kind="disconnect", reason=reason, why=DHAN_DISCONNECT.get(reason, "server disconnect"))
        else:
            p.update(kind="status" if code == 7 else "oi")
        out.append(p)
        at += max(size, length if size <= length <= len(data) - at else size)
    return out


def dhan_subscriptions(instruments: List[Tuple[str, str]], mode: str = "full") -> List[str]:
    """JSON subscribe messages, at most 100 instruments each (the feed reference's limit)."""
    code = DHAN_MODES[mode]
    return [json.dumps({"RequestCode": code, "InstrumentCount": len(part),
                        "InstrumentList": [{"ExchangeSegment": seg, "SecurityId": str(sid)} for seg, sid in part]})
            for part in (instruments[i:i + 100] for i in range(0, len(instruments), 100))]


# ------------------------------------------------------------------------------------------- Angel One
def angel_packet(data: bytes) -> Optional[Dict[str, Any]]:
    if len(data) < 51:
        return None
    mode, exch = data[0], data[1]
    token = data[2:27].split(b"\x00", 1)[0].decode("ascii", "replace")
    seq, ex_ts, ltp = struct.unpack_from("<qqq", data, 27)
    p: Dict[str, Any] = {"mode": mode, "exchange_type": exch, "token": token, "sequence": seq,
                         "exchange_ts_ms": ex_ts, "ltp": ltp / 100.0}
    if mode in (2, 3) and len(data) >= 123:
        ltq, atp, vol = struct.unpack_from("<qqq", data, 51)
        tbq, tsq = struct.unpack_from("<dd", data, 75)
        o, h, l, c = struct.unpack_from("<qqqq", data, 91)
        p.update(ltq=ltq, atp=atp / 100.0, volume=vol, total_buy=tbq, total_sell=tsq, open=o / 100.0, high=h / 100.0,
                 low=l / 100.0, close=c / 100.0)
    if mode == 3 and len(data) >= 379:
        p["last_trade_ts"] = struct.unpack_from("<q", data, 123)[0]
        bids, asks = [], []
        for i in range(10):
            flag, qty, price, _orders = struct.unpack_from("<HqqH", data, 147 + 20 * i)
            if price > 0:
                (bids if flag == 1 else asks).append((price / 100.0, qty))
        p["bids"] = sorted(bids, key=lambda x: -x[0])
        p["asks"] = sorted(asks, key=lambda x: x[0])
        up, lo = struct.unpack_from("<qq", data, 347)
        p.update(upper=up / 100.0, lower=lo / 100.0)
    return p


def angel_subscription(tokens: List[str], mode: str = "snap", correlation: str = "avyakta01") -> str:
    return json.dumps({"correlationID": correlation[:10], "action": 1,
                       "params": {"mode": ANGEL_MODES[mode], "tokenList": [{"exchangeType": 1, "tokens": list(tokens)}]}})


def epoch_seconds(x) -> Optional[float]:
    """Feeds mix seconds and milliseconds: a value above 1e12 is milliseconds."""
    v = md.num(x)
    if not v or v <= 0:
        return None
    return v / 1000.0 if v > 1e12 else v


# ------------------------------------------------------------------------------------------- stream
class Stream:
    """One feed connection. Subclasses supply url/headers, subscribe messages and packet -> observation."""
    provider = "X"
    heartbeat_every = 10.0

    def __init__(self, on_observation: Callable[[Dict[str, Any]], None], connect: Optional[Callable] = None):
        self.on_observation = on_observation
        self.connect_fn = connect or (lambda url, headers: WebSocket(url, headers, timeout=10).connect())
        self.ws: Optional[WebSocket] = None
        self.wanted: Dict[str, Any] = {}            # ticker -> provider key
        self.subscribed: set = set()
        self.recovering: set = set()
        self.connection = 0
        self.clock = md.ClockBasis()
        self.stats = {"connected": False, "messages": 0, "last_message": None, "last_heartbeat": None,
                      "reconnects": 0, "last_error": None, "subscribed": 0, "recovering": 0, "fatal": None}
        self.stop = threading.Event()

    # subclasses
    def url_headers(self) -> Tuple[str, Dict[str, str]]:
        raise NotImplementedError

    def subscribe_messages(self, keys: List[Any]) -> List[str]:
        raise NotImplementedError

    def handle(self, message) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def heartbeat(self) -> None:
        self.ws.ping()

    # common
    def want(self, mapping: Dict[str, Any]) -> None:
        self.wanted = dict(mapping)

    def run(self) -> None:
        backoff = 2.0
        while not self.stop.is_set():
            try:
                self._session()
                backoff = 2.0
            except Fatal as exc:
                self.stats.update(fatal=str(exc), connected=False)
                return
            except (ConnectionClosed, WebSocketError, OSError, ValueError) as exc:
                self.stats.update(connected=False, last_error=netio.redact(f"{type(exc).__name__}: {exc}")[:160])
            self.stats["reconnects"] += 1
            self.stop.wait(backoff)
            backoff = min(60.0, backoff * 2)

    def _session(self) -> None:
        url, headers = self.url_headers()
        self.ws = self.connect_fn(url, headers)
        self.connection += 1
        self.stats["connected"] = True
        self.recovering = set(self.subscribed) | set(self.wanted)      # nothing is eligible until a fresh message
        self.subscribed = set()
        self.ws.settimeout(1.0)
        last_beat = time.time()
        try:
            while not self.stop.is_set():
                self._sync_subscriptions()
                if time.time() - last_beat >= self.heartbeat_every:
                    self.heartbeat()
                    last_beat = time.time()
                    self.stats["last_heartbeat"] = last_beat
                try:
                    msg = self.ws.recv()
                except (TimeoutError, OSError) as exc:
                    if isinstance(exc, ConnectionClosed):
                        raise
                    if "timed out" in str(exc) or isinstance(exc, TimeoutError):
                        continue
                    raise
                self.stats["messages"] += 1
                self.stats["last_message"] = time.time()
                for obs in self.handle(msg):
                    self.recovering.discard(obs["ticker"])
                    self.on_observation(obs)
                self.stats["recovering"] = len(self.recovering)
        finally:
            try:
                self.ws.close()
            except Exception:
                pass
            self.stats["connected"] = False

    def _sync_subscriptions(self) -> None:
        new = [t for t in self.wanted if t not in self.subscribed]
        if not new:
            return
        for msg in self.subscribe_messages([self.wanted[t] for t in new]):
            self.ws.send(msg)
        self.subscribed |= set(new)
        self.stats["subscribed"] = len(self.subscribed)


class Fatal(Exception):
    """A disconnect that retrying cannot fix (token expired, no data subscription, too many connections)."""


class DhanStream(Stream):
    provider = "DHAN"

    def __init__(self, provider, on_observation, connect=None, mode: str = "full"):
        super().__init__(on_observation, connect)
        self.p, self.mode = provider, mode
        self.by_sid: Dict[Tuple[str, str], str] = {}

    def want(self, tickers: Iterable[str]) -> None:
        mapping = {}
        for t in tickers:
            kind, sym = md.split(t)
            try:
                seg, sid, _ = self.p.security(kind, sym)
            except Exception:
                continue
            mapping[md.ticker_of(md.instrument_id(t))] = (seg, sid)
            self.by_sid[(seg, str(sid))] = md.ticker_of(md.instrument_id(t))
        super().want(mapping)

    def url_headers(self):
        self.p._ensure_token()
        url = f"{DHAN_WSS}?version=2&token={self.p._token}&clientId={self.p.client_id}&authType=2"
        netio.check_allowed("DHAN", "WSS", url)
        return url, {}

    def subscribe_messages(self, keys):
        return dhan_subscriptions(list(keys), self.mode)

    def heartbeat(self) -> None:
        self.ws.ping()

    def handle(self, message) -> List[Dict[str, Any]]:
        if isinstance(message, str):
            return []
        received = time.time()
        out = []
        for p in dhan_packets(message):
            if p["kind"] == "disconnect":
                if p["reason"] in (805, 806, 807, 808, 809):
                    raise Fatal(f"Dhan feed: {p['why']} ({p['reason']})")
                raise ConnectionClosed(p["reason"], p["why"])
            t = self.by_sid.get((p["segment"], p["security_id"]))
            if not t or p["kind"] not in ("ticker", "quote", "full"):
                continue
            trade, flag = self.clock.convert(p.get("ltt"), received)
            q = md.quote("DHAN", f"feed/{p['kind']}", t, ltp=p["ltp"], received_at=received, exchange_trade_at=trade,
                         cumulative_volume=p.get("volume"), clock_basis=self.clock.basis or "unverified",
                         flags=[flag] if flag else (), sequence=None,
                         provider_meta={"connection": self.connection, "security_id": p["security_id"]})
            obs = md.book(q, p.get("bids") or [], p.get("asks") or []) if p["kind"] == "full" else q
            out.append(obs)
        return out


class AngelStream(Stream):
    provider = "ANGEL"

    def __init__(self, provider, on_observation, connect=None, mode: str = "snap"):
        super().__init__(on_observation, connect)
        self.p, self.mode = provider, mode
        self.by_token: Dict[str, str] = {}

    def want(self, tickers: Iterable[str]) -> None:
        mapping = {}
        for t in tickers:
            kind, sym = md.split(t)
            try:
                tok = self.p.token(kind, sym)
            except Exception:
                continue
            tk = md.ticker_of(md.instrument_id(t))
            mapping[tk] = tok
            self.by_token[str(tok)] = tk
        super().want(mapping)

    def url_headers(self):
        netio.check_allowed("ANGEL", "WSS", ANGEL_WSS)
        return ANGEL_WSS, self.p.feed_credentials()

    def subscribe_messages(self, keys):
        keys = list(keys)
        return [angel_subscription(keys[i:i + 50], self.mode) for i in range(0, len(keys), 50)]

    def heartbeat(self) -> None:
        self.ws.send("ping")

    def handle(self, message) -> List[Dict[str, Any]]:
        if isinstance(message, str):
            if message.strip().lower() == "pong":
                self.stats["last_heartbeat"] = time.time()
            return []
        p = angel_packet(message)
        if not p:
            return []
        t = self.by_token.get(p["token"])
        if not t:
            return []
        received = time.time()
        feed = epoch_seconds(p.get("exchange_ts_ms"))
        trade = epoch_seconds(p.get("last_trade_ts"))
        q = md.quote("ANGEL", f"stream/mode{p['mode']}", t, ltp=p["ltp"], received_at=received, exchange_feed_at=feed,
                     exchange_trade_at=trade, cumulative_volume=p.get("volume"), lower=p.get("lower"),
                     upper=p.get("upper"), sequence=p.get("sequence"),
                     provider_meta={"connection": self.connection, "token": p["token"]})
        return [md.book(q, p.get("bids") or [], p.get("asks") or []) if p["mode"] == 3 else q]
