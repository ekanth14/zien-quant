"""Angel One SmartAPI: free real-time data with your own Angel One account.

.env (worker only): ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PIN, ANGEL_TOTP_SECRET
  (the TOTP secret is the base32 key shown when you enable "external TOTP" in SmartAPI).
Login: loginByPassword with client code + PIN + a TOTP code -> JWT (valid until midnight).
History: getCandleData (about 3 requests a second). Quotes: market/v1/quote FULL, 50 tokens a call,
which also carries 5-level depth and the circuit limits.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import struct
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List

from ..market import IST
from .base import Provider, ProviderError, cached_file, daily_stamp, download, http_json, split

API = "https://apiconnect.angelone.in"
MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
# Well-known tokens; every other index is looked up by name in the scrip master (AMXIDX rows).
INDEX_TOKENS = {"NIFTY50": "99926000", "NIFTYBANK": "99926009", "INDIAVIX": "99926017"}
INTERVAL = {1: ("ONE_MINUTE", 30), 5: ("FIVE_MINUTE", 100), 15: ("FIFTEEN_MINUTE", 200), 60: ("ONE_HOUR", 400),
            1440: ("ONE_DAY", 2000)}
ENV = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_PIN", "ANGEL_TOTP_SECRET")


def totp(secret: str, at: float = None, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 TOTP (SHA-1), the code an authenticator app shows."""
    key = base64.b32decode(secret.replace(" ", "").upper() + "=" * (-len(secret.replace(" ", "")) % 8))
    counter = int((time.time() if at is None else at) // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 10 ** digits
    return str(code).zfill(digits)


class Angel(Provider):
    name = "ANGEL"
    source = "ANGEL"
    realtime = True
    history_rate = 2.5
    quote_batch = 50

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        missing = [k for k in ENV if not os.environ.get(k)]
        if missing:
            raise ProviderError("Angel One keys missing in .env: " + ", ".join(missing))
        self._jwt, self._jwt_at, self._lock = None, 0.0, threading.Lock()
        self._tokens: Dict[str, str] = {}

    # ---- auth
    def _headers(self, auth: bool = True) -> Dict[str, str]:
        h = {"X-PrivateKey": os.environ["ANGEL_API_KEY"], "X-UserType": "USER", "X-SourceID": "WEB",
             "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1", "X-MACAddress": "00:00:00:00:00:00"}
        if auth:
            h["Authorization"] = "Bearer " + self._login()
        return h

    def _login(self) -> str:
        with self._lock:
            if self._jwt and time.time() - self._jwt_at < 6 * 3600:
                return self._jwt
            d = http_json("Angel One", API + "/rest/auth/angel-user/v1/loginByPassword", method="POST",
                          headers=self._headers(auth=False),
                          body={"clientcode": os.environ["ANGEL_CLIENT_CODE"], "password": os.environ["ANGEL_PIN"],
                                "totp": totp(os.environ["ANGEL_TOTP_SECRET"])})
            jwt = ((d or {}).get("data") or {}).get("jwtToken")
            if not d.get("status") or not jwt:
                raise ProviderError("Angel One login failed: " + str(d.get("message") or "check client code, PIN and TOTP")[:80])
            self._jwt, self._jwt_at = jwt, time.time()
            return jwt

    def _post(self, path: str, body: Dict[str, Any]) -> Any:
        d = http_json("Angel One", API + path, method="POST", headers=self._headers(), body=body)
        if not d.get("status"):
            raise ProviderError("Angel One: " + str(d.get("message") or d.get("errorcode") or "request refused")[:80])
        return d.get("data")

    # ---- instruments
    def token(self, kind: str, symbol: str) -> str:
        if kind == "INDEX" and symbol in INDEX_TOKENS:
            return INDEX_TOKENS[symbol]
        if not self._tokens:
            rows = json.loads(cached_file(self.runtime / "angel_scrip_master.json", 86400, lambda: download(MASTER_URL)))
            for r in rows:
                if r.get("exch_seg") != "NSE":
                    continue
                if str(r.get("symbol", "")).endswith("-EQ"):
                    self._tokens["EQ:" + r["symbol"][:-3]] = r["token"]
                elif r.get("instrumenttype") == "AMXIDX":
                    self._tokens["INDEX:" + str(r.get("name", "")).replace(" ", "").upper()] = r["token"]
        token = self._tokens.get(f"{kind}:{symbol}")
        if not token:
            raise ProviderError(f"{symbol} is not in Angel One's NSE list")
        return token

    # ---- data
    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        if tf not in INTERVAL:
            raise ProviderError(f"Angel One has no {tf}-minute candles")
        interval, max_days = INTERVAL[tf]
        token, rows, cursor = self.token(kind, symbol), [], start
        while cursor < end:
            chunk_end = min(end, cursor + timedelta(days=max_days))
            self.limiter.wait()
            data = self._post("/rest/secure/angelbroking/historical/v1/getCandleData",
                              {"exchange": "NSE", "symboltoken": token, "interval": interval,
                               "fromdate": cursor.strftime("%Y-%m-%d %H:%M"), "todate": chunk_end.strftime("%Y-%m-%d %H:%M")})
            for t, o, h, l, c, v in data or []:
                dt = datetime.fromisoformat(t).astimezone(IST)
                rows.append({"t": daily_stamp(dt.date()) if tf >= 1440 else int(dt.timestamp()),
                             "o": o, "h": h, "l": l, "c": c, "v": float(v or 0)})
            cursor = chunk_end
        return rows

    def _full(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        tokens = {}
        for kind, sym in pairs:
            try:
                tokens[self.token(kind, sym)] = (kind, sym)
            except ProviderError:
                continue
        if not tokens:
            return {}
        data = self._post("/rest/secure/angelbroking/market/v1/quote/", {"mode": "FULL", "exchangeTokens": {"NSE": list(tokens)}})
        return {tokens[r["symbolToken"]]: r for r in (data or {}).get("fetched", []) if r.get("symbolToken") in tokens}

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        out = {}
        for key, r in self._full(pairs).items():
            stamp = None
            try:
                stamp = datetime.strptime(r["exchFeedTime"], "%d-%b-%Y %H:%M:%S").replace(tzinfo=IST).timestamp()
            except (KeyError, TypeError, ValueError):
                pass
            out[key] = {"price": r.get("ltp"), "stamp": stamp, "change": r.get("percentChange"), "volume": r.get("tradeVolume")}
        return out

    def depth(self, tick: str) -> Dict[str, Any]:
        r = self._full([split(tick)]).get(split(tick))
        if not r:
            raise ProviderError("Angel One returned no depth")
        bids = [(float(x["price"]), int(x["quantity"])) for x in (r.get("depth") or {}).get("buy", []) if x.get("price", 0) > 0]
        asks = [(float(x["price"]), int(x["quantity"])) for x in (r.get("depth") or {}).get("sell", []) if x.get("price", 0) > 0]
        return book(bids, asks, r.get("lowerCircuit"), r.get("upperCircuit"), "Angel One")

    def status(self):
        self._login()
        return {"valid": True, "realtime": True, "provider": self.name, "expires": self._jwt_at + 6 * 3600}


def book(bids, asks, lower, upper, name) -> Dict[str, Any]:
    """Same shape as the FYERS depth the fleet already uses."""
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        raise ProviderError(f"One-sided or crossed {name} order book")
    bid, ask = bids[0][0], asks[0][0]
    mid = (bid + ask) / 2
    bv = sum(p * q for p, q in bids if p >= mid * .998)
    av = sum(p * q for p, q in asks if p <= mid * 1.002)
    # An unknown circuit band is stored as 0 / 1e12 (JSON has no infinity), i.e. "not at a limit".
    return {"lower": float(lower or 0), "upper": float(upper) if upper else 1e12, "bid": bid, "ask": ask,
            "spread": (ask - bid) / mid, "depth": min(bv, av), "imbalance": (bv - av) / (bv + av) if bv + av else None,
            "bids": [list(x) for x in bids], "asks": [list(x) for x in asks]}
