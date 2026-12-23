"""Smart-money structure read of one chart (Desk panel "Smart-Money Structure"). Closed archived bars only.

  swings        fractal pivots: a high above the k bars on each side (lows mirrored). A pivot is only known k bars
                later, so every swing carries `confirmed` (the bar at which it could first be used).
  labels        each swing high HH / LH and each swing low HL / LL against the previous one of its kind
  BOS / CHoCH   a close through the last confirmed, unbroken swing high (low). With the running trend it is a break
                of structure (BOS); against it a change of character (CHoCH), which flips the trend
  order blocks  for every break, the last opposite-colour candle before it (where the move started); "tested" once
                price trades back into it, "broken" once a close goes through its far side
  fair-value    three-candle imbalance: bar i's low above bar i-2's high (bullish) or its high below bar i-2's low
  gaps          (bearish), at least 0.1 ATR wide; "filled" once price trades through the whole gap
  liquidity     previous session high / low / close, central pivot range, previous week high / low, and (intraday)
                today's 15-minute opening range. A sweep is a bar that trades through a level and closes back inside
  zones         swing prices within half an ATR of each other clustered into support / resistance, scored by
                touches and recency
  regime        today's ATR% as a percentile of the last 250 bars; trend from the close vs EMA 50 / 200 and the
                EMA 50 slope over 10 bars

Ideas from market-lab (MIT, (c) 2026 Market Lab contributors; see docs/MARKET_LAB_PORT.md), rewritten for ZILLERS'
archived bars. Descriptive only: not a signal and not investment advice.
"""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence

from .indicators import ema
from .market import IST

Bar = dict
DRAW = 160            # bars returned for the panel's chart


def atr(bars: Sequence[Bar], n: int = 14) -> List[Optional[float]]:
    """Wilder ATR; None until n bars exist."""
    out: List[Optional[float]] = [None] * len(bars)
    prev, total = None, 0.0
    for i, b in enumerate(bars):
        tr = b["h"] - b["l"] if i == 0 else max(b["h"] - b["l"], abs(b["h"] - bars[i - 1]["c"]), abs(b["l"] - bars[i - 1]["c"]))
        if i < n:
            total += tr
            if i == n - 1:
                prev = total / n
                out[i] = prev
        else:
            prev = (prev * (n - 1) + tr) / n
            out[i] = prev
    return out


def _day(t: float):
    return datetime.fromtimestamp(t, IST).date()


# ----------------------------------------------------------------------------------------------- swings and labels
def swings(bars: Sequence[Bar], k: int = 3) -> List[Dict]:
    out = []
    for i in range(k, len(bars) - k):
        h, l = bars[i]["h"], bars[i]["l"]
        left, right = bars[i - k:i], bars[i + 1:i + k + 1]
        if h > max(b["h"] for b in left) and h >= max(b["h"] for b in right):
            out.append({"i": i, "t": bars[i]["t"], "price": h, "kind": "high", "confirmed": i + k})
        if l < min(b["l"] for b in left) and l <= min(b["l"] for b in right):
            out.append({"i": i, "t": bars[i]["t"], "price": l, "kind": "low", "confirmed": i + k})
    return label(out)


def label(points: List[Dict]) -> List[Dict]:
    last = {"high": None, "low": None}
    for p in points:
        prev = last[p["kind"]]
        if prev is None:
            p["label"] = "H" if p["kind"] == "high" else "L"
        elif p["kind"] == "high":
            p["label"] = "HH" if p["price"] > prev else "LH"
        else:
            p["label"] = "HL" if p["price"] > prev else "LL"
        last[p["kind"]] = p["price"]
    return points


# ------------------------------------------------------------------------------------------------ BOS and CHoCH
def breaks(bars: Sequence[Bar], points: List[Dict]) -> List[Dict]:
    """Walk the closes: each confirmed swing level can be broken once."""
    by_confirm: Dict[int, List[Dict]] = {}
    for p in points:
        by_confirm.setdefault(p["confirmed"], []).append(p)
    hi = lo = None
    trend, out = 0, []
    for i, b in enumerate(bars):
        for p in by_confirm.get(i, ()):
            if p["kind"] == "high":
                hi = p
            else:
                lo = p
        if hi is not None and b["c"] > hi["price"] and i > hi["i"]:
            out.append({"i": i, "t": b["t"], "kind": "BOS" if trend >= 0 else "CHoCH", "dir": 1, "level": hi["price"],
                        "from": hi["i"], "from_t": hi["t"]})
            trend, hi = 1, None
        elif lo is not None and b["c"] < lo["price"] and i > lo["i"]:
            out.append({"i": i, "t": b["t"], "kind": "BOS" if trend <= 0 else "CHoCH", "dir": -1, "level": lo["price"],
                        "from": lo["i"], "from_t": lo["t"]})
            trend, lo = -1, None
    return out


# ---------------------------------------------------------------------------------- order blocks and fair-value gaps
def order_blocks(bars: Sequence[Bar], events: List[Dict], look: int = 20) -> List[Dict]:
    out = []
    for e in events:
        i, d = e["i"], e["dir"]
        j = next((j for j in range(i - 1, max(i - look, 0) - 1, -1)
                  if (bars[j]["c"] < bars[j]["o"] if d > 0 else bars[j]["c"] > bars[j]["o"])), None)
        if j is None:
            continue
        top, bottom = bars[j]["h"], bars[j]["l"]
        status, touched = "fresh", None
        for m in range(i + 1, len(bars)):
            b = bars[m]
            if (d > 0 and b["c"] < bottom) or (d < 0 and b["c"] > top):
                status, touched = "broken", touched or b["t"]
                break
            if touched is None and ((d > 0 and b["l"] <= top) or (d < 0 and b["h"] >= bottom)):
                status, touched = "tested", b["t"]
        out.append({"i": j, "t": bars[j]["t"], "dir": d, "top": top, "bottom": bottom, "status": status,
                    "touched": touched, "event": e["kind"]})
    return out


def fair_value_gaps(bars: Sequence[Bar], atrs: Sequence[Optional[float]], min_atr: float = 0.1) -> List[Dict]:
    out = []
    for i in range(2, len(bars)):
        a = atrs[i] or 0.0
        if bars[i]["l"] > bars[i - 2]["h"] and bars[i]["l"] - bars[i - 2]["h"] >= min_atr * a:
            gap = {"i": i - 1, "t": bars[i - 1]["t"], "dir": 1, "bottom": bars[i - 2]["h"], "top": bars[i]["l"]}
        elif bars[i]["h"] < bars[i - 2]["l"] and bars[i - 2]["l"] - bars[i]["h"] >= min_atr * a:
            gap = {"i": i - 1, "t": bars[i - 1]["t"], "dir": -1, "bottom": bars[i]["h"], "top": bars[i - 2]["l"]}
        else:
            continue
        gap["status"], gap["filled"] = "open", None
        for m in range(i + 1, len(bars)):
            b = bars[m]
            inside = b["l"] <= gap["top"] if gap["dir"] > 0 else b["h"] >= gap["bottom"]
            through = b["l"] <= gap["bottom"] if gap["dir"] > 0 else b["h"] >= gap["top"]
            if through:
                gap["status"], gap["filled"] = "filled", b["t"]
                break
            if inside:
                gap["status"] = "partial"
        out.append(gap)
    return out


# ------------------------------------------------------------------------------------------- liquidity and sweeps
def levels(bars: Sequence[Bar], intraday: bool) -> Dict[str, float]:
    """Previous session H/L/C, its CPR, previous week H/L and (intraday) today's 15-minute opening range."""
    if not bars:
        return {}
    days: Dict = {}
    for b in bars:
        days.setdefault(_day(b["t"]), []).append(b)
    order = sorted(days)
    today = order[-1]
    out: Dict[str, float] = {}
    if len(order) > 1:
        prev = days[order[-2]]
        h, l, c = max(b["h"] for b in prev), min(b["l"] for b in prev), prev[-1]["c"]
        pivot, bc = (h + l + c) / 3, (h + l) / 2
        out.update(PDH=h, PDL=l, PDC=c, CPR_P=pivot, CPR_TC=max(bc, 2 * pivot - bc), CPR_BC=min(bc, 2 * pivot - bc))
    monday = today - timedelta(days=today.weekday())
    last_week = [b for d in order if monday - timedelta(days=7) <= d < monday for b in days[d]]
    if last_week:
        out.update(PWH=max(b["h"] for b in last_week), PWL=min(b["l"] for b in last_week))
    if intraday:
        start = days[today][0]["t"]
        first = [b for b in days[today] if b["t"] < start + 15 * 60]
        if first:
            out.update(ORH=max(b["h"] for b in first), ORL=min(b["l"] for b in first))
    return out


def sweeps(bars: Sequence[Bar], lv: Dict[str, float], intraday: bool, recent: int = 10) -> List[Dict]:
    """Bars of the latest session (intraday) or the last `recent` bars (daily) that trade through a liquidity level
    and close back on the other side: above-levels swept = buy-side liquidity taken (bearish read), and the mirror."""
    if not bars:
        return []
    if intraday:
        today = _day(bars[-1]["t"])
        span = [i for i, b in enumerate(bars) if _day(b["t"]) == today]
    else:
        span = list(range(max(1, len(bars) - recent), len(bars)))
    out = []
    for i in span:
        b = bars[i]
        if intraday:
            keys = {k: v for k, v in lv.items() if k in ("PDH", "PDL", "PWH", "PWL")}
            if "ORH" in lv and b["t"] >= bars[span[0]]["t"] + 15 * 60:
                keys.update(ORH=lv["ORH"], ORL=lv["ORL"])
        else:
            p = bars[i - 1]
            keys = {"PDH": p["h"], "PDL": p["l"]}
        for name, level in keys.items():
            if b["h"] > level > b["c"] and b["o"] < level:
                out.append({"i": i, "t": b["t"], "level": name, "price": level, "dir": -1, "kind": "buy-side sweep"})
            elif b["l"] < level < b["c"] and b["o"] > level:
                out.append({"i": i, "t": b["t"], "level": name, "price": level, "dir": 1, "kind": "sell-side sweep"})
    return out


# --------------------------------------------------------------------------------------------- zones and regime
def zones(points: List[Dict], width: float, close: float, top: int = 6) -> List[Dict]:
    if not points or not width:
        return []
    n = max(p["i"] for p in points) or 1
    out: List[Dict] = []
    for p in sorted(points, key=lambda p: p["price"]):
        if out and p["price"] - out[-1]["hi"] <= 0.5 * width:
            z = out[-1]
            z["hi"], z["touches"], z["last"] = p["price"], z["touches"] + 1, max(z["last"], p["i"])
            z["prices"].append(p["price"])
        else:
            out.append({"lo": p["price"], "hi": p["price"], "touches": 1, "last": p["i"], "prices": [p["price"]]})
    for z in out:
        z["mid"] = sum(z["prices"]) / len(z["prices"])
        z["score"] = round(z["touches"] + 2 * z["last"] / n, 2)
        z["kind"] = "support" if z["mid"] < close else "resistance"
        del z["prices"]
    return sorted(out, key=lambda z: -z["score"])[:top]


def regime(bars: Sequence[Bar], atrs: Sequence[Optional[float]]) -> Dict:
    c = [b["c"] for b in bars]
    pct = [a / b["c"] for a, b in zip(atrs, bars) if a]
    out: Dict = {"atr": atrs[-1] if atrs else None}
    if len(pct) >= 30:
        hist = pct[-250:]
        out["atr_pct"] = pct[-1] * 100
        out["percentile"] = 100 * sum(x <= pct[-1] for x in hist) / len(hist)
        out["volatility"] = "high" if out["percentile"] >= 80 else "low" if out["percentile"] <= 20 else "normal"
    e50, e200 = ema(c, 50), ema(c, 200)
    if e50[-1] is not None:
        slope = (e50[-1] / e50[-11] - 1) * 100 if len(c) > 60 and e50[-11] else None
        above50 = c[-1] > e50[-1]
        above200 = e200[-1] is None or c[-1] > e200[-1]
        out.update(ema50=e50[-1], ema200=e200[-1], slope50=slope)
        if above50 and above200 and (slope or 0) > 0:
            out["trend"] = "uptrend"
        elif not above50 and not above200 and (slope or 0) < 0:
            out["trend"] = "downtrend"
        else:
            out["trend"] = "range"
    return out


# ----------------------------------------------------------------------------------------------------------- read
def read(bars: Sequence[Bar], interval_minutes: int) -> Dict:
    """Everything the panel shows. Objects older than the drawn window are kept only while still live."""
    bars = list(bars)
    if len(bars) < 30:
        raise ValueError("Needs at least 30 closed bars for a structure read")
    intraday = interval_minutes < 1440
    k = 2 if interval_minutes <= 5 else 3
    atrs = atr(bars)
    pts = swings(bars, k)
    events = breaks(bars, pts)
    obs = order_blocks(bars, events)
    gaps = fair_value_gaps(bars, atrs)
    lv = levels(bars, intraday)
    sw = sweeps(bars, lv, intraday)
    last = bars[-1]
    width = atrs[-1] or (last["h"] - last["l"])
    zs = zones([p for p in pts if p["i"] >= len(bars) - 250], width, last["c"])
    reg = regime(bars, atrs)
    start = max(0, len(bars) - DRAW)
    t0 = bars[start]["t"]
    trend = events[-1]["dir"] if events else 0
    live_obs = [o for o in obs if o["status"] != "broken" or o["t"] >= t0][-8:]
    live_gaps = [g for g in gaps if g["status"] != "filled" or g["t"] >= t0][-8:]
    timeline = sorted([{"t": e["t"], "what": f"{e['kind']} {'up' if e['dir'] > 0 else 'down'}", "price": e["level"], "dir": e["dir"]}
                       for e in events[-12:]] +
                      [{"t": s["t"], "what": f"{s['kind']} of {s['level']}", "price": s["price"], "dir": s["dir"]} for s in sw[-8:]] +
                      [{"t": o["touched"], "what": f"{'bullish' if o['dir'] > 0 else 'bearish'} order block {o['status']}",
                        "price": o["top"] if o["dir"] > 0 else o["bottom"], "dir": o["dir"]} for o in live_obs if o["touched"]],
                      key=lambda x: x["t"])[-16:]
    return {"bars": [{k2: b[k2] for k2 in ("t", "o", "h", "l", "c", "v")} for b in bars[start:]],
            "swings": [p for p in pts if p["i"] >= start], "events": [e for e in events if e["i"] >= start],
            "order_blocks": live_obs, "fvgs": live_gaps, "levels": lv, "sweeps": [s for s in sw if s["i"] >= start],
            "zones": zs, "regime": reg, "structure": "bullish" if trend > 0 else "bearish" if trend < 0 else "undecided",
            "last_break": events[-1] if events else None, "timeline": timeline[::-1], "pivot_k": k,
            "summary": summary(last["c"], events, live_obs, live_gaps, lv, reg)}


def ordinal(x: float) -> str:
    n = int(round(x))
    return f"{n}{'th' if 10 <= n % 100 <= 20 else {1: 'st', 2: 'nd', 3: 'rd'}.get(n % 10, 'th')}"


def summary(close: float, events, obs, gaps, lv, reg) -> List[str]:
    out = []
    if events:
        e = events[-1]
        out.append(f"Last structure event: {e['kind']} {'up' if e['dir'] > 0 else 'down'} through {e['level']:,.2f}.")
    if reg.get("trend"):
        out.append(f"Trend: {reg['trend']} (close vs EMA 50 / 200)." + (f" Volatility {reg['volatility']} "
                   f"(ATR at the {ordinal(reg['percentile'])} percentile of the last 250 bars)." if reg.get("volatility") else ""))
    fresh_bull = [o for o in obs if o["dir"] > 0 and o["status"] != "broken" and o["top"] < close]
    fresh_bear = [o for o in obs if o["dir"] < 0 and o["status"] != "broken" and o["bottom"] > close]
    if fresh_bull:
        o = max(fresh_bull, key=lambda o: o["top"])
        out.append(f"Nearest bullish order block below: {o['bottom']:,.2f}–{o['top']:,.2f} ({o['status']}).")
    if fresh_bear:
        o = min(fresh_bear, key=lambda o: o["bottom"])
        out.append(f"Nearest bearish order block above: {o['bottom']:,.2f}–{o['top']:,.2f} ({o['status']}).")
    open_gaps = [g for g in gaps if g["status"] != "filled"]
    if open_gaps:
        out.append(f"{len(open_gaps)} unfilled fair-value gap{'s' if len(open_gaps) > 1 else ''} on the chart.")
    if "PDH" in lv:
        where = "above" if close > lv["PDH"] else "below" if close < lv["PDL"] else "inside"
        out.append(f"Close is {where} the previous session's range ({lv['PDL']:,.2f}–{lv['PDH']:,.2f}).")
    return out
