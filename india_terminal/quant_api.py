"""GET /api/quant/<route> for the Quant page: money flow, the five-strategy blueprint, backtests and formula tools.

The web server holds no broker keys: everything here reads the archive, the money-flow snapshots the chart-feed
worker stores, and the paper ledger. Results are cached briefly; responses are made JSON-safe (no NaN / inf).
"""
from __future__ import annotations

import math
import threading
import time
from datetime import datetime
from functools import lru_cache
from typing import Dict

import numpy as np

from . import blueprint, moneyflow, service
from . import quant_formulas as Q
from .market import IST

_LOCK = threading.Lock()
_CACHE: Dict[str, tuple] = {}
_LOCKS: Dict[str, threading.Lock] = {}


def clean(x):
    """JSON-safe copy: non-finite floats -> None, numpy scalars -> Python, tuples -> lists."""
    if isinstance(x, dict):
        return {str(k): clean(v) for k, v in x.items()}
    if isinstance(x, (list, tuple)):
        return [clean(v) for v in x]
    if isinstance(x, (np.floating, float)):
        v = float(x)
        return v if math.isfinite(v) else None
    if isinstance(x, (np.integer,)):
        return int(x)
    if isinstance(x, np.bool_):
        return bool(x)
    if isinstance(x, np.ndarray):
        return clean(x.tolist())
    return x


def cached(key: str, ttl: float, fn):
    now = time.time()
    hit = _CACHE.get(key)
    if hit and now - hit[0] < ttl:
        return hit[1]
    with _LOCK:
        lock = _LOCKS.setdefault(key, threading.Lock())
    with lock:                                        # one computation per key; other keys are not held up
        hit = _CACHE.get(key)
        if hit and time.time() - hit[0] < ttl:
            return hit[1]
        value = clean(fn())
        _CACHE[key] = (time.time(), value)
        return value


def num(args: Dict, key: str, default: float, lo: float, hi: float) -> float:
    raw = args.get(key)
    try:
        v = float(raw) if raw not in (None, "") else default
    except ValueError:
        raise ValueError(f"{key} must be a number")
    if not math.isfinite(v) or not lo <= v <= hi:
        raise ValueError(f"{key} must be between {lo:g} and {hi:g}")
    return v


def get(route: str, args: Dict, ledger) -> Dict:
    if route == "moneyflow":
        return cached(f"mf:{int(time.time() // 30)}", 30, moneyflow.board)
    if route == "blueprint":
        report = None
        if ledger is not None:                        # only for a signed-in session (P&L stays private)
            try:
                report = ledger.report()
            except Exception:
                report = None
        return cached(f"bp:{ledger is not None}", 300, lambda: blueprint.evaluate(report))
    if route == "backtest":
        sid = args.get("strategy", "").upper()
        if sid not in blueprint.BACKTESTS:
            raise ValueError("strategy must be S1, S2, S4 or S5 (S3 needs intraday index history)")
        gated = args.get("gated", "1") != "0"
        fn = (lambda: blueprint.backtest2(gated)) if sid == "S2" else blueprint.BACKTESTS[sid]
        return cached(f"bt:{sid}:{gated}:{datetime.now(IST).date()}", 6 * 3600, fn)
    if route == "formula":
        return clean(formula(args.get("name", ""), args))
    raise KeyError("Unknown quant route")


def formula(name: str, a: Dict) -> Dict:
    if name == "costs":
        seg = a.get("segment", "futures")
        if seg not in Q.SEGMENTS:
            raise ValueError("segment must be delivery, intraday, futures, futures_pre or options")
        units = num(a, "units", 0, 0, 1e6) or None
        return Q.round_trip_cost(seg, num(a, "value", 1690000, 1, 1e11), int(num(a, "legs", 1, 1, 8)), units,
                                 num(a, "slip_bps", 0, 0, 500), num(a, "slip_points", 0, 0, 100))
    if name == "dsr":
        return Q.deflated_sharpe(num(a, "sr", 1.5, -5, 10), int(num(a, "n", 50, 1, 100000)), num(a, "v", 0.25, 0.0001, 10),
                                 int(num(a, "t", 1260, 10, 100000)), num(a, "skew", 0, -10, 10), num(a, "kurt", 3, 1, 100),
                                 int(num(a, "periods", 252, 1, 365)))
    if name == "montecarlo":
        mu, vol = num(a, "mu", 0.1746, -0.5, 1), num(a, "vol", 0.1003, 0.01, 1)
        paths = int(num(a, "paths", 4000, 500, 20000))
        return cached(f"mc:{mu}:{vol}:{paths}", 3600, lambda: blueprint.monte_carlo_cached(round(mu, 6), round(vol, 6), paths))
    if name == "collateral":
        return Q.collateral_5050(num(a, "equity", 5500000, 0, 1e11), num(a, "cash", 4500000, 0, 1e11),
                                 num(a, "equity_haircut", 0.20, 0, 1), num(a, "cash_haircut", 0.075, 0, 1),
                                 num(a, "peak", 0.35, 0, 1))
    if name == "bsm":
        kind = a.get("kind", "call")
        if kind not in ("call", "put"):
            raise ValueError("kind must be call or put")
        return Q.bsm(num(a, "spot", 26000, 1, 1e7), num(a, "strike", 26000, 1, 1e7), num(a, "dte", 6, 0, 3650) / 365,
                     num(a, "iv", 15, 0.1, 300) / 100, num(a, "rate", 6.5, -5, 30) / 100, kind)
    if name == "as":
        symbol = a.get("symbol", "RELIANCE").upper()
        bars = [b for b in blueprint.bars(symbol)][-61:]
        if len(bars) < 20:
            raise ValueError(f"{symbol} needs 20 daily bars in the archive")
        closes = np.array([b["c"] for b in bars], float)
        mid = float(closes[-1])
        row = moneyflow.load(datetime.now(IST).date())
        if row and row[-1]["rows"].get(symbol):
            mid = row[-1]["rows"][symbol][0] or mid
        sigma_day = float(np.std(np.diff(closes), ddof=1))               # rupees per session
        out = Q.avellaneda_stoikov(mid, num(a, "inventory", 0, -1e6, 1e6), num(a, "gamma", 0.1, 1e-4, 10),
                                   sigma_day, num(a, "horizon", 1, 0.01, 10), num(a, "k", 1.5, 1e-3, 1000))
        return {**out, "symbol": symbol, "mid": mid, "sigma_per_session": sigma_day}
    if name == "vrp":
        return cached(f"vrp:{datetime.now(IST).date()}", 3600, vrp_history)
    if name == "impact":
        # A synthetic 5-level book from spread and depth the controls sweep stores, when present.
        symbol = a.get("symbol", "RELIANCE").upper()
        row = service.read("controls.json", {}).get("symbols", {}).get(symbol, {})
        if not row.get("bid") or not row.get("ask") or not row.get("depth"):
            raise ValueError(f"no order-book snapshot for {symbol} (the controls sweep reads the 25 most liquid books in session)")
        size = num(a, "value", 2500000, 1000, 1e10)
        per_level = row["depth"] / 2 / 5
        asks = [(row["ask"] * (1 + 0.0002 * i), per_level / (row["ask"] * (1 + 0.0002 * i))) for i in range(5)]
        bids = [(row["bid"] * (1 - 0.0002 * i), per_level / (row["bid"] * (1 - 0.0002 * i))) for i in range(5)]
        return {"symbol": symbol, "impact_cost_pct": Q.impact_cost(asks, bids, size), "bid": row["bid"], "ask": row["ask"],
                "book_value": row["depth"], "imbalance": row.get("imbalance"),
                "note": "levels spread 2 bp apart with the stored depth split evenly (the sweep keeps totals, not the ladder)"}
    raise ValueError("unknown formula")


def vrp_history() -> Dict:
    """India VIX implied variance against Nifty's realised variance (10 and 21 sessions), with the note's t-test on
    daily variances: implied (VIX/100)^2 / 252 vs the next session's squared log return."""
    nifty, vix = blueprint.series(blueprint.NIFTY), blueprint.series(blueprint.VIX)
    days = sorted(set(nifty) & set(vix))
    if len(days) < 40:
        return {"error": "needs Nifty and India VIX history"}
    closes = np.array([nifty[d]["c"] for d in days], float)
    r = np.diff(np.log(closes))
    out, iv_d, rv_d = [], [], []
    for i in range(21, len(days)):
        v = vix[days[i]]["c"]
        rv10 = float(np.std(r[i - 10:i], ddof=1) * math.sqrt(252))
        rv21 = float(np.std(r[i - 21:i], ddof=1) * math.sqrt(252))
        out.append([days[i].isoformat(), v, rv10 * 100, rv21 * 100])
        if i < len(r):
            iv_d.append((v / 100) ** 2 / 252)
            rv_d.append(r[i] ** 2)
    t = Q.vrp_tstat(iv_d, rv_d)
    last = out[-1]
    step = max(1, len(out) // 200)
    return {"series": out[::step] + ([out[-1]] if (len(out) - 1) % step else []), "tstat": t,
            "latest": {"date": last[0], "vix": last[1], "rv10": last[2], "rv21": last[3],
                       "vrp_points": last[1] - last[2], "ratio": last[1] / last[2] if last[2] else None}}
