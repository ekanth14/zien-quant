"""Closed-bar indicators migrated from the stock workstation."""
from __future__ import annotations
import math
from typing import Dict, List, Optional, Sequence
Candle = dict
MODELS = [
    {"key": "trend", "name": "Trend", "weight": 1.2, "rule": "+1 if SMA10 > SMA30, else -1"},
    {"key": "momentum", "name": "Momentum", "weight": 1.0, "rule": "+1 if 20-bar return > +3%, -1 if < -3%, else 0"},
    {"key": "volume", "name": "Volume", "weight": 0.8, "rule": "Volume > 1.4x 20-bar average: +1 on a green bar, -1 on red"},
    {"key": "drawdown", "name": "Drawdown", "weight": 0.6, "rule": "-1 if drawdown < -25%; +1 in the -25%..-5% dip zone"},
]
BUY_AT = 1.2
SELL_AT = -1.2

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
