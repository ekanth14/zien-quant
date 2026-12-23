"""Upstox: free market data with your own Upstox account.

.env (worker only): UPSTOX_ANALYTICS_TOKEN — the long-lived (1 year) read-only Analytics Token from the
Upstox developer console (no daily login). UPSTOX_ACCESS_TOKEN (the daily OAuth token) also works.
History: /v3/historical-candle (+ /intraday for today). Quotes: /v2/market-quote/quotes (up to 500 keys,
with last trade time, depth and circuit limits); market status: /v2/market/status/NSE.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta
from typing import Any, Dict, List
from urllib.parse import quote, urlencode

from ..market import IST
from .angel import book
from .base import Provider, ProviderError, cached_file, daily_stamp, download, http_json, split

API = "https://api.upstox.com"
MASTER_URL = "https://assets.upstox.com/market-quote/instruments/exchange/NSE.json.gz"
INDEX_KEYS = {"NIFTY50": "NSE_INDEX|Nifty 50", "NIFTYBANK": "NSE_INDEX|Nifty Bank", "INDIAVIX": "NSE_INDEX|India VIX",
              "NIFTYIT": "NSE_INDEX|Nifty IT", "NIFTYPHARMA": "NSE_INDEX|Nifty Pharma", "NIFTYAUTO": "NSE_INDEX|Nifty Auto",
              "NIFTYFMCG": "NSE_INDEX|Nifty FMCG", "NIFTYMETAL": "NSE_INDEX|Nifty Metal", "NIFTYREALTY": "NSE_INDEX|Nifty Realty",
              "NIFTYENERGY": "NSE_INDEX|Nifty Energy", "NIFTYPSUBANK": "NSE_INDEX|Nifty PSU Bank",
              "NIFTYFINSERVICE": "NSE_INDEX|Nifty Fin Service", "NIFTYMEDIA": "NSE_INDEX|Nifty Media"}
# (unit, interval, days per request) — Upstox caps each request's range by unit.
INTERVAL = {1: ("minutes", 1, 28), 5: ("minutes", 5, 28), 15: ("minutes", 15, 28), 60: ("hours", 1, 88),
            1440: ("days", 1, 3600)}


class Upstox(Provider):
    name = "UPSTOX"
    source = "UPSTOX"
    realtime = True
    history_rate = 4.0
    quote_batch = 400

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        if not (os.environ.get("UPSTOX_ANALYTICS_TOKEN") or os.environ.get("UPSTOX_ACCESS_TOKEN")):
            raise ProviderError("Upstox token missing in .env: UPSTOX_ANALYTICS_TOKEN")
        self._keys: Dict[str, str] = {}

    def _get(self, path: str, query: Dict[str, Any] = None) -> Any:
        token = os.environ.get("UPSTOX_ANALYTICS_TOKEN") or os.environ.get("UPSTOX_ACCESS_TOKEN")
        url = API + path + ("?" + urlencode(query, safe="|,") if query else "")
        d = http_json("Upstox", url, headers={"Authorization": "Bearer " + token})
        if d.get("status") != "success":
            raise ProviderError("Upstox: " + str((d.get("errors") or [{}])[0].get("message") or "request refused")[:80])
        return d.get("data")

    def key(self, kind: str, symbol: str) -> str:
        if kind == "INDEX":
            if symbol not in INDEX_KEYS:
                raise ProviderError(f"Upstox has no mapping for index {symbol}")
            return INDEX_KEYS[symbol]
        if not self._keys:
            rows = json.loads(cached_file(self.runtime / "upstox_nse.json", 86400, lambda: download(MASTER_URL)))
            self._keys = {r["trading_symbol"]: r["instrument_key"] for r in rows
                          if r.get("segment") == "NSE_EQ" and r.get("instrument_type") in ("EQ", "BE", "BZ", None)}
        if symbol not in self._keys:
            raise ProviderError(f"{symbol} is not in Upstox's NSE equity list")
        return self._keys[symbol]

    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        if tf not in INTERVAL:
            raise ProviderError(f"Upstox has no {tf}-minute candles")
        unit, n, span = INTERVAL[tf]
        k = quote(self.key(kind, symbol), safe="")
        rows, cursor = [], start
        while cursor.date() < end.date():
            chunk_end = min(end - timedelta(days=1), cursor + timedelta(days=span))
            self.limiter.wait()
            data = self._get(f"/v3/historical-candle/{k}/{unit}/{n}/{chunk_end.date()}/{cursor.date()}")
            rows += self._parse((data or {}).get("candles") or [], tf)
            cursor = chunk_end + timedelta(days=1)
        if tf < 1440:                                    # today's bars live on the intraday endpoint
            self.limiter.wait()
            data = self._get(f"/v3/historical-candle/intraday/{k}/{unit}/{n}")
            rows += self._parse((data or {}).get("candles") or [], tf)
        return rows

    @staticmethod
    def _parse(candles, tf) -> List[Dict[str, Any]]:
        out = []
        for c in candles:
            dt = datetime.fromisoformat(c[0]).astimezone(IST)
            out.append({"t": daily_stamp(dt.date()) if tf >= 1440 else int(dt.timestamp()),
                        "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": float(c[5] or 0)})
        return out

    def _full(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        keys = {}
        for kind, sym in pairs:
            try:
                keys[self.key(kind, sym)] = (kind, sym)
            except ProviderError:
                continue
        if not keys:
            return {}
        data = self._get("/v2/market-quote/quotes", {"instrument_key": ",".join(keys)}) or {}
        return {keys[r["instrument_token"]]: r for r in data.values() if r.get("instrument_token") in keys}

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        out = {}
        for key, r in self._full(pairs).items():
            price, change = r.get("last_price"), r.get("net_change")
            prev = price - change if price is not None and change is not None else None
            stamp = r.get("last_trade_time") or r.get("timestamp")
            try:
                stamp = int(stamp) / 1000 if str(stamp).isdigit() else datetime.fromisoformat(str(stamp)).timestamp()
            except (TypeError, ValueError):
                stamp = None
            out[key] = {"price": price, "stamp": stamp, "change": (change / prev * 100) if prev else None,
                        "volume": r.get("volume")}
        return out

    def depth(self, tick: str) -> Dict[str, Any]:
        r = self._full([split(tick)]).get(split(tick))
        if not r:
            raise ProviderError("Upstox returned no depth")
        d = r.get("depth") or {}
        bids = [(float(x["price"]), int(x["quantity"])) for x in d.get("buy", []) if x.get("price", 0) > 0]
        asks = [(float(x["price"]), int(x["quantity"])) for x in d.get("sell", []) if x.get("price", 0) > 0]
        return book(bids, asks, r.get("lower_circuit_limit"), r.get("upper_circuit_limit"), "Upstox")

    def halted(self):
        try:
            st = str((self._get("/v2/market/status/NSE") or {}).get("status", "")).upper()
        except ProviderError:
            return super().halted()
        return None if not st else st not in ("NORMAL_OPEN", "OPEN")

    def status(self):
        self._get("/v2/market/status/NSE")
        return {"valid": True, "realtime": True, "provider": self.name, "expires": None}
