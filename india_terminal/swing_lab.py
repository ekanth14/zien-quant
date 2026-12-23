"""Swing Lab (page /swing): 23 daily swing rules x 7 exit rules tested across the top-2,000 universe on archived
daily bars, a model portfolio of one candidate system, where it worked, and today's radar.

Test contract (every rule, every stock):
  * a signal at a session's close is bought at the NEXT session's open; the stop is fixed before entry;
  * exits are walked bar by bar: a gap through the stop fills at that open, an intrabar stop fills at the stop, a
    target fills at the target (or a better open); time and indicator exits fill at the close;
  * longs only, in delivery (CNC): one open trade per stock and rule at a time;
  * round-trip cost = ZILLERS' own CNC charges on a Rs 1 lakh order (config/india.json: brokerage, STT, exchange,
    SEBI, stamp, DP, GST) plus 0.05% slippage a side;
  * a daily move over 35% (bad print or unadjusted split) near the entry or inside the trade drops the trade;
  * "excess" = the trade's gross return minus the equal-weight universe over the same days; "in-sample" is the first
    two thirds of entry dates and "out-of-sample" the last third.

The candidate system (as in market-lab): a VCP tightening break (trend template, within 8% of the 52-week high, the
last 10 sessions inside 3.6 ATR, then a close above the 10-day high on 1.3x the 50-day volume), bought only while
NIFTY 50 closes above its 200-day average, 3R target or 40 sessions, at most 10 equal slots, strongest 63-day
relative strength first.

The full study runs in a child process (python -m india_terminal.swing_lab) and writes swing_lab.json in the state
folder; it reads candles.db read-only and makes no network calls. Survivorship bias: the universe is today's top
2,000. Ideas from market-lab's Swing Lab (MIT, (c) 2026 Market Lab contributors; see docs/MARKET_LAB_PORT.md),
rewritten for ZILLERS. Research only; not investment advice.
"""
from __future__ import annotations

import bisect
import json
from array import array
import math
import os
import subprocess
import sys
import threading
import time
from concurrent.futures import ProcessPoolExecutor
from contextlib import nullcontext
from datetime import date, datetime
from itertools import repeat
from typing import Callable, Dict, List, Optional, Sequence, Tuple

import numpy as np
import pandas as pd

from . import data, rustcore, service
from .market import IST, ROOT, RUNTIME, charges_inr

NIFTY = "NSE:NIFTY50-INDEX"
RESULT, STATUS = "swing_lab.json", "swing_lab_status.json"
MIN_BARS, START = 250, 200            # history a stock needs; first bar a signal may fire on
BAD_MOVE = 35.0                        # % daily move treated as a bad print / unadjusted split
SLIPPAGE = 0.0005                      # per side
EXITS = {"trail3": "3-ATR trailing stop", "ema20": "close under the 20 EMA", "rr2_20": "2R target or 20 sessions",
         "rr3_40": "3R target or 40 sessions", "time5": "5 sessions", "time10": "10 sessions", "mr5": "close above the 5 SMA"}
HOLD = {"trail3": 120, "ema20": 120, "rr2_20": 20, "rr3_40": 40, "time5": 5, "time10": 10, "mr5": 10}
TARGET = {"rr2_20": 2.0, "rr3_40": 3.0}
CANDIDATE = {"rule": "VCP tightening break", "exit": "rr3_40", "slots": 10, "capital": 10_00_000}


def cost_fraction(notional: float = 1_00_000.0) -> float:
    """CNC round trip as a fraction of the order value, from ZILLERS' fee table, plus slippage both sides."""
    price, qty = 1000.0, max(1, int(notional // 1000))
    total = charges_inr("CNC", "BUY", price, qty)["total"] + charges_inr("CNC", "SELL", price, qty)["total"]
    return total / (price * qty) + 2 * SLIPPAGE


COST = cost_fraction()


# ------------------------------------------------------------------------------------------------------ features
def _ema(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).ewm(span=n, adjust=False).mean().to_numpy()


def _rma(x: np.ndarray, n: int) -> np.ndarray:
    return pd.Series(x).ewm(alpha=1 / n, adjust=False).mean().to_numpy()


def _prior(x: np.ndarray, k: int = 1) -> np.ndarray:
    out = np.full(len(x), np.nan)
    if k < len(x):
        out[k:] = np.asarray(x, float)[:-k]
    return out


def _roll(x: np.ndarray, n: int, how: str) -> np.ndarray:
    return getattr(pd.Series(x).rolling(n), how)().to_numpy()


def supertrend(h: np.ndarray, l: np.ndarray, c: np.ndarray, atr: np.ndarray, mult: float = 3.0) -> Tuple[np.ndarray, np.ndarray]:
    """Direction (+1 / -1) and the active band of a Supertrend on the given ATR."""
    n = len(c)
    mid = (h + l) / 2
    up, dn = mid - mult * atr, mid + mult * atr
    d, line = np.ones(n), np.full(n, np.nan)
    for i in range(1, n):
        if c[i - 1] >= up[i - 1]:
            up[i] = max(up[i], up[i - 1])
        if c[i - 1] <= dn[i - 1]:
            dn[i] = min(dn[i], dn[i - 1])
        d[i] = 1 if c[i] > dn[i - 1] else -1 if c[i] < up[i - 1] else d[i - 1]
        line[i] = up[i] if d[i] > 0 else dn[i]
    return d, line


def regime_table(nifty_bars: Sequence[dict]) -> Dict:
    """NIFTY 50 by date: above its 200-day average, and its 63-session return (%)."""
    c = np.array([b["c"] for b in nifty_bars], float)
    sma = _roll(c, 200, "mean")
    roc = (c / _prior(c, 63) - 1) * 100
    days = [datetime.fromtimestamp(b["t"], IST).date() for b in nifty_bars]
    return {"days": days, "up": [bool(x > s) if np.isfinite(s) else False for x, s in zip(c, sma)], "roc63": roc.tolist()}


def _at(regime: Dict, days: Sequence[date], key: str, default):
    """Regime values aligned to `days` (the last known value on or before each day)."""
    out = []
    for d in days:
        k = bisect.bisect_right(regime["days"], d) - 1
        out.append(regime[key][k] if k >= 0 else default)
    return out


def features(bars: Sequence[dict], regime: Optional[Dict] = None) -> Dict:
    o, h, l, c, v = (np.array([b[k] for b in bars], float) for k in ("o", "h", "l", "c", "v"))
    n = len(c)
    pc = _prior(c)
    pc[0] = c[0]
    tr = np.maximum(h - l, np.maximum(np.abs(h - pc), np.abs(l - pc)))
    f = {"o": o, "h": h, "l": l, "c": c, "v": v, "n": n, "t": [b["t"] for b in bars],
         "days": [datetime.fromtimestamp(b["t"], IST).date() for b in bars], "atr": _rma(tr, 14)}
    for k in (5, 10, 20, 50, 200):
        f[f"sma{k}"] = _roll(c, k, "mean")
    for k in (10, 20, 50):
        f[f"ema{k}"] = _ema(c, k)
    delta = np.diff(c, prepend=c[0])
    for k in (2, 14):
        gain, loss = _rma(np.maximum(delta, 0), k), _rma(np.maximum(-delta, 0), k)
        f[f"rsi{k}"] = 100 - 100 / (1 + gain / np.maximum(loss, 1e-12))
    sd = _roll(c, 20, "std")
    f["bbu"], f["bbl"] = f["sma20"] + 2 * sd, f["sma20"] - 2 * sd
    f["bbw"] = 4 * sd / f["sma20"]
    f["bbw_min"] = _roll(f["bbw"], 120, "min")
    for k in (10, 20, 55, 252):
        f[f"hh{k}"] = _prior(_roll(h, k, "max"))           # prior k-session high (excludes today)
    f["ll10"], f["ll20"] = _roll(l, 10, "min"), _roll(l, 20, "min")
    f["vavg"] = _prior(_roll(v, 50, "mean"))
    macd = _ema(c, 12) - _ema(c, 26)
    f["macd"], f["macds"] = macd, _ema(macd, 9)
    f["st"], f["stl"] = supertrend(h, l, c, _rma(tr, 10), 3.0)
    up_move, down_move = h - _prior(h), _prior(l) - l
    up_move[0] = down_move[0] = 0
    pdm = np.where((up_move > down_move) & (up_move > 0), up_move, 0.0)
    mdm = np.where((down_move > up_move) & (down_move > 0), down_move, 0.0)
    a = np.maximum(f["atr"], 1e-12)
    pdi, mdi = 100 * _rma(pdm, 14) / a, 100 * _rma(mdm, 14) / a
    f["adx"], f["pdi"], f["mdi"] = _rma(100 * np.abs(pdi - mdi) / np.maximum(pdi + mdi, 1e-12), 14), pdi, mdi
    rng = h - l
    with np.errstate(invalid="ignore", divide="ignore"):
        f["nr7"] = rng <= _roll(rng, 7, "min")
        f["inside"] = (h < _prior(h)) & (l > _prior(l))
        f["roc63"] = (c / _prior(c, 63) - 1) * 100
        f["roc126"] = (c / _prior(c, 126) - 1) * 100
        f["gap"] = (o / _prior(c) - 1) * 100
        f["chg"] = (c / _prior(c) - 1) * 100
        body = np.abs(c - o)
        f["bull_engulf"] = (c > o) & (_prior(c) < _prior(o)) & (c >= _prior(o)) & (o <= _prior(c))
        f["hammer"] = ((np.minimum(o, c) - l) >= 2 * body) & ((h - np.maximum(o, c)) <= 0.3 * np.maximum(rng, 1e-9))
    if regime:
        f["mkt_up"] = np.array(_at(regime, f["days"], "up", False), bool)
        f["rs63"] = f["roc63"] - np.array(_at(regime, f["days"], "roc63", np.nan), float)
    else:
        f["mkt_up"], f["rs63"] = np.ones(n, bool), np.full(n, np.nan)
    f["uptrend"] = _T(c > f["sma200"]) & _T(f["sma50"] > f["sma200"]) & _T(f["ema20"] > f["sma50"])
    return f


def _T(cond) -> np.ndarray:
    """A comparison with NaNs as False."""
    return np.nan_to_num(np.asarray(cond, float)) > 0


def _cmp(fn: Callable) -> Callable:
    def wrapped(f):
        with np.errstate(invalid="ignore"):
            return fn(f)
    wrapped.__doc__ = fn.__doc__
    return wrapped


# ------------------------------------------------------------------------------------------- rules: (signal, stop)
@_cmp
def r_break20(f):
    """Close above the prior 20-session high in an uptrend; stop 2 ATR."""
    return _T(f["c"] > f["hh20"]) & f["uptrend"], f["c"] - 2 * f["atr"]


@_cmp
def r_turtle55(f):
    """Close above the prior 55-session high in an uptrend; stop 2.5 ATR."""
    return _T(f["c"] > f["hh55"]) & f["uptrend"], f["c"] - 2.5 * f["atr"]


@_cmp
def r_high52(f):
    """New 52-week closing high on 1.5x the 50-day volume; stop 2.5 ATR."""
    return _T(f["c"] > f["hh252"]) & _T(f["v"] > 1.5 * f["vavg"]), f["c"] - 2.5 * f["atr"]


@_cmp
def r_pull20(f):
    """Dip to the 20 EMA that closes back above it on a green candle, in an uptrend."""
    touch = _T(f["l"] <= f["ema20"]) & _T(f["c"] > f["ema20"]) & _T(f["c"] > f["o"])
    return touch & f["uptrend"], np.fmin(f["l"], _prior(f["l"])) - 0.5 * f["atr"]


@_cmp
def r_pull50(f):
    """Dip to within 1% of the 50 SMA that closes back above it, with the 50 above the 200."""
    touch = _T(f["l"] <= f["sma50"] * 1.01) & _T(f["c"] > f["sma50"]) & _T(f["c"] > f["o"])
    return touch & _T(f["c"] > f["sma200"]) & _T(f["sma50"] > f["sma200"]), f["l"] - 0.5 * f["atr"]


@_cmp
def r_rsi2(f):
    """2-period RSI under 10 above the 200 SMA (mean reversion)."""
    return _T(f["rsi2"] < 10) & _T(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


@_cmp
def r_three_down(f):
    """Three lower closes in a row inside an uptrend (mean reversion)."""
    c = f["c"]
    down = _T(c < _prior(c)) & _T(_prior(c) < _prior(c, 2)) & _T(_prior(c, 2) < _prior(c, 3))
    return down & f["uptrend"], c - 2.5 * f["atr"]


@_cmp
def r_lower_band(f):
    """Close under the lower Bollinger band (20, 2) above the 200 SMA (mean reversion)."""
    return _T(f["c"] < f["bbl"]) & _T(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


@_cmp
def r_squeeze(f):
    """Band width within 10% of its 120-session low yesterday, then a close above the upper band."""
    tight = _T(_prior(f["bbw"]) <= _prior(f["bbw_min"]) * 1.1)
    return tight & _T(f["c"] > f["bbu"]) & _T(f["c"] > f["sma200"]), f["sma20"] - 0.5 * f["atr"]


@_cmp
def r_nr7(f):
    """Yesterday was the narrowest range of 7; today closes above its high, in an uptrend."""
    was = _T(_prior(f["nr7"].astype(float)))
    return was & _T(f["c"] > _prior(f["h"])) & f["uptrend"], _prior(f["l"]) - 0.3 * f["atr"]


@_cmp
def r_inside(f):
    """Yesterday was an inside day; today closes above the mother bar's high, in an uptrend."""
    was = _T(_prior(f["inside"].astype(float)))
    return was & _T(f["c"] > _prior(f["h"], 2)) & f["uptrend"], _prior(f["l"]) - 0.3 * f["atr"]


@_cmp
def r_flag(f):
    """A 12% pole over 10 sessions, a 5-session flag inside 2 ATR, then a close above the flag."""
    pole = (_prior(f["c"], 5) / _prior(f["c"], 15) - 1) * 100
    top, bottom = _prior(_roll(f["h"], 5, "max")), _prior(_roll(f["l"], 5, "min"))
    ok = _T(pole > 12) & _T((top - bottom) < 2 * f["atr"]) & _T(f["c"] > top)
    return ok & _T(f["c"] > f["sma50"]), bottom - 0.3 * f["atr"]


@_cmp
def r_ema_cross(f):
    """20 EMA crosses above the 50 SMA, above the 200 SMA."""
    x = _T(f["ema20"] > f["sma50"]) & _T(_prior(f["ema20"]) <= _prior(f["sma50"]))
    return x & _T(f["c"] > f["sma200"]), f["c"] - 2.5 * f["atr"]


@_cmp
def r_golden(f):
    """50 SMA crosses above the 200 SMA."""
    return _T(f["sma50"] > f["sma200"]) & _T(_prior(f["sma50"]) <= _prior(f["sma200"])), f["c"] - 3 * f["atr"]


@_cmp
def r_macd(f):
    """MACD crosses its signal while above zero, in an uptrend."""
    x = _T(f["macd"] > f["macds"]) & _T(_prior(f["macd"]) <= _prior(f["macds"])) & _T(f["macd"] > 0)
    return x & f["uptrend"], f["c"] - 2.5 * f["atr"]


@_cmp
def r_supertrend(f):
    """Supertrend (10, 3) flips up above the 200 SMA; stop on the band."""
    return _T(f["st"] > 0) & _T(_prior(f["st"]) < 0) & _T(f["c"] > f["sma200"]), f["stl"]


@_cmp
def r_adx(f):
    """ADX over 25 with +DI on top: buy the close back above the 10 EMA, in an uptrend."""
    strong = _T(f["adx"] > 25) & _T(f["pdi"] > f["mdi"])
    dip = _T(f["c"] > f["ema10"]) & _T(_prior(f["c"]) <= _prior(f["ema10"]))
    return strong & dip & f["uptrend"], f["ll10"] - 0.3 * f["atr"]


@_cmp
def r_engulf(f):
    """Bullish engulfing candle at the 20 EMA, in an uptrend."""
    return f["bull_engulf"] & _T(f["l"] <= f["ema20"] * 1.01) & f["uptrend"], np.fmin(f["l"], _prior(f["l"])) - 0.3 * f["atr"]


@_cmp
def r_hammer(f):
    """Hammer candle at the 20 EMA or the 50 SMA, in an uptrend."""
    near = _T(f["l"] <= f["sma50"] * 1.01) | _T(f["l"] <= f["ema20"])
    return f["hammer"] & near & f["uptrend"], f["l"] - 0.3 * f["atr"]


@_cmp
def r_pocket(f):
    """Pocket pivot: an up day whose volume beats every down day's of the last 10, near the 50 SMA."""
    c, v = f["c"], f["v"]
    down_vol = np.where(_T(c < _prior(c)), v, 0.0)
    biggest = _prior(_roll(down_vol, 10, "max"))
    ok = _T(c > _prior(c)) & _T(v > biggest) & _T(c > f["ema10"]) & f["uptrend"] & _T(f["l"] <= f["sma50"] * 1.05)
    return ok, c - 2 * f["atr"]


@_cmp
def r_gap_go(f):
    """Gap up over 3% on 2.5x volume that closes green above the 50 SMA (earnings-style)."""
    ok = _T(f["gap"] > 3) & _T(f["v"] > 2.5 * f["vavg"]) & _T(f["c"] > f["o"]) & _T(f["c"] > f["sma50"])
    return ok, f["l"] - 0.3 * f["atr"]


@_cmp
def r_vcp(f):
    """VCP: trend template, within 8% of the 52-week high, last 10 sessions inside 3.6 ATR, then a close above the
    10-day high on 1.3x volume; stop under the 10-day low."""
    top, bottom = f["hh10"], _prior(_roll(f["l"], 10, "min"))
    ok = _T(top - bottom < 3.6 * f["atr"]) & _T(f["c"] >= 0.92 * f["hh252"]) & _T(f["c"] > top) & f["uptrend"] \
        & _T(f["v"] > 1.3 * f["vavg"])
    return ok, bottom - 0.3 * f["atr"]


@_cmp
def r_rs_leader(f):
    """63-day return beats NIFTY's by 15 points: buy the close back above the 10 EMA, in an uptrend."""
    dip = _T(f["c"] > f["ema10"]) & _T(_prior(f["c"]) <= _prior(f["ema10"]))
    return dip & _T(f["rs63"] > 15) & f["uptrend"], f["ll10"] - 0.3 * f["atr"]


RULES: Dict[str, Tuple[Callable, str]] = {
    "20-day breakout": (r_break20, "trend"), "55-day breakout (Turtle)": (r_turtle55, "trend"),
    "52-week high + volume": (r_high52, "trend"), "Pullback to 20 EMA": (r_pull20, "trend"),
    "Pullback to 50 SMA": (r_pull50, "trend"), "RSI(2) dip": (r_rsi2, "mr"), "3 down days in uptrend": (r_three_down, "mr"),
    "Close under lower Bollinger": (r_lower_band, "mr"), "Volatility squeeze break": (r_squeeze, "trend"),
    "NR7 breakout": (r_nr7, "trend"), "Inside-day breakout": (r_inside, "trend"), "Bull flag": (r_flag, "trend"),
    "EMA20 / SMA50 cross": (r_ema_cross, "trend"), "Golden cross": (r_golden, "trend"), "MACD cross above 0": (r_macd, "trend"),
    "Supertrend flip": (r_supertrend, "trend"), "ADX trend dip-buy": (r_adx, "trend"), "Bullish engulfing at EMA": (r_engulf, "trend"),
    "Hammer at MA": (r_hammer, "trend"), "Pocket pivot": (r_pocket, "trend"), "Gap and go": (r_gap_go, "trend"),
    "VCP tightening break": (r_vcp, "trend"), "RS leader dip-buy": (r_rs_leader, "trend"),
}


def exits_for(rule: str) -> List[str]:
    return [e for e in EXITS if e != "mr5" or RULES[rule][1] == "mr"]


# -------------------------------------------------------------------------------------------------------- trades
def follow(f: Dict, ie: int, stop: float, mode: str, lists: Optional[Dict] = None) -> Tuple[int, float, str]:
    """Walk one long from bar `ie`'s open. Returns (exit bar, exit price, reason); reason "open" when the data ends
    first."""
    L = lists or {k: f[k].tolist() for k in ("o", "h", "l", "c", "atr", "sma5", "ema20")}
    o, h, l, c, atr = L["o"], L["h"], L["l"], L["c"], L["atr"]
    entry = o[ie]
    risk = entry - stop
    target = entry + TARGET[mode] * risk if mode in TARGET else None
    last = min(f["n"], ie + HOLD[mode])
    st, peak = stop, entry
    for j in range(ie, last):
        if j > ie and o[j] <= st:
            return j, o[j], "gap stop"
        if l[j] <= st:
            return j, st, "stop"
        if target is not None and h[j] >= target:
            return j, (max(target, o[j]) if j > ie else target), "target"
        if mode == "mr5" and c[j] > L["sma5"][j]:
            return j, c[j], "signal"
        if mode == "ema20" and j > ie and c[j] < L["ema20"][j]:
            return j, c[j], "signal"
        if mode == "trail3":
            peak = max(peak, c[j])
            if peak >= entry + risk:
                st = max(st, entry)
            st = max(st, peak - 3 * atr[j])
    if last < ie + HOLD[mode]:
        return f["n"] - 1, c[f["n"] - 1], "open"
    return last - 1, c[last - 1], "time"


def walk(f: Dict, rule: str, mode: str, start: int = START, lists: Optional[Dict] = None, signals=None) -> List[Dict]:
    """Every trade of one rule and exit on one stock, plus a pending SIGNAL when the last bar fired."""
    sig, stop = signals if signals is not None else RULES[rule][0](f)
    sig = np.asarray(sig, bool).copy()
    sig[:start] = False
    L = lists or {k: f[k].tolist() for k in ("o", "h", "l", "c", "atr", "sma5", "ema20")}
    bad = np.abs(np.nan_to_num(f["chg"])) > BAD_MOVE
    out, busy, n = [], -1, f["n"]
    for i in np.flatnonzero(sig):
        if i <= busy or not math.isfinite(stop[i]):
            continue
        if i == n - 1:
            risk = f["c"][i] - stop[i]
            if risk > 0 and risk / f["c"][i] <= 0.25:
                out.append({"status": "SIGNAL", "i": int(i), "t_sig": f["t"][i], "entry": float(f["c"][i]), "stop": float(stop[i]),
                            "target": float(f["c"][i] + TARGET[mode] * risk) if mode in TARGET else None,
                            "mkt_up": bool(f["mkt_up"][i]), "rs63": _num(f["rs63"][i])})
            continue
        ie = i + 1
        entry = L["o"][ie]
        risk = entry - stop[i]
        if risk <= 0 or risk / entry > 0.25 or bad[max(0, i - 5):ie + 1].any():
            continue
        j, px, why = follow(f, ie, float(stop[i]), mode, L)
        if bad[ie:j + 1].any():
            continue
        busy = j
        gross = px / entry - 1
        out.append({"status": "OPEN" if why == "open" else "CLOSED", "i": int(i), "ie": ie, "j": j, "t_in": f["t"][ie],
                    "t_out": f["t"][j], "entry": entry, "stop": float(stop[i]),
                    "target": entry + TARGET[mode] * risk if mode in TARGET else None, "exit": px, "why": why,
                    "days": j - ie + 1, "gross": gross * 100, "net": (gross - COST) * 100, "R": (gross - COST) * entry / risk,
                    "risk": risk / entry * 100, "mkt_up": bool(f["mkt_up"][i]), "rs63": _num(f["rs63"][i]),
                    "roc126": _num(f["roc126"][i]), "value_cr": _num(f["c"][i] * f["vavg"][i] / 1e7)})
    return out


def _num(x) -> Optional[float]:
    x = float(x)
    return x if math.isfinite(x) else None


def setup_state(f: Dict) -> Dict:
    """Where the last close stands in the candidate's VCP setup: FORMING (tight near the high, waiting for the
    trigger) or NONE; the caller upgrades it to SIGNAL / OPEN from the trades."""
    i = f["n"] - 1
    atr = float(f["atr"][i])
    hi10, lo10 = float(np.max(f["h"][i - 9:i + 1])), float(np.min(f["l"][i - 9:i + 1]))
    high52 = f["hh252"][i]
    near = bool(np.isfinite(high52) and f["c"][i] >= 0.92 * high52)
    tight = bool(hi10 - lo10 < 3.6 * atr)
    trend = bool(f["uptrend"][i])
    base = {"close": float(f["c"][i]), "atr_pct": atr / f["c"][i] * 100, "rs63": _num(f["rs63"][i]),
            "from_high": _num((f["c"][i] / high52 - 1) * 100) if np.isfinite(high52) else None,
            "trend": trend, "tight": tight, "near_high": near, "mkt_up": bool(f["mkt_up"][i]), "t": f["t"][i]}
    if trend and near and tight:
        trigger = hi10 + 0.05
        stop = lo10 - 0.3 * atr
        risk = trigger - stop
        return {**base, "state": "FORMING", "trigger": trigger, "stop": stop, "target": trigger + 3 * risk,
                "risk_pct": risk / trigger * 100, "dist_pct": (trigger / f["c"][i] - 1) * 100,
                "vol_need": _num(1.3 * f["vavg"][i])}
    return {**base, "state": "NONE"}


# ---------------------------------------------------------------------------------------------------- the study
def universe(limit: int = 2000) -> List[dict]:
    return service.read("universe.json", {}).get("symbols", [])[:limit]


def load_bars(symbols: Sequence[str], limit: int = 1500, now: Optional[datetime] = None) -> Dict[str, List[dict]]:
    path = RUNTIME / "candles.db"
    if not path.exists():
        return {}
    actions = service.read("corporate_actions.json", {})
    out = {}
    with data.readonly(path) as db:
        for s in symbols:
            b = data.candles(s, "1d", now=now, actions=actions.get(s, {}).get("events", []), limit=limit, db=db)
            if b:
                out[s] = b
    return out


def day_returns(bars: Dict[str, List[dict]]) -> Dict[date, List[float]]:
    """Every stock's daily return, grouped by session (moves over 35% left out)."""
    rets: Dict[date, List[float]] = {}
    for s, b in bars.items():
        if s == NIFTY:
            continue
        for k in range(1, len(b)):
            r = b[k]["c"] / b[k - 1]["c"] - 1
            if abs(r) * 100 <= BAD_MOVE:
                rets.setdefault(datetime.fromtimestamp(b[k]["t"], IST).date(), []).append(r)
    return rets


def ew_index(rets: Dict[date, List[float]]) -> Tuple[List[date], List[float]]:
    """Equal-weight universe: each session the mean daily return of the stocks that traded."""
    days = sorted(d for d, v in rets.items() if len(v) >= 5)
    level, out = 1.0, []
    for d in days:
        level *= 1 + sum(rets[d]) / len(rets[d])
        out.append(level)
    return days, out


def _level(days: List[date], levels: List[float], d: date) -> Optional[float]:
    k = bisect.bisect_right(days, d) - 1
    return levels[k] if k >= 0 else None


CHUNK = 40                             # stocks per slice of the study


def workers() -> int:
    """Processes for a full study: every core but two, so the terminal stays responsive. INDIA_SWING_WORKERS overrides."""
    raw = os.environ.get("INDIA_SWING_WORKERS", "")
    return max(1, min(60, int(raw) if raw.isdigit() else (os.cpu_count() or 1) - 2))     # Windows allows at most 61


class Slice:
    """What the study keeps from some of the stocks. Merging slices in stock order gives the same result as one pass."""

    def __init__(self):
        self.tested, self.last_session, self.returns, self.book = 0, None, {}, Book()
        self.cand: List[Dict] = []
        self.radar = {"forming": [], "signals": [], "open": [], "recent": []}
        self.opens, self.closes = {}, {}          # only the candidate's stocks: the model portfolio prices nothing else

    def merge(self, other: "Slice") -> None:
        self.tested += other.tested
        self.last_session = max(filter(None, (self.last_session, other.last_session)), default=None)
        for d, v in other.returns.items():
            self.returns.setdefault(d, []).extend(v)
        self.book.merge(other.book)
        self.cand += other.cand
        for key, found in other.radar.items():
            self.radar[key] += found
        self.opens.update(other.opens)
        self.closes.update(other.closes)


def study(bars: Dict[str, List[dict]], symbols: Sequence[str], regime: Dict) -> Slice:
    """Every rule and exit on `symbols`, one stock at a time."""
    out = Slice()
    out.returns = day_returns(bars)
    for s in symbols:
        if len(bars.get(s, [])) < MIN_BARS:
            continue
        f = features(bars[s], regime)
        out.tested += 1
        out.last_session = max(out.last_session or f["days"][-1], f["days"][-1])
        L = {key: f[key].tolist() for key in ("o", "h", "l", "c", "atr", "sma5", "ema20")}
        for rule, (fn, _kind) in RULES.items():
            signals = fn(f)
            for mode in exits_for(rule):
                for t in walk(f, rule, mode, lists=L, signals=signals):
                    t.update(sym=s, rule=rule, exit=mode)
                    out.book.add(t)
                    if rule == CANDIDATE["rule"] and mode == CANDIDATE["exit"]:
                        _radar(out.radar, t, f)
                        if t["status"] != "SIGNAL":
                            out.cand.append(t)
                            out.opens[s], out.closes[s] = dict(zip(f["days"], L["o"])), dict(zip(f["days"], L["c"]))
        st = setup_state(f)
        if st["state"] == "FORMING":
            out.radar["forming"].append({**st, "sym": s})
    return out


def study_archive(symbols: Sequence[str], regime: Dict, now: Optional[datetime] = None) -> Slice:
    """`study` on archived bars; the unit of work of one worker process."""
    return study(load_bars(symbols, now=now), symbols, regime)


def run(progress: Callable[[int, int], None] = lambda done, total: None, symbols: Optional[List[str]] = None,
        bars: Optional[Dict[str, List[dict]]] = None, sectors: Optional[Dict[str, str]] = None) -> Dict:
    """The whole study. `bars` and `sectors` can be injected (tests); injected bars are always studied in Python."""
    started = time.time()
    if sectors is None:
        from .moneyflow import sector_map
        sectors = sector_map()
    if bars is not None:
        found = python_study(progress, symbols, bars, sectors)
    else:
        found = rustcore.run("swing", lambda: python_study(progress, symbols, None, sectors), symbols=symbols, sectors=sectors, cost=COST)
        progress(found["stocks"], found["stocks"])
    return {"built": time.time(), "seconds": round(time.time() - started, 1), "cost_pct": COST * 100,
            **{k: found[k] for k in ("stocks", "universe", "trades", "open_trades")}, "min_bars": MIN_BARS,
            **{k: found[k] for k in ("session", "first_entry", "rules", "cut")},
            "candidate": {**CANDIDATE, "label": "VCP tightening break · NIFTY above 200-DMA · 3R / 40 sessions",
                          **{k: found[k] for k in ("model", "profile", "best")}},
            **{k: found[k] for k in ("radar", "radar_counts", "market")},
            "exits": EXITS, "list": list(RULES), "descriptions": {k: v[0].__doc__ for k, v in RULES.items()}}


def python_study(progress: Callable[[int, int], None], symbols: Optional[List[str]], bars: Optional[Dict[str, List[dict]]],
                 sectors: Dict[str, str], now: Optional[datetime] = None) -> Dict:
    """The reference for rust/src/swing.rs; also the fallback without the Rust core. Uses several processes when it
    reads the archive."""
    rows = universe()
    turnover = {u["symbol"]: u.get("median_turnover") for u in rows}
    rank = {u["symbol"]: u.get("rank") for u in rows}
    symbols = symbols or [u["symbol"] for u in rows]
    nifty_bars = (load_bars([NIFTY], now=now) if bars is None else bars).get(NIFTY, [])
    regime = regime_table(nifty_bars)
    if bars is not None:
        total = study(bars, symbols, regime)
    else:
        total, done = Slice(), 0
        slices = [symbols[k:k + CHUNK] for k in range(0, len(symbols), CHUNK)]
        n = min(workers(), len(slices))
        with (ProcessPoolExecutor(n) if n > 1 else nullcontext()) as pool:
            for part, names in zip((pool.map if pool else map)(study_archive, slices, repeat(regime), repeat(now)), slices):
                total.merge(part)
                done += len(names)
                progress(done, len(symbols))
    progress(total.tested, total.tested)
    ew_days, ew = ew_index(total.returns)
    book, cand, radar, last_session = total.book, total.cand, total.radar, total.last_session
    book.benchmark(ew_days, ew)
    summary = summarize(book)
    nifty = {datetime.fromtimestamp(b["t"], IST).date(): b["c"] for b in nifty_bars}
    model = portfolio([t for t in cand if t["mkt_up"]], total.opens, total.closes, nifty, ew_days, ew)
    skipped = [t for t in cand if not t["mkt_up"] and t["status"] == "CLOSED" and model.get("start")
               and _d(t["t_in"]).isoformat() >= model["start"]]
    model["skipped"] = {"n": len(skipped), "avg": _avg(t["net"] for t in skipped)}
    for key in radar:
        for r in radar[key]:
            r.setdefault("sector", sectors.get(r["sym"]))
            r.setdefault("rank", rank.get(r["sym"]))
    radar["forming"].sort(key=lambda r: r["dist_pct"])
    radar["signals"].sort(key=lambda r: -(r.get("rs63") or -1e9))
    radar["open"].sort(key=lambda r: -r["t_in"])
    radar["recent"].sort(key=lambda r: -r["t_out"])
    up = regime["up"][-1] if regime["up"] else None
    return {"stocks": total.tested, "universe": len(symbols), "trades": book.count, "open_trades": book.open,
            "session": last_session.isoformat() if last_session else None, "first_entry": book.first(),
            "rules": summary["rules"], "cut": summary["cut"],
            "model": model, "profile": profile(cand, sectors, turnover), "best": best_stocks(cand, sectors),
            "radar": {k: v[:60] for k, v in radar.items()}, "radar_counts": {k: len(v) for k, v in radar.items()},
            "market": {"nifty_up": up, "nifty": nifty_bars[-1]["c"] if nifty_bars else None,
                       "nifty_as_of": nifty_bars[-1]["t"] if nifty_bars else None}}


class Book:
    """Closed trades, kept compactly per (rule, exit) as typed arrays: entry and exit day (ordinals), gross %, net %, R
    and sessions held. `columns` adds the excess % over the equal-weight universe for the same days (NaN when the
    benchmark is missing)."""
    FIELDS = ("day", "out", "gross", "net", "R", "days")

    def __init__(self, ew_days: Sequence[date] = (), ew: Sequence[float] = ()):
        self.rows, self.count, self.open = {}, 0, 0
        self.benchmark(ew_days, ew)

    def benchmark(self, ew_days: Sequence[date], ew: Sequence[float]) -> None:
        self.ew_days = np.array([d.toordinal() for d in ew_days], float)
        self.ew = np.array([v or math.nan for v in ew] + [math.nan], float)      # the last entry: before the first day

    def add(self, t: Dict) -> None:
        if t["status"] == "OPEN":
            self.open += 1
        if t["status"] != "CLOSED":
            return
        cols = self.rows.setdefault((t["rule"], t["exit"]), tuple(array("d") for _ in self.FIELDS))
        for col, v in zip(cols, (_d(t["t_in"]).toordinal(), _d(t["t_out"]).toordinal(), t["gross"], t["net"], t["R"], t["days"])):
            col.append(v)
        self.count += 1

    def merge(self, other: "Book") -> None:
        for key, cols in other.rows.items():
            for mine, theirs in zip(self.rows.setdefault(key, tuple(array("d") for _ in self.FIELDS)), cols):
                mine.extend(theirs)
        self.count += other.count
        self.open += other.open

    def _level(self, days: np.ndarray) -> np.ndarray:
        return self.ew[np.searchsorted(self.ew_days, days, side="right") - 1]    # -1: no session yet, so NaN

    def columns(self, rule: str, mode: str) -> Optional[Dict[str, np.ndarray]]:
        cols = self.rows.get((rule, mode))
        if not cols:
            return None
        c = {k: np.frombuffer(v, dtype=float) for k, v in zip(self.FIELDS, cols)}
        c["excess"] = c["gross"] - (self._level(c["out"]) / self._level(c["day"] - 1) - 1) * 100
        return c

    def first(self) -> Optional[str]:
        days = [min(c[0]) for c in self.rows.values() if len(c[0])]
        return date.fromordinal(int(min(days))).isoformat() if days else None


def _d(t: float) -> date:
    return datetime.fromtimestamp(t, IST).date()


def _avg(xs) -> Optional[float]:
    xs = [x for x in xs if x is not None]
    return sum(xs) / len(xs) if xs else None


def _radar(radar: Dict, t: Dict, f: Dict) -> None:
    keep = {k: t.get(k) for k in ("sym", "entry", "stop", "target", "rs63", "mkt_up", "status", "t_in", "t_out", "exit", "net", "R", "days", "why")}
    if t["status"] == "SIGNAL":
        radar["signals"].append({**keep, "t_sig": t["t_sig"]})
    elif t["status"] == "OPEN" and t["mkt_up"]:
        radar["open"].append({**keep, "last": float(f["c"][-1]), "unreal": (f["c"][-1] / t["entry"] - 1) * 100})
    elif t["status"] == "CLOSED" and t["j"] >= f["n"] - 15:
        radar["recent"].append(keep)


def _mean(x: np.ndarray) -> Optional[float]:
    x = x[np.isfinite(x)]
    return float(x.mean()) if len(x) else None


def summarize(book: Book) -> Dict:
    """Per rule: every exit's scorecard, the best exit by excess return, and whether the rule still works. The first
    two thirds of all entry dates are in-sample, the rest out-of-sample."""
    if not book.count:
        return {"rules": [], "cut": None}
    every = np.concatenate([np.frombuffer(c[0], dtype=float) for c in book.rows.values()])
    cut = float(np.sort(every)[int(len(every) * 2 / 3)])
    table: Dict[str, List[Dict]] = {}
    for (rule, mode) in book.rows:
        c = book.columns(rule, mode)
        n = len(c["net"])
        ins, oos = c["day"] < cut, c["day"] >= cut
        years = np.array([date.fromordinal(int(d)).year for d in c["day"]])
        by_year = {int(y): float(c["net"][years == y].mean()) for y in np.unique(years)}
        table.setdefault(rule, []).append({
            "exit": mode, "exit_name": EXITS[mode], "n": n, "win": float((c["net"] > 0).mean() * 100),
            "net": _mean(c["net"]), "R": _mean(c["R"]), "days": _mean(c["days"]), "excess": _mean(c["excess"]),
            "is_net": _mean(c["net"][ins]), "oos_net": _mean(c["net"][oos]), "oos_excess": _mean(c["excess"][oos]),
            "n_oos": int(oos.sum()), "years": by_year, "years_up": sum(1 for v in by_year.values() if v > 0),
            "total_R": float(c["R"].sum())})
    rules = []
    for rule in RULES:
        rows = sorted(table.get(rule, []), key=lambda r: list(EXITS).index(r["exit"]))
        if not rows:
            rules.append({"rule": rule, "kind": RULES[rule][1], "best": None, "exits": [], "working": False})
            continue
        eligible = [r for r in rows if r["n"] >= 20] or rows
        best = max(eligible, key=lambda r: r["excess"] if r["excess"] is not None else -1e9)
        working = bool(best["n"] >= 30 and (best["excess"] or 0) >= 0.25 and (best["oos_excess"] or 0) > 0 and (best["net"] or 0) > 0)
        rules.append({"rule": rule, "kind": RULES[rule][1], "best": best, "exits": rows, "working": working})
    rules.sort(key=lambda r: (not r["working"], -((r["best"] or {}).get("excess") or -1e9)))
    return {"rules": rules, "cut": date.fromordinal(int(cut)).isoformat()}


def portfolio(trades: List[Dict], opens: Dict, closes: Dict, nifty: Dict[date, float], ew_days: List[date], ew: List[float],
              slots: int = CANDIDATE["slots"], capital: float = CANDIDATE["capital"]) -> Dict:
    """Equal slots, signals taken strongest-RS first while a slot is free, marked to the close every session, the
    round-trip cost charged at each exit. Benchmarks: NIFTY 50 and the equal-weight universe from the same day."""
    closed = [t for t in trades if t["status"] in ("CLOSED", "OPEN")]
    if not closed:
        return {"trades": 0, "note": "No candidate trades in the archive yet"}
    by_day: Dict[date, List[Dict]] = {}
    for t in sorted(closed, key=lambda t: (t["t_in"], -(t["rs63"] or -1e9))):
        by_day.setdefault(_d(t["t_in"]), []).append(t)
    start = min(by_day)
    days = [d for d in ew_days if d >= start]
    cash, held, curve, log = float(capital), {}, [], []
    for d in days:
        for sym in [s for s, p in held.items() if p["out"] <= d and p["status"] == "CLOSED"]:
            p = held.pop(sym)
            px = p["entry"] * (1 + p["gross"] / 100)
            cash += p["qty"] * px - p["qty"] * p["entry"] * COST
            log.append(p["qty"] * (px - p["entry"]) - p["qty"] * p["entry"] * COST)
        value = cash + sum(p["qty"] * closes[s].get(d, p["mark"]) for s, p in held.items())
        for t in by_day.get(d, []):
            if len(held) >= slots or t["sym"] in held:
                continue
            price = opens.get(t["sym"], {}).get(d)
            if not price:
                continue
            qty = int(min(value / slots, cash) // price)
            if qty <= 0:
                continue
            cash -= qty * price
            held[t["sym"]] = {"qty": qty, "entry": price, "mark": price, "out": _d(t["t_out"]), "gross": t["gross"], "status": t["status"]}
        for s, p in held.items():
            p["mark"] = closes[s].get(d, p["mark"])
        curve.append((d, cash + sum(p["qty"] * p["mark"] for p in held.values())))
    if len(curve) < 2:
        return {"trades": len(log), "note": "Too few sessions since the first candidate trade"}
    base_ew = _level(ew_days, ew, start)
    nifty_days = sorted(nifty)
    n0 = nifty.get(nifty_days[bisect.bisect_right(nifty_days, start) - 1]) if nifty_days and nifty_days[0] <= start else None
    out_curve, out_nifty, out_ew = [], [], []
    for d, v in curve:
        out_curve.append([d.isoformat(), v / capital * 100])
        e = _level(ew_days, ew, d)
        out_ew.append([d.isoformat(), e / base_ew * 100 if e and base_ew else None])
        k = bisect.bisect_right(nifty_days, d) - 1
        out_nifty.append([d.isoformat(), nifty[nifty_days[k]] / n0 * 100 if n0 and k >= 0 else None])
    return {"start": start.isoformat(), "trades": len(log), "open": len(held), "win": 100 * sum(x > 0 for x in log) / len(log) if log else None,
            "metrics": metrics([v for _, v in out_curve], days), "nifty": metrics([v for _, v in out_nifty], days),
            "ew": metrics([v for _, v in out_ew], days), "curve": _thin(out_curve), "curve_nifty": _thin(out_nifty), "curve_ew": _thin(out_ew)}


def _thin(rows: List[list], keep: int = 260) -> List[list]:
    step = max(1, math.ceil(len(rows) / keep))
    return rows[::step] + ([rows[-1]] if (len(rows) - 1) % step else [])


def metrics(levels: List[Optional[float]], days: List[date]) -> Dict:
    pts = [(d, v) for d, v in zip(days, levels) if v]
    if len(pts) < 2:
        return {}
    v = np.array([p[1] for p in pts], float)
    years = max((pts[-1][0] - pts[0][0]).days / 365.25, 1 / 365.25)
    r = np.diff(v) / v[:-1]
    by_year: Dict[int, list] = {}
    for d, x in pts:
        by_year.setdefault(d.year, []).append(x)
    first = {y: (by_year[y - 1][-1] if y - 1 in by_year else xs[0]) for y, xs in by_year.items()}
    return {"total": (v[-1] / v[0] - 1) * 100, "cagr": ((v[-1] / v[0]) ** (1 / years) - 1) * 100 if years >= 0.5 else None,
            "max_dd": float((v / np.maximum.accumulate(v) - 1).min() * 100),
            "sharpe": float(r.mean() / r.std() * math.sqrt(252)) if len(r) > 2 and r.std() else None,
            "years": {y: (xs[-1] / first[y] - 1) * 100 for y, xs in sorted(by_year.items())}, "span_years": years}


def _bucket(x: Optional[float], edges: Sequence[float], labels: Sequence[str]) -> str:
    if x is None:
        return "Unknown"
    for e, lab in zip(edges, labels):
        if x < e:
            return lab
    return labels[-1]


def profile(trades: List[Dict], sectors: Dict[str, str], turnover: Dict[str, Optional[float]], min_n: int = 8) -> Dict:
    """Which kinds of stocks the candidate's own trades (market filter on) did best in."""
    ts = [t for t in trades if t["status"] == "CLOSED" and t["mkt_up"]]
    keys = {
        "Sector": lambda t: sectors.get(t["sym"]) or "Others",
        "Liquidity (median turnover)": lambda t: _bucket((turnover.get(t["sym"]) or 0) / 1e7, (10, 30, 100),
                                                         ("Under ₹10 cr/day", "₹10–30 cr/day", "₹30–100 cr/day", "₹100 cr+/day")),
        "Base width (risk to stop)": lambda t: _bucket(t["risk"], (6, 9, 13), ("Tight (< 6%)", "6–9%", "9–13%", "Wide (> 13%)")),
        "Strength vs NIFTY (63 sessions)": lambda t: _bucket(t["rs63"], (0, 15, 30), ("Weaker than NIFTY", "RS 0–15", "RS 15–30", "RS 30+ (leaders)")),
    }
    out = {}
    for title, fn in keys.items():
        g: Dict[str, List[float]] = {}
        for t in ts:
            g.setdefault(fn(t), []).append(t["net"])
        rows = [{"k": k, "n": len(v), "avg": sum(v) / len(v), "win": 100 * sum(x > 0 for x in v) / len(v)} for k, v in g.items() if len(v) >= min_n]
        out[title] = sorted(rows, key=lambda r: -r["avg"])
    return {"groups": out, "trades": len(ts), "min_n": min_n}


def best_stocks(trades: List[Dict], sectors: Dict[str, str], min_n: int = 2, top: int = 25) -> List[Dict]:
    g: Dict[str, List[float]] = {}
    for t in trades:
        if t["status"] == "CLOSED" and t["mkt_up"]:
            g.setdefault(t["sym"], []).append(t["net"])
    rows = [{"sym": s, "n": len(v), "avg": sum(v) / len(v), "total": sum(v), "win": 100 * sum(x > 0 for x in v) / len(v),
             "sector": sectors.get(s)} for s, v in g.items() if len(v) >= min_n]
    return sorted(rows, key=lambda r: -r["avg"])[:top]


# ------------------------------------------------------------------------------------------------ one stock (chart)
def trades_for(symbol: str, rule: Optional[str] = None, mode: Optional[str] = None, bars: Optional[List[dict]] = None,
               nifty: Optional[List[dict]] = None) -> Dict:
    rule = rule if rule in RULES else CANDIDATE["rule"]
    mode = mode if mode in exits_for(rule) else (CANDIDATE["exit"] if rule == CANDIDATE["rule"] else "trail3")
    if bars is None:
        got = load_bars([symbol, NIFTY])
        bars, nifty = got.get(symbol, []), got.get(NIFTY, [])
    if len(bars) < MIN_BARS:
        raise ValueError(f"{symbol} needs {MIN_BARS} archived daily bars for a swing read (has {len(bars)})")
    f = features(bars, regime_table(nifty or []))
    ts = walk(f, rule, mode)
    closed = [t for t in ts if t["status"] == "CLOSED"]
    state = setup_state(f) if rule == CANDIDATE["rule"] else None
    if state and ts and ts[-1]["status"] in ("SIGNAL", "OPEN"):
        # The trade's own levels replace the setup's next trigger (a SIGNAL buys at the next open, near this close).
        last = ts[-1]
        state = {**{k: v for k, v in state.items() if k not in ("trigger", "dist_pct", "vol_need")}, "state": last["status"],
                 **{k: last[k] for k in ("entry", "stop", "target")}, "risk_pct": (last["entry"] - last["stop"]) / last["entry"] * 100}
    show = bars[-320:]
    first = len(bars) - len(show)
    for t in ts:
        t["sym"] = symbol
        for key in ("i", "ie", "j"):
            if key in t:
                t[key + "_chart"] = t[key] - first
    return {"symbol": symbol, "rule": rule, "exit": mode, "exit_name": EXITS[mode], "rules": list(RULES), "exits": exits_for(rule),
            "description": RULES[rule][0].__doc__, "cost_pct": COST * 100, "state": state, "trades": ts,
            "bars": [{k: b[k] for k in ("t", "o", "h", "l", "c")} for b in show],
            "summary": {"n": len(closed), "win": 100 * sum(t["net"] > 0 for t in closed) / len(closed) if closed else None,
                        "avg_R": _avg(t["R"] for t in closed), "total_R": sum(t["R"] for t in closed),
                        "net": sum(t["net"] for t in closed)}}


# ----------------------------------------------------------------------------------------------- background runs
_PROC = {"p": None}
_START_LOCK = threading.Lock()
_LATEST = {"at": 0.0, "ts": None}
STALE_BEAT = 180


def latest_bar() -> Optional[float]:
    """Newest daily bar in candles.db (cached a few minutes)."""
    if time.time() - _LATEST["at"] < 300:
        return _LATEST["ts"]
    path = RUNTIME / "candles.db"
    ts = None
    if path.exists():
        with data.readonly(path) as db:
            ts = db.execute("SELECT max(ts) FROM candles WHERE timeframe=1440").fetchone()[0]
    _LATEST.update(at=time.time(), ts=ts)
    return ts


def running() -> bool:
    p = _PROC["p"]
    if p is not None and p.poll() is None:
        return True
    st = service.read(STATUS, {})
    return bool(st.get("running") and time.time() - st.get("beat", 0) < STALE_BEAT)


def start(reason: str = "manual") -> bool:
    """Start the study in a child process unless one runs."""
    with _START_LOCK:
        if running():
            return False
        service.write(STATUS, {"running": True, "beat": time.time(), "started": time.time(), "reason": reason, "done": 0, "total": None})
        _PROC["p"] = subprocess.Popen([sys.executable, "-m", "india_terminal.swing_lab"], cwd=ROOT, stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                      creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        return True


def summary(refresh: bool = False) -> Dict:
    """The stored study, plus its run status. Starts a run when there is none, when a newer session has closed since
    the last one, or on request (`refresh`, at most every 10 minutes)."""
    doc = service.read(RESULT, {})
    st = service.read(STATUS, {})
    newest = latest_bar()
    stale = not doc or (newest and doc.get("session") and _d(newest).isoformat() > doc["session"])
    started = False
    if not running():
        recent = time.time() - max(st.get("started", 0), doc.get("built", 0)) < 600
        if (stale and not st.get("error")) or (refresh and not recent):
            started = start("refresh" if refresh else "stale")
        elif refresh and recent:
            st = {**st, "note": "The study ran less than 10 minutes ago"}
    return {**doc, "status": {**service.read(STATUS, {}), "running": running(), "started_now": started,
                              "note": st.get("note")}, "available": bool(doc)}


def main() -> None:
    def beat(done: int, total: int) -> None:
        service.write(STATUS, {**service.read(STATUS, {}), "running": True, "beat": time.time(), "done": done, "total": total})
    try:
        result = run(beat)
        from .quant_api import clean
        service.write(RESULT, clean(result))
        service.write(STATUS, {**service.read(STATUS, {}), "running": False, "beat": time.time(), "finished": time.time(), "error": None})
    except Exception as exc:                          # recorded for the page, then re-raised for the log
        service.write(STATUS, {**service.read(STATUS, {}), "running": False, "beat": time.time(), "finished": time.time(),
                               "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
        raise


if __name__ == "__main__":
    main()
