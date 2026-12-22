"""Angel One SmartAPI: real-time data with your own Angel One account.

.env (worker only): ANGEL_API_KEY, ANGEL_CLIENT_CODE, ANGEL_PIN, ANGEL_TOTP_SECRET
  (the TOTP secret is the base32 key shown when you enable "external TOTP" in SmartAPI).
Login: loginByPassword with client code + PIN + a TOTP code -> JWT, refresh token and feed token. A JWT older than
6 hours is refreshed with generateTokens (no new TOTP login); a rejected token triggers one fresh login.
Routes follow the official SDK, angel-one/smartapi-python SmartApi/smartConnect.py @ 7f10dad8baad16c4c17d658818cfd574a90cbf53
(the login path used here before 1 Dec 2026, /rest/auth/angel-user/v1/loginByPassword, is not a SmartAPI route).

Quotes: market/v1/quote FULL, 50 tokens a request. One FULL reply carries the LTP, the exchange feed time and the
last trade time, the day volume, five bid and five ask levels with quantities and the circuit limits; it is kept for
FULL_REUSE seconds so a depth read right after a quote read needs no second request (and vice versa).
Requests go through netio (endpoint allowlist, shared quota lanes ANGEL:quote / ANGEL:history / ANGEL:auth, throttle
vs expired-login classification: SmartAPI reports throttling as HTTP 403 "exceeding access rate").
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import statistics
import struct
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from .. import marketdata as md
from .. import netio
from ..market import IST
from .base import Provider, ProviderError, cached_file, daily_stamp, download, split, ticker

API = netio.ANGEL_API
LOGIN = "/rest/auth/angelbroking/user/v1/loginByPassword"
REFRESH = "/rest/auth/angelbroking/jwt/v1/generateTokens"
PROFILE = "/rest/secure/angelbroking/user/v1/getProfile"
QUOTE = "/rest/secure/angelbroking/market/v1/quote/"
CANDLES = "/rest/secure/angelbroking/historical/v1/getCandleData"
MASTER_URL = "https://margincalculator.angelbroking.com/OpenAPI_File/files/OpenAPIScripMaster.json"
# Well-known tokens; every other index is looked up by name in the scrip master (AMXIDX rows).
INDEX_TOKENS = {"NIFTY50": "99926000", "NIFTYBANK": "99926009", "INDIAVIX": "99926017"}
# interval -> (SmartAPI name, longest request span in days: 30 at 1m, 100 at 5m, 200 at 15m, 400 at 1h, 2000 at 1D)
INTERVAL = {1: ("ONE_MINUTE", 30), 5: ("FIVE_MINUTE", 100), 15: ("FIFTEEN_MINUTE", 200), 60: ("ONE_HOUR", 400),
            1440: ("ONE_DAY", 2000)}
ENV = ("ANGEL_API_KEY", "ANGEL_CLIENT_CODE", "ANGEL_PIN", "ANGEL_TOTP_SECRET")
JWT_REFRESH_AFTER = 6 * 3600
# After a failed login, wait before the next attempt: 2, then 5, then 15 minutes. On the nights of 3 and 4 Dec 2026 the
# candle backfill, after every brief network drop while the Mac slept, tried a fresh Angel One login per stock and used
# the whole day's login allowance (60) by 06:38.
LOGIN_BACKOFF_S = (120, 300, 900)
_SESSIONS: Dict[str, dict] = {}          # one Angel One session per account in this process, shared by every instance
_LOGIN_FAILS: Dict[str, dict] = {}       # account -> {"at", "n", "kind", "why"}
FULL_REUSE = 2.0


def totp(secret: str, at: float = None, digits: int = 6, step: int = 30) -> str:
    """RFC 6238 TOTP (SHA-1), the code an authenticator app shows."""
    key = base64.b32decode(secret.replace(" ", "").upper() + "=" * (-len(secret.replace(" ", "")) % 8))
    counter = int((time.time() if at is None else at) // step)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    off = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[off:off + 4])[0] & 0x7FFFFFFF) % 10 ** digits
    return str(code).zfill(digits)


def feed_time(value) -> Optional[float]:
    """SmartAPI FULL time fields ('21-Jun-2023 10:46:10', IST) -> epoch seconds."""
    if not value:
        return None
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%m-%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S"):
        try:
            return datetime.strptime(str(value).strip(), fmt).replace(tzinfo=IST).timestamp()
        except ValueError:
            continue
    return None


def quota_errors() -> tuple:
    from .. import quota
    return (quota.QuotaExhausted, quota.QuotaBusy)


class Angel(Provider):
    name = "ANGEL"
    source = "ANGEL"
    realtime = True
    history_rate = 2.5
    quote_batch = 50

    def __init__(self, *a, env: Optional[Dict[str, str]] = None, **kw):
        super().__init__(*a, **kw)
        e = env if env is not None else os.environ
        missing = [k for k in ENV if not e.get(k)]
        if missing:
            raise ProviderError("Angel One keys missing in .env: " + ", ".join(missing))
        self._env = {k: str(e[k]).strip() for k in ENV}
        self._follow_env = env is None          # injected env (tests): never look at .env
        self.login_backoff = True               # the owner's TEST button turns it off: a person asked, try now
        self._jwt = self._refresh = self._feed = None
        self._jwt_at = 0.0
        self._lock = threading.RLock()
        self._tokens: Dict[str, str] = {}
        self._ticks: Dict[str, float] = {}
        self._full_cache: Dict[str, Tuple[float, dict]] = {}

    # ---------------------------------------------------------------------------------- auth
    def secrets(self) -> List[str]:
        return [x for x in (*self._env.values(), self._jwt, self._refresh, self._feed) if x]

    def _headers(self, auth: bool = True) -> Dict[str, str]:
        jwt = self._login() if auth else None          # first: it may switch to keys re-saved in .env
        h = {"X-PrivateKey": self._env["ANGEL_API_KEY"], "X-UserType": "USER", "X-SourceID": "WEB",
             "X-ClientLocalIP": "127.0.0.1", "X-ClientPublicIP": "127.0.0.1", "X-MACAddress": "00:00:00:00:00:00"}
        if auth:
            h["Authorization"] = "Bearer " + jwt
        return h

    def _keys_changed(self) -> bool:
        """Keys the owner re-saved in .env after this worker started (`marketdata --keys ANGEL`) are used from the next
        request on, with a fresh login: no restart."""
        if not self._follow_env:
            return False
        from ..env_loader import reread
        from ..market import ROOT
        got = reread(ROOT / ".env", ENV) or {}
        new = {k: str(v).strip() for k, v in got.items() if k in ENV}
        if len(new) == len(ENV) and new != self._env:
            self._env = new
            self._jwt = self._refresh = self._feed = None
            return True
        return False

    def _account(self) -> str:
        return self._env["ANGEL_API_KEY"] + "|" + self._env["ANGEL_CLIENT_CODE"]

    def _adopt(self) -> None:
        """Use a newer session another instance in this process already opened (smoke test, router, stream)."""
        shared = _SESSIONS.get(self._account())
        if shared and shared["at"] > self._jwt_at:
            self._jwt, self._jwt_at, self._refresh, self._feed = shared["jwt"], shared["at"], shared["refresh"], shared["feed"]

    def _share(self) -> None:
        _SESSIONS[self._account()] = {"jwt": self._jwt, "at": self._jwt_at, "refresh": self._refresh, "feed": self._feed}
        _LOGIN_FAILS.pop(self._account(), None)

    def _paused(self) -> None:
        if not self.login_backoff:
            return
        f = _LOGIN_FAILS.get(self._account())
        if not f:
            return
        wait = LOGIN_BACKOFF_S[min(f["n"], len(LOGIN_BACKOFF_S)) - 1] - (time.time() - f["at"])
        if wait > 0:
            raise netio.DataError("ANGEL", f["kind"], f"Angel One login paused for {wait:.0f} s after {f['n']} failed "
                                  f"attempt{'s' if f['n'] > 1 else ''} ({f['why'][:90]})")

    def _failed(self, exc: "netio.DataError") -> None:
        if getattr(exc, "kind", "") in ("throttled",) or isinstance(exc, quota_errors()):
            return                               # the quota lanes already pace these
        f = _LOGIN_FAILS.get(self._account()) or {"n": 0}
        _LOGIN_FAILS[self._account()] = {"at": time.time(), "n": f["n"] + 1, "kind": getattr(exc, "kind", "network"),
                                         "why": str(exc)}

    def _login(self, force: bool = False) -> str:
        with self._lock:
            self._keys_changed()
            self._adopt()
            if self._jwt and not force and time.time() - self._jwt_at < JWT_REFRESH_AFTER:
                return self._jwt
            self._paused()
            if self._jwt and self._refresh and not force:
                try:
                    d = netio.request("ANGEL", "POST", API + REFRESH, lane="auth", priority="auth", endpoint=REFRESH,
                                      headers={**self._headers(auth=False), "Authorization": "Bearer " + self._jwt},
                                      body={"refreshToken": self._refresh}, secrets=self.secrets(), runtime=self.runtime)
                    data = (d or {}).get("data") or {}
                    if data.get("jwtToken"):
                        self._jwt, self._jwt_at = str(data["jwtToken"]).replace("Bearer ", ""), time.time()
                        self._refresh = data.get("refreshToken") or self._refresh
                        self._feed = data.get("feedToken") or self._feed
                        self._share()
                        return self._jwt
                except netio.DataError as exc:
                    if exc.kind == "network":
                        self._failed(exc)
                        raise                    # offline: a full login would fail the same way
            try:
                d = netio.request("ANGEL", "POST", API + LOGIN, lane="auth", priority="auth", endpoint=LOGIN,
                                  headers=self._headers(auth=False), secrets=self.secrets(), runtime=self.runtime,
                                  body={"clientcode": self._env["ANGEL_CLIENT_CODE"], "password": self._env["ANGEL_PIN"],
                                        "totp": totp(self._env["ANGEL_TOTP_SECRET"])})
                data = (d or {}).get("data") or {}
                if not data.get("jwtToken"):
                    raise netio.DataError("ANGEL", "auth_required", "Angel One login failed: check client code, PIN and TOTP")
            except (netio.DataError, *quota_errors()) as exc:
                self._failed(exc)
                raise
            self._jwt, self._jwt_at = str(data["jwtToken"]).replace("Bearer ", ""), time.time()
            self._refresh, self._feed = data.get("refreshToken"), data.get("feedToken")
            self._share()
            return self._jwt

    def feed_credentials(self) -> Dict[str, str]:
        """What SmartStream needs (data worker only): JWT, API key, client code, feed token."""
        jwt = self._login()
        return {"Authorization": "Bearer " + jwt, "x-api-key": self._env["ANGEL_API_KEY"],
                "x-client-code": self._env["ANGEL_CLIENT_CODE"], "x-feed-token": self._feed or ""}

    def _post(self, path: str, body: Dict[str, Any], lane: str, priority: Optional[str] = None) -> Any:
        for attempt in (0, 1):
            try:
                d = netio.request("ANGEL", "POST", API + path, lane=lane, priority=priority or md.current_use(),
                                  endpoint=path, headers=self._headers(), body=body, secrets=self.secrets(),
                                  runtime=self.runtime)
                return (d or {}).get("data")
            except netio.DataError as exc:
                if exc.kind == "auth_required" and attempt == 0:
                    self._login(force=True)
                    continue
                raise

    # ---------------------------------------------------------------------------------- instruments
    def token(self, kind: str, symbol: str) -> str:
        if kind == "INDEX" and symbol in INDEX_TOKENS:
            return INDEX_TOKENS[symbol]
        if not self._tokens:
            rows = json.loads(cached_file(self.runtime / "angel_scrip_master.json", 86400, lambda: download(MASTER_URL)))
            ticks = []
            for r in rows:
                if r.get("exch_seg") != "NSE":
                    continue
                if str(r.get("symbol", "")).endswith("-EQ"):
                    key = "EQ:" + r["symbol"][:-3]
                elif r.get("instrumenttype") == "AMXIDX":
                    key = "INDEX:" + str(r.get("name", "")).replace(" ", "").upper()
                else:
                    continue
                self._tokens[key] = r["token"]
                t = md.num(r.get("tick_size"))
                if t:
                    self._ticks[r["token"]] = t
                    ticks.append(t)
            if ticks and statistics.median(ticks) >= 1:          # SmartAPI's master gives the tick in paise
                self._ticks = {k: round(v / 100, 4) for k, v in self._ticks.items()}
        token = self._tokens.get(f"{kind}:{symbol}")
        if not token:
            raise ProviderError(f"{symbol} is not in Angel One's NSE list")
        return token

    # ---------------------------------------------------------------------------------- quotes and books
    def snapshot(self, tickers: List[str], priority: Optional[str] = None) -> Dict[str, dict]:
        """FULL observations {ticker: book observation}; a FULL reply under FULL_REUSE seconds old is reused."""
        tokens: Dict[str, str] = {}
        for t in dict.fromkeys(tickers):
            kind, sym = split(t)
            try:
                tokens[self.token(kind, sym)] = ticker(kind, sym)
            except ProviderError:
                continue
        out, now = {}, time.time()
        need = []
        for tok, t in tokens.items():
            hit = self._full_cache.get(tok)
            if hit and now - hit[0] <= FULL_REUSE:
                out[t] = hit[1]
            else:
                need.append(tok)
        if len(out):
            from .. import quota
            quota.count("ANGEL", QUOTE, "cached", len(out), runtime=self.runtime)
        for i in range(0, len(need), self.quote_batch):
            part = need[i:i + self.quote_batch]
            data = self._post(QUOTE, {"mode": "FULL", "exchangeTokens": {"NSE": part}}, lane="quote", priority=priority)
            received = time.time()
            for r in (data or {}).get("fetched", []) or []:
                tok = str(r.get("symbolToken"))
                if tok not in tokens:
                    continue
                obs = self._observation(tokens[tok], r, received, self._ticks.get(tok))
                self._full_cache[tok] = (received, obs)
                out[tokens[tok]] = obs
        return out

    @staticmethod
    def _observation(t: str, r: dict, received: float, tick: Optional[float]) -> dict:
        depth = r.get("depth") or {}
        bids = [(x.get("price"), x.get("quantity")) for x in depth.get("buy") or [] if (md.num(x.get("price")) or 0) > 0]
        asks = [(x.get("price"), x.get("quantity")) for x in depth.get("sell") or [] if (md.num(x.get("price")) or 0) > 0]
        lower, upper = md.num(r.get("lowerCircuit")), md.num(r.get("upperCircuit"))
        q = md.quote("ANGEL", QUOTE + " FULL", t, ltp=r.get("ltp"), received_at=received,
                     exchange_feed_at=feed_time(r.get("exchFeedTime")), exchange_trade_at=feed_time(r.get("exchTradeTime")),
                     cumulative_volume=r.get("tradeVolume"), lower=lower if lower and lower > 0 else None,
                     upper=upper if upper and upper > 0 else None, tick=tick, change_pct=r.get("percentChange"),
                     provider_meta={"symbol_token": r.get("symbolToken"), "tot_buy": r.get("totBuyQuan"),
                                    "tot_sell": r.get("totSellQuan"), "avg_price": r.get("avgPrice")})
        return md.book(q, bids, asks)

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        got = self.snapshot([ticker(k, s) for k, s in pairs])
        return {split(t): md.to_legacy(o) for t, o in got.items() if o.get("ltp")}

    def quotes(self, tickers):
        return {t: md.to_legacy(o) for t, o in self.snapshot(list(tickers)).items() if o.get("ltp")}

    def depth(self, tick: str) -> Dict[str, Any]:
        o = self.snapshot([tick]).get(ticker(*split(tick)))
        if not o:
            raise ProviderError("Angel One returned no depth")
        return md.to_depth(o)

    # ---------------------------------------------------------------------------------- history
    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        if tf not in INTERVAL:
            raise ProviderError(f"Angel One has no {tf}-minute candles")
        interval, max_days = INTERVAL[tf]
        token, rows, cursor = self.token(kind, symbol), [], start
        while cursor < end:
            chunk_end = min(end, cursor + timedelta(days=max_days))
            data = self._post(CANDLES, {"exchange": "NSE", "symboltoken": token, "interval": interval,
                                        "fromdate": cursor.strftime("%Y-%m-%d %H:%M"), "todate": chunk_end.strftime("%Y-%m-%d %H:%M")},
                              lane="history")
            for t, o, h, l, c, v in data or []:
                dt = datetime.fromisoformat(t).astimezone(IST)
                rows.append({"t": daily_stamp(dt.date()) if tf >= 1440 else int(dt.timestamp()),
                             "o": o, "h": h, "l": l, "c": c, "v": float(v or 0)})
            cursor = chunk_end
        return rows

    def history(self, symbol: str, tf: int, days: int, fresh: bool = False) -> List[Dict[str, Any]]:
        from .dhan import ranked_history
        return ranked_history(self, symbol, tf, days)

    def status(self):
        self._login()
        return {"valid": True, "realtime": True, "provider": self.name, "expires": self._jwt_at + JWT_REFRESH_AFTER}

    def profile(self) -> Dict[str, Any]:
        d = netio.request("ANGEL", "GET", API + PROFILE, lane="auth", priority="auth", endpoint=PROFILE,
                          headers=self._headers(), secrets=self.secrets(), runtime=self.runtime)
        data = (d or {}).get("data") or {}
        return {"exchanges": data.get("exchanges"), "products": data.get("products"),
                "entitled": "NSE" in [str(x).upper() for x in (data.get("exchanges") or [])] or bool(data)}


def book(bids, asks, lower, upper, name, received_at: Optional[float] = None) -> Dict[str, Any]:
    """Same shape as the FYERS depth the fleet already uses, now with the visible levels and sizes (execution.py fills
    only against the shown quantity)."""
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        raise ProviderError(f"One-sided or crossed {name} order book")
    bid, ask = bids[0][0], asks[0][0]
    mid = (bid + ask) / 2
    bv = sum(p * q for p, q in bids if p >= mid * .998)
    av = sum(p * q for p, q in asks if p <= mid * 1.002)
    # An unknown circuit band is stored as 0 / 1e12 (JSON has no infinity), i.e. "not at a limit".
    return {"lower": float(lower or 0), "upper": float(upper) if upper else 1e12, "bid": bid, "ask": ask,
            "spread": (ask - bid) / mid, "depth": min(bv, av), "imbalance": (bv - av) / (bv + av) if bv + av else None,
            "bids": [list(x) for x in bids], "asks": [list(x) for x in asks],
            "received_at": received_at if received_at is not None else time.time()}
