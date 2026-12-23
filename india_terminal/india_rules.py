"""India-specific Lab candidates (docs/INDIA_ALGOS_RESEARCH.md). Long only, decided at bar t's close.

They face the same promotion gate as every other candidate; nothing here is trusted on published
evidence alone. Each uses only information available at bar t:

  resid_mom       Residual momentum (Blitz, Huij & Martens; NSE evidence: arXiv 2302.13245). Daily stock
                  returns regressed on NIFTY 50 over up to 756 sessions (min 504); score = t-statistic of the
                  residuals from t-252 to t-21. Long while score > 1 and NIFTY > its 200-day average; exit when
                  score < 0 or NIFTY < its 200-day average (the crash filter).
  mom_score       NIFTY200 Momentum 30-style score: mean of 6- and 12-month price return divided by annual
                  volatility. Long while score > 1 and close > SMA200; exit score < 0.25 or close < SMA200.
  low_vol         Low volatility (NIFTY Low Volatility 30 idea, single-stock form): 252-day volatility in the
                  lowest 30% of its own 3-year history and close > SMA200; exit above the 70th percentile.
  delivery_accum  Delivery-% accumulation (NSE bhavcopy DELIV_PER): today's delivery % at least 10 points
                  above its 20-session average on an up close above SMA50; hold 10 sessions or until close
                  < SMA50. Only sessions with a cached bhavcopy count.
  sector_rs       Sector rotation: the stock's NIFTY sector index beats NIFTY 50 over 63 sessions and is above
                  its 50-day average, and the stock is above its own 50-day average.
  tom             Turn of month: long after closes in the last 5 calendar days of a month until the 3rd day
                  of the next (about the last 3 + first 3 sessions); calendar only, no future bars.
  gap_go / gap_fade  (5m / 15m only) First bar of the session: gap up >= 1% that closes above its open, or gap
                  down >= 1.5% that closes above its open (reversal). Flat before the 15:15 IST square-off.
"""
from __future__ import annotations

import math
from datetime import datetime
from typing import Dict, List, Optional, Sequence

import numpy as np

from .indicators import sma
from .market import IST

NIFTY = "NSE:NIFTY50-INDEX"
SECTOR_INDEX = {"Technology": "NIFTYIT", "Financials": "NIFTYFINSERVICE", "Healthcare": "NIFTYPHARMA",
                "Energy & Utilities": "NIFTYENERGY", "FMCG": "NIFTYFMCG", "Automobile": "NIFTYAUTO",
                "Metals & Mining": "NIFTYMETAL"}
NAMES = {"resid_mom": "Residual momentum vs NIFTY", "mom_score": "NIFTY200 Momentum-style score",
         "low_vol": "Low volatility regime", "delivery_accum": "Delivery % accumulation",
         "sector_rs": "Sector relative strength", "tom": "Turn of month", "gap_go": "Gap and go (first bar)",
         "gap_fade": "Gap-down reversal (first bar)"}


def _day(t) -> str:
    return datetime.fromtimestamp(t, IST).date().isoformat()


def align(bars: Sequence[dict], other: Sequence[dict]) -> List[Optional[float]]:
    """Close of `other` on each bar's session date. A date missing from `other` carries its last known
    close forward (past data only), so one gap never poisons the moving averages after it."""
    m = {_day(b["t"]): b["c"] for b in other}
    out, last = [], None
    for b in bars:
        v = m.get(_day(b["t"]))
        last = v if v is not None else last
        out.append(last)
    return out


def _hold(n: int, enter, exit_, start: int = 0) -> List[int]:
    pos, cur, held = [0] * n, 0, 0
    for i in range(start, n):
        if cur == 0 and enter(i):
            cur, held = 1, 0
        elif cur == 1:
            held += 1
            if exit_(i, held):
                cur = 0
        pos[i] = cur
    return pos


# ------------------------------------------------------------------------------------------- daily
def residual_momentum(close: Sequence[float], index: Sequence[Optional[float]], reg: int = 756, look: int = 252,
                      skip: int = 21, min_reg: int = 504) -> List[Optional[float]]:
    """Blitz, Huij & Martens: beta and alpha from up to 36 months (min 24) of daily returns against NIFTY;
    score = t-statistic of the residuals from t-252 to t-21. Estimating over a longer window than the
    scoring window matters: over a single window OLS residuals sum to zero by construction."""
    n = len(close)
    out: List[Optional[float]] = [None] * n
    r = np.full(n, np.nan)
    m = np.full(n, np.nan)
    for i in range(1, n):
        if close[i - 1] > 0 and index[i] and index[i - 1]:
            r[i] = math.log(close[i] / close[i - 1])
            m[i] = math.log(index[i] / index[i - 1])
    for i in range(min_reg + 1, n):
        lo = max(1, i - reg + 1)
        y, x = r[lo:i + 1], m[lo:i + 1]
        ok = ~(np.isnan(y) | np.isnan(x))
        if ok.sum() < min_reg * 0.8:
            continue
        xv, yv = x[ok], y[ok]
        var = xv.var()
        if var <= 0:
            continue
        beta = ((xv - xv.mean()) * (yv - yv.mean())).mean() / var
        alpha = yv.mean() - beta * xv.mean()
        resid = (r[i - look + 1:i - skip + 1] - (alpha + beta * m[i - look + 1:i - skip + 1]))
        resid = resid[~np.isnan(resid)]
        sd = resid.std(ddof=1) if len(resid) > 20 else 0
        if sd > 0:
            out[i] = float(resid.sum() / (sd * math.sqrt(len(resid))))
    return out


def momentum_score(close: Sequence[float]) -> List[Optional[float]]:
    n, out = len(close), [None] * len(close)
    logs = [math.log(close[i] / close[i - 1]) if i and close[i - 1] > 0 else 0.0 for i in range(n)]
    for i in range(252, n):
        sd = float(np.std(logs[i - 251:i + 1], ddof=1)) * math.sqrt(252)
        if sd > 0:
            out[i] = ((close[i] / close[i - 126] - 1) / sd + (close[i] / close[i - 252] - 1) / sd) / 2
    return out


def vol_percentile(close: Sequence[float], n: int = 252, hist: int = 756) -> List[Optional[float]]:
    logs = [math.log(close[i] / close[i - 1]) if i and close[i - 1] > 0 else 0.0 for i in range(len(close))]
    vol = [None] * len(close)
    for i in range(n, len(close)):
        vol[i] = float(np.std(logs[i - n + 1:i + 1], ddof=1))
    out = [None] * len(close)
    for i in range(n + 120, len(close)):
        past = [v for v in vol[max(n, i - hist):i + 1] if v is not None]
        if len(past) >= 120:
            out[i] = sum(v <= vol[i] for v in past) / len(past)
    return out


def positions_daily(bars: Sequence[dict], nifty: Sequence[dict] = (), delivery: Dict[str, float] = None,
                    sector: Sequence[dict] = ()) -> Dict[str, List[int]]:
    close = [b["c"] for b in bars]
    n = len(close)
    s50, s200 = sma(close, 50), sma(close, 200)
    out: Dict[str, List[int]] = {}
    idx = align(bars, nifty) if nifty else [None] * n
    first = next((i for i, v in enumerate(idx) if v is not None), n)
    idx_sma = [None] * first + sma(idx[first:], 200) if first < n else [None] * n
    market_up = [idx[i] is not None and idx_sma[i] is not None and idx[i] > idx_sma[i] for i in range(n)]
    rm = residual_momentum(close, idx) if nifty else [None] * n
    out["resid_mom"] = _hold(n, lambda i: rm[i] is not None and rm[i] > 1 and market_up[i],
                             lambda i, h: rm[i] is None or rm[i] < 0 or not market_up[i])
    ms = momentum_score(close)
    out["mom_score"] = _hold(n, lambda i: ms[i] is not None and ms[i] > 1 and s200[i] is not None and close[i] > s200[i],
                             lambda i, h: ms[i] is None or ms[i] < .25 or s200[i] is None or close[i] < s200[i])
    vp = vol_percentile(close)
    out["low_vol"] = _hold(n, lambda i: vp[i] is not None and vp[i] < .3 and s200[i] is not None and close[i] > s200[i],
                           lambda i, h: vp[i] is None or vp[i] > .7 or s200[i] is None or close[i] < s200[i])
    deliv = [None] * n
    if delivery:
        deliv = [delivery.get(_day(b["t"])) for b in bars]

    def deliv_signal(i):
        if deliv[i] is None or i < 20 or s50[i] is None:
            return False
        past = [d for d in deliv[i - 20:i] if d is not None]
        return len(past) >= 10 and deliv[i] >= sum(past) / len(past) + 10 and close[i] > close[i - 1] and close[i] > s50[i]
    out["delivery_accum"] = _hold(n, deliv_signal, lambda i, h: h >= 10 or s50[i] is None or close[i] < s50[i])
    if sector and nifty:
        sec = align(bars, sector)
        f = next((i for i, v in enumerate(sec) if v is not None), n)
        sec_s50 = [None] * f + sma(sec[f:], 50) if f < n else [None] * n

        def rs(i):
            if i < 63 or None in (sec[i], sec[i - 63], idx[i], idx[i - 63]) or s50[i] is None:
                return None
            return (sec[i] / sec[i - 63]) - (idx[i] / idx[i - 63])
        out["sector_rs"] = _hold(n, lambda i: (rs(i) or 0) > 0 and sec_s50[i] is not None and sec[i] > sec_s50[i] and close[i] > s50[i],
                                 lambda i, h: (rs(i) or 0) <= 0 or s50[i] is None or close[i] < s50[i])
    else:
        out["sector_rs"] = [0] * n                       # no sector index: counted as a trial, never trades
    out["tom"] = turn_of_month(bars)
    return out


def turn_of_month(bars: Sequence[dict], last_days: int = 5, first_days: int = 3) -> List[int]:
    """Long after the close of any session in the last 5 calendar days of a month, until the close of the
    3rd calendar day of the next (roughly the last 3 + first 3 sessions). Uses each bar's own date only."""
    import calendar
    out = []
    for b in bars:
        d = datetime.fromtimestamp(b["t"], IST).date()
        days = calendar.monthrange(d.year, d.month)[1]
        out.append(int(d.day > days - last_days or d.day < first_days))
    return out


# ----------------------------------------------------------------------------------------- intraday
def positions_intraday(bars: Sequence[dict], interval_minutes: int = 15, flat_by: str = "15:15") -> Dict[str, List[int]]:
    """Decided at the first bar's close; held until the bar after which the next one would end past the
    MIS square-off time. Uses the clock, never the number of bars left in the session."""
    n = len(bars)
    go, fade = [0] * n, [0] * n
    hh, mm = map(int, flat_by.split(":"))
    cutoff = hh * 60 + mm
    day = prev_close = None
    state = {"go": 0, "fade": 0}
    for i, b in enumerate(bars):
        dt = datetime.fromtimestamp(b["t"], IST)
        minute = dt.hour * 60 + dt.minute
        if dt.date() != day:                               # first bar of a new session
            day = dt.date()
            gap = b["o"] / prev_close - 1 if prev_close else 0.0
            green = b["c"] > b["o"]
            state = {"go": int(prev_close is not None and gap >= .01 and green),
                     "fade": int(prev_close is not None and gap <= -.015 and green)}
        if minute + 2 * interval_minutes > cutoff:         # the next bar would end after the square-off
            state = {"go": 0, "fade": 0}
        go[i], fade[i] = state["go"], state["fade"]
        prev_close = b["c"]
    return {"gap_go": go, "gap_fade": fade}


def positions(bars: Sequence[dict], interval: str, context: Optional[dict] = None) -> Dict[str, tuple]:
    """{key: (name, position list)} for the Lab. `context` may hold nifty, sector and delivery data."""
    ctx = context or {}
    if interval in ("5m", "15m"):
        got = positions_intraday(bars, 5 if interval == "5m" else 15)
    elif interval == "1d":
        got = positions_daily(bars, ctx.get("nifty") or (), ctx.get("delivery"), ctx.get("sector") or ())
    else:
        return {}
    return {k: (NAMES[k], v) for k, v in got.items()}


def context(symbol: Optional[str]) -> dict:
    """NIFTY 50 and sector-index daily bars plus the stock's delivery-% history, from the local archive."""
    if not symbol:
        return {}
    from . import data, universe
    ctx = {"nifty": data.candles(NIFTY, "1d"), "delivery": universe.delivery_series(symbol)}
    try:                                              # point-in-time quarterly results (fundamentals.py), when stored
        from . import fundamentals
        ctx["results"] = fundamentals.history(symbol)
    except Exception:
        ctx["results"] = []
    sector = next((r.get("sector") for r in data.instruments() if r["symbol"] == symbol), None)
    if sector in SECTOR_INDEX:
        ctx["sector"] = data.candles(f"NSE:{SECTOR_INDEX[sector]}-INDEX", "1d")
    return ctx
