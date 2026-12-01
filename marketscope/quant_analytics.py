"""Per-stock quant analytics on closed candles. Descriptive research, not advice.

Sections: return distribution, volatility estimators and regime, GARCH(1,1),
tail risk, drawdowns, market relation (CAPM vs NIFTY 50), statistical character
(Hurst, ADF, variance ratio, autocorrelation), trend strength (ADX), Monte Carlo
and seasonality. Hot loops run in C++ through ``native`` when available.
"""
from __future__ import annotations

import math
from datetime import datetime
from statistics import NormalDist
from typing import Any, Dict, List, Optional, Sequence

import native
from action_desk import IST, INTERVALS, Candle, InsufficientData, sma

N = NormalDist()
MIN_BARS = 120


# ---------------------------------------------------------------- helpers
def _mean(x: Sequence[float]) -> float:
    return sum(x) / len(x)


def _std(x: Sequence[float], ddof: int = 1) -> float:
    if len(x) <= ddof:
        return 0.0
    m = _mean(x)
    return math.sqrt(sum((v - m) ** 2 for v in x) / (len(x) - ddof))


def _quantile(x: Sequence[float], q: float) -> float:
    s = sorted(x)
    if not s:
        return math.nan
    pos = q * (len(s) - 1)
    lo, hi = math.floor(pos), math.ceil(pos)
    return s[lo] + (s[hi] - s[lo]) * (pos - lo)


def _ols(y: Sequence[float], xs: Sequence[Sequence[float]]):
    """Least squares with intercept via normal equations. Returns (coef, t-stats, resid)."""
    n, k = len(y), len(xs) + 1
    X = [[1.0] + [col[i] for col in xs] for i in range(n)]
    xtx = [[sum(X[r][a] * X[r][b] for r in range(n)) for b in range(k)] for a in range(k)]
    xty = [sum(X[r][a] * y[r] for r in range(n)) for a in range(k)]
    inv = _invert(xtx)
    if inv is None:
        return None
    beta = [sum(inv[a][b] * xty[b] for b in range(k)) for a in range(k)]
    resid = [y[r] - sum(beta[a] * X[r][a] for a in range(k)) for r in range(n)]
    s2 = sum(e * e for e in resid) / max(1, n - k)
    tstats = [beta[a] / math.sqrt(s2 * inv[a][a]) if s2 > 0 and inv[a][a] > 0 else math.nan for a in range(k)]
    return beta, tstats, resid


def _invert(m: List[List[float]]) -> Optional[List[List[float]]]:
    n = len(m)
    a = [row[:] + [1.0 if i == j else 0.0 for j in range(n)] for i, row in enumerate(m)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(a[r][col]))
        if abs(a[piv][col]) < 1e-14:
            return None
        a[col], a[piv] = a[piv], a[col]
        p = a[col][col]
        a[col] = [v / p for v in a[col]]
        for r in range(n):
            if r != col and a[r][col]:
                f = a[r][col]
                a[r] = [v - f * w for v, w in zip(a[r], a[col])]
    return [row[n:] for row in a]


def chi2_sf(x: float, k: int) -> float:
    """Survival function of chi-square via the regularised lower incomplete gamma series."""
    if x <= 0:
        return 1.0
    s, a = k / 2.0, x / 2.0
    term = total = 1.0 / s
    for n in range(1, 500):
        term *= a / (s + n)
        total += term
        if term < total * 1e-12:
            break
    lower = math.exp(-a + s * math.log(a) - math.lgamma(s)) * total
    return max(0.0, min(1.0, 1.0 - lower))


def _day(t: float) -> str:
    return datetime.fromtimestamp(t, IST).date().isoformat()


# ---------------------------------------------------------------- sections
def distribution(r: Sequence[float], bpy: float) -> Dict[str, Any]:
    n, m, sd = len(r), _mean(r), _std(r)
    skew = sum((x - m) ** 3 for x in r) / n / sd ** 3 if sd else 0.0
    kurt = sum((x - m) ** 4 for x in r) / n / sd ** 4 - 3 if sd else 0.0
    jb = n / 6 * (skew ** 2 + kurt ** 2 / 4)
    lo, hi = _quantile(r, 0.005), _quantile(r, 0.995)
    bins = 31
    width = (hi - lo) / bins or 1e-9
    counts = [0] * bins
    for x in r:
        counts[min(bins - 1, max(0, int((x - lo) / width)))] += 1
    normal = [n * width * N.pdf(((lo + (i + 0.5) * width) - m) / sd) / sd if sd else 0 for i in range(bins)]
    return {
        "bars": n, "mean": m, "ann_return": (1 + m) ** bpy - 1, "ann_vol": sd * math.sqrt(bpy),
        "skew": skew, "excess_kurtosis": kurt, "jarque_bera": jb, "jb_p_value": chi2_sf(jb, 2),
        "best": max(r), "worst": min(r), "pct_up": sum(1 for x in r if x > 0) / n,
        "histogram": {"lo": lo, "width": width, "counts": counts, "normal": normal},
    }


def volatility(c: Sequence[Candle], bpy: float) -> Dict[str, Any]:
    O, H, L, C = ([x[k] for x in c] for k in ("o", "h", "l", "c"))
    lr = [math.log(C[i] / C[i - 1]) for i in range(1, len(C))]
    ann = math.sqrt(bpy)

    def window(w: int) -> Dict[str, float]:
        idx = range(len(C) - w, len(C))
        cc = _std(lr[-w:]) * ann
        park = math.sqrt(sum(math.log(H[i] / L[i]) ** 2 for i in idx) / (4 * w * math.log(2))) * ann
        gk = math.sqrt(max(0.0, sum(0.5 * math.log(H[i] / L[i]) ** 2 - (2 * math.log(2) - 1) * math.log(C[i] / O[i]) ** 2
                                    for i in idx) / w)) * ann
        rs = math.sqrt(max(0.0, sum(math.log(H[i] / C[i]) * math.log(H[i] / O[i]) + math.log(L[i] / C[i]) * math.log(L[i] / O[i])
                                    for i in idx) / w)) * ann
        on = [math.log(O[i] / C[i - 1]) for i in idx]
        oc = [math.log(C[i] / O[i]) for i in idx]
        kk = 0.34 / (1.34 + (w + 1) / (w - 1))
        yz_var = _std(on) ** 2 + kk * _std(oc) ** 2 + (1 - kk) * (rs / ann) ** 2
        return {"close_to_close": cc, "parkinson": park, "garman_klass": gk, "rogers_satchell": rs,
                "yang_zhang": math.sqrt(max(0.0, yz_var)) * ann}

    ewma = _std(lr[:30]) ** 2
    for x in lr[30:]:
        ewma = 0.94 * ewma + 0.06 * x * x
    short, long_ = window(20), window(min(120, len(C) - 2))
    ratio = short["garman_klass"] / long_["garman_klass"] if long_["garman_klass"] else None
    if ratio is None:
        regime, readiness = "UNKNOWN", None
    elif ratio < 0.65:
        regime, readiness = "COMPRESSION", min(98.0, 70 + (0.65 - ratio) * 100)
    elif ratio > 1.45:
        regime, readiness = "EXPANSION", None
    else:
        regime, readiness = "NORMAL", None
    # Rolling 20-bar close-to-close volatility for the chart.
    rolling = [None] * 20 + [_std(lr[i - 20:i]) * ann for i in range(20, len(lr) + 1)]
    return {"w20": short, "w_long": long_, "long_window": min(120, len(C) - 2), "ewma": math.sqrt(ewma) * ann,
            "compression_ratio": ratio, "regime": regime, "breakout_readiness": readiness,
            "rolling20": rolling[-260:], "rolling_t": [x["t"] for x in c][-260:]}


def garch(r: Sequence[float], bpy: float) -> Dict[str, Any]:
    """GARCH(1,1) by maximum likelihood with variance targeting; Nelder-Mead on (alpha, beta)."""
    r = list(r[-1500:])
    var = _std(r, 0) ** 2
    buf = native.buffer(r)

    def nll(p):
        a, b = p
        if a <= 0 or b <= 0 or a + b >= 0.999:
            return math.inf
        return native.garch11_nll(r, var * (1 - a - b), a, b, buf)

    best = min(((a, b) for a in (0.02, 0.05, 0.1, 0.15) for b in (0.7, 0.8, 0.88, 0.94)), key=nll)
    simplex = [list(best), [best[0] + 0.02, best[1]], [best[0], best[1] + 0.02]]
    for _ in range(200):
        simplex.sort(key=nll)
        cen = [(simplex[0][i] + simplex[1][i]) / 2 for i in range(2)]
        worst = simplex[2]
        refl = [cen[i] + (cen[i] - worst[i]) for i in range(2)]
        if nll(refl) < nll(simplex[0]):
            exp = [cen[i] + 2 * (cen[i] - worst[i]) for i in range(2)]
            simplex[2] = exp if nll(exp) < nll(refl) else refl
        elif nll(refl) < nll(simplex[1]):
            simplex[2] = refl
        else:
            con = [cen[i] + 0.5 * (worst[i] - cen[i]) for i in range(2)]
            if nll(con) < nll(worst):
                simplex[2] = con
            else:
                simplex = [simplex[0]] + [[simplex[0][i] + 0.5 * (p[i] - simplex[0][i]) for i in range(2)] for p in simplex[1:]]
        if abs(nll(simplex[0]) - nll(simplex[2])) < 1e-9:
            break
    a, b = min(simplex, key=nll)
    if not math.isfinite(nll((a, b))):
        return {"status": "DID_NOT_CONVERGE"}
    omega = var * (1 - a - b)
    m = _mean(r)
    h = var
    for x in r:
        h = omega + a * (x - m) ** 2 + b * h
    pers = a + b

    def avg_forecast(k):
        return sum(var + pers ** j * (h - var) for j in range(k)) / k

    return {"status": "OK", "omega": omega, "alpha": a, "beta": b, "persistence": pers,
            "half_life_bars": math.log(0.5) / math.log(pers) if 0 < pers < 1 else None,
            "long_run_vol": math.sqrt(var * bpy), "forecast_1": math.sqrt(h * bpy),
            "forecast_5": math.sqrt(avg_forecast(5) * bpy), "forecast_21": math.sqrt(avg_forecast(21) * bpy),
            "bars_used": len(r)}


def tail_risk(r: Sequence[float], closes: Sequence[float], bpy: float) -> Dict[str, Any]:
    m, sd = _mean(r), _std(r)
    n = len(r)
    skew = sum((x - m) ** 3 for x in r) / n / sd ** 3 if sd else 0
    kurt = sum((x - m) ** 4 for x in r) / n / sd ** 4 - 3 if sd else 0
    out: Dict[str, Any] = {}
    for conf in (0.95, 0.99):
        q = _quantile(r, 1 - conf)
        tail = [x for x in r if x <= q]
        z = N.inv_cdf(1 - conf)
        zcf = z + (z * z - 1) * skew / 6 + (z ** 3 - 3 * z) * kurt / 24 - (2 * z ** 3 - 5 * z) * skew ** 2 / 36
        key = int(conf * 100)
        out[f"var{key}_hist"] = q
        out[f"cvar{key}_hist"] = _mean(tail) if tail else q
        out[f"var{key}_normal"] = m + z * sd
        out[f"var{key}_cornish_fisher"] = m + zcf * sd
    peak, dd, under, longest, cur_len = closes[0], [], 0.0, 0, 0
    for p in closes:
        peak = max(peak, p)
        d = p / peak - 1
        dd.append(d)
        cur_len = cur_len + 1 if d < 0 else 0
        longest = max(longest, cur_len)
    downside = math.sqrt(sum(min(0.0, x) ** 2 for x in r) / n)
    gains, losses = sum(x for x in r if x > 0), -sum(x for x in r if x < 0)
    years = n / bpy
    cagr = (closes[-1] / closes[0]) ** (1 / years) - 1 if years > 0 else None
    mdd = min(dd)
    out.update({
        "max_drawdown": mdd, "current_drawdown": dd[-1], "longest_drawdown_bars": longest,
        "ulcer_index": math.sqrt(_mean([d * d for d in dd])), "cagr": cagr,
        "sharpe": m / sd * math.sqrt(bpy) if sd else None,
        "sortino": m / downside * math.sqrt(bpy) if downside else None,
        "calmar": cagr / abs(mdd) if cagr is not None and mdd < 0 else None,
        "omega": gains / losses if losses else None,
        "tail_ratio": abs(_quantile(r, 0.95) / _quantile(r, 0.05)) if _quantile(r, 0.05) else None,
        "underwater": dd[-260:],
    })
    return out


def market_relation(c: Sequence[Candle], bench: Sequence[Candle], bpy: float) -> Dict[str, Any]:
    bmap = {_day(x["t"]): x["c"] for x in bench}
    pairs = [(x["c"], bmap[_day(x["t"])]) for x in c if _day(x["t"]) in bmap]
    if len(pairs) < 60:
        return {"status": "INSUFFICIENT_OVERLAP", "overlap_bars": len(pairs)}
    rs = [pairs[i][0] / pairs[i - 1][0] - 1 for i in range(1, len(pairs))]
    rb = [pairs[i][1] / pairs[i - 1][1] - 1 for i in range(1, len(pairs))]
    ms, mb = _mean(rs), _mean(rb)
    cov = sum((a - ms) * (b - mb) for a, b in zip(rs, rb)) / (len(rs) - 1)
    vb, vs = _std(rb) ** 2, _std(rs) ** 2
    beta = cov / vb if vb else None
    corr = cov / math.sqrt(vb * vs) if vb and vs else None
    active = [a - b for a, b in zip(rs, rb)]
    te = _std(active) * math.sqrt(bpy)
    up = [(a, b) for a, b in zip(rs, rb) if b > 0]
    dn = [(a, b) for a, b in zip(rs, rb) if b < 0]
    roll = []
    for i in range(63, len(rs) + 1, 5):
        a, b = rs[i - 63:i], rb[i - 63:i]
        ma, mb2 = _mean(a), _mean(b)
        v = sum((y - mb2) ** 2 for y in b)
        roll.append(sum((x - ma) * (y - mb2) for x, y in zip(a, b)) / v if v else None)
    return {
        "status": "OK", "benchmark": "NIFTY 50", "overlap_bars": len(rs), "beta": beta, "correlation": corr,
        "r_squared": corr ** 2 if corr is not None else None,
        "alpha_ann": (ms - (beta or 0) * mb) * bpy,
        "tracking_error": te, "information_ratio": _mean(active) * bpy / te if te else None,
        "up_capture": _mean([a for a, _ in up]) / _mean([b for _, b in up]) if up else None,
        "down_capture": _mean([a for a, _ in dn]) / _mean([b for _, b in dn]) if dn else None,
        "relative_return_1y": (pairs[-1][0] / pairs[max(0, len(pairs) - 253)][0]) / (pairs[-1][1] / pairs[max(0, len(pairs) - 253)][1]) - 1,
        "rolling_beta_63": roll[-60:],
    }


def adx(c: Sequence[Candle], n: int = 14) -> Dict[str, Optional[float]]:
    if len(c) < 2 * n + 2:
        return {"adx": None, "plus_di": None, "minus_di": None}
    tr, pdm, mdm = [], [], []
    for i in range(1, len(c)):
        up, dn = c[i]["h"] - c[i - 1]["h"], c[i - 1]["l"] - c[i]["l"]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        tr.append(max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]), abs(c[i]["l"] - c[i - 1]["c"])))
    atr_, p, m = sum(tr[:n]), sum(pdm[:n]), sum(mdm[:n])
    dx = []
    pdi = mdi = 0.0
    for i in range(n, len(tr)):
        atr_ = atr_ - atr_ / n + tr[i]
        p = p - p / n + pdm[i]
        m = m - m / n + mdm[i]
        pdi, mdi = 100 * p / atr_, 100 * m / atr_
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0)
    a = _mean(dx[:n])
    for x in dx[n:]:
        a = (a * (n - 1) + x) / n
    return {"adx": a, "plus_di": pdi, "minus_di": mdi}


def character(c: Sequence[Candle]) -> Dict[str, Any]:
    C = [x["c"] for x in c]
    lr = [math.log(C[i] / C[i - 1]) for i in range(1, len(C))]
    y = [math.log(p) for p in C][-750:]
    dy = [y[i] - y[i - 1] for i in range(1, len(y))]
    adf = _ols(dy[1:], [y[1:-1], dy[:-1]])
    adf_t = adf[1][1] if adf else None
    lam = adf[0][1] if adf else None
    # Variance ratio VR(q) with homoskedastic z-statistic (Lo-MacKinlay).
    q, x = 5, lr[-750:]
    n = len(x)
    mu = _mean(x)
    v1 = sum((v - mu) ** 2 for v in x) / (n - 1)
    sums = [sum(x[i - q + 1:i + 1]) for i in range(q - 1, n)]
    vq = sum((s - q * mu) ** 2 for s in sums) / (q * (n - q + 1) * (1 - q / n)) if n > q else math.nan
    vr = vq / v1 if v1 else math.nan
    vr_z = (vr - 1) / math.sqrt(2 * (2 * q - 1) * (q - 1) / (3 * q * n)) if v1 else math.nan
    acf = []
    m = _mean(x)
    den = sum((v - m) ** 2 for v in x)
    for k in range(1, 6):
        acf.append(sum((x[i] - m) * (x[i - k] - m) for i in range(k, n)) / den if den else 0.0)
    lb = n * (n + 2) * sum(a * a / (n - k) for k, a in enumerate(acf, start=1))
    hurst = native.hurst_rs(lr[-1024:])
    trend = adx(c)
    memory = None if hurst is None else "TRENDING" if hurst > 0.55 else "MEAN_REVERTING" if hurst < 0.45 else "RANDOM_WALK"
    return {
        "hurst": hurst, "memory": memory,
        "adf_t": adf_t, "adf_critical": {"1%": -3.43, "5%": -2.86, "10%": -2.57},
        "stationary_5pct": adf_t is not None and adf_t < -2.86,
        "mean_reversion_half_life": (-math.log(2) / lam) if lam is not None and lam < 0 else None,
        "variance_ratio_5": vr, "variance_ratio_z": vr_z,
        "autocorrelation": acf, "ljung_box_q5": lb, "ljung_box_p": chi2_sf(lb, 5),
        **trend,
        "trend_strength": None if trend["adx"] is None else ("STRONG" if trend["adx"] > 25 else "WEAK" if trend["adx"] < 20 else "MODERATE"),
    }


def monte_carlo(r: Sequence[float], horizon: int, paths: int = 4000, seed: int = 2026) -> Dict[str, Any]:
    rets, dds = native.bootstrap(list(r[-1250:]), horizon, paths, seed)
    pct = lambda xs: {str(p): _quantile(xs, p / 100) for p in (5, 25, 50, 75, 95)}
    return {"horizon_bars": horizon, "paths": paths, "return": pct(rets), "max_drawdown": pct(dds),
            "p_loss": sum(1 for x in rets if x < 0) / paths, "p_dd_20": sum(1 for d in dds if d <= -0.20) / paths,
            "method": "IID bootstrap of historical bar returns"}


def seasonality(c: Sequence[Candle]) -> Dict[str, Any]:
    by_dow: Dict[int, List[float]] = {}
    by_month: Dict[int, List[float]] = {}
    for i in range(1, len(c)):
        d = datetime.fromtimestamp(c[i]["t"], IST)
        r = c[i]["c"] / c[i - 1]["c"] - 1
        by_dow.setdefault(d.weekday(), []).append(r)
    months: Dict[str, List[float]] = {}
    for x in c:
        months.setdefault(datetime.fromtimestamp(x["t"], IST).strftime("%Y-%m"), []).append(x["c"])
    keys = sorted(months)
    for a, b in zip(keys, keys[1:]):
        by_month.setdefault(int(b[5:]), []).append(months[b][-1] / months[a][-1] - 1)
    names = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]
    mnames = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
    return {
        "weekday": [{"label": names[k], "mean": _mean(v), "hit": sum(1 for x in v if x > 0) / len(v), "n": len(v)}
                    for k, v in sorted(by_dow.items()) if k < 5],
        "month": [{"label": mnames[k - 1], "mean": _mean(v), "hit": sum(1 for x in v if x > 0) / len(v), "n": len(v)}
                  for k, v in sorted(by_month.items())],
        "note": "Calendar averages are descriptive; few observations per month make them unreliable.",
    }


def analyze(candles: Sequence[Candle], interval: str = "1d", benchmark: Optional[Sequence[Candle]] = None) -> Dict[str, Any]:
    c = [x for x in candles if x.get("closed", True)]
    if len(c) < MIN_BARS:
        raise InsufficientData(f"Analytics need {MIN_BARS} closed bars, have {len(c)}")
    bpy = INTERVALS.get(interval, INTERVALS["1d"])[2]
    C = [x["c"] for x in c]
    r = [C[i] / C[i - 1] - 1 for i in range(1, len(C))]
    lr = [math.log(C[i] / C[i - 1]) for i in range(1, len(C))]
    s200 = sma(C, 200)
    vol = volatility(c, bpy)
    char = character(c)
    regime = []
    if s200[-1] is not None:
        regime.append("Above 200-bar average" if C[-1] > s200[-1] else "Below 200-bar average")
    regime.append({"COMPRESSION": "Volatility squeeze", "EXPANSION": "Volatility expanding", "NORMAL": "Normal volatility"}.get(vol["regime"], ""))
    if char["trend_strength"]:
        side = "up" if (char["plus_di"] or 0) > (char["minus_di"] or 0) else "down"
        regime.append(f"{char['trend_strength'].title()} {side}-trend (ADX {char['adx']:.0f})")
    if char["memory"]:
        regime.append({"TRENDING": "Persistent returns", "MEAN_REVERTING": "Mean-reverting returns",
                       "RANDOM_WALK": "Random-walk-like returns"}[char["memory"]])
    horizon = {"1d": 252, "1wk": 52, "1h": 7 * 21}.get(interval, 252)
    return {
        "interval": interval, "as_of": c[-1]["t"], "from": c[0]["t"], "bars": len(c), "price": C[-1],
        "engine": native.backend(),
        "regime": [x for x in regime if x],
        "distribution": distribution(r, bpy),
        "volatility": vol,
        "garch": garch(lr, bpy),
        "risk": tail_risk(r, C, bpy),
        "market": market_relation(c, benchmark, bpy) if benchmark else {"status": "UNAVAILABLE"},
        "character": char,
        "monte_carlo": monte_carlo(r, horizon),
        "seasonality": seasonality(c) if interval == "1d" else None,
        "underwater_t": [x["t"] for x in c][-260:],
    }
