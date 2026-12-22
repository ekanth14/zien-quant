"""Upstox: market data with your own Upstox account (free).

.env (worker only): UPSTOX_ANALYTICS_TOKEN, the read-only Analytics Token (valid 1 year, no daily login, free) from
account.upstox.com/developer/apps -> Analytics -> Generate Token. UPSTOX_ACCESS_TOKEN (the daily OAuth token) also works.

Two uses: the primary provider in single-provider mode (choice UPSTOX), and since 2 Dec 2026 a secondary in the
multi-provider router, where it replaced Dhan (Dhan's market data needs its paid Data API). Every request goes through
netio: the endpoint allowlist (GET market data only; the Analytics Token cannot trade anyway), the shared quota lanes
UPSTOX:quote / UPSTOX:history / UPSTOX:intraday / UPSTOX:auth (published: 50/s, 500/min, 2,000 per 30 minutes, per
API and per user), error classes (429 / UDAPI10005 throttled, 401 log in again, 403 not entitled) and secret redaction.

Endpoints (Upstox developer documentation, read 2 Dec 2026):
  GET /v2/market-quote/quotes?instrument_key=...   up to 500 keys a request: last price, last trade time (ms), volume,
                                                   OHLC, net change, 5-level depth with quantities, circuit limits
  GET /v3/historical-candle/{key}/{unit}/{n}/{to}/{from}   minutes 1-15: 1 month a request (data from Jan 2022);
                                                   hours: a quarter; days: a decade (from 2000). Candles
                                                   [ISO time +05:30, open, high, low, close, volume, open interest]
  GET /v3/historical-candle/intraday/{key}/{unit}/{n}      today's candles (asked only when today's bar can count)
  GET /v2/market/status/NSE                         market status: the token check
Instruments: the public NSE.json.gz master (assets.upstox.com), cached a day; keys are ISIN based (NSE_EQ|INE002A01018);
its tick_size is in paise. Live feed: Market Data Feed V3 is protobuf, which this app does not decode; Angel One
streams prices instead, so Upstox's stream route stays off (mdconfig.STREAMING).
"""
from __future__ import annotations

import json
import os
import threading
import time
from datetime import datetime, time as dtime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import quote, urlencode

from .. import marketdata as md
from .. import netio
from ..market import IST, RUNTIME, session
from .base import Provider, ProviderError, cached_file, download, split, ticker

API = "https://api.upstox.com"
MASTER_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
QUOTES = "/v2/market-quote/quotes"
STATUS = "/v2/market/status/NSE"
ENV = ("UPSTOX_ANALYTICS_TOKEN", "UPSTOX_ACCESS_TOKEN")
INDEX_KEYS = {"NIFTY50": "NSE_INDEX|Nifty 50", "NIFTYBANK": "NSE_INDEX|Nifty Bank", "INDIAVIX": "NSE_INDEX|India VIX",
              "NIFTYIT": "NSE_INDEX|Nifty IT", "NIFTYPHARMA": "NSE_INDEX|Nifty Pharma", "NIFTYAUTO": "NSE_INDEX|Nifty Auto",
              "NIFTYFMCG": "NSE_INDEX|Nifty FMCG", "NIFTYMETAL": "NSE_INDEX|Nifty Metal", "NIFTYREALTY": "NSE_INDEX|Nifty Realty",
              "NIFTYENERGY": "NSE_INDEX|Nifty Energy", "NIFTYPSUBANK": "NSE_INDEX|Nifty PSU Bank",
              "NIFTYFINSERVICE": "NSE_INDEX|Nifty Fin Service", "NIFTYMEDIA": "NSE_INDEX|Nifty Media"}
# minutes -> (unit, interval, days per request): Upstox caps each request's range by unit (1 month for minutes 1-15,
# a quarter for hours, a decade for days); kept a little inside those caps.
INTERVAL = {1: ("minutes", 1, 28), 5: ("minutes", 5, 28), 15: ("minutes", 15, 28), 60: ("hours", 1, 88),
            1440: ("days", 1, 3600)}
QUOTE_KEYS = 500
AUTH_PAUSE_S = 300          # after "Invalid token": stop sending that token for 5 minutes (a new one lifts it)


def trade_time(value: Any) -> Optional[float]:
    """Upstox last_trade_time: epoch milliseconds (number or string); None when absent or zero."""
    try:
        ms = float(value)
    except (TypeError, ValueError):
        return None
    return ms / 1000.0 if ms > 0 else None


def tick_rupees(value: Any) -> Optional[float]:
    """The instrument master lists tick_size in paise (5.0 = Rs 0.05); a value under 1 is taken as rupees already."""
    tick = md.num(value)
    if not tick or tick <= 0:
        return None
    return round(tick / 100.0, 4) if tick >= 1 else tick


class Upstox(Provider):
    name = "UPSTOX"
    source = "UPSTOX"
    realtime = True
    history_rate = 4.0
    quote_batch = QUOTE_KEYS

    def __init__(self, runtime: Path = RUNTIME, env: Optional[Dict[str, str]] = None):
        super().__init__(runtime)
        e = env if env is not None else os.environ
        token = e.get("UPSTOX_ANALYTICS_TOKEN") or e.get("UPSTOX_ACCESS_TOKEN")
        if not token:
            raise ProviderError("Upstox token missing in .env: UPSTOX_ANALYTICS_TOKEN")
        self._token = str(token).strip()
        self._analytics = bool(e.get("UPSTOX_ANALYTICS_TOKEN"))
        self._follow_env = env is None          # injected env (tests): never look at .env
        self._rejected: Optional[Tuple[str, float]] = None          # (token, when Upstox said it is invalid)
        self._lock = threading.RLock()
        self._rows: Optional[Dict[str, dict]] = None

    # ---------------------------------------------------------------------------------- requests
    def _fresh(self) -> str:
        """The token to send. A long-running worker picks up a token the owner saved in .env after it started (no
        restart): until 3 Dec 2026 the workers kept the token they started with and kept failing with UDAPI100050."""
        if self._follow_env:
            from ..env_loader import reread
            from ..market import ROOT
            got = reread(ROOT / ".env", ENV)
            if got:
                token = str(got.get("UPSTOX_ANALYTICS_TOKEN") or got.get("UPSTOX_ACCESS_TOKEN") or "").strip()
                if token and token != self._token:
                    self._token, self._analytics = token, bool(got.get("UPSTOX_ANALYTICS_TOKEN"))
                    self._rejected = None
        return self._token

    def _blocked(self) -> None:
        """After Upstox rejected this token, do not send it again for AUTH_PAUSE_S: every request would fail the same
        way (35 "Invalid token" replies in a row on 3 Dec 2026). Callers fall back to FYERS at once. A new token in
        .env lifts the pause immediately."""
        token = self._fresh()
        if self._rejected and self._rejected[0] == token and time.time() - self._rejected[1] < AUTH_PAUSE_S:
            raise netio.DataError("UPSTOX", "auth_required", "Upstox token rejected (UDAPI100050) "
                                  f"{int(time.time() - self._rejected[1])} s ago; paused: save a new Analytics Token "
                                  "with `marketdata --keys UPSTOX` (picked up without a restart)")

    def secrets(self) -> List[str]:
        return [self._fresh()]

    def priority(self) -> str:
        return md.current_use()

    def token_expiry(self) -> Optional[float]:
        return netio.jwt_expiry(self._fresh())

    def _get(self, path: str, query: Optional[Dict[str, Any]] = None, *, lane: str, priority: Optional[str] = None,
             endpoint: Optional[str] = None) -> Any:
        url = API + path + ("?" + urlencode(query, safe="|,") if query else "")
        self._blocked()
        token = self._token
        try:
            d = netio.request("UPSTOX", "GET", url, lane=lane, priority=priority or self.priority(),
                              endpoint=endpoint or path, headers={"Authorization": "Bearer " + token},
                              secrets=[token], runtime=self.runtime)
        except netio.DataError as exc:
            if exc.kind == "auth_required":
                self._rejected = (token, time.time())
            raise
        if not isinstance(d, dict) or str(d.get("status")).lower() != "success":
            raise ProviderError("Upstox sent an unexpected reply on " + (endpoint or path))
        return d.get("data")

    # ---------------------------------------------------------------------------------- instruments
    def instruments(self) -> Dict[str, dict]:
        with self._lock:
            if self._rows is None:
                rows = json.loads(cached_file(self.runtime / "upstox_nse.json", 86400, lambda: download(MASTER_URL)))
                self._rows = {"EQ:" + r["trading_symbol"]: r for r in rows
                              if r.get("segment") == "NSE_EQ" and r.get("trading_symbol") and r.get("instrument_key")
                              and r.get("instrument_type") in ("EQ", "BE", "BZ", None)}
            return self._rows

    def security(self, kind: str, symbol: str) -> Tuple[str, str, dict]:
        """(segment, instrument key, {id, tick, isin}) for an instrument."""
        if kind == "INDEX":
            if symbol not in INDEX_KEYS:
                raise ProviderError(f"Upstox has no mapping for index {symbol}")
            return "NSE_INDEX", INDEX_KEYS[symbol], {"id": INDEX_KEYS[symbol], "tick": 0.05}
        row = self.instruments().get("EQ:" + symbol)
        if not row:
            raise ProviderError(f"{symbol} is not in Upstox's NSE equity list")
        return "NSE_EQ", row["instrument_key"], {"id": row["instrument_key"], "tick": tick_rupees(row.get("tick_size")),
                                                 "isin": row.get("isin")}

    def key(self, kind: str, symbol: str) -> str:
        return self.security(kind, symbol)[1]

    # ---------------------------------------------------------------------------------- quotes and books
    def snapshot(self, tickers: List[str], priority: Optional[str] = None) -> Dict[str, dict]:
        """One full-market-quote request per 500 instruments -> {ticker: book observation} (quote + 5 levels)."""
        want: Dict[str, str] = {}
        meta: Dict[str, dict] = {}
        for t in dict.fromkeys(tickers):
            kind, sym = split(t)
            try:
                _, key, row = self.security(kind, sym)
            except ProviderError:
                continue
            want[key] = ticker(kind, sym)
            meta[key] = row
        out: Dict[str, dict] = {}
        keys = list(want)
        for i in range(0, len(keys), QUOTE_KEYS):
            data = self._get(QUOTES, {"instrument_key": ",".join(keys[i:i + QUOTE_KEYS])}, lane="quote",
                             priority=priority, endpoint=QUOTES) or {}
            received = time.time()
            for r in data.values():
                if not isinstance(r, dict):
                    continue
                key = r.get("instrument_token")
                if key in want:
                    out[want[key]] = self._observation(want[key], r, received, meta.get(key) or {})
        return out

    def _observation(self, t: str, r: dict, received: float, row: dict) -> dict:
        ltp, change = md.num(r.get("last_price")), md.num(r.get("net_change"))
        prev = ltp - change if ltp is not None and change is not None else None
        lower, upper = md.num(r.get("lower_circuit_limit")), md.num(r.get("upper_circuit_limit"))
        depth = r.get("depth") or {}
        bids = [(x.get("price"), x.get("quantity")) for x in depth.get("buy") or [] if (md.num(x.get("price")) or 0) > 0]
        asks = [(x.get("price"), x.get("quantity")) for x in depth.get("sell") or [] if (md.num(x.get("price")) or 0) > 0]
        day = r.get("ohlc") if isinstance(r.get("ohlc"), dict) else {}
        q = md.quote("UPSTOX", QUOTES, t, ltp=ltp, received_at=received, exchange_trade_at=trade_time(r.get("last_trade_time")),
                     cumulative_volume=r.get("volume"), lower=lower if lower and lower > 0 else None,
                     upper=upper if upper and upper > 0 else None, tick=row.get("tick"),
                     change_pct=((ltp / prev - 1) * 100) if ltp and prev else None,
                     provider_meta={"instrument_key": row.get("id"), "average_price": r.get("average_price"),
                                    "buy_quantity": r.get("total_buy_quantity"), "sell_quantity": r.get("total_sell_quantity"),
                                    # the session's open / high / low so far (the big-player radar's live bars)
                                    "day_open": md.num(day.get("open")), "day_high": md.num(day.get("high")),
                                    "day_low": md.num(day.get("low"))})
        return md.book(q, bids, asks)

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        got = self.snapshot([ticker(k, s) for k, s in pairs])
        return {split(t): md.to_legacy(o) for t, o in got.items() if o.get("ltp")}

    def quotes(self, tickers):
        tickers = list(dict.fromkeys(tickers))
        return {t: md.to_legacy(o) for t, o in self.snapshot(tickers).items() if o.get("ltp")}

    def depth(self, tick: str) -> Dict[str, Any]:
        o = self.snapshot([tick]).get(ticker(*split(tick)))
        if not o:
            raise ProviderError("Upstox returned no depth")
        return md.to_depth(o)

    # ---------------------------------------------------------------------------------- history
    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        if tf not in INTERVAL:
            raise ProviderError(f"Upstox has no {tf}-minute candles")
        unit, n, span = INTERVAL[tf]
        k = quote(self.key(kind, symbol), safe="")
        end = end.astimezone(IST)
        today = end.date()
        rows, cursor = [], start.astimezone(IST)
        while cursor.date() < today:                     # completed days: the historical endpoint, up to yesterday
            chunk_end = min(datetime.combine(today - timedelta(days=1), dtime(12, 0), IST), cursor + timedelta(days=span))
            data = self._get(f"/v3/historical-candle/{k}/{unit}/{n}/{chunk_end.date()}/{cursor.date()}", lane="history",
                             endpoint="/v3/historical-candle")
            rows += self._parse((data or {}).get("candles") or [], tf)
            cursor = chunk_end + timedelta(days=1)
        # Today: the intraday endpoint, only on a trading day and only when today's bar can count (intraday bars
        # during the session; the daily bar once the session has closed), so the evening daily refresh stays at
        # about two requests a stock and the morning catch-up at one.
        trading = bool(session(datetime.combine(today, dtime(12, 0), IST)).get("open"))
        if trading and (tf < 1440 or end.strftime("%H:%M") >= "15:35"):
            data = self._get(f"/v3/historical-candle/intraday/{k}/{unit}/{n}", lane="intraday",
                             endpoint="/v3/historical-candle/intraday")
            rows += self._parse((data or {}).get("candles") or [], tf)
        return rows

    @staticmethod
    def _parse(candles, tf) -> List[Dict[str, Any]]:
        from .base import daily_stamp
        out = []
        for c in candles:
            try:
                dt = datetime.fromisoformat(str(c[0])).astimezone(IST)
            except (TypeError, ValueError, IndexError):
                continue
            out.append({"t": daily_stamp(dt.date()) if tf >= 1440 else int(dt.timestamp()),
                        "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": float(c[5] or 0)})
        return out

    def history(self, symbol: str, tf: int, days: int, fresh: bool = False) -> List[Dict[str, Any]]:
        from .dhan import ranked_history
        return ranked_history(self, symbol, tf, days)

    # ---------------------------------------------------------------------------------- status
    def halted(self):
        try:
            st = str((self._get(STATUS, lane="auth", priority="auth", endpoint=STATUS) or {}).get("status", "")).upper()
        except (ProviderError, netio.DataError):
            return super().halted()
        return None if not st else st not in ("NORMAL_OPEN", "OPEN")

    def status(self) -> Dict[str, Any]:
        self._get(STATUS, lane="auth", priority="auth", endpoint=STATUS)          # the token check
        return {"valid": True, "realtime": True, "provider": self.name, "expires": self.token_expiry()}

    def profile(self) -> Dict[str, Any]:
        """Upstox market data is included for every account (free); the user profile endpoint needs a static IP, so
        the token check (status) and the quote check stand for the entitlement."""
        return {"entitled": True, "data_plan": "free market data, " + ("Analytics Token (read-only, 1 year)"
                                                                         if self._analytics else "daily access token")}
