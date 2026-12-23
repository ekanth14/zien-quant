"""Quant analytics for one NSE stock (Desk panel). Closed daily bars only; descriptive, not a forecast of returns.

  beta, correlation     vs NIFTY 50 over 252 sessions (and correlation over the last 60)
  relative strength     63-session return minus NIFTY's
  volatility            annualised from 21 / 63 / 252 daily log returns
  GARCH(1,1)            variance-targeted: omega = (1 - a - b) * sample variance; (a, b) chosen by maximum
                        Gaussian likelihood on a grid; reports the next-session volatility forecast
  VaR / CVaR 95%        historical, one session, from the last 500 returns
  Amihud illiquidity    mean |return| / rupee turnover over 60 sessions, per Rs 1 crore
  delivery %            latest and 20-session average (NSE bhavcopy)
  drawdown              maximum over 252 sessions and current distance from the 252-session high
  Hurst exponent        rescaled-range estimate on 252 returns (> 0.5 trending, < 0.5 mean-reverting)
  half-Kelly            0.5 * mean / variance of daily returns, clipped to [0, 1]; buy-and-hold, informational
"""
from __future__ import annotations

import math
from typing import Dict, List, Optional

import numpy as np

from . import native


def _logs(close: List[float]) -> np.ndarray:
    c = np.asarray(close, dtype=float)
    return np.diff(np.log(c))


def garch11(r: np.ndarray) -> Optional[Dict[str, float]]:
    r = r[-1000:] - r[-1000:].mean()
    if len(r) < 250:
        return None
    var = float(r.var())
    if var <= 0:                                                               # the price never moved
        return None
    r = r.tolist()
    buf = native.buffer(r)
    _, a, b = min((native.garch11_nll(r, (1 - a - b) * var, a, b, buf), a, b)
                  for a in (0.02, 0.04, 0.06, 0.08, 0.10, 0.13, 0.16, 0.20)
                  for b in (0.70, 0.75, 0.80, 0.84, 0.87, 0.90, 0.92, 0.94, 0.96) if a + b < 0.999)
    w, h_next = (1 - a - b) * var, var
    for x in r:
        h_next = w + a * x * x + b * h_next
    return {"alpha": a, "beta": b, "persistence": a + b, "next_vol_annual": math.sqrt(h_next * 252),
            "long_run_vol_annual": math.sqrt(var * 252)}


def hurst(r: np.ndarray) -> Optional[float]:
    r = r[-252:]
    if len(r) < 128:
        return None
    sizes, rs = [], []
    for n in (8, 16, 32, 64, 128):
        chunks = [r[i:i + n] for i in range(0, len(r) - n + 1, n)]
        vals = []
        for c in chunks:
            dev = np.cumsum(c - c.mean())
            s = c.std(ddof=1)
            if s > 0:
                vals.append((dev.max() - dev.min()) / s)
        if vals:
            sizes.append(math.log(n))
            rs.append(math.log(np.mean(vals)))
    if len(sizes) < 3:
        return None
    return float(np.polyfit(sizes, rs, 1)[0])


def analyze(bars: List[dict], nifty: List[dict], delivery: Dict[str, float]) -> Dict:
    from .india_rules import _day, align
    if len(bars) < 64:
        raise ValueError("Need at least 64 daily bars for analytics")
    close = [b["c"] for b in bars]
    r = _logs(close)
    out: Dict = {"bars": len(bars)}
    for n in (21, 63, 252):
        if len(r) >= n:
            out[f"vol_{n}"] = float(r[-n:].std(ddof=1) * math.sqrt(252))
    if nifty:
        idx = align(bars, nifty)
        m = np.array([math.log(idx[i] / idx[i - 1]) if idx[i] and idx[i - 1] else np.nan for i in range(1, len(idx))])
        for n in (252, 60):
            y, x = r[-n:], m[-n:]
            ok = ~np.isnan(x)
            if ok.sum() > n * 0.8:
                c = np.corrcoef(y[ok], x[ok])[0, 1]
                out[f"corr_{n}"] = float(c)
                if n == 252:
                    out["beta"] = float(np.cov(y[ok], x[ok])[0, 1] / x[ok].var(ddof=1))
        if len(close) > 63 and idx[-64] and idx[-1]:
            out["rel_strength_63"] = (close[-1] / close[-64]) - (idx[-1] / idx[-64])
    g = garch11(r)
    if g:
        out["garch"] = g
    tail = r[-500:]
    if len(tail) >= 100:
        q = float(np.percentile(tail, 5))
        out["var95"] = math.expm1(q)
        out["cvar95"] = math.expm1(float(tail[tail <= q].mean()))
    window = bars[-60:]
    rets = np.abs(r[-60:])
    turnover = np.array([b["c"] * b["v"] for b in window[-len(rets):]], dtype=float)
    ok = turnover > 0
    if ok.sum() >= 30:
        out["amihud_per_cr"] = float((rets[ok] / turnover[ok]).mean() * 1e7)
    peak = max(b["h"] for b in bars[-252:])
    out["from_high_252"] = close[-1] / peak - 1
    eq = np.asarray(close[-252:], dtype=float)
    out["max_dd_252"] = float((eq / np.maximum.accumulate(eq) - 1).min())
    h = hurst(r)
    if h is not None:
        out["hurst"] = h
    mu, var = float(r[-252:].mean()), float(r[-252:].var(ddof=1))
    out["half_kelly"] = max(0.0, min(1.0, 0.5 * mu / var)) if var > 0 else None
    out["sharpe_252"] = mu / math.sqrt(var) * math.sqrt(252) if var > 0 else None
    if delivery:
        days = [_day(b["t"]) for b in bars[-20:]]
        vals = [delivery[d] for d in days if d in delivery]
        if vals:
            out["delivery_last"] = vals[-1]
            out["delivery_avg20"] = float(np.mean(vals))
    return out
