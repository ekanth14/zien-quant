"""Formulas from the research note "Quantitative Anatomy of the NSE and Indian Stock Market" (Dec 2026).

Pure functions only (no I/O), each checked in test_quant_formulas.py against the note's own worked numbers where it
gives them: the post-April 2026 NSE cost and breakeven table, the Deflated Sharpe table, the three-sleeve portfolio
statistics and the 50:50 collateral example. Research only, not investment advice.

  costs ............ round_trip_cost              (Section 2: STT, exchange, SEBI, stamp, GST, DP, brokerage, slippage)
  microstructure ... avellaneda_stoikov, order_flow_imbalance, book_imbalance, impact_cost   (Sections 3, 5)
  dispersion ....... implied_correlation                                                     (Section 3)
  factors .......... zscores, nse_normalized_momentum, factor_composite                      (Section 4A, Strategy 1)
  volatility ....... variance_risk_premium, vrp_tstat, bsm, strike_for_delta                 (Section 4B, Strategy 2)
  stat-arb ......... ou_fit, generalized_hurst, adf, engle_granger, benjamini_hochberg       (Section 4C, Strategy 4)
  events ........... sue                                                                    (Strategy 5A)
  validation ....... expected_max_sharpe, deflated_sharpe, probabilistic_sharpe              (Section 5)
  portfolio ........ portfolio_stats, kelly, collateral_5050, drawdown_exposure, monte_carlo (Section 7)
  regimes .......... regime_rule, GaussianHMM                                                (Strategy 1)
"""
from __future__ import annotations

import math
from statistics import NormalDist
from typing import Dict, List, Optional, Sequence, Tuple

import numpy as np

NORMAL = NormalDist()
EULER_GAMMA = 0.5772156649015329

# ------------------------------------------------------------------------------------------------------------ costs
# NSE schedule from 1 Mar 2026 (IPFT folded into exchange charges) and Budget 2026 STT from 1 Apr 2026.
SEGMENTS = {
    #               STT buy, STT sell, exchange (each side), stamp (buy side)
    "delivery":     (0.001, 0.001, 0.0000307, 0.00015),
    "intraday":     (0.0, 0.00025, 0.0000307, 0.00003),
    "futures":      (0.0, 0.0005, 0.0000183, 0.00002),
    "futures_pre":  (0.0, 0.0002, 0.0000183, 0.00002),     # before 1 Apr 2026 (0.02 % futures STT)
    "options":      (0.0, 0.0015, 0.0003553, 0.00003),     # on premium
}
SEBI_PER_CRORE = 10.0
GST = 0.18
BROKERAGE_PER_ORDER = 20.0      # flat discount brokerage for intraday and F&O; equity delivery is free
DP_PER_SALE = 13.5              # depository charge per scrip sold from demat (delivery only), plus GST


def round_trip_cost(segment: str, leg_value: float, legs: int = 1, units: Optional[float] = None,
                    slip_bps: float = 0.0, slip_points: float = 0.0, brokerage: Optional[float] = None) -> Dict:
    """All-in cost of buying and selling `legs` positions of `leg_value` rupees each (premium for options).

    Slippage is one-way: `slip_bps` of value (cash) or `slip_points` per unit per leg (F&O), paid on entry and exit.
    With `units` (contract quantity) the breakeven is also given in index points (per leg for options)."""
    if segment not in SEGMENTS:
        raise ValueError(f"segment must be one of {sorted(SEGMENTS)}")
    stt_buy, stt_sell, exchange, stamp = SEGMENTS[segment]
    buy = sell = leg_value * legs
    turnover = buy + sell
    orders = 2 * legs
    if brokerage is None:
        brokerage = 0.0 if segment == "delivery" else BROKERAGE_PER_ORDER * orders
    stt = buy * stt_buy + sell * stt_sell
    exch = turnover * exchange
    sebi = turnover / 1e7 * SEBI_PER_CRORE
    stamp_duty = buy * stamp
    gst = GST * (brokerage + exch + sebi)
    dp = DP_PER_SALE * (1 + GST) * legs if segment == "delivery" else 0.0
    other = exch + sebi + stamp_duty + gst + dp
    explicit = stt + other + brokerage
    slippage = slip_bps / 1e4 * turnover + (slip_points * units * 2 * legs if units else 0.0)
    all_in = explicit + slippage
    out = {"segment": segment, "stt": stt, "exchange": exch, "sebi": sebi, "stamp": stamp_duty, "gst": gst, "dp": dp,
           "other": other, "brokerage": brokerage, "explicit": explicit, "slippage": slippage, "all_in": all_in,
           "explicit_bps": explicit / buy * 1e4, "all_in_bps": all_in / buy * 1e4,
           "explicit_pct": explicit / buy * 100, "all_in_pct": all_in / buy * 100}
    if units:
        out["explicit_points"] = explicit / (units * legs)
        out["breakeven_points"] = all_in / (units * legs)
    return out


# --------------------------------------------------------------------------------------------- microstructure
def avellaneda_stoikov(mid: float, inventory: float, gamma: float, sigma: float, horizon: float, k: float) -> Dict:
    """Avellaneda & Stoikov (2008): reservation price r = s - q*gamma*sigma^2*(T-t), optimal total spread
    delta = gamma*sigma^2*(T-t) + (2/gamma)*ln(1 + gamma/k). sigma in price units per unit time of `horizon`."""
    if gamma <= 0 or k <= 0 or sigma < 0 or horizon < 0:
        raise ValueError("gamma and k must be positive; sigma and horizon non-negative")
    reservation = mid - inventory * gamma * sigma ** 2 * horizon
    spread = gamma * sigma ** 2 * horizon + (2 / gamma) * math.log(1 + gamma / k)
    return {"reservation": reservation, "spread": spread, "bid": reservation - spread / 2,
            "ask": reservation + spread / 2, "skew": reservation - mid}


def order_flow_imbalance(books: Sequence[Tuple[float, float, float, float]]) -> Dict:
    """Cont, Kukanov & Stoikov (2014) order-flow imbalance from successive best quotes (bid, bid_qty, ask, ask_qty):
    e_n = 1[Pb_n >= Pb_n-1] qb_n - 1[Pb_n <= Pb_n-1] qb_n-1 - 1[Pa_n <= Pa_n-1] qa_n + 1[Pa_n >= Pa_n-1] qa_n-1."""
    events = []
    for (pb0, qb0, pa0, qa0), (pb, qb, pa, qa) in zip(books, books[1:]):
        e = (qb if pb >= pb0 else 0) - (qb0 if pb <= pb0 else 0) - (qa if pa <= pa0 else 0) + (qa0 if pa >= pa0 else 0)
        events.append(e)
    return {"events": events, "ofi": float(sum(events))}


def book_imbalance(bid_qty: float, ask_qty: float) -> Optional[float]:
    """Order-book imbalance (bid - ask) / (bid + ask), in [-1, 1]."""
    total = bid_qty + ask_qty
    return (bid_qty - ask_qty) / total if total > 0 else None


def impact_cost(asks: Sequence[Tuple[float, float]], bids: Sequence[Tuple[float, float]], order_value: float,
                side: str = "buy") -> Optional[float]:
    """NSE impact cost (%) of executing `order_value` rupees against the visible book: (execution VWAP - ideal price)
    / ideal price x 100 for a buy (ideal = best bid/ask mid), mirrored for a sell. None if the book is too thin."""
    if not asks or not bids:
        return None
    ideal = (asks[0][0] + bids[0][0]) / 2
    levels = asks if side == "buy" else bids
    remaining, qty, spent = order_value, 0.0, 0.0
    for price, size in levels:
        take = min(size, remaining / price)
        qty += take
        spent += take * price
        remaining -= take * price
        if remaining <= 1e-9:
            break
    if remaining > 1e-6:
        return None
    vwap = spent / qty
    return (vwap - ideal) / ideal * 100 if side == "buy" else (ideal - vwap) / ideal * 100


def implied_correlation(index_vol: float, weights: Sequence[float], vols: Sequence[float]) -> Optional[float]:
    """Average correlation implied by index variance: rho = (sigma_I^2 - sum w_i^2 s_i^2) / (sum_{i!=j} w_i w_j s_i s_j)."""
    w, s = np.asarray(weights, float), np.asarray(vols, float)
    own = float(np.sum(w ** 2 * s ** 2))
    cross = float(np.sum(w * s) ** 2 - own)
    return (index_vol ** 2 - own) / cross if cross > 0 else None


# ------------------------------------------------------------------------------------------------------ factors
def zscores(values: Sequence[Optional[float]], winsor: Tuple[float, float] = (2, 98)) -> List[Optional[float]]:
    """Cross-sectional z-scores after winsorising at the given percentiles; None stays None."""
    arr = np.array([np.nan if v is None else float(v) for v in values])
    ok = np.isfinite(arr)
    if ok.sum() < 3:
        return [None] * len(arr)
    lo, hi = np.percentile(arr[ok], winsor)
    clipped = np.clip(arr, lo, hi)
    mu, sd = np.nanmean(clipped[ok]), np.nanstd(clipped[ok])
    return [None if not ok[i] or sd == 0 else float((clipped[i] - mu) / sd) for i in range(len(arr))]


def nse_normalized_momentum(r12: Sequence[float], r6: Sequence[float], vol: Sequence[float]) -> List[Optional[float]]:
    """NSE momentum-index method: momentum ratios R12/sigma and R6/sigma (returns to month-end M-1, sigma = 1-year
    annualised daily log-return volatility), z-scored, averaged, re-standardised to Z, then normalised to
    1 + Z (Z >= 0) or 1 / (1 - Z) (Z < 0). Constituent weight = free-float market cap x this score."""
    ratio12 = [a / v if v else None for a, v in zip(r12, vol)]
    ratio6 = [a / v if v else None for a, v in zip(r6, vol)]
    z12, z6 = zscores(ratio12, (0, 100)), zscores(ratio6, (0, 100))
    avg = [None if a is None or b is None else (a + b) / 2 for a, b in zip(z12, z6)]
    z = zscores(avg, (0, 100))
    return [None if v is None else (1 + v if v >= 0 else 1 / (1 - v)) for v in z]


def factor_composite(factors: Dict[str, List[Optional[float]]], weights: Dict[str, float]) -> List[Optional[float]]:
    """Weighted sum of factor z-scores; a missing factor's weight is spread over the factors a stock has."""
    n = len(next(iter(factors.values())))
    out = []
    for i in range(n):
        have = {k: factors[k][i] for k in weights if factors.get(k) and factors[k][i] is not None}
        total = sum(weights[k] for k in have)
        out.append(sum(weights[k] * v for k, v in have.items()) / total if total else None)
    return out


# --------------------------------------------------------------------------------------------------- volatility
def variance_risk_premium(vix_percent: float, daily_log_returns: Sequence[float], periods: int = 252) -> Dict:
    """Implied variance (VIX/100)^2 minus annualised realised variance of the given daily log returns."""
    r = np.asarray(daily_log_returns, float)
    iv = (vix_percent / 100) ** 2
    rv = float(np.mean(r ** 2) * periods) if len(r) else float("nan")
    return {"implied_var": iv, "realized_var": rv, "vrp": iv - rv,
            "implied_vol": vix_percent / 100, "realized_vol": math.sqrt(rv) if rv == rv else None,
            "ratio": (vix_percent / 100) / math.sqrt(rv) if rv and rv == rv else None}


def vrp_tstat(implied_daily_var: Sequence[float], realized_daily_var: Sequence[float]) -> Dict:
    """Mean of (implied - realised) daily variance and its t-statistic (the note: t = 18.315 on Nifty)."""
    d = np.asarray(implied_daily_var, float) - np.asarray(realized_daily_var, float)
    d = d[np.isfinite(d)]
    if len(d) < 3:
        return {"n": len(d), "mean": None, "t": None}
    se = d.std(ddof=1) / math.sqrt(len(d))
    return {"n": int(len(d)), "mean": float(d.mean()), "t": float(d.mean() / se) if se > 0 else None,
            "share_positive": float((d > 0).mean())}


def bsm(spot: float, strike: float, years: float, vol: float, rate: float = 0.065, kind: str = "call") -> Dict:
    """Black-Scholes-Merton price and Greeks (theta per calendar day, vega per 1 vol point)."""
    if years <= 0 or vol <= 0:
        intrinsic = max(0.0, spot - strike) if kind == "call" else max(0.0, strike - spot)
        delta = (1.0 if spot > strike else 0.0) if kind == "call" else (-1.0 if spot < strike else 0.0)
        return {"price": intrinsic, "delta": delta, "gamma": 0.0, "theta": 0.0, "vega": 0.0}
    sq = vol * math.sqrt(years)
    d1 = (math.log(spot / strike) + (rate + vol * vol / 2) * years) / sq
    d2 = d1 - sq
    pdf = math.exp(-d1 * d1 / 2) / math.sqrt(2 * math.pi)
    disc = math.exp(-rate * years)
    if kind == "call":
        price = spot * NORMAL.cdf(d1) - strike * disc * NORMAL.cdf(d2)
        delta = NORMAL.cdf(d1)
        theta = -spot * pdf * vol / (2 * math.sqrt(years)) - rate * strike * disc * NORMAL.cdf(d2)
    else:
        price = strike * disc * NORMAL.cdf(-d2) - spot * NORMAL.cdf(-d1)
        delta = NORMAL.cdf(d1) - 1
        theta = -spot * pdf * vol / (2 * math.sqrt(years)) + rate * strike * disc * NORMAL.cdf(-d2)
    return {"price": price, "delta": delta, "gamma": pdf / (spot * sq), "theta": theta / 365, "vega": spot * pdf * math.sqrt(years) / 100}


def strike_for_delta(spot: float, years: float, vol: float, target: float, kind: str, step: float = 50,
                     skew_per_100pts: float = 0.0, rate: float = 0.065) -> Dict:
    """Nearest `step`-point strike whose BSM delta is closest to `target` (e.g. +0.16 call, -0.15 put). OTM put
    volatility rises by `skew_per_100pts` (absolute vol) per 100 points below spot, the note's NSE put skew."""
    best = None
    base = round(spot / step) * step
    for i in range(1, 80):
        strike = base + i * step if kind == "call" else base - i * step
        iv = vol + (max(0.0, spot - strike) / 100 * skew_per_100pts if kind == "put" else 0.0)
        g = bsm(spot, strike, years, iv, rate, kind)
        gap = abs(g["delta"] - target)
        if best is None or gap < best["gap"]:
            best = {"strike": strike, "iv": iv, **g, "gap": gap}
    best.pop("gap")
    return best


# ------------------------------------------------------------------------------------------------------ stat-arb
def ou_fit(spread: Sequence[float]) -> Dict:
    """Discrete Ornstein-Uhlenbeck fit: ds_t = a + b s_t-1 + e. Half-life = -ln 2 / ln(1 + b) periods (inf if b >= 0)."""
    s = np.asarray(spread, float)
    x, y = s[:-1], np.diff(s)
    if len(x) < 10 or np.std(x) == 0:
        return {"half_life": math.inf, "b": None, "mean": None, "sigma_eq": None}
    b, a = np.polyfit(x, y, 1)
    resid = y - (a + b * x)
    hl = -math.log(2) / math.log(1 + b) if -1 < b < 0 else math.inf
    sigma_eq = float(np.std(resid) / math.sqrt(1 - (1 + b) ** 2)) if -1 < b < 0 else None
    return {"half_life": hl, "b": float(b), "mean": float(-a / b) if b else None, "sigma_eq": sigma_eq}


def generalized_hurst(series: Sequence[float], q: float = 1.0, max_tau: int = 20) -> Optional[float]:
    """Generalised Hurst exponent H(q): E|x(t+tau) - x(t)|^q ~ tau^(q H). H < 0.5 mean-reverting, 0.5 random walk."""
    x = np.asarray(series, float)
    taus = [t for t in range(1, max_tau + 1) if len(x) - t >= 20]
    if len(taus) < 5:
        return None
    k = [np.mean(np.abs(x[t:] - x[:-t]) ** q) for t in taus]
    if min(k) <= 0:
        return None
    slope = np.polyfit(np.log(taus), np.log(k), 1)[0]
    return float(slope / q)


# MacKinnon (2010) response surfaces, constant included: crit(T) = b_inf + b1/T + b2/T^2 + b3/T^3.
_MACKINNON = {
    1: {0.01: (-3.43035, -6.5393, -16.786, -79.433), 0.05: (-2.86154, -2.8903, -4.234, -40.040),
        0.10: (-2.56677, -1.5384, -2.809, 0.0)},
    2: {0.01: (-3.89644, -10.9519, -22.527, 0.0), 0.05: (-3.33613, -6.1101, -6.823, 0.0),
        0.10: (-3.04445, -4.2412, -2.720, 0.0)},
}


def mackinnon_critical(n_vars: int, nobs: int) -> Dict[float, float]:
    return {lvl: b[0] + b[1] / nobs + b[2] / nobs ** 2 + b[3] / nobs ** 3 for lvl, b in _MACKINNON[n_vars].items()}


def mackinnon_p(tau: float, n_vars: int, nobs: int) -> float:
    """Approximate p-value: the normal quantile is interpolated linearly in tau through the 1 %, 5 % and 10 %
    MacKinnon (2010) critical values (exact at those three levels), and extended along the nearest segment."""
    crit = mackinnon_critical(n_vars, nobs)
    pts = sorted((crit[p], NORMAL.inv_cdf(p)) for p in (0.01, 0.05, 0.10))
    if tau <= pts[1][0]:
        (t0, z0), (t1, z1) = pts[0], pts[1]
    else:
        (t0, z0), (t1, z1) = pts[1], pts[2]
    z = z0 + (tau - t0) * (z1 - z0) / (t1 - t0)
    return float(min(0.999, max(1e-5, NORMAL.cdf(z))))


def _ols(y: np.ndarray, X: np.ndarray) -> Tuple[np.ndarray, np.ndarray, float]:
    beta, *_ = np.linalg.lstsq(X, y, rcond=None)
    resid = y - X @ beta
    dof = max(1, len(y) - X.shape[1])
    s2 = float(resid @ resid / dof)
    cov = s2 * np.linalg.pinv(X.T @ X)
    return beta, np.sqrt(np.diag(cov)), float(resid @ resid)


def adf(series: Sequence[float], maxlag: Optional[int] = None, constant: bool = True, n_vars: int = 1) -> Dict:
    """Augmented Dickey-Fuller: dy_t = [a] + g y_t-1 + sum d_i dy_t-i + e, lag order by AIC over a common sample,
    then re-estimated. tau = g / se(g); p from MacKinnon (2010) for `n_vars` (2 for Engle-Granger residuals)."""
    y = np.asarray(series, float)
    dy = np.diff(y)
    nobs_all = len(dy)
    if maxlag is None:
        maxlag = int(12 * (len(y) / 100) ** 0.25)
    maxlag = max(0, min(maxlag, nobs_all // 3))

    def design(p, start):
        rows = range(start, nobs_all)
        X = [np.asarray([y[t] for t in rows])]
        for i in range(1, p + 1):
            X.append(np.asarray([dy[t - i] for t in rows]))
        if constant:
            X.append(np.ones(len(rows)))
        return np.column_stack(X), dy[start:]

    best = None
    for p in range(maxlag + 1):
        X, target = design(p, maxlag)
        _, _, ssr = _ols(target, X)
        n = len(target)
        aic = n * math.log(ssr / n) + 2 * X.shape[1]
        if best is None or aic < best[0]:
            best = (aic, p)
    lag = best[1]
    X, target = design(lag, lag)
    beta, se, _ = _ols(target, X)
    tau = float(beta[0] / se[0]) if se[0] > 0 else float("nan")
    return {"tau": tau, "lag": lag, "nobs": len(target), "p": mackinnon_p(tau, n_vars, len(target)),
            "critical": mackinnon_critical(n_vars, len(target))}


def engle_granger(y: Sequence[float], x: Sequence[float]) -> Dict:
    """Engle-Granger two-step test: OLS y = a + b x + u, then ADF on u (no constant; MacKinnon N=2 values)."""
    ya, xa = np.asarray(y, float), np.asarray(x, float)
    X = np.column_stack([xa, np.ones(len(xa))])
    beta, _, _ = _ols(ya, X)
    resid = ya - X @ beta
    test = adf(resid, constant=False, n_vars=2)
    return {"beta": float(beta[0]), "alpha": float(beta[1]), "residual": resid, **test}


def benjamini_hochberg(pvalues: Sequence[float], q: float = 0.05) -> List[bool]:
    """Benjamini-Hochberg false-discovery control: which hypotheses are rejected at FDR q."""
    m = len(pvalues)
    order = sorted(range(m), key=lambda i: pvalues[i])
    cutoff = -1
    for rank, i in enumerate(order, 1):
        if pvalues[i] <= q * rank / m:
            cutoff = rank
    keep = set(order[:cutoff]) if cutoff > 0 else set()
    return [i in keep for i in range(m)]


# ------------------------------------------------------------------------------------------------------- events
def sue(quarterly_eps: Sequence[Optional[float]], window: int = 8) -> List[Optional[float]]:
    """Standardised unexpected earnings, seasonal random walk: (EPS_q - EPS_q-4) / sd of the last `window`
    seasonal differences (needs at least 4 of them). Oldest quarter first; None where not computable."""
    out: List[Optional[float]] = []
    diffs: List[float] = []
    for i, eps in enumerate(quarterly_eps):
        prev = quarterly_eps[i - 4] if i >= 4 else None
        if eps is None or prev is None:
            out.append(None)
            continue
        d = eps - prev
        hist = diffs[-window:]
        sd = float(np.std(hist, ddof=1)) if len(hist) >= 4 else 0.0
        out.append(d / sd if sd > 0 else None)
        diffs.append(d)
    return out


# --------------------------------------------------------------------------------------------------- validation
def expected_max_sharpe(n_trials: int, var_trials: float) -> float:
    """Expected maximum Sharpe of N independent null trials (Bailey & Lopez de Prado 2014):
    sqrt(V) [(1 - g) Z^-1(1 - 1/N) + g Z^-1(1 - 1/(N e))], g = Euler-Mascheroni. 0 for one trial."""
    if n_trials <= 1:
        return 0.0
    return math.sqrt(var_trials) * ((1 - EULER_GAMMA) * NORMAL.inv_cdf(1 - 1 / n_trials)
                                    + EULER_GAMMA * NORMAL.inv_cdf(1 - 1 / (n_trials * math.e)))


def probabilistic_sharpe(sr: float, sr_star: float, nobs: int, skew: float = 0.0, kurt: float = 3.0) -> float:
    """PSR: probability the true per-period Sharpe exceeds sr_star given T observations, skewness and raw kurtosis."""
    denom = math.sqrt(max(1e-12, 1 - skew * sr + (kurt - 1) / 4 * sr * sr))
    return NORMAL.cdf((sr - sr_star) * math.sqrt(max(1, nobs - 1)) / denom)


def deflated_sharpe(sr_annual: float, n_trials: int, var_trials_annual: float, nobs: int, skew: float = 0.0,
                    kurt: float = 3.0, periods: int = 252, confidence: float = 0.95) -> Dict:
    """Deflated Sharpe Ratio, its 95 % verdict and the minimum track record (years) to clear the noise hurdle."""
    sr = sr_annual / math.sqrt(periods)
    hurdle_annual = expected_max_sharpe(n_trials, var_trials_annual)
    sr0 = hurdle_annual / math.sqrt(periods)
    dsr = probabilistic_sharpe(sr, sr0, nobs, skew, kurt)
    shape = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    z = NORMAL.inv_cdf(confidence)
    min_trl = 1 + shape * (z / (sr - sr0)) ** 2 if sr > sr0 else math.inf
    return {"sr_annual": sr_annual, "hurdle_annual": hurdle_annual, "dsr": dsr, "pass": dsr >= confidence,
            "min_track_record_years": min_trl / periods, "nobs": nobs, "n_trials": n_trials}


def sharpe_stats(daily_returns: Sequence[float], periods: int = 252) -> Dict:
    """Annualised Sharpe (rf = 0 on excess returns), skewness and raw kurtosis of a return series."""
    r = np.asarray(daily_returns, float)
    r = r[np.isfinite(r)]
    if len(r) < 3 or r.std() < 1e-12:
        return {"sharpe": None, "skew": 0.0, "kurt": 3.0, "nobs": int(len(r))}
    z = (r - r.mean()) / r.std()
    return {"sharpe": float(r.mean() / r.std() * math.sqrt(periods)), "skew": float(np.mean(z ** 3)),
            "kurt": float(np.mean(z ** 4)), "nobs": int(len(r))}


# ---------------------------------------------------------------------------------------------------- portfolio
def _cov(vols: Sequence[float], corr: Sequence[Sequence[float]]) -> np.ndarray:
    v = np.asarray(vols, float)
    return np.outer(v, v) * np.asarray(corr, float)


def student_t_es(alpha: float = 0.95, df: int = 5) -> float:
    """Expected shortfall of a unit-variance Student-t at `alpha` (positive number of standard deviations)."""
    from scipy import stats
    t = stats.t.ppf(alpha, df)
    es = (df + t * t) / (df - 1) * stats.t.pdf(t, df) / (1 - alpha)
    return float(es * math.sqrt((df - 2) / df))


def portfolio_stats(weights: Sequence[float], mu: Sequence[float], vols: Sequence[float],
                    corr: Sequence[Sequence[float]], rf: float = 0.065, df: int = 5) -> Dict:
    """Expected return, volatility, Sharpe and daily 95 % CVaR (Student-t, `df` degrees of freedom)."""
    w = np.asarray(weights, float)
    ret = float(w @ np.asarray(mu, float))
    vol = float(math.sqrt(w @ _cov(vols, corr) @ w))
    daily_mu, daily_sd = ret / 252, vol / math.sqrt(252)
    return {"return": ret, "vol": vol, "sharpe": (ret - rf) / vol if vol else None,
            "cvar95_daily": daily_mu - daily_sd * student_t_es(0.95, df)}


def kelly(mu: Sequence[float], vols: Sequence[float], corr: Sequence[Sequence[float]], rf: float = 0.065,
          fraction: float = 1.0) -> Dict:
    """Continuous-time Kelly weights w = fraction x Sigma^-1 (mu - rf); gross leverage = sum |w|."""
    w = fraction * np.linalg.solve(_cov(vols, corr), np.asarray(mu, float) - rf)
    return {"weights": [float(x) for x in w], "leverage": float(np.sum(np.abs(w)))}


def collateral_5050(equity_value: float, cash_equivalent_value: float, equity_haircut: float = 0.20,
                    cash_haircut: float = 0.075, peak_margin_share: float = 0.35) -> Dict:
    """SEBI 50:50 rule (1 Apr 2026): non-cash collateral counts only up to the cash-equivalent amount."""
    non_cash = equity_value * (1 - equity_haircut)
    cash = cash_equivalent_value * (1 - cash_haircut)
    usable = cash + min(non_cash, cash)
    return {"non_cash": non_cash, "cash_equivalent": cash, "usable_margin": usable,
            "peak_margin_ceiling": usable * peak_margin_share, "idle_non_cash": max(0.0, non_cash - cash)}


def drawdown_exposure(drawdown: float, start: float = -0.05, end: float = -0.12, floor: float = 0.35,
                      crisis: float = 0.20) -> float:
    """Dynamic drawdown deleveraging: 1.0x until -5 %, linear to 0.35x at -12 %, 0.20x beyond."""
    if drawdown > start:
        return 1.0
    if drawdown >= end:
        return 1.0 - (1.0 - floor) * (drawdown - start) / (end - start)
    return crisis


def monte_carlo(mu: float, vol: float, rf: float = 0.065, years: int = 3, paths: int = 10000, df: int = 5,
                seed: int = 7, start: float = -0.05, end: float = -0.12, floor: float = 0.35, crisis: float = 0.20) -> Dict:
    """Fat-tailed (Student-t) daily simulation of an unmanaged portfolio and the same with drawdown deleveraging
    (released capital earns rf). Returns median CAGR and 95th / 99th percentile worst drawdowns for both."""
    rng = np.random.default_rng(seed)
    days = 252 * years
    scale = math.sqrt((df - 2) / df)
    shocks = rng.standard_t(df, size=(days, paths)) * scale
    daily = mu / 252 + vol / math.sqrt(252) * shocks
    rf_d = rf / 252
    out = {}
    for name, managed in (("unmanaged", False), ("managed", True)):
        nav = np.ones(paths)
        peak = np.ones(paths)
        worst = np.zeros(paths)
        fan = np.empty((days + 1, 3))
        fan[0] = 1.0
        for d in range(days):
            if managed:
                dd = nav / peak - 1
                expo = np.where(dd > start, 1.0, np.where(dd >= end, 1.0 - (1.0 - floor) * (dd - start) / (end - start), crisis))
                ret = expo * daily[d] + (1 - expo) * rf_d
            else:
                ret = daily[d]
            nav = nav * (1 + ret)
            peak = np.maximum(peak, nav)
            worst = np.minimum(worst, nav / peak - 1)
            fan[d + 1] = np.percentile(nav, [5, 50, 95])
        cagr = nav ** (1 / years) - 1
        out[name] = {"median_cagr": float(np.median(cagr)), "dd_p95": float(np.percentile(worst, 5)),
                     "dd_p99": float(np.percentile(worst, 1)), "prob_loss": float(np.mean(nav < 1)),
                     "fan": [[round(float(v), 5) for v in fan[i]] for i in range(0, days + 1, 6)]}
    out.update({"paths": paths, "days": days, "df": df})
    return out


# ------------------------------------------------------------------------------------------------------ regimes
REGIME_NAMES = {1: "Trending bull", 2: "Volatile rotation", 3: "Crisis / high stress"}
REGIME_RULES = {
    1: {"equity": 1.00, "fixed_income": 0.00, "weights": {"momentum": 0.35, "quality": 0.30, "low_vol": 0.20, "value": 0.15}},
    2: {"equity": 0.75, "fixed_income": 0.25, "weights": {"value": 0.35, "quality": 0.35, "low_vol": 0.20, "momentum": 0.10}},
    3: {"equity": 0.50, "fixed_income": 0.50, "weights": {"low_vol": 0.50, "quality": 0.50}},
}


def regime_rule(closes: Sequence[float], vix: Optional[float]) -> Dict:
    """Strategy 1's deterministic regime: 1 if Nifty > 200-DMA, 50-DMA > 200-DMA and VIX < 20; 3 if Nifty < 200-DMA
    and (VIX > 26 or the 1-month drawdown exceeds 10 %); otherwise 2."""
    c = np.asarray(closes, float)
    if len(c) < 200 or vix is None:
        return {"regime": None, "reason": "needs 200 Nifty closes and India VIX"}
    sma50, sma200 = float(c[-50:].mean()), float(c[-200:].mean())
    dd_1m = float(c[-1] / c[-21:].max() - 1)
    conditions = {1: bool(c[-1] > sma200 and sma50 > sma200 and vix < 20),
                  2: bool(c[-1] <= sma200 or 20 <= vix <= 26 or sma50 <= sma200),
                  3: bool(c[-1] < sma200 and (vix > 26 or dd_1m < -0.10))}
    if c[-1] > sma200 and sma50 > sma200 and vix < 20:
        reg = 1
    elif c[-1] < sma200 and (vix > 26 or dd_1m < -0.10):
        reg = 3
    else:
        reg = 2
    return {"regime": reg, "name": REGIME_NAMES[reg], "nifty": float(c[-1]), "sma50": sma50, "sma200": sma200,
            "vix": vix, "dd_1m": dd_1m, "conditions": conditions, **REGIME_RULES[reg]}


class GaussianHMM:
    """Diagonal-covariance Gaussian hidden Markov model fitted by Baum-Welch (scaled forward-backward)."""

    def __init__(self, states: int = 3, iterations: int = 60, seed: int = 11):
        self.k, self.iterations, self.seed = states, iterations, seed

    def _emissions(self, X):
        var = self.var[None, :, :]
        d = X[:, None, :] - self.mean[None, :, :]
        logp = -0.5 * np.sum(d * d / var + np.log(2 * np.pi * var), axis=2)
        return np.exp(logp - logp.max(axis=1, keepdims=True)), logp.max(axis=1)

    def fit(self, X: np.ndarray) -> "GaussianHMM":
        X = np.asarray(X, float)
        n, f = X.shape
        rng = np.random.default_rng(self.seed)
        order = np.argsort(X[:, 1] if f > 1 else X[:, 0])        # seed states along the volatility feature
        chunks = np.array_split(order, self.k)
        self.mean = np.array([X[c].mean(axis=0) for c in chunks])
        self.var = np.array([X[c].var(axis=0) + 1e-6 for c in chunks])
        self.start = np.full(self.k, 1 / self.k)
        self.trans = np.full((self.k, self.k), 0.05 / (self.k - 1)) + np.eye(self.k) * (0.95 - 0.05 / (self.k - 1))
        self.mean += rng.normal(0, 1e-6, self.mean.shape)
        for _ in range(self.iterations):
            gamma, xi = self._estep(X)
            self.start = gamma[0] / gamma[0].sum()
            self.trans = xi / xi.sum(axis=1, keepdims=True)
            w = gamma / gamma.sum(axis=0, keepdims=True)
            self.mean = w.T @ X
            self.var = np.maximum(np.einsum("nk,nkf->kf", w, (X[:, None, :] - self.mean[None]) ** 2), 1e-6)
        return self

    def _estep(self, X):
        B, _ = self._emissions(X)
        n = len(X)
        alpha, beta, c = np.zeros((n, self.k)), np.zeros((n, self.k)), np.zeros(n)
        alpha[0] = self.start * B[0]
        c[0] = alpha[0].sum() or 1e-300
        alpha[0] /= c[0]
        for t in range(1, n):
            alpha[t] = (alpha[t - 1] @ self.trans) * B[t]
            c[t] = alpha[t].sum() or 1e-300
            alpha[t] /= c[t]
        beta[-1] = 1
        for t in range(n - 2, -1, -1):
            beta[t] = (self.trans @ (B[t + 1] * beta[t + 1])) / c[t + 1]
        gamma = alpha * beta
        gamma /= gamma.sum(axis=1, keepdims=True)
        xi = np.zeros((self.k, self.k))
        for t in range(n - 1):
            m = alpha[t][:, None] * self.trans * (B[t + 1] * beta[t + 1])[None, :]
            xi += m / (m.sum() or 1e-300)
        return gamma, xi

    def filtered(self, X: np.ndarray) -> np.ndarray:
        """P(state_t | observations up to t): no look-ahead."""
        B, _ = self._emissions(np.asarray(X, float))
        out = np.zeros((len(B), self.k))
        a = self.start * B[0]
        out[0] = a / a.sum()
        for t in range(1, len(B)):
            a = (out[t - 1] @ self.trans) * B[t]
            out[t] = a / (a.sum() or 1e-300)
        return out
