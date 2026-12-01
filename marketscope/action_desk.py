"""Action Desk for NSE equities: rule models, portfolio manager, paper book,
scoreboard with permutation tests, risk panel and a universe scanner.

Adapted from the ZILLERS decision architecture (docs/ALGORITHMS_AND_DECISION_ARCHITECTURE.md
in the crypto project) to NSE cash equities:

* Spot, long-only, no leverage.
* No lookahead: a decision on bar t uses data up to and including t's close and
  fills at bar t+1's open. A still-forming bar is shown but never used.
* Real data only: candles come from Yahoo Finance chart history. If a fetch fails
  or history is too short, the result is ``INSUFFICIENT_DATA``, never invented.
* Statistical honesty: permutation p-values with Bonferroni correction.

Pure standard library.
"""
from __future__ import annotations

import json
import math

import native
import operator
import random
import threading
import time
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

IST = timezone(timedelta(hours=5, minutes=30))
USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36"

# interval -> (yahoo interval, yahoo range, NSE bars per year)
INTERVALS: Dict[str, tuple] = {
    "1h": ("60m", "730d", 252 * 7),
    "1d": ("1d", "5y", 252),
    "1wk": ("1wk", "10y", 52),
}
DEFAULT_FEE = 0.001  # per side, an approximation of NSE delivery costs
MIN_BARS = 60
FORWARD_BARS = 5
PERMUTATIONS = 1000
SCOREBOARD_BARS = 1250  # most recent bars scored; keeps the permutation test fast
ALPHA = 0.05

Candle = Dict[str, float]


class InsufficientData(Exception):
    """Raised when there is not enough real history to compute a result."""


# ---------------------------------------------------------------------------
# Data
# ---------------------------------------------------------------------------
_cache: Dict[str, tuple] = {}
_cache_lock = threading.Lock()


def _yahoo_ticker(symbol: str) -> str:
    symbol = symbol.strip().upper()
    if symbol.startswith("^") or "." in symbol:
        return symbol
    return f"{symbol}.NS"


def _bar_closed(ts: float, interval: str, now: float) -> bool:
    """True when the bar that opened at ``ts`` has finished (NSE closes 15:30 IST)."""
    start = datetime.fromtimestamp(ts, IST)
    if interval == "1h":
        session_close = start.replace(hour=15, minute=30, second=0, microsecond=0)
        return now >= min(ts + 3600, session_close.timestamp())
    if interval == "1wk":
        week_end = (start + timedelta(days=4 - start.weekday())).replace(hour=15, minute=30, second=0, microsecond=0)
        return now >= week_end.timestamp()
    session_close = start.replace(hour=15, minute=30, second=0, microsecond=0)
    return now >= session_close.timestamp()


def parse_yahoo_chart(raw: Dict[str, Any], interval: str, now: Optional[float] = None) -> List[Candle]:
    now = time.time() if now is None else now
    result = (raw.get("chart") or {}).get("result") or []
    if not result:
        return []
    obj = result[0]
    stamps = obj.get("timestamp") or []
    quote = ((obj.get("indicators") or {}).get("quote") or [{}])[0]
    out: List[Candle] = []
    for i, t in enumerate(stamps):
        try:
            o, h, l, c = (quote[k][i] for k in ("open", "high", "low", "close"))
            v = (quote.get("volume") or [0] * len(stamps))[i] or 0
        except (KeyError, IndexError, TypeError):
            continue
        if None in (o, h, l, c) or min(o, h, l, c) <= 0 or h < max(o, c, l) or l > min(o, c, h):
            continue
        out.append({"t": int(t), "o": float(o), "h": float(h), "l": float(l), "c": float(c), "v": float(v),
                    "closed": _bar_closed(t, interval, now)})
    dedup: Dict[int, Candle] = {}
    for c in out:
        dedup[c["t"]] = c
    return [dedup[k] for k in sorted(dedup)]


def fetch_candles(symbol: str, interval: str = "1d", ttl: float = 600.0,
                  opener: Optional[Callable[[str], Dict[str, Any]]] = None) -> List[Candle]:
    if interval not in INTERVALS:
        raise ValueError(f"Unsupported interval {interval}")
    key = f"{symbol.upper()}|{interval}"
    now = time.time()
    with _cache_lock:
        hit = _cache.get(key)
        if hit and now - hit[0] < ttl:
            return hit[1]
    yi, yr, _ = INTERVALS[interval]
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{urllib.parse.quote(_yahoo_ticker(symbol))}"
           f"?interval={yi}&range={yr}")
    if opener is None:
        def opener(u: str) -> Dict[str, Any]:
            req = urllib.request.Request(u, headers={"User-Agent": USER_AGENT})
            with urllib.request.urlopen(req, timeout=8.0) as resp:
                return json.loads(resp.read().decode("utf-8"))
    last_error: Optional[Exception] = None
    for delay in (0, 0.6, 1.5):
        if delay:
            time.sleep(delay)
        try:
            candles = parse_yahoo_chart(opener(url), interval)
            with _cache_lock:
                _cache[key] = (time.time(), candles)
            return candles
        except Exception as exc:  # network/JSON failures are reported, never filled in
            last_error = exc
    raise InsufficientData(f"Could not load {symbol} {interval} history: {last_error}")


# ---------------------------------------------------------------------------
# Indicators (index-aligned lists; None until enough history)
# ---------------------------------------------------------------------------
def sma(values: Sequence[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    s = 0.0
    for i, v in enumerate(values):
        s += v
        if i >= n:
            s -= values[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(values: Sequence[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    k = 2 / (n + 1)
    prev: Optional[float] = None
    for i, v in enumerate(values):
        if v is None:
            continue
        if prev is None:
            if i >= n - 1 and all(x is not None for x in values[i - n + 1:i + 1]):
                prev = sum(values[i - n + 1:i + 1]) / n
                out[i] = prev
            continue
        prev = k * v + (1 - k) * prev
        out[i] = prev
    return out


def stdev(values: Sequence[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    for i in range(n - 1, len(values)):
        w = values[i - n + 1:i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((x - m) ** 2 for x in w) / n)
    return out


def rsi(closes: Sequence[float], n: int = 14) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(closes)
    if len(closes) <= n:
        return out
    gains = losses = 0.0
    for i in range(1, n + 1):
        d = closes[i] - closes[i - 1]
        gains += max(d, 0)
        losses += max(-d, 0)
    ag, al = gains / n, losses / n
    out[n] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    for i in range(n + 1, len(closes)):
        d = closes[i] - closes[i - 1]
        ag = (ag * (n - 1) + max(d, 0)) / n
        al = (al * (n - 1) + max(-d, 0)) / n
        out[i] = 100.0 if al == 0 else 100 - 100 / (1 + ag / al)
    return out


def true_range(c: Sequence[Candle]) -> List[float]:
    return [c[0]["h"] - c[0]["l"]] + [max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]),
                                         abs(c[i]["l"] - c[i - 1]["c"])) for i in range(1, len(c))]


def atr(c: Sequence[Candle], n: int = 14, wilder: bool = False) -> List[Optional[float]]:
    tr = true_range(c)
    if not wilder:
        return sma(tr, n)
    out: List[Optional[float]] = [None] * len(tr)
    if len(tr) < n:
        return out
    prev = sum(tr[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(tr)):
        prev = (prev * (n - 1) + tr[i]) / n
        out[i] = prev
    return out


def macd(closes: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    ef, es = ema(closes, fast), ema(closes, slow)
    line = [None if a is None or b is None else a - b for a, b in zip(ef, es)]
    first = next((i for i, v in enumerate(line) if v is not None), None)
    sig: List[Optional[float]] = [None] * len(line)
    if first is not None:
        tail = ema([v for v in line[first:]], signal)
        sig[first:] = tail
    hist = [None if a is None or b is None else a - b for a, b in zip(line, sig)]
    return line, sig, hist


def log_returns(closes: Sequence[float]) -> List[float]:
    return [math.log(closes[i] / closes[i - 1]) for i in range(1, len(closes))]


# ---------------------------------------------------------------------------
# Rule models (each votes +1 / 0 / -1) and portfolio manager
# ---------------------------------------------------------------------------
MODELS = [
    {"key": "trend", "name": "Trend", "weight": 1.2, "rule": "+1 if SMA10 > SMA30, else -1"},
    {"key": "momentum", "name": "Momentum", "weight": 1.0, "rule": "+1 if 20-bar return > +3%, -1 if < -3%, else 0"},
    {"key": "volume", "name": "Volume", "weight": 0.8, "rule": "Volume > 1.4x 20-bar average: +1 on a green bar, -1 on red"},
    {"key": "drawdown", "name": "Drawdown", "weight": 0.6, "rule": "-1 if drawdown < -25%; +1 in the -25%..-5% dip zone"},
]
MAX_SCORE = sum(m["weight"] for m in MODELS)  # 3.6
BUY_AT = 1.2
SELL_AT = -1.2


def model_votes(c: Sequence[Candle]) -> Dict[str, List[Optional[int]]]:
    closes = [x["c"] for x in c]
    vols = [x["v"] for x in c]
    s10, s30 = sma(closes, 10), sma(closes, 30)
    n = len(c)
    trend: List[Optional[int]] = [None] * n
    mom: List[Optional[int]] = [None] * n
    vol: List[Optional[int]] = [None] * n
    dd: List[Optional[int]] = [None] * n
    peak = 0.0
    for i in range(n):
        peak = max(peak, closes[i])
        if s10[i] is not None and s30[i] is not None:
            trend[i] = 1 if s10[i] > s30[i] else -1
        if i >= 20:
            r = closes[i] / closes[i - 20] - 1
            mom[i] = 1 if r > 0.03 else -1 if r < -0.03 else 0
            avg = sum(vols[i - 20:i]) / 20
            if avg > 0:
                ratio = vols[i] / avg
                vol[i] = (1 if c[i]["c"] >= c[i]["o"] else -1) if ratio > 1.4 else 0
            else:
                vol[i] = 0
        d = closes[i] / peak - 1
        dd[i] = -1 if d < -0.25 else 1 if d <= -0.05 else 0
    return {"trend": trend, "momentum": mom, "volume": vol, "drawdown": dd}


def pm_scores(votes: Dict[str, List[Optional[int]]]) -> List[Optional[float]]:
    n = len(votes["trend"])
    out: List[Optional[float]] = [None] * n
    for i in range(n):
        vs = [votes[m["key"]][i] for m in MODELS]
        if any(v is None for v in vs):
            continue
        out[i] = round(sum(m["weight"] * v for m, v in zip(MODELS, vs)), 4)
    return out


def pm_vote(score: Optional[float]) -> Optional[int]:
    if score is None:
        return None
    return 1 if score >= BUY_AT else -1 if score <= SELL_AT else 0


# ---------------------------------------------------------------------------
# Paper book: decision at close t, fill at open t+1, fee per side.
# ---------------------------------------------------------------------------
def paper_book(c: Sequence[Candle], scores: Sequence[Optional[float]], fee: float = DEFAULT_FEE) -> Dict[str, Any]:
    n = len(c)
    equity = [1.0] * n
    cash, shares, long = 1.0, 0.0, False
    trades: List[Dict[str, Any]] = []
    entry: Optional[Dict[str, Any]] = None
    pending: Optional[str] = None
    for i in range(n):
        if pending == "BUY" and not long:
            px = c[i]["o"]
            shares, cash, long = cash * (1 - fee) / px, 0.0, True
            entry = {"entry_t": c[i]["t"], "entry_px": px}
        elif pending == "SELL" and long:
            px = c[i]["o"]
            cash, shares, long = shares * px * (1 - fee), 0.0, False
            gross = px / entry["entry_px"] - 1
            trades.append({**entry, "exit_t": c[i]["t"], "exit_px": px, "gross": gross,
                           "net": (1 + gross) * (1 - fee) ** 2 - 1, "open": False})
            entry = None
        pending = None
        equity[i] = shares * c[i]["c"] if long else cash
        s = scores[i]
        if s is not None and i + 1 < n:
            if s >= BUY_AT and not long:
                pending = "BUY"
            elif s <= SELL_AT and long:
                pending = "SELL"
    if long and entry:
        px = c[-1]["c"]
        gross = px / entry["entry_px"] - 1
        trades.append({**entry, "exit_t": None, "exit_px": px, "gross": gross,
                       "net": (1 + gross) * (1 - fee) ** 2 - 1, "open": True})
    return {"equity": equity, "trades": trades, "long": long, "pending": pending}


# ---------------------------------------------------------------------------
# Statistics
# ---------------------------------------------------------------------------
def max_drawdown(curve: Sequence[float]) -> float:
    peak, mdd = curve[0] if curve else 1.0, 0.0
    for v in curve:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return mdd


def sharpe(rets: Sequence[float], bars_per_year: float) -> Optional[float]:
    if len(rets) < 2:
        return None
    m = sum(rets) / len(rets)
    sd = math.sqrt(sum((r - m) ** 2 for r in rets) / (len(rets) - 1))
    return None if sd == 0 else m / sd * math.sqrt(bars_per_year)


def curve_returns(curve: Sequence[float]) -> List[float]:
    return [curve[i] / curve[i - 1] - 1 for i in range(1, len(curve)) if curve[i - 1] > 0]


def permutation_p(votes: Sequence[int], fwd: Sequence[float], trials: int = PERMUTATIONS, seed: int = 7) -> Optional[float]:
    """Keep the vote counts, shuffle them against the real forward returns."""
    active = [v for v in votes if v != 0]
    if not active:
        return None
    real_sum = sum(v * f for v, f in zip(votes, fwd))
    beat = native.perm_edge([float(v) for v in votes], list(fwd), trials, seed, real_sum)
    return (beat + 1) / (trials + 1)


def scoreboard(c: Sequence[Candle], votes: Dict[str, List[Optional[int]]], scores: Sequence[Optional[float]],
               horizon: int = FORWARD_BARS) -> Dict[str, Any]:
    closes = [x["c"] for x in c]
    rows = []
    series = dict(votes)
    series["pm"] = [pm_vote(s) for s in scores]
    tests = [m["key"] for m in MODELS] + ["pm"]
    threshold = ALPHA / len(tests)
    start = max(0, len(c) - horizon - SCOREBOARD_BARS)
    for key in tests:
        idx = [i for i in range(start, len(c) - horizon) if series[key][i] is not None]
        v = [series[key][i] for i in idx]
        f = [closes[i + horizon] / closes[i] - 1 for i in idx]
        active = [(a, b) for a, b in zip(v, f) if a != 0]
        hits = sum(1 for a, b in active if (a > 0 and b > 0) or (a < 0 and b < 0))
        edge = sum(a * b for a, b in active) / len(active) if active else None
        p = permutation_p(v, f) if active else None
        meta = next((m for m in MODELS if m["key"] == key), {"name": "Portfolio manager", "weight": None,
                                                             "rule": f"BUY zone score >= {BUY_AT}, SELL zone <= {SELL_AT}"})
        rows.append({"key": key, "name": meta["name"], "weight": meta["weight"], "rule": meta["rule"],
                     "votes": len(active), "hit_rate": hits / len(active) if active else None,
                     "mean_edge": edge, "p_value": p,
                     "significant": bool(p is not None and p < threshold)})
    return {"horizon_bars": horizon, "bonferroni_threshold": threshold, "trials": PERMUTATIONS, "rows": rows,
            "from": c[start]["t"] if c else None, "bars_scored": max(0, len(c) - horizon - start)}


# ---------------------------------------------------------------------------
# Public entry points
# ---------------------------------------------------------------------------
def _closed(c: Sequence[Candle]) -> List[Candle]:
    return [x for x in c if x.get("closed", True)]


def analyze(candles: Sequence[Candle], interval: str = "1d", fee: float = DEFAULT_FEE,
            with_scoreboard: bool = True) -> Dict[str, Any]:
    bpy = INTERVALS.get(interval, INTERVALS["1d"])[2]
    forming = candles[-1] if candles and not candles[-1].get("closed", True) else None
    c = _closed(candles)
    if len(c) < MIN_BARS:
        raise InsufficientData(f"Need at least {MIN_BARS} closed bars, have {len(c)}")
    closes = [x["c"] for x in c]
    votes = model_votes(c)
    scores = pm_scores(votes)
    book = paper_book(c, scores, fee)
    i = len(c) - 1
    score = scores[i]
    if score is None:
        raise InsufficientData("Not enough history for all four models")
    long = book["long"]
    action = "BUY" if score >= BUY_AT and not long else "SELL" if score <= SELL_AT and long else "HOLD"
    stance = "LONG" if long else "FLAT"

    s10, s30, s50, s200 = sma(closes, 10), sma(closes, 30), sma(closes, 50), sma(closes, 200)
    r14 = rsi(closes)
    a14 = atr(c, 14)
    _, _, hist = macd(closes)
    sd20, m20 = stdev(closes, 20), sma(closes, 20)
    lr = log_returns(closes)
    vol20 = (math.sqrt(sum((x - sum(lr[-20:]) / 20) ** 2 for x in lr[-20:]) / 19) * math.sqrt(bpy)) if len(lr) >= 20 else None
    peak = max(closes)
    simple = [closes[k] / closes[k - 1] - 1 for k in range(1, len(closes))]
    var95 = sorted(simple)[max(0, int(0.05 * len(simple)) - 1)] if simple else None
    bh = [x / closes[0] for x in closes]
    pctb = None if not sd20[i] else (closes[i] - (m20[i] - 2 * sd20[i])) / (4 * sd20[i])
    vol_avg = sum(x["v"] for x in c[i - 20:i]) / 20

    bars = [{"t": x["t"], "o": x["o"], "h": x["h"], "l": x["l"], "c": x["c"], "v": x["v"],
             "sma10": s10[k], "sma30": s30[k], "score": scores[k]} for k, x in enumerate(c)]
    markers = []
    for tr in book["trades"]:
        markers.append({"t": tr["entry_t"], "side": "BUY", "px": tr["entry_px"]})
        if tr["exit_t"]:
            markers.append({"t": tr["exit_t"], "side": "SELL", "px": tr["exit_px"]})

    desk_rets, bh_rets = curve_returns(book["equity"]), curve_returns(bh)
    wins = [t for t in book["trades"] if t["net"] > 0]
    out = {
        "interval": interval,
        "as_of": c[-1]["t"],
        "forming_bar": forming,
        "price": closes[-1],
        "decision": {
            "action": action, "stance": stance, "score": score, "max_score": MAX_SCORE,
            "bull_pct": 50 + 50 * score / MAX_SCORE, "buy_at": BUY_AT, "sell_at": SELL_AT,
            "pending_fill": "Next bar open" if action != "HOLD" else None,
            "models": [{**m, "vote": votes[m["key"]][i], "contribution": m["weight"] * votes[m["key"]][i]} for m in MODELS],
        },
        "indicators": {
            "sma10": s10[i], "sma30": s30[i], "sma50": s50[i], "sma200": s200[i], "rsi14": r14[i],
            "atr14": a14[i], "atr_pct": a14[i] / closes[i] if a14[i] else None, "macd_hist": hist[i],
            "bollinger_pctb": pctb, "ret20": closes[i] / closes[i - 20] - 1,
            "volume_ratio": c[i]["v"] / vol_avg if vol_avg else None,
            "drawdown": closes[i] / peak - 1, "ann_vol": vol20,
        },
        "risk": {
            "atr14": a14[i], "ann_vol": vol20, "var95_1bar": var95, "worst_bar": min(simple) if simple else None,
            "desk_max_dd": max_drawdown(book["equity"]), "bh_max_dd": max_drawdown(bh),
            "desk_sharpe": sharpe(desk_rets, bpy), "bh_sharpe": sharpe(bh_rets, bpy),
        },
        "book": {
            "fee_per_side": fee, "desk_return": book["equity"][-1] - 1, "bh_return": bh[-1] - 1,
            "trades": book["trades"][-25:][::-1], "trade_count": len(book["trades"]),
            "win_rate": len(wins) / len(book["trades"]) if book["trades"] else None,
            "equity": [{"t": c[k]["t"], "desk": book["equity"][k], "bh": bh[k]} for k in range(len(c))],
        },
        "bars": bars,
        "markers": markers,
    }
    if with_scoreboard:
        out["scoreboard"] = scoreboard(c, votes, scores)
    return out


# ---------------------------------------------------------------------------
# Scanner (doc §5.1, adapted: NSE trading-day windows instead of 24/7 days)
# ---------------------------------------------------------------------------
def _z(values: List[float]) -> List[float]:
    if len(values) < 2:
        return [0.0] * len(values)
    m = sum(values) / len(values)
    sd = math.sqrt(sum((v - m) ** 2 for v in values) / len(values))
    return [0.0 if sd == 0 else (v - m) / sd for v in values]


def scan_factors(symbol: str, c: Sequence[Candle]) -> Dict[str, Any]:
    c = _closed(c)[-120:]
    if len(c) < 60:
        raise InsufficientData("Need 60 daily bars")
    closes = [x["c"] for x in c]
    i = len(c) - 1
    lr = log_returns(closes)[-21:]
    m = sum(lr) / len(lr)
    vol21 = math.sqrt(sum((x - m) ** 2 for x in lr) / (len(lr) - 1)) * math.sqrt(252)
    r5, r21 = closes[i] / closes[i - 5] - 1, closes[i] / closes[i - 21] - 1
    s10, s20, s30 = sma(closes, 10)[i], sma(closes, 20)[i], sma(closes, 30)[i]
    r14 = rsi(closes)[i]
    a14 = atr(c, 14)[i]
    hi90 = max(closes[-90:])
    turnover = sum(x["c"] * x["v"] for x in c[-20:]) / 20
    trend = closes[i] > s20 and s10 > s30
    dd = closes[i] / hi90 - 1
    votes = model_votes(c)
    score = pm_scores(votes)[i]
    reasons = []
    if not trend:
        reasons.append("No uptrend")
    if not (45 <= r14 <= 78):
        reasons.append(f"RSI {r14:.0f} outside 45-78")
    if dd < -0.25:
        reasons.append("More than 25% below 90-day high")
    if vol21 < 0.10:
        reasons.append("Volatility below 10%")
    if abs(r5) > 0.25:
        reasons.append("Moved more than 25% in a week")
    if turnover < 1e8:
        reasons.append("Average turnover below INR 10 cr")
    return {
        "symbol": symbol, "price": closes[i], "as_of": c[i]["t"], "r5": r5, "r21": r21, "vol21": vol21,
        "momentum": (0.4 * r5 + 0.6 * r21) / vol21 if vol21 else 0.0,
        "trend": trend, "rsi14": r14, "atr_pct": a14 / closes[i] if a14 else None, "drawdown90": dd,
        "turnover": turnover, "pm_score": score, "pm_zone": {1: "BUY", -1: "SELL", 0: "HOLD"}.get(pm_vote(score), "—"),
        "eligible": not reasons, "reasons": reasons,
    }


def rank_universe(rows: List[Dict[str, Any]], top: int = 5) -> List[Dict[str, Any]]:
    if rows:
        zm = _z([r["momentum"] for r in rows])
        z5 = _z([r["r5"] for r in rows])
        zt = _z([math.log(max(r["turnover"], 1)) for r in rows])
        za = _z([r["atr_pct"] or 0 for r in rows])
        for r, a, b, d, e in zip(rows, zm, z5, zt, za):
            r["scan_score"] = 0.45 * a + 0.25 * b + 0.20 * d - 0.10 * e
    rows.sort(key=lambda r: (r["eligible"], r["scan_score"]), reverse=True)
    picks = 0
    for r in rows:
        r["pick"] = bool(r["eligible"] and picks < top)
        picks += r["pick"]
    return rows


def scan(symbols: Sequence[str], names: Optional[Dict[str, Dict[str, Any]]] = None,
         fetch: Callable[[str], List[Candle]] = lambda s: fetch_candles(s, "1d")) -> Dict[str, Any]:
    names = names or {}
    rows, errors = [], []

    def work(sym: str):
        try:
            return scan_factors(sym, fetch(sym)), None
        except Exception as exc:
            return None, {"symbol": sym, "error": str(exc)[:160]}

    with ThreadPoolExecutor(max_workers=8) as pool:
        for row, err in pool.map(work, symbols):
            if row:
                meta = names.get(row["symbol"], {})
                row["name"], row["sector"] = meta.get("name", row["symbol"]), meta.get("sector", "")
                rows.append(row)
            if err:
                errors.append(err)
    rows = rank_universe(rows)
    return {"generated_at": time.time(), "count": len(rows), "picks": [r["symbol"] for r in rows if r["pick"]],
            "rows": rows, "errors": errors,
            "formula": "0.45 z(M) + 0.25 z(r5) + 0.20 z(ln turnover) - 0.10 z(ATR%), M = (0.4 r5 + 0.6 r21) / vol21"}
