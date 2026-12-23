"""Research "potential" ranking of the whole universe (Scanner page). Not a buy list.

Cross-sectional factors from the Indian-market literature (docs/INDIA_ALGOS_RESEARCH.md), computed from
closed daily bars only, so it works outside market hours and without broker controls:

  resid_mom   residual momentum t-statistic vs NIFTY (12-1 months, beta from up to 3 years)   weight .30
  mom_score   NIFTY200 Momentum 30-style: mean of 6m and 12m return / annual volatility       weight .25
  high52      close / highest high of 252 sessions (George & Hwang 52-week-high effect)         weight .15
  low_vol     minus 252-session volatility (low-volatility anomaly; evidence in India mixed)    weight .15
  delivery    average delivery % of the last 5 sessions minus the 20-session average            weight .15
Each factor is winsorised at the 2nd/98th percentile and z-scored across stocks; missing factors are
skipped and the weights renormalised. Trend filter: a stock below its 200-day average is listed but
flagged. Trading still needs the live scanner controls and a promoted Lab strategy.
"""
from __future__ import annotations

import math
import time
from typing import Dict, List, Optional

import numpy as np

WEIGHTS = {"resid_mom": .30, "mom_score": .25, "high52": .15, "low_vol": .15, "delivery": .15}
_CACHE = {"at": 0.0, "value": None}


def _z(values: Dict[str, float]) -> Dict[str, float]:
    if len(values) < 10:
        return {}
    arr = np.array(list(values.values()), dtype=float)
    lo, hi = np.percentile(arr, [2, 98])
    arr = np.clip(arr, lo, hi)
    sd = arr.std()
    if sd <= 0:
        return {}
    mu = arr.mean()
    return {k: float((v - mu) / sd) for k, v in zip(values, arr)}


def factors_for(bars: List[dict], nifty: List[dict], delivery: Dict[str, float]) -> Optional[Dict[str, float]]:
    from .india_rules import align, momentum_score, residual_momentum, _day
    if len(bars) < 260:
        return None
    close = [b["c"] for b in bars]
    out: Dict[str, float] = {}
    ms = momentum_score(close)[-1]
    if ms is not None:
        out["mom_score"] = ms
    if nifty:
        rm = residual_momentum(close, align(bars, nifty))[-1]
        if rm is not None:
            out["resid_mom"] = rm
    out["high52"] = close[-1] / max(b["h"] for b in bars[-252:])
    logs = np.diff(np.log(np.array(close[-253:], dtype=float)))
    out["low_vol"] = -float(logs.std(ddof=1) * math.sqrt(252))
    if delivery:
        days = [_day(b["t"]) for b in bars[-20:]]
        vals = [delivery[d] for d in days if d in delivery]
        if len(vals) >= 10:
            out["delivery"] = float(np.mean(vals[-5:]) - np.mean(vals))
    sma200 = float(np.mean(close[-200:]))
    out["_above200"] = float(close[-1] > sma200)
    out["_ret_1m"] = close[-1] / close[-22] - 1
    out["_vol"] = -out["low_vol"]
    return out


def python_rank(now=None) -> Dict:
    """The reference for rust/src/potential.rs; also the fallback without the Rust core."""
    from . import data, service, universe
    from .india_rules import NIFTY
    members = universe.members()
    nifty = data.candles(NIFTY, "1d", now=now)
    path = data.RUNTIME / "candles.db"
    raw: Dict[str, Dict[str, float]] = {}
    if path.exists() and members:
        import sqlite3
        from contextlib import closing
        delivery = {}
        if universe.DB.exists():
            with closing(sqlite3.connect(universe.DB)) as db:
                for d, s, v in db.execute("SELECT day, symbol, delivery_pct FROM daily WHERE delivery_pct IS NOT NULL"):
                    delivery.setdefault(s, {})[d] = v
        with data.readonly(path) as db:
            for sym in members:
                f = factors_for(service.records(sym, "1d", limit=800, db=db, now=now), nifty, delivery.get(sym, {}))
                if f:
                    raw[sym] = f
    zs = {k: _z({s: f[k] for s, f in raw.items() if k in f}) for k in WEIGHTS}
    rows = []
    for sym, f in raw.items():
        parts = {k: zs[k][sym] for k in WEIGHTS if sym in zs[k]}
        if not parts:
            continue
        w = sum(WEIGHTS[k] for k in parts)
        score = sum(WEIGHTS[k] * v for k, v in parts.items()) / w
        rows.append({"symbol": sym, "score": round(score, 3), "z": {k: round(v, 2) for k, v in parts.items()},
                     "resid_mom": f.get("resid_mom"), "mom_score": f.get("mom_score"), "high52": f["high52"],
                     "vol": f["_vol"], "delivery_shift": f.get("delivery"), "ret_1m": f["_ret_1m"],
                     "above200": bool(f["_above200"])})
    rows.sort(key=lambda r: -r["score"])
    for i, r in enumerate(rows):
        r["rank"] = i + 1
    return {"count": len(rows), "universe": len(members), "nifty_bars": len(nifty), "rows": rows}


def rank(max_age: float = 1800.0) -> Dict:
    """Ranked universe with factor z-scores; cached for 30 minutes (daily data changes once a day)."""
    if _CACHE["value"] and time.time() - _CACHE["at"] < max_age:
        return _CACHE["value"]
    from . import rustcore
    found = rustcore.run("potential", python_rank)
    doc = {"as_of": time.time(), "count": found["count"], "universe": found["universe"], "weights": WEIGHTS,
           "nifty_bars": found["nifty_bars"], "rows": found["rows"], "method": __doc__}
    _CACHE.update(at=time.time(), value=doc)
    return doc
