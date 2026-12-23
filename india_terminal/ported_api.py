"""GET routes for the features ported from market-lab (docs/MARKET_LAB_PORT.md):

  /api/sectors?range=today|w1|m1|m3      sector map: every board sector against NIFTY 50, ranks and rank trails
  /api/sectors/detail?name=IT            one sector: breadth, movers, laggards, members, relative chart
  /api/sectors/stock?symbol=TCS          one stock against its sector and NIFTY, with peers
  /api/swing[?refresh=1]                 the Swing Lab study (a background child process keeps it current)
  /api/swing/trades?symbol=&rule=&exit=  one stock's swing trades for any rule and exit, with its daily bars
  /api/structure?symbol=&interval=       smart-money structure read of one chart
  /api/note?symbol=                      the research note

Everything reads the local archive; responses are JSON-safe (no NaN / inf) and cached briefly.
"""
from __future__ import annotations

import time
from typing import Dict

from .market import INTERVALS
from .quant_api import cached, clean

ROUTES = ("sectors", "swing", "structure", "note")


def get(route: str, args: Dict, symbol: str, interval: str) -> Dict:
    from . import sector_map, service, stock_note, structure, swing_lab
    if route == "sectors":
        return clean(sector_map.horizon(sector_map.snapshot(), args.get("range", "today")))
    if route == "sectors/detail":
        return clean(sector_map.detail(sector_map.snapshot(), args.get("name", "")))
    if route == "sectors/stock":
        return clean(sector_map.stock(sector_map.snapshot(), symbol))
    if route == "swing":
        return clean(swing_lab.summary(refresh=args.get("refresh") == "1"))
    if route == "swing/trades":
        rule, mode = args.get("rule") or None, args.get("exit") or None
        if rule and rule not in swing_lab.RULES:
            raise ValueError("Unknown swing rule")
        if mode and mode not in swing_lab.EXITS:
            raise ValueError("Unknown exit rule")
        key = f"swing:{symbol}:{rule}:{mode}:{swing_lab.latest_bar()}"
        return cached(key, 600, lambda: swing_lab.trades_for(symbol, rule, mode))
    if route == "structure":
        if interval not in INTERVALS:
            raise ValueError("Pick 1m, 5m, 15m, 1h, 1d or 1wk for a structure read")
        bars = service.records(symbol, interval, limit=1500)
        if not bars:
            raise ValueError("No archived candles for this stock and interval yet")
        out = structure.read(bars, INTERVALS[interval])
        return clean({**out, "symbol": symbol, "interval": interval, "source": bars[-1]["source"], "count": len(bars)})
    if route == "note":
        return cached(f"note:{symbol}:{int(time.time() // 600)}", 600, lambda: stock_note.note(symbol))
    raise KeyError("Unknown route")
