"""Sector Map (page /sectors): which board sectors beat NIFTY 50 today, over a week, a month and 3 months; a sector's
breadth, movers and laggards; one stock against its sector and the index.

Data (all local, no feed is polled per page view):
  * daily closed bars from candles.db for the top-2,000 universe (`universe.json`), with ZILLERS' corporate-action
    handling (data.candles + corporate_actions.json);
  * board sectors from sectors.json (the same map as Quant's money flow);
  * today's move from quotes.json when a quote is newer than the stock's last daily bar, else the last session;
  * NIFTY 50 from its archived daily bars, and today's level from the money-flow snapshots when there are any.

A sector's level is an equal-weight index of its members: each session the mean of the members' daily returns
(a move over 35% is a bad print or an unadjusted split and is left out), chained from 100.

Ideas from market-lab's Sector Map (MIT, (c) 2026 Market Lab contributors; see docs/MARKET_LAB_PORT.md), rewritten.
Research only; not investment advice.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from statistics import median
from typing import Dict, List, Optional

from . import data, service
from .market import IST, RUNTIME

NIFTY = "NSE:NIFTY50-INDEX"
RANGES = {"today": None, "w1": 5, "m1": 21, "m3": 63}
LABELS = {"today": "Today", "w1": "1 week", "m1": "1 month", "m3": "3 months"}
BAD_MOVE = 0.35
HISTORY = 300                 # daily bars read per stock
TTL = 600                     # seconds a snapshot is reused
_LOCK = threading.Lock()
_CACHE: Dict[str, tuple] = {}


def _day(t: float):
    return datetime.fromtimestamp(t, IST).date()


# ---------------------------------------------------------------------------------------------------- loading
def load(symbols: List[str], limit: int = HISTORY) -> Dict[str, List[dict]]:
    """Daily closed bars per symbol over one read-only connection (splits and bonuses applied as on the Desk)."""
    path = RUNTIME / "candles.db"
    if not path.exists():
        return {}
    actions = service.read("corporate_actions.json", {})
    out = {}
    with data.readonly(path) as db:
        for s in symbols:
            bars = data.candles(s, "1d", actions=actions.get(s, {}).get("events", []), limit=limit, db=db)
            if bars:
                out[s] = bars
    return out


def gather() -> Dict:
    """Everything `build` needs, read from the runtime folder."""
    from .moneyflow import sector_map
    universe = service.read("universe.json", {}).get("symbols", [])
    sectors = sector_map()
    rows = [u for u in universe if sectors.get(u["symbol"])]
    bars = load([u["symbol"] for u in rows] + [NIFTY])
    return {"universe": rows, "sectors": sectors, "bars": bars, "quotes": service.read("quotes.json", {}),
            "nifty_snaps": nifty_snaps()}


def nifty_snaps(days: int = 7) -> Dict:
    """NIFTY 50's latest money-flow snapshot of each of the last `days` days: {date: {t, price, prev}}. Used when the
    index's daily archive has not caught up with the stocks' (the snapshots are taken in session by the worker)."""
    from datetime import timedelta
    from .moneyflow import load as snaps
    out = {}
    today = datetime.now(IST).date()
    for k in range(days):
        d = today - timedelta(days=k)
        rows = snaps(d)
        row = rows[-1]["rows"].get("NIFTY") if rows else None
        if row and row[0] and row[4]:
            out[d] = {"t": rows[-1]["t"], "price": row[0], "prev": row[4]}
    return out


# ---------------------------------------------------------------------------------------------------- building
def _ret(closes: List[float], n: int) -> Optional[float]:
    return closes[-1] / closes[-1 - n] - 1 if len(closes) > n and closes[-1 - n] else None


def stock_stats(bars: List[dict], quote: Optional[dict], session=None) -> Dict:
    """`session` is the latest session on the calendar: a stock whose last bar is older has no "today" move."""
    c = [b["c"] for b in bars]
    last = bars[-1]
    current = session is None or _day(last["t"]) >= session
    today, live = (c[-1] / c[-2] - 1 if len(c) > 1 and current else None), False
    if quote and quote.get("stamp") and quote.get("change") is not None and _day(quote["stamp"]) > _day(last["t"])             and (session is None or _day(quote["stamp"]) >= session):
        today, live = quote["change"] / 100, True
    if today is not None and abs(today) > BAD_MOVE:
        today = None
    dma50 = sum(c[-50:]) / 50 if len(c) >= 50 else None
    dma50_wk = sum(c[-56:-6]) / 50 if len(c) >= 56 else None
    high52 = max(b["h"] for b in bars[-252:]) if len(bars) >= 200 else None
    vavg = sum(b["v"] for b in bars[-51:-1]) / 50 if len(bars) >= 51 else None
    price = quote["price"] if live and quote.get("price") else c[-1]
    return {"price": price, "close": c[-1], "as_of": last["t"], "live": live, "today": today,
            "w1": _ret(c, 5), "m1": _ret(c, 21), "m3": _ret(c, 63), "dma50": dma50,
            "above50": c[-1] > dma50 if dma50 else None, "above50_wk": c[-6] > dma50_wk if dma50_wk else None,
            "high52": high52, "near_high": bool(high52 and c[-1] >= 0.95 * high52),
            "from_high": c[-1] / high52 - 1 if high52 else None,
            "vol_ratio": last["v"] / vavg if vavg else None}


def ew_index(members: List[str], closes: Dict[str, Dict], dates: List) -> List[Optional[float]]:
    """Equal-weight index on the session calendar `dates`; None until two members have a return."""
    out: List[Optional[float]] = []
    level = None
    for i, d in enumerate(dates):
        if i == 0:
            out.append(None)
            continue
        p = dates[i - 1]
        rets = [closes[s][d] / closes[s][p] - 1 for s in members
                if d in closes[s] and p in closes[s] and closes[s][p] > 0]
        rets = [r for r in rets if abs(r) <= BAD_MOVE]
        if len(rets) >= 2:
            level = (level or 100.0) * (1 + sum(rets) / len(rets))
        out.append(level)
    return out


def calendar(bars: Dict[str, List[dict]], keep: int = HISTORY, share: float = 0.3) -> List:
    """Session dates: days on which at least `share` of the busiest day's stocks have a bar (drops stray bars)."""
    count: Dict = {}
    for s, b in bars.items():
        if s == NIFTY:
            continue
        for x in b:
            d = _day(x["t"])
            count[d] = count.get(d, 0) + 1
    if not count:
        return sorted({_day(x["t"]) for x in bars.get(NIFTY, [])})[-keep:]
    floor = max(2, share * max(count.values())) if len(bars) > 3 else 1
    return sorted(d for d, n in count.items() if n >= floor)[-keep:]


def build(src: Dict) -> Dict:
    bars = src["bars"]
    dates = calendar(bars)
    session = dates[-1] if dates else None
    nifty_bars = bars.get(NIFTY, [])
    nc = [b["c"] for b in nifty_bars]
    stocks, closes, groups = {}, {}, {}
    for u in src["universe"]:
        s = u["symbol"]
        b = bars.get(s)
        if not b or len(b) < 22:
            continue
        st = stock_stats(b, src["quotes"].get(s), session)
        st.update(symbol=s, sector=src["sectors"][s], rank=u.get("rank"), turnover=u.get("median_turnover"))
        stocks[s] = st
        closes[s] = {_day(x["t"]): x["c"] for x in b}
        groups.setdefault(st["sector"], []).append(s)
    index = {name: ew_index(mem, closes, dates) for name, mem in groups.items()}
    own = {_day(b["t"]): b["c"] for b in nifty_bars}
    as_of, basis = (nifty_bars[-1]["t"] if nifty_bars else None), "daily close"
    snap = (src.get("nifty_snaps") or {}).get(session)
    if snap and session not in own and nc and abs(snap["prev"] / nc[-1] - 1) < 0.002:
        # The archive ends the session before: the worker's last snapshot of this session stands in for its close.
        own[session], as_of = snap["price"], snap["t"]
        nc = nc + [snap["price"]]
        basis = "money-flow snapshot " + datetime.fromtimestamp(snap["t"], IST).strftime("%H:%M IST")
    line, prev = [], None
    for d in dates:                                     # a session the index lacks carries its last close
        prev = own.get(d, prev)
        line.append(prev)
    moves = {k: _ret(nc, n or 1) for k, n in RANGES.items()}
    return {"dates": dates, "stocks": stocks, "groups": groups, "index": index, "nifty": line, "closes": closes,
            "nifty_moves": moves, "nifty_live": basis != "daily close", "nifty_basis": basis, "built": time.time(),
            "session": session, "nifty_as_of": as_of, "nifty_last": nc[-1] if nc else None,
            "as_of": max((s["as_of"] for s in stocks.values()), default=None),
            "quotes_at": max((q.get("stamp") or 0 for q in src["quotes"].values()), default=None) or None}


def snapshot(fresh: bool = False) -> Dict:
    hit = _CACHE.get("snap")
    if hit and not fresh and time.time() - hit[0] < TTL:
        return hit[1]
    with _LOCK:
        hit = _CACHE.get("snap")
        if hit and not fresh and time.time() - hit[0] < TTL:
            return hit[1]
        snap = build(gather())
        _CACHE["snap"] = (time.time(), snap)
        return snap


# ---------------------------------------------------------------------------------------------------- views
def _series_ret(line: List[Optional[float]], n: int, end: int = 0) -> Optional[float]:
    """Return over n sessions ending `end` sessions ago."""
    i = len(line) - 1 - end
    j = i - n
    if j < 0 or line[i] is None or line[j] is None or not line[j]:
        return None
    return line[i] / line[j] - 1


def _mean(xs) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def sector_move(snap: Dict, name: str, rng: str, end: int = 0) -> Optional[float]:
    if rng == "today":
        if end == 0:
            return _mean(snap["stocks"][s]["today"] for s in snap["groups"][name])
        return _series_ret(snap["index"][name], 1, end)
    return _series_ret(snap["index"][name], RANGES[rng], end)


def nifty_move(snap: Dict, rng: str) -> Optional[float]:
    """NIFTY 50 over its own last bars (its archive may end a session before the stocks')."""
    return snap["nifty_moves"].get(rng)


def ranks(values: Dict[str, Optional[float]]) -> Dict[str, int]:
    order = sorted((k for k, v in values.items() if v is not None), key=lambda k: -values[k])
    return {k: i + 1 for i, k in enumerate(order)}


def rank_history(snap: Dict, weeks: int = 10) -> Dict[str, List[Optional[int]]]:
    """Each sector's rank by its trailing 21-session move at the end of each of the last `weeks` weeks (oldest first)."""
    out = {k: [] for k in snap["groups"]}
    for w in range(weeks, -1, -1):
        rk = ranks({k: _series_ret(snap["index"][k], 21, 5 * w) for k in snap["groups"]})
        for k in out:
            out[k].append(rk.get(k))
    return out


def horizon(snap: Dict, rng: str = "today") -> Dict:
    if rng not in RANGES:
        raise ValueError("range must be today, w1, m1 or m3")
    names = [k for k in snap["groups"] if len(snap["groups"][k]) >= 3]
    now = {k: sector_move(snap, k, rng) for k in names}
    before = {k: sector_move(snap, k, rng, 1 if rng == "today" else 5) for k in names}
    rk, rk0 = ranks(now), ranks(before)
    hist = rank_history({**snap, "groups": {k: snap["groups"][k] for k in names}})
    nm = nifty_move(snap, rng)
    rows = []
    for k in names:
        mem = [snap["stocks"][s] for s in snap["groups"][k]]
        above = [m["above50"] for m in mem if m["above50"] is not None]
        rows.append({"name": k, "move": now[k], "vs_nifty": now[k] - nm if now[k] is not None and nm is not None else None,
                     "rank": rk.get(k), "rank_before": rk0.get(k), "members": len(mem),
                     "turnover": sum(m["turnover"] or 0 for m in mem),
                     "above50": sum(above) / len(above) if above else None,
                     "live": sum(1 for m in mem if m["live"]), "rank_hist": hist[k]})
    rows.sort(key=lambda r: (r["rank"] is None, r["rank"] or 0))
    beat = [r for r in rows if r["vs_nifty"] is not None and r["vs_nifty"] > 0]
    return {"range": rng, "label": LABELS[rng], "nifty": {"move": nm, "last": snap["nifty_last"], "as_of": snap["nifty_as_of"],
                                                           "basis": snap["nifty_basis"]},
            "session": snap["session"].isoformat() if snap["session"] else None,
            "sectors": rows, "beating": len(beat), "count": len(rows), "as_of": snap["as_of"], "quotes_at": snap["quotes_at"],
            "basis": "live quotes where newer than the last close" if rng == "today" else "closed daily bars",
            "climbers": sorted([{"name": r["name"], "from": r["rank_before"], "to": r["rank"]} for r in rows
                                if r["rank"] and r["rank_before"] and r["rank"] != r["rank_before"]],
                               key=lambda x: x["to"] - x["from"])[:6]}


def _row(st: Dict) -> Dict:
    keys = ("symbol", "price", "today", "w1", "m1", "m3", "above50", "near_high", "from_high", "vol_ratio", "rank",
            "turnover", "live", "dma50", "high52")
    return {k: st.get(k) for k in keys}


def _rebased(line: List[Optional[float]], n: int) -> List[Optional[float]]:
    seg = line[-n:]
    base = next((x for x in seg if x), None)
    return [x / base * 100 if x and base else None for x in seg]


def find_sector(snap: Dict, name: str) -> str:
    match = next((k for k in snap["groups"] if k.lower() == (name or "").strip().lower()), None)
    if not match:
        raise ValueError("Unknown sector")
    return match


def detail(snap: Dict, name: str) -> Dict:
    name = find_sector(snap, name)
    mem = [snap["stocks"][s] for s in snap["groups"][name]]
    rows = sorted((_row(m) for m in mem), key=lambda r: (r["rank"] is None, r["rank"] or 0))
    by_w1 = sorted((r for r in rows if r["w1"] is not None), key=lambda r: -r["w1"])
    n = len(mem)
    count = lambda key: sum(1 for m in mem if m.get(key))
    moves = {rng: {"sector": sector_move(snap, name, rng), "nifty": nifty_move(snap, rng)} for rng in RANGES}
    for v in moves.values():
        v["gap"] = v["sector"] - v["nifty"] if v["sector"] is not None and v["nifty"] is not None else None
    span = 60
    hist = rank_history({**snap, "groups": {k: v for k, v in snap["groups"].items() if len(v) >= 3}})
    return {"name": name, "members": n, "moves": moves, "rank_hist": hist.get(name, []),
            "breadth": {"above50": count("above50"), "above50_wk": count("above50_wk"),
                        "rose_week": sum(1 for m in mem if (m["w1"] or 0) > 0), "near_high": count("near_high"),
                        "busy": sum(1 for m in mem if (m["vol_ratio"] or 0) > 1.5), "n": n},
            "movers": by_w1[:6], "laggards": by_w1[::-1][:4], "stocks": rows,
            "chart": {"dates": [d.isoformat() for d in snap["dates"][-span:]], "sector": _rebased(snap["index"][name], span),
                      "nifty": _rebased(snap["nifty"], span)},
            "as_of": snap["as_of"]}


def stock(snap: Dict, symbol: str) -> Dict:
    st = snap["stocks"].get(symbol)
    if not st:
        raise ValueError(f"{symbol} has no sector or daily history in the top-2,000 universe")
    name = st["sector"]
    against = []
    for rng in RANGES:
        a, b = st[rng], sector_move(snap, name, rng)
        against.append({"range": rng, "label": LABELS[rng], "stock": a, "sector": b, "nifty": nifty_move(snap, rng),
                        "gap": a - b if a is not None and b is not None else None})
    ws = sorted((snap["stocks"][s] for s in snap["groups"][name] if snap["stocks"][s]["w1"] is not None), key=lambda m: -m["w1"])
    pos = next((i + 1 for i, m in enumerate(ws) if m["symbol"] == symbol), None)
    peers = sorted((_row(snap["stocks"][s]) for s in snap["groups"][name] if s != symbol),
                   key=lambda r: (r["rank"] is None, r["rank"] or 0))[:12]
    cal = snap["closes"].get(symbol, {})
    span = 63
    dates = snap["dates"][-span:]
    line = [cal.get(d) for d in dates]
    return {"symbol": symbol, "sector": name, "row": _row(st), "against": against,
            "rank": {"pos": pos, "of": len(ws)}, "peers": peers,
            "lines": {"dates": [d.isoformat() for d in dates], "stock": _rebased(line, span),
                      "sector": _rebased(snap["index"][name], span), "nifty": _rebased(snap["nifty"], span)},
            "volume": {"ratio": st["vol_ratio"]}, "as_of": st["as_of"]}
