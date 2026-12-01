"""Portfolio risk analytics for a basket of NSE stocks (closed daily bars).

Correlation structure, Ledoit-Wolf shrunk covariance, and four long-only
weightings: equal, inverse volatility, minimum variance and equal risk
contribution (risk parity). Weights are estimated on the same history they are
evaluated on, so the statistics are descriptive, not a forecast.
"""
from __future__ import annotations

import math
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from typing import Any, Callable, Dict, List, Optional, Sequence

from action_desk import IST, Candle, InsufficientData, fetch_candles

LOOKBACK = 252


def _day(t: float) -> str:
    return datetime.fromtimestamp(t, IST).date().isoformat()


def aligned_returns(series: Dict[str, Sequence[Candle]], lookback: int = LOOKBACK):
    closes = {s: {_day(x["t"]): x["c"] for x in c if x.get("closed", True)} for s, c in series.items()}
    common = sorted(set.intersection(*(set(v) for v in closes.values()))) if closes else []
    common = common[-(lookback + 1):]
    if len(common) < 61:
        raise InsufficientData(f"Only {len(common)} common trading days across the basket")
    rets = {s: [closes[s][b] / closes[s][a] - 1 for a, b in zip(common, common[1:])] for s in closes}
    return common[1:], rets


def covariance(rets: Dict[str, List[float]], symbols: List[str]):
    n = len(rets[symbols[0]])
    means = {s: sum(rets[s]) / n for s in symbols}
    X = [[rets[s][t] - means[s] for s in symbols] for t in range(n)]
    k = len(symbols)
    S = [[sum(X[t][i] * X[t][j] for t in range(n)) / n for j in range(k)] for i in range(k)]
    # Ledoit-Wolf (2004) shrinkage toward mu * I.
    mu = sum(S[i][i] for i in range(k)) / k
    d2 = sum((S[i][j] - (mu if i == j else 0.0)) ** 2 for i in range(k) for j in range(k))
    b2 = 0.0
    for t in range(n):
        b2 += sum((X[t][i] * X[t][j] - S[i][j]) ** 2 for i in range(k) for j in range(k))
    b2 = min(d2, b2 / n ** 2)
    delta = b2 / d2 if d2 else 0.0
    shrunk = [[(1 - delta) * S[i][j] + (delta * mu if i == j else 0.0) for j in range(k)] for i in range(k)]
    return shrunk, S, delta


def _mv(cov, w):
    return [sum(cov[i][j] * w[j] for j in range(len(w))) for i in range(len(w))]


def portfolio_vol(cov, w) -> float:
    return math.sqrt(max(0.0, sum(a * b for a, b in zip(w, _mv(cov, w)))))


def _project_simplex(v: List[float], cap: float) -> List[float]:
    """Euclidean projection onto {w >= 0, sum w = 1, w <= cap} by bisection on the shift."""
    lo, hi = min(v) - 1.0, max(v)
    for _ in range(100):
        tau = (lo + hi) / 2
        s = sum(min(cap, max(0.0, x - tau)) for x in v)
        lo, hi = (tau, hi) if s > 1 else (lo, tau)
    return [min(cap, max(0.0, x - (lo + hi) / 2)) for x in v]


def min_variance(cov, cap: float = 0.25, iters: int = 3000) -> List[float]:
    k = len(cov)
    cap = max(cap, 1.0 / k)
    w = [1.0 / k] * k
    lr = 1.0 / max(sum(abs(x) for x in row) for row in cov)
    for _ in range(iters):
        g = _mv(cov, w)
        w = _project_simplex([wi - lr * gi for wi, gi in zip(w, g)], cap)
    return w


def risk_parity(cov, iters: int = 500) -> List[float]:
    k = len(cov)
    w = [1.0 / math.sqrt(cov[i][i]) for i in range(k)]
    s = sum(w)
    w = [x / s for x in w]
    for _ in range(iters):
        m = _mv(cov, w)
        total = sum(a * b for a, b in zip(w, m))
        rc = [w[i] * m[i] / total for i in range(k)]
        w = [w[i] * math.sqrt((1.0 / k) / rc[i]) if rc[i] > 0 else w[i] for i in range(k)]
        s = sum(w)
        w = [x / s for x in w]
        if max(abs(r - 1.0 / k) for r in rc) < 1e-6:
            break
    return w


def risk_contributions(cov, w) -> List[float]:
    m = _mv(cov, w)
    total = sum(a * b for a, b in zip(w, m))
    return [w[i] * m[i] / total if total else 0.0 for i in range(len(w))]


def first_eigen(corr) -> tuple:
    k = len(corr)
    v = [1.0] * k
    lam = 0.0
    for _ in range(300):
        u = _mv(corr, v)
        lam = math.sqrt(sum(x * x for x in u))
        v = [x / lam for x in u]
    return lam, v


def evaluate(name: str, w: List[float], cov, symbols, rets, days) -> Dict[str, Any]:
    n = len(days)
    port = [sum(w[i] * rets[s][t] for i, s in enumerate(symbols)) for t in range(n)]
    eq, peak, mdd, curve = 1.0, 1.0, 0.0, []
    for r in port:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
        curve.append(eq)
    m = sum(port) / n
    sd = math.sqrt(sum((x - m) ** 2 for x in port) / (n - 1))
    vols = [math.sqrt(cov[i][i]) for i in range(len(w))]
    pv = portfolio_vol(cov, w)
    rc = risk_contributions(cov, w)
    top = max(range(len(w)), key=lambda i: rc[i])
    return {
        "name": name, "weights": dict(zip(symbols, w)), "risk_contrib": dict(zip(symbols, rc)),
        "ann_vol": pv * math.sqrt(252), "realised_vol": sd * math.sqrt(252), "return": eq - 1,
        "sharpe": m / sd * math.sqrt(252) if sd else None, "max_dd": mdd,
        "diversification_ratio": sum(a * b for a, b in zip(w, vols)) / pv if pv else None,
        "effective_n": 1 / sum(x * x for x in w), "top_risk": symbols[top], "top_risk_share": rc[top],
        "curve": curve[::max(1, n // 200)] + [curve[-1]],
    }


def analyze(series: Dict[str, Sequence[Candle]], benchmark: Optional[Sequence[Candle]] = None,
            names: Optional[Dict[str, Dict[str, Any]]] = None) -> Dict[str, Any]:
    days, rets = aligned_returns(series)
    names = names or {}
    lam, vec = None, None
    symbols = sorted(rets)
    cov, sample, delta = covariance(rets, symbols)
    k = len(symbols)
    vols = [math.sqrt(sample[i][i]) for i in range(k)]
    corr = [[sample[i][j] / (vols[i] * vols[j]) if vols[i] and vols[j] else 0.0 for j in range(k)] for i in range(k)]
    lam, vec = first_eigen(corr)
    # Order the heatmap by loading on the first principal component.
    order = sorted(range(k), key=lambda i: -vec[i])
    pairs = [(corr[i][j], symbols[i], symbols[j]) for i in range(k) for j in range(i + 1, k)]
    pairs.sort()
    bench_beta = {}
    if benchmark:
        bmap = {_day(x["t"]): x["c"] for x in benchmark if x.get("closed", True)}
        idx = [i for i in range(1, len(days)) if days[i] in bmap and days[i - 1] in bmap]
        if len(idx) >= 60:
            br = [bmap[days[i]] / bmap[days[i - 1]] - 1 for i in idx]
            mb = sum(br) / len(br)
            vb = sum((x - mb) ** 2 for x in br)
            for s in symbols:
                sr = [rets[s][i] for i in idx]
                ms = sum(sr) / len(sr)
                bench_beta[s] = sum((a - ms) * (b - mb) for a, b in zip(sr, br)) / vb if vb else None
    inv = [1 / v for v in vols]
    inv = [x / sum(inv) for x in inv]
    weightings = [
        evaluate("Equal weight", [1.0 / k] * k, cov, symbols, rets, days),
        evaluate("Inverse volatility", inv, cov, symbols, rets, days),
        evaluate("Minimum variance", min_variance(cov), cov, symbols, rets, days),
        evaluate("Risk parity", risk_parity(cov), cov, symbols, rets, days),
    ]
    stocks = [{"symbol": s, "name": names.get(s, {}).get("name", s), "sector": names.get(s, {}).get("sector", ""),
               "ann_vol": vols[i] * math.sqrt(252), "return": math.prod(1 + r for r in rets[s]) - 1,
               "beta": bench_beta.get(s), "pc1_loading": vec[i],
               "avg_corr": (sum(corr[i]) - 1) / (k - 1) if k > 1 else None} for i, s in enumerate(symbols)]
    return {
        "from": days[0], "to": days[-1], "days": len(days), "symbols": [symbols[i] for i in order],
        "correlation": [[corr[i][j] for j in order] for i in order],
        "avg_correlation": sum(p[0] for p in pairs) / len(pairs) if pairs else None,
        "pc1_share": lam / k, "shrinkage": delta,
        "most_correlated": [{"a": a, "b": b, "corr": c} for c, a, b in pairs[-5:][::-1]],
        "least_correlated": [{"a": a, "b": b, "corr": c} for c, a, b in pairs[:5]],
        "stocks": stocks, "weightings": weightings,
        "curve_days": days[::max(1, len(days) // 200)] + [days[-1]],
        "note": "Weights use the same year of data they are scored on (in-sample). Long-only, max 25% per stock for minimum variance.",
    }


def analyze_symbols(symbols: Sequence[str], names=None,
                    fetch: Callable[[str], List[Candle]] = lambda s: fetch_candles(s, "1d")) -> Dict[str, Any]:
    if len(symbols) < 2:
        raise InsufficientData("Choose at least two stocks")
    errors, series = [], {}

    def load(s):
        try:
            return s, fetch(s), None
        except Exception as exc:
            return s, None, str(exc)[:160]

    with ThreadPoolExecutor(max_workers=8) as pool:
        for s, c, err in pool.map(load, list(symbols) + ["^NSEI"]):
            if c:
                series[s] = c
            else:
                errors.append({"symbol": s, "error": err})
    bench = series.pop("^NSEI", None)
    if len(series) < 2:
        raise InsufficientData("Fewer than two stocks have history")
    out = analyze(series, bench, names)
    out["errors"] = errors
    return out
