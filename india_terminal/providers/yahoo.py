"""Yahoo Finance: no account or key. Prices may be delayed, so it is research data only (charts, scanner,
Lab, backfill); the paper fleet needs a real-time broker. Daily closes are split-adjusted by Yahoo, which
is why its bars keep their own source tag and never count as broker-verified history."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any, Dict, List
from urllib.parse import quote, urlencode

from ..market import CONFIG, IST, session
from .base import Provider, ProviderError, daily_stamp, http_json

BASE = "https://query1.finance.yahoo.com"
INDEX = {"NIFTY50": "^NSEI", "INDIAVIX": "^INDIAVIX", "NIFTYBANK": "^NSEBANK", "NIFTYIT": "^CNXIT",
         "NIFTYPHARMA": "^CNXPHARMA", "NIFTYAUTO": "^CNXAUTO", "NIFTYFMCG": "^CNXFMCG", "NIFTYMETAL": "^CNXMETAL",
         "NIFTYREALTY": "^CNXREALTY", "NIFTYENERGY": "^CNXENERGY", "NIFTYPSUBANK": "^CNXPSUBANK",
         "NIFTYFINSERVICE": "NIFTY_FIN_SERVICE.NS", "NIFTYMEDIA": "^CNXMEDIA"}
INTERVAL = {1: ("1m", 7), 5: ("5m", 59), 15: ("15m", 59), 60: ("60m", 720), 1440: ("1d", 20000)}


def yahoo_symbol(kind: str, symbol: str) -> str:
    if kind == "INDEX":
        if symbol not in INDEX:
            raise ProviderError(f"Yahoo has no mapping for index {symbol}")
        return INDEX[symbol]
    return symbol + ".NS"


class Yahoo(Provider):
    name = "YAHOO"
    source = "Yahoo chart OHLC (adjustment basis unverified)"   # same tag as the archive's existing Yahoo rows
    realtime = False
    history_rate = 2.0
    quote_batch = 20                                             # spark accepts at most 20 symbols

    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        if tf not in INTERVAL:
            raise ProviderError(f"Yahoo has no {tf}-minute candles")
        interval, max_days = INTERVAL[tf]
        start = max(start, end - timedelta(days=max_days))
        self.limiter.wait()
        q = urlencode({"interval": interval, "period1": int(start.timestamp()), "period2": int(end.timestamp()),
                       "includePrePost": "false"})
        d = http_json("Yahoo", f"{BASE}/v8/finance/chart/{quote(yahoo_symbol(kind, symbol), safe='^._')}?{q}")
        res = ((d.get("chart") or {}).get("result") or [None])[0]
        if not res or not res.get("timestamp"):
            return []
        qt = res["indicators"]["quote"][0]
        rows = []
        for i, t in enumerate(res["timestamp"]):
            if tf < 1440:
                dt = datetime.fromtimestamp(t, IST)
                hours = session(dt)
                if dt.year in CONFIG["calendar"]["years"]:
                    if hours["status"] != "Open" or dt.second or (dt+timedelta(minutes=tf)).strftime("%H:%M") > hours["close"]:
                        continue
                    hour,minute = map(int,hours["open"].split(":"))
                    if ((dt.hour-hour)*60+dt.minute-minute) % tf:
                        continue
            o, h, l, c, v = (qt[k][i] for k in ("open", "high", "low", "close", "volume"))
            if None in (o, h, l, c):
                continue
            stamp = daily_stamp(datetime.fromtimestamp(t, IST).date()) if tf >= 1440 else int(t)
            rows.append({"t": stamp, "o": o, "h": h, "l": l, "c": c, "v": float(v or 0)})
        return rows

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        names = {}
        for kind, sym in pairs:
            try:
                names[yahoo_symbol(kind, sym)] = (kind, sym)
            except ProviderError:
                continue
        if not names:
            return {}
        self.limiter.wait()
        q = urlencode({"symbols": ",".join(names), "range": "1d", "interval": "5m"}, safe="^,")
        try:
            d = http_json("Yahoo", f"{BASE}/v7/finance/spark?{q}")
        except ProviderError as exc:
            if len(names)>3 or any(code in str(exc) for code in ("401","403","429")):
                raise
            d = {}
        out = {}
        for item in (d.get("spark") or {}).get("result") or []:
            key = names.get(item.get("symbol"))
            meta = ((item.get("response") or [{}])[0] or {}).get("meta") or {}
            price, prev = meta.get("regularMarketPrice"), meta.get("chartPreviousClose") or meta.get("previousClose")
            if key and price and meta.get("regularMarketTime"):
                out[key] = {"price": price, "stamp": meta.get("regularMarketTime"),
                            "change": (price / prev - 1) * 100 if prev else None, "volume": meta.get("regularMarketVolume")}
        if len(names)<=3:
            for name,key in names.items():
                if key in out:
                    continue
                self.limiter.wait()
                try:
                    chart = http_json("Yahoo", f"{BASE}/v8/finance/chart/{quote(name,safe='^._')}?interval=1m&range=1d")
                except ProviderError:
                    if not out:
                        raise
                    break
                meta = (((chart.get("chart") or {}).get("result") or [{}])[0] or {}).get("meta") or {}
                price,stamp = meta.get("regularMarketPrice"),meta.get("regularMarketTime")
                if meta.get("symbol") == name and price and stamp:
                    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
                    out[key] = {"price":price,"stamp":stamp,"change":(price/prev-1)*100 if prev else None,
                                "volume":meta.get("regularMarketVolume")}
        return out

    def status(self):
        q = self.quotes(["NSE:NIFTY50-INDEX"])
        if not q:
            raise ProviderError("Yahoo returned no NIFTY 50 quote")
        return {"valid": True, "realtime": False, "provider": self.name, "expires": None,
                "note": "No account needed; prices may be delayed, research only"}
