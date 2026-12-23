"""The research note's five strategies and its three-sleeve portfolio, evaluated on ZILLERS' own data (page /quant).

  S1  Regime-adaptive multi-factor (Quality, Momentum, Value, Low volatility) with a fixed-income shield   Sleeve A
  S2  VIX-gated 16-delta Nifty weekly iron condor                                                          Sleeve B1
  S3  Quad-filtered expiry-day morning-range iron condor                                                   Sleeve B2
  S4  Half-life- and cost-gated sector pairs (Engle-Granger, Hurst, OU half-life, 4x cost hurdle)          Sleeve C1
  S5  Midcap post-earnings drift (SUE) and scheduled-event IV crush                                        Sleeve C2

Each strategy reports its gates (pass / fail / not available, with the value checked), its current signal or plan
and, where the archive allows, a backtest net of the note's post-April 2026 costs with a Deflated Sharpe verdict.
Options legs are modelled with Black-Scholes-Merton on India VIX (ZILLERS has no historical option quotes) and
nothing here places orders: ZILLERS is a paper terminal and live routing is locked. Research only.
"""
from __future__ import annotations

import json
import math
import time
from datetime import date, datetime, timedelta
from functools import lru_cache
from typing import Dict, List, Optional, Tuple

import numpy as np

from . import data, fundamentals, moneyflow, service
from . import quant_formulas as Q
from .market import CONFIG, IST, session

NIFTY, VIX, BANKNIFTY = "NSE:NIFTY50-INDEX", "NSE:INDIAVIX-INDEX", "NSE:NIFTYBANK-INDEX"
CFG = {"capital": 1_00_00_000, "option_lots": 5, "rf": 0.065, "events": ["2027-02-01"], "blackout": [],
       "sleeves": {"A": 0.55, "B": 0.30, "C": 0.15},
       "assumptions": {"mu": [0.185, 0.173, 0.14], "vols": [0.15, 0.11, 0.12],
                       "corr": [[1, 0.25, 0.10], [0.25, 1, 0.15], [0.10, 0.15, 1]]},
       **CONFIG.get("blueprint", {})}
TRIALS = {"S1": 3, "S2": 2, "S4": 4, "S5": 2}           # pre-registered variants per strategy (note: N <= 10)


def gate(name: str, ok: Optional[bool], value=None, need: str = "") -> dict:
    """One rule check: ok True / False, or None when ZILLERS lacks the data (treated as not passed)."""
    return {"name": name, "status": "pass" if ok else "fail" if ok is False else "n/a", "value": value, "need": need}


# ----------------------------------------------------------------------------------------------------- data
@lru_cache(maxsize=1024)
def _bars(symbol: str, key: str) -> tuple:
    return tuple(data.candles(symbol, "1d"))


def bars(symbol: str) -> List[dict]:
    return list(_bars(symbol, date.today().isoformat()))


def series(symbol: str) -> Dict[date, dict]:
    return {datetime.fromtimestamp(b["t"], IST).date(): b for b in bars(symbol)}


def aligned(symbols: List[str]) -> Tuple[List[date], np.ndarray]:
    """Dates every symbol traded, and a (days x symbols) close matrix."""
    maps = [series(s) for s in symbols]
    days = sorted(set.intersection(*(set(m) for m in maps))) if maps else []
    return days, np.array([[m[d]["c"] for m in maps] for d in days], float)


def live_quote(name: str) -> Optional[list]:
    """Latest intraday snapshot row [price, open, high, low, prev_close, atp, volume] of today, if any."""
    snaps = moneyflow.load(datetime.now(IST).date())
    return snaps[-1]["rows"].get(name) if snaps else None


def context(now: Optional[datetime] = None) -> Dict:
    """Nifty and India VIX state shared by every strategy: closes, latest VIX, 10-day realised vol, regime."""
    now = now or datetime.now(IST)
    nifty = bars(NIFTY)
    vix_bars = bars(VIX)
    closes = [b["c"] for b in nifty]
    vq = live_quote("INDIAVIX")
    nq = live_quote("NIFTY")
    vix = vq[0] if vq and vq[0] else (vix_bars[-1]["c"] if vix_bars else None)
    vix_prev = vq[4] if vq and vq[4] else (vix_bars[-2]["c"] if len(vix_bars) > 1 else None)
    spot = nq[0] if nq and nq[0] else (closes[-1] if closes else None)
    logs = np.diff(np.log(closes[-11:])) if len(closes) > 11 else np.array([])
    rv10 = float(np.std(logs, ddof=1) * math.sqrt(252)) if len(logs) > 2 else None
    rule = Q.regime_rule(closes, vix)
    hmm = hmm_regime(nifty, vix_bars)
    # The HMM proposes a regime; the deterministic rule confirms it (the note's cross-check). Unconfirmed -> the rule.
    final = rule.get("regime")
    if final and hmm.get("regime") and rule["conditions"].get(hmm["regime"]):
        final = hmm["regime"]
    return {"vix_as_of": "live" if vq else (datetime.fromtimestamp(vix_bars[-1]["t"], IST).date().isoformat() if vix_bars else None),
            "confirmed": bool(hmm.get("regime") and rule.get("conditions", {}).get(hmm["regime"])),
            "spot": spot, "spot_live": bool(nq), "vix": vix, "vix_prev": vix_prev, "vix_live": bool(vq), "rv10": rv10,
            "rule": rule, "hmm": hmm, "regime": final, "regime_name": Q.REGIME_NAMES.get(final),
            "allocation": Q.REGIME_RULES.get(final), "as_of": nifty[-1]["t"] if nifty else None}


def hmm_regime(nifty: List[dict], vix_bars: List[dict]) -> Dict:
    """3-state Gaussian HMM on 20-day EWMA log return, 20-day EWMA realised vol and India VIX (expanding window,
    filtered probabilities: no look-ahead). States are named by their mean volatility (calm, choppy, stressed)."""
    vmap = {datetime.fromtimestamp(b["t"], IST).date(): b["c"] for b in vix_bars}
    rows = [(datetime.fromtimestamp(b["t"], IST).date(), b["c"]) for b in nifty]
    if len(rows) < 260:
        return {"regime": None, "reason": "needs a year of Nifty history"}
    r = np.diff(np.log([c for _, c in rows]))
    alpha = 2 / 21
    m = v = 0.0
    feats, days = [], []
    for i, x in enumerate(r):
        m = alpha * x + (1 - alpha) * m
        v = alpha * x * x + (1 - alpha) * v
        d = rows[i + 1][0]
        if i >= 20 and d in vmap:
            feats.append([m * 252, math.sqrt(v * 252), vmap[d] / 100])
            days.append(d)
    X = np.array(feats)
    if len(X) < 200:
        return {"regime": None, "reason": "needs India VIX history"}
    mu, sd = X.mean(axis=0), X.std(axis=0) + 1e-9
    model = Q.GaussianHMM(3, 40).fit((X - mu) / sd)
    post = model.filtered((X - mu) / sd)
    order = np.argsort(model.mean[:, 1])                  # by volatility: calm -> regime 1, stressed -> regime 3
    probs = {int(rank + 1): float(post[-1][state]) for rank, state in enumerate(order)}
    best = max(probs, key=probs.get)
    return {"regime": best, "name": Q.REGIME_NAMES[best], "probabilities": probs, "as_of": days[-1].isoformat()}


# ------------------------------------------------------------------------------------- S1 multi-factor QMV-LV
def factor_table(t_cut: Optional[float] = None, pool: int = 300, when: Optional[float] = None) -> List[dict]:
    """Cross-sectional factor z-scores for the most liquid universe stocks, using bars up to `t_cut` (epoch; default:
    all) and fundamentals public at `when`. Momentum = mean of 12- and 6-month returns lagged one month / 1-year
    daily log-return SD; low volatility = -SD; value = E/P (TTM EPS); quality = -EPS-growth volatility."""
    uni = service.read("universe.json", {}).get("symbols", [])[:pool]
    sectors = moneyflow.sector_map()
    actions = service.read("corporate_actions.json", {})
    rows = []
    db = fundamentals.connect()
    for u in uni:
        b = bars(u["symbol"])
        if t_cut is not None:
            b = [x for x in b if x["t"] <= t_cut]
        if len(b) < 260:
            continue
        c = np.array([x["c"] for x in b], float)
        logs = np.diff(np.log(c[-253:]))
        sd = float(np.std(logs, ddof=1) * math.sqrt(252))
        if sd <= 0:
            continue
        r12 = c[-22] / c[-253] - 1
        r6 = c[-22] / c[-127] - 1
        row = {"symbol": u["symbol"], "sector": sectors.get(u["symbol"], "Others"), "price": float(c[-1]),
               "median_turnover": u.get("median_turnover"), "vol": sd, "mom_raw": (r12 + r6) / 2 / sd,
               "lv_raw": -sd, "value_raw": None, "quality_raw": None}
        hist = fundamentals.history(u["symbol"], db)
        if hist:
            pit = fundamentals.as_of(hist, when or time.time())
            pit = fundamentals.restate(pit, actions.get(u["symbol"], {}).get("events", []))
            met = fundamentals.metrics(pit, float(c[-1]))
            if met.get("eps_ttm") is not None:
                row["value_raw"] = met["eps_ttm"] / float(c[-1])
            eps = [r["eps"] for r in pit if r.get("eps") is not None]
            growth = [eps[i] / eps[i - 4] - 1 for i in range(4, len(eps)) if eps[i - 4] and eps[i - 4] > 0]
            if len(growth) >= 3:
                row["quality_raw"] = -float(np.std(growth))
        rows.append(row)
    db.close()
    for key, raw in (("momentum", "mom_raw"), ("low_vol", "lv_raw"), ("value", "value_raw"), ("quality", "quality_raw")):
        z = Q.zscores([r[raw] for r in rows])
        for r, v in zip(rows, z):
            r[key] = v
    return rows


def select(rows: List[dict], weights: Dict[str, float], held: List[str] = (), n: int = 25, buffer: int = 45,
           stock_cap: float = 0.05, sector_cap: float = 0.25) -> List[dict]:
    """Top `n` by the regime's factor composite, keeping holdings still inside the top `buffer`; equal weights,
    capped at 5 % a stock and 25 % a sector."""
    comp = Q.factor_composite({k: [r.get(k) for r in rows] for k in weights}, weights)
    ranked = sorted([dict(r, composite=c) for r, c in zip(rows, comp) if c is not None], key=lambda r: -r["composite"])
    for i, r in enumerate(ranked, 1):
        r["rank"] = i
    keep = [r for r in ranked[:buffer] if r["symbol"] in set(held)]
    picks, per_sector = list(keep), {}
    for r in picks:
        per_sector[r["sector"]] = per_sector.get(r["sector"], 0) + 1
    limit = max(1, int(sector_cap * n))
    for r in ranked:
        if len(picks) >= n:
            break
        if r in picks or per_sector.get(r["sector"], 0) >= limit:
            continue
        picks.append(r)
        per_sector[r["sector"]] = per_sector.get(r["sector"], 0) + 1
    w = min(stock_cap, 1 / max(1, len(picks)))
    return [dict(r, weight=w) for r in sorted(picks, key=lambda r: r["rank"])]


def strategy1(ctx: Dict) -> Dict:
    alloc = ctx.get("allocation") or Q.REGIME_RULES[2]
    rows = factor_table()
    liquid = [r for r in rows if (r["median_turnover"] or 0) >= 20e7]
    prev = service.read("blueprint_s1.json", {})
    picks = select(liquid, alloc["weights"], prev.get("holdings", []))
    coverage = {k: sum(r.get(k) is not None for r in liquid) for k in ("momentum", "low_vol", "value", "quality")}
    gates = [
        gate("Regime (rule + HMM)", ctx.get("regime") is not None, ctx.get("regime_name"), "Nifty 200-DMA, VIX, HMM"),
        gate("Liquidity >= Rs 20 Cr median value", bool(liquid), f"{len(liquid)} of {len(rows)} stocks", "6-month median"),
        gate("Listing >= 1 year", bool(rows), f"{len(rows)} with 252+ sessions"),
        gate("Promoter pledge <= 15 %, not rising", None, None, "NSE shareholding pledge data (not in ZILLERS)"),
        gate("Positive TTM operating cash flow", None, None, "cash-flow statements (not in ZILLERS)"),
        gate("Fundamentals on XBRL filing dates", True, f"value {coverage['value']}, quality {coverage['quality']} stocks",
             "point-in-time filings"),
    ]
    today = datetime.now(IST).date()
    quarter_end = date(today.year, ((today.month - 1) // 3 + 1) * 3, 1)
    quarter_end = (quarter_end.replace(day=28) + timedelta(days=4)).replace(day=1) - timedelta(days=1)
    equity = alloc["equity"]
    return {"id": "S1", "name": "Regime-adaptive multi-factor QMV-LV", "sleeve": "A", "gates": gates,
            "signal": {"regime": ctx.get("regime"), "regime_name": ctx.get("regime_name"), "equity": equity,
                       "fixed_income": alloc["fixed_income"], "factor_weights": alloc["weights"],
                       "fixed_income_split": {"liquid_tbill": 0.5, "gsec_8_13y": 0.5,
                                              "note": "100 % T-bill if the 10-year yield rose > 40 bp in 60 days (yield feed not in ZILLERS)"},
                       "holdings": [{k: r.get(k) for k in ("symbol", "sector", "price", "momentum", "low_vol", "value",
                                                            "quality", "composite", "rank")} | {"weight": r["weight"] * equity}
                                    for r in picks],
                       "next_rebalance": quarter_end.isoformat(), "coverage": coverage}}


def backtest1(pool: int = 200) -> Dict:
    """Quarterly rebalance through the archive: regime split, factor ranks from bars (value/quality where filings
    exist, point in time), fixed income at the risk-free rate, delivery costs on turnover. Survivorship: today's
    liquid universe is used throughout (the archive has no point-in-time index membership)."""
    nifty = bars(NIFTY)
    vix_map = series(VIX)
    if len(nifty) < 400:
        return {"error": "needs at least 400 Nifty sessions in the archive"}
    days = [datetime.fromtimestamp(b["t"], IST).date() for b in nifty]
    uni = [u["symbol"] for u in service.read("universe.json", {}).get("symbols", [])[:pool]]
    closes = {s: series(s) for s in uni}
    cost_side = Q.round_trip_cost("delivery", 10_00_000, slip_bps=5)["all_in_bps"] / 2 / 1e4
    rf_d = CFG["rf"] / 252
    nav, held, weights, eq_share = 1.0, [], {}, 1.0
    curve, regimes, trades_cost = [], [], 0.0
    for i in range(252, len(days)):
        d = days[i]
        if i > 252 and weights:
            ret = 0.0
            for s, w in weights.items():
                a, b = closes[s].get(days[i - 1]), closes[s].get(d)
                if a and b:
                    ret += w * (b["c"] / a["c"] - 1)
            nav *= 1 + eq_share * ret + (1 - eq_share) * rf_d
        rebalance = d.month in (3, 6, 9, 12) and (i + 1 == len(days) or days[i + 1].month != d.month)
        if rebalance or not weights:
            ctx_closes = [b["c"] for b in nifty[:i + 1]]
            v = vix_map.get(d, {}).get("c")
            reg = Q.regime_rule(ctx_closes, v)
            alloc = Q.REGIME_RULES.get(reg.get("regime") or 2)
            t_cut = nifty[i]["t"] + 3600
            rows = factor_table_cached(t_cut, pool)
            picks = select(rows, alloc["weights"], held)
            new = {r["symbol"]: 1 / len(picks) for r in picks} if picks else {}
            turnover = sum(abs(new.get(s, 0) - weights.get(s, 0)) for s in set(new) | set(weights)) * alloc["equity"]
            turnover += abs(alloc["equity"] - eq_share)
            nav *= 1 - turnover * cost_side
            trades_cost += turnover * cost_side
            weights, held, eq_share = new, list(new), alloc["equity"]
            regimes.append({"date": d.isoformat(), "regime": reg.get("regime"), "equity": eq_share})
        curve.append((d, nav))
    by_day = dict(zip(days, (b["c"] for b in nifty)))
    bench = [(d, by_day[d]) for d, _ in curve]
    return summarize("S1", curve, bench, extra={"rebalances": regimes[-8:], "cost_drag": trades_cost,
                                                "survivorship": "today's liquid universe throughout"})


@lru_cache(maxsize=64)
def factor_table_cached(t_cut: float, pool: int) -> List[dict]:
    return factor_table(t_cut=t_cut, pool=pool, when=t_cut)


# --------------------------------------------------------------------------------------------- options helpers
SKEW_PER_100 = 0.0045        # OTM put IV +0.45 vol pt per 100 points (the note: +1.5 to +3.0 % at the short put)


def lot_size(d: date) -> int:
    return 25 if d < date(2024, 11, 20) else 75 if d < date(2026, 1, 1) else 65


def expiry_weekday(d: date) -> int:
    return 1 if d >= date(2025, 9, 1) else 3                # Tuesday from Sep 2025, Thursday before


def condor(spot: float, vix: float, years: float, call_delta: float = 0.16, put_delta: float = -0.15,
           wings: float = 300) -> Dict:
    iv = vix / 100
    sc = Q.strike_for_delta(spot, years, iv, call_delta, "call")
    sp = Q.strike_for_delta(spot, years, iv, put_delta, "put", skew_per_100pts=SKEW_PER_100)
    lc_k, lp_k = sc["strike"] + wings, sp["strike"] - wings
    lc = Q.bsm(spot, lc_k, years, iv, kind="call")
    lp = Q.bsm(spot, lp_k, years, iv + max(0, spot - lp_k) / 100 * SKEW_PER_100, kind="put")
    credit = sc["price"] - lc["price"] + sp["price"] - lp["price"]
    theta = -(sc["theta"] - lc["theta"] + sp["theta"] - lp["theta"])
    gamma = -(sc["gamma"] - lc["gamma"] + sp["gamma"] - lp["gamma"])
    return {"short_call": sc["strike"], "long_call": lc_k, "short_put": sp["strike"], "long_put": lp_k,
            "credit": credit, "max_loss": wings - credit, "credit_ratio": credit / (wings - credit) if wings > credit else None,
            "theta": theta, "gamma": gamma, "call_delta": sc["delta"], "put_delta": sp["delta"],
            "avg_leg_premium": (sc["price"] + lc["price"] + sp["price"] + lp["price"]) / 4,
            "legs": [("SELL", "CE", sc["strike"], sc["price"]), ("BUY", "CE", lc_k, lc["price"]),
                     ("SELL", "PE", sp["strike"], sp["price"]), ("BUY", "PE", lp_k, lp["price"])]}


def condor_value(spot: float, vix: float, years: float, k: Dict) -> float:
    iv = vix / 100
    put_iv = lambda strike: iv + max(0, spot - strike) / 100 * SKEW_PER_100
    return (Q.bsm(spot, k["short_call"], years, iv, kind="call")["price"] - Q.bsm(spot, k["long_call"], years, iv, kind="call")["price"]
            + Q.bsm(spot, k["short_put"], years, put_iv(k["short_put"]), kind="put")["price"]
            - Q.bsm(spot, k["long_put"], years, put_iv(k["long_put"]), kind="put")["price"])


# ---------------------------------------------------------------------------------- S2 VIX-gated weekly condor
def strategy2(ctx: Dict, now: Optional[datetime] = None) -> Dict:
    now = now or datetime.now(IST)
    vix, rv10, spot = ctx.get("vix"), ctx.get("rv10"), ctx.get("spot")
    lots = int(CFG["option_lots"])
    today = now.date()
    expiry = today + timedelta(days=(expiry_weekday(today) - today.weekday()) % 7 or 7)
    entry = expiry - timedelta(days=6)
    blackout = today.isoformat() in CFG.get("blackout", []) or expiry.isoformat() in CFG.get("blackout", [])
    gates = [
        gate("Entry window: Wednesday 09:45 (6 DTE)", today.weekday() == entry.weekday() and now.hour * 60 + now.minute >= 585,
             f"next entry {entry.isoformat()}"),
        gate("12.5 <= India VIX <= 28", vix is not None and 12.5 <= vix <= 28, vix),
        gate("VRP: VIX > 1.10 x RV10", None if vix is None or rv10 is None else vix / 100 > 1.10 * rv10,
             None if rv10 is None else f"VIX {vix:.2f} vs 1.10 x {rv10 * 100:.2f}"),
        gate(">= 5 lots (fee drag 0.43 % not 1.21 %)", lots >= 5, f"{lots} lots (config blueprint.option_lots)"),
        gate("Event blackout", not blackout, "listed in config blueprint.blackout" if blackout else "none listed"),
    ]
    plan = None
    if spot and vix:
        dte = max(1, (expiry - today).days)
        k = condor(spot, vix, dte / 365)
        units = lot_size(today) * lots
        cost = Q.round_trip_cost("options", k["avg_leg_premium"] * units, legs=4, units=units, slip_points=0.4)
        plan = {**{x: k[x] for x in ("short_call", "long_call", "short_put", "long_put", "call_delta", "put_delta")},
                "legs": k["legs"], "expiry": expiry.isoformat(), "dte": dte, "units": units,
                "credit_points": k["credit"], "credit_inr": k["credit"] * units, "max_loss_inr": k["max_loss"] * units,
                "credit_ratio": k["credit_ratio"], "theta_inr_day": k["theta"] * units,
                "theta_gamma": k["theta"] / abs(k["gamma"]) / 100 if k["gamma"] else None,
                "cost_inr": cost["all_in"], "cost_share_of_credit": cost["all_in"] / (k["credit"] * units) if k["credit"] > 0 else None,
                "exits": "take profit at <= 45 % of credit; stop at 1.5x credit loss; max 2 rolls at |delta| >= 0.32; "
                         "close by Tuesday 14:30 IST"}
    return {"id": "S2", "name": "VIX-gated 16-delta weekly iron condor", "sleeve": "B1", "gates": gates, "signal": plan,
            "model": "BSM on India VIX with OTM put skew; no live option quotes"}


def backtest2(gated: bool = True) -> Dict:
    nifty, vmap = bars(NIFTY), series(VIX)
    rows = [(datetime.fromtimestamp(b["t"], IST).date(), b["c"]) for b in nifty]
    if len(rows) < 120:
        return {"error": "needs Nifty history"}
    closes = [c for _, c in rows]
    trades = []
    sleeve_capital = CFG["capital"] * CFG["sleeves"]["B"]          # returns on Sleeve B capital
    i = 11
    while i < len(rows) - 1:
        d, spot = rows[i]
        exp_wd = expiry_weekday(d)
        if d.weekday() != (exp_wd - 6) % 7 or d not in vmap:
            i += 1
            continue
        vix = vmap[d]["c"]
        logs = np.diff(np.log(closes[i - 10:i + 1]))
        rv10 = float(np.std(logs, ddof=1) * math.sqrt(252))
        expiry = d + timedelta(days=6)
        if gated and not (12.5 <= vix <= 28 and vix / 100 > 1.10 * rv10):
            i += 1
            continue
        k = condor(spot, vix, 6 / 365)
        if k["credit"] <= 0:
            i += 1
            continue
        units = lot_size(d) * int(CFG["option_lots"])
        exit_value, exit_day, reason = None, None, "expiry"
        j = i + 1
        while j < len(rows) and rows[j][0] <= expiry:
            dj, sj = rows[j]
            left = max(0.0, (expiry - dj).days) / 365
            vj = vmap.get(dj, {}).get("c", vix)
            value = condor_value(sj, vj, left, k) if left > 0 else (
                max(0, sj - k["short_call"]) - max(0, sj - k["long_call"]) + max(0, k["short_put"] - sj) - max(0, k["long_put"] - sj))
            exit_value, exit_day = value, dj
            if value <= 0.45 * k["credit"]:
                reason = "profit"
                break
            if value - k["credit"] >= 1.5 * k["credit"]:
                reason = "stop"
                break
            j += 1
        if exit_value is None:
            break
        cost = Q.round_trip_cost("options", k["avg_leg_premium"] * units, legs=4, units=units, slip_points=0.4)["all_in"]
        pnl = (k["credit"] - exit_value) * units - cost
        trades.append({"entry": d.isoformat(), "exit": exit_day.isoformat(), "vix": vix, "credit": k["credit"],
                       "exit_value": exit_value, "pnl": pnl, "reason": reason, "max_loss": k["max_loss"] * units,
                       "return": pnl / sleeve_capital})
        i = j + 1
    return trade_summary("S2", trades, periods=52, extra={"gated": gated, "capital": sleeve_capital,
                                                          "model": "BSM on India VIX close; no option quotes"})


# --------------------------------------------------------------------------- S3 expiry-day morning-range condor
def strategy3(ctx: Dict, now: Optional[datetime] = None) -> Dict:
    now = now or datetime.now(IST)
    today = now.date()
    is_expiry = today.weekday() == expiry_weekday(today)
    snaps = moneyflow.load(today)
    morning = next((s for s in snaps if datetime.fromtimestamp(s["t"], IST).time() >= datetime(2000, 1, 1, 9, 45).time()), None)
    nifty = bars(NIFTY)
    prev = nifty[-1] if nifty and datetime.fromtimestamp(nifty[-1]["t"], IST).date() < today else (nifty[-2] if len(nifty) > 1 else None)
    row = morning["rows"].get("NIFTY") if morning else None
    vrow = morning["rows"].get("INDIAVIX") if morning else None
    inside = width = vix_ok = None
    if row and prev:
        o, h, l = row[1], row[2], row[3]
        inside = prev["l"] <= o <= prev["h"] if o else None
        width = (h - l) / row[0] if h and l else None
    if vrow and vrow[0] and vrow[4]:
        vix_ok = vrow[0] / vrow[4] - 1 < 0.08 and vrow[0] >= 11.5
    gates = [
        gate("Expiry day (Tuesday Nifty)", is_expiry, today.strftime("%A"), "Sensex Thursday leg needs BSE data"),
        gate("09:15 open inside prior high-low", inside, None if not row or not prev else f"open {row[1]} in [{prev['l']}, {prev['h']}]"),
        gate("Morning range 0.25-0.75 % of spot", None if width is None else 0.0025 <= width <= 0.0075,
             None if width is None else f"{width * 100:.2f} %"),
        gate("Weekly PCR 0.70-1.40", None, None, "option-chain open interest (not in ZILLERS)"),
        gate("VIX < +8 % on the day and >= 11.5", vix_ok, None if not vrow else f"VIX {vrow[0]}"),
    ]
    plan = None
    if row and row[2] and row[3]:
        sc = math.ceil(row[2] / 50) * 50 + 50
        sp = math.floor(row[3] / 50) * 50 - 50
        hours_left = max(0.25, (datetime.combine(today, datetime.min.time(), IST).replace(hour=15, minute=30) - now).total_seconds() / 3600)
        k = {"short_call": sc, "long_call": sc + 150, "short_put": sp, "long_put": sp - 150}
        credit = condor_value(row[0], (vrow[0] if vrow else ctx.get("vix") or 15), hours_left / 24 / 365, k)
        plan = {**k, "credit_points": credit, "exits": "60 % credit decay; two 5-minute closes 0.15 % beyond a short strike; 14:30 IST"}
    return {"id": "S3", "name": "Quad-filtered expiry-day morning-range condor", "sleeve": "B2", "gates": gates, "signal": plan,
            "model": "needs the 09:45 Nifty snapshot (money-flow sweep) and option-chain PCR; no backtest without intraday index history"}


# --------------------------------------------------------------------------------------------- S4 sector pairs
def pair_candidates(top: int = 80, per_sector: int = 10) -> List[Tuple[str, str, str]]:
    fo = set(service.read("membership.json", {}).get("members", {}).get("fo", []))
    sectors = moneyflow.sector_map()
    uni = [u["symbol"] for u in service.read("universe.json", {}).get("symbols", [])[:top]]
    groups: Dict[str, List[str]] = {}
    for s in uni:
        sec = sectors.get(s, "Others")
        if (not fo or s in fo) and sec != "Others":
            groups.setdefault(sec, []).append(s)
    out = []
    for sec, names in groups.items():
        pairs = [(a, b, sec) for i, a in enumerate(names) for b in names[i + 1:]]
        out += pairs[:per_sector]
    return out


def two_leg_cost_bps() -> float:
    leg = Q.round_trip_cost("futures", 10_00_000, slip_bps=3.5)
    return 2 * leg["all_in_bps"]


def pair_test(ly: np.ndarray, lx: np.ndarray) -> Dict:
    eg = Q.engle_granger(ly, lx)
    spread = eg["residual"]
    ou = Q.ou_fit(spread)
    hl = ou["half_life"]
    hurst = Q.generalized_hurst(spread, q=1, max_tau=20)
    window = int(round(2 * hl)) if math.isfinite(hl) else 0
    sd = float(np.std(spread[-window:], ddof=1)) if window >= 5 else float(np.std(spread, ddof=1))
    return {"beta": eg["beta"], "alpha": eg["alpha"], "tau": eg["tau"], "p": eg["p"], "half_life": hl, "hurst": hurst,
            "window": window, "sd": sd, "expected_move_pct": 1.75 * sd * 100}       # z 2.0 -> 0.25, % of the y leg


def strategy4(now: Optional[datetime] = None) -> Dict:
    cands = pair_candidates()
    hurdle = 4 * two_leg_cost_bps() / 100                  # % of gross notional
    tested = []
    for a, b, sec in cands:
        days, m = aligned([a, b])
        if len(days) < 260:
            continue
        ly, lx = np.log(m[-252:, 0]), np.log(m[-252:, 1])
        t = pair_test(ly, lx)
        spread = ly - (t["alpha"] + t["beta"] * lx)
        z = None
        if t["window"] >= 5:
            win = spread[-t["window"]:]
            z = float((spread[-1] - win.mean()) / (win.std(ddof=1) or 1))
        tested.append({"pair": f"{a}/{b}", "y": a, "x": b, "sector": sec, **t, "z": z})
    keep = Q.benjamini_hochberg([t["p"] for t in tested], 0.05) if tested else []
    rows = []
    for t, fdr in zip(tested, keep):
        checks = {"fdr": fdr, "hurst": t["hurst"] is not None and t["hurst"] < 0.45,
                  "half_life": 5 < t["half_life"] < 25, "cost": t["expected_move_pct"] >= hurdle}
        qualified = all(checks.values())
        signal = None
        if qualified and t["z"] is not None:
            if abs(t["z"]) >= 3.5:
                signal = "stop zone (|z| >= 3.5)"
            elif t["z"] >= 2:
                signal = f"SHORT {t['y']} / LONG {t['x']} x{t['beta']:.2f}"
            elif t["z"] <= -2:
                signal = f"LONG {t['y']} / SHORT {t['x']} x{t['beta']:.2f}"
            else:
                signal = "wait (|z| < 2)"
        rows.append({k: t[k] for k in ("pair", "sector", "beta", "tau", "p", "half_life", "hurst", "z", "expected_move_pct")}
                    | {"checks": checks, "qualified": qualified, "signal": signal})
    rows.sort(key=lambda r: (not r["qualified"], r["p"]))
    bn = banknifty_ratio()
    count = lambda key: f"{sum(r['checks'][key] for r in rows)} of {len(rows)} pairs"
    gates = [gate("Engle-Granger ADF p < 0.05 after 5 % BH-FDR", any(r["checks"]["fdr"] for r in rows) if rows else None, count("fdr")),
             gate("Generalised Hurst < 0.45", any(r["checks"]["hurst"] for r in rows) if rows else None, count("hurst")),
             gate("OU half-life 5-25 sessions", any(r["checks"]["half_life"] for r in rows) if rows else None, count("half_life")),
             gate(f"Cost hurdle: 2.0 -> 0.25 z move >= 4x costs ({hurdle:.2f} %)", any(r["checks"]["cost"] for r in rows) if rows else None, count("cost")),
             gate("All four on one pair", any(r["qualified"] for r in rows) if rows else None, f"{sum(r['qualified'] for r in rows)} qualified"),
             gate("No earnings within 5 sessions / MWPL < 80 %", None, None, "results calendar and MWPL (not in ZILLERS)")]
    return {"id": "S4", "name": "Half-life and cost-gated sector pairs", "sleeve": "C1", "gates": gates,
            "signal": {"pairs": rows[:40], "qualified": sum(r["qualified"] for r in rows), "tested": len(rows),
                       "hurdle_pct": hurdle, "two_leg_cost_bps": two_leg_cost_bps(), "banknifty_nifty": bn,
                       "rules": "enter next morning at |z| >= 2, target |z| <= 0.25, stop |z| >= 3.5 or -2.5 %, "
                                "time stop 2.5x half-life (max 30), exit T-2 before monthly expiry"}}


def banknifty_ratio() -> Optional[Dict]:
    days, m = aligned([BANKNIFTY, NIFTY])
    if len(days) < 260:
        return {"status": "needs Nifty Bank history (the chart feed backfills it)"}
    lr = np.log(m[:, 0] / m[:, 1])
    win = lr[-250:]
    z = float((lr[-1] - win.mean()) / (win.std(ddof=1) or 1))
    return {"z": z, "signal": "SHORT BANKNIFTY / LONG NIFTY" if z > 2 else "LONG BANKNIFTY / SHORT NIFTY" if z < -2 else "wait",
            "rules": "250-day log-ratio z: enter |z| > 2, target 0, stop 3.5, max 20 sessions"}


def monthly_expiry(d: date) -> date:
    """Last Tuesday (from Sep 2025; last Thursday before) of d's month."""
    nxt = (d.replace(day=28) + timedelta(days=4)).replace(day=1)
    last = nxt - timedelta(days=1)
    wd = expiry_weekday(d)
    while last.weekday() != wd:
        last -= timedelta(days=1)
    return last


def backtest4(max_pairs: int = 5) -> Dict:
    """Walk-forward on the Nifty calendar: every 21 sessions re-test every sector pair on its own common closes in
    the trailing 252 sessions (BH-FDR across the pairs tested), then trade the qualified ones until the next re-test
    (open trades run to their own exits). Equal capital per slot; returns on the y-leg notional net of costs."""
    cands = pair_candidates()
    closes = {}
    for a, b, _ in cands:
        for s in (a, b):
            if s not in closes:
                closes[s] = series(s)
    calendar = sorted(series(NIFTY))
    if len(calendar) < 300:
        return {"error": "needs Nifty history"}
    cost = two_leg_cost_bps() / 1e4
    hurdle = 4 * cost * 100
    active: Dict[str, dict] = {}
    trades, nav, curve, retests = [], 1.0, [], 0
    gate_counts = {"tested": 0, "fdr": 0, "hurst": 0, "half_life": 0, "cost": 0}
    params: Dict[str, dict] = {}

    def spread_at(t, d):
        y, x = closes[t["y"]].get(d), closes[t["x"]].get(d)
        return math.log(y["c"]) - (t["alpha"] + t["beta"] * math.log(x["c"])) if y and x else None

    for i in range(252, len(calendar)):
        d = calendar[i]
        if (i - 252) % 21 == 0:
            window = calendar[i - 252:i]
            tested = []
            for a, b, sec in cands:
                common = [x for x in window if x in closes[a] and x in closes[b]]
                if len(common) < 240:
                    continue
                t = pair_test(np.log([closes[a][x]["c"] for x in common]), np.log([closes[b][x]["c"] for x in common]))
                tested.append((f"{a}/{b}", a, b, t))
            retests += 1
            keep = Q.benjamini_hochberg([t[3]["p"] for t in tested], 0.05) if tested else []
            for (_, _, _, t), k in zip(tested, keep):
                gate_counts["tested"] += 1
                gate_counts["fdr"] += bool(k)
                gate_counts["hurst"] += bool(t["hurst"] is not None and t["hurst"] < 0.45)
                gate_counts["half_life"] += bool(5 < t["half_life"] < 25)
                gate_counts["cost"] += bool(t["expected_move_pct"] >= hurdle)
            params = {p: dict(t, y=a, x=b) for (p, a, b, t), k in zip(tested, keep)
                      if k and t["hurst"] is not None and t["hurst"] < 0.45 and 5 < t["half_life"] < 25
                      and t["expected_move_pct"] >= hurdle}
        day_ret = 0.0
        for p, pos in list(active.items()):
            t = pos["t"]
            s_now = spread_at(t, d)
            if s_now is None:
                continue
            gross = -pos["side"] * (s_now - pos["last"])
            day_ret += gross / max_pairs
            pos["last"], pos["pnl"], pos["days"] = s_now, pos["pnl"] + gross, pos["days"] + 1
            pos["window"] = (pos["window"] + [s_now])[-t["window"]:]
            z = (s_now - np.mean(pos["window"])) / (np.std(pos["window"], ddof=1) or 1)
            reason = None
            if abs(z) <= 0.25:
                reason = "target"
            elif abs(z) >= 3.5 or pos["pnl"] <= -0.025:
                reason = "stop"
            elif pos["days"] >= min(30, 2.5 * t["half_life"]):
                reason = "time"
            elif (monthly_expiry(d) - d).days in (1, 2):
                reason = "T-2 roll"
            if reason:
                day_ret -= cost / max_pairs
                trades.append({"pair": p, "entry": pos["entry"], "exit": d.isoformat(), "days": pos["days"],
                               "return": pos["pnl"] - cost, "reason": reason})
                del active[p]
        for p, t in params.items():
            if p in active or len(active) >= max_pairs or t["window"] < 5:
                continue
            spread = [v for v in (spread_at(t, x) for x in calendar[max(0, i - t["window"] + 1):i + 1]) if v is not None]
            if len(spread) < max(5, t["window"] - 2):
                continue
            z = (spread[-1] - np.mean(spread)) / (np.std(spread, ddof=1) or 1)
            if 2 <= abs(z) < 3.5:
                active[p] = {"t": t, "side": 1 if z > 0 else -1, "last": spread[-1], "pnl": 0.0, "days": 0,
                             "entry": d.isoformat(), "window": spread}
        nav *= 1 + day_ret
        curve.append((d, nav))
    nifty = series(NIFTY)
    bench = [(d, nifty[d]["c"]) for d, _ in curve]
    return summarize("S4", curve, bench, extra={"trades": trades[-25:], "trade_count": len(trades), "retests": retests,
                                                "gate_counts": gate_counts,
                                                "win_rate": float(np.mean([t["return"] > 0 for t in trades])) if trades else None,
                                                "avg_trade": float(np.mean([t["return"] for t in trades])) if trades else None,
                                                "two_leg_cost_bps": cost * 1e4})


# ------------------------------------------------------------------------------------ S5 PEAD-flow + IV crush
def pead_events(now_ts: Optional[float] = None) -> List[dict]:
    """Every filing with its SUE, the prior quarter's top-decile cutoff and the 2-day abnormal return vs Nifty."""
    nifty = series(NIFTY)
    nifty_days = sorted(nifty)
    nifty50 = set(service.read("membership.json", {}).get("members", {}).get("nifty_member", []))
    actions = service.read("corporate_actions.json", {})
    with fundamentals.connect() as db:
        symbols = [r[0] for r in db.execute("SELECT DISTINCT symbol FROM results")]
        filings = []
        for sym in symbols:
            rows = fundamentals.restate(fundamentals.history(sym, db), actions.get(sym, {}).get("events", []))
            eps = [r["eps"] for r in rows]
            sues = Q.sue(eps)
            for r, s in zip(rows, sues):
                if s is not None and r.get("published"):
                    filings.append({"symbol": sym, "period_end": r["period_end"], "published": r["published"], "sue": s})
    by_q: Dict[str, List[float]] = {}
    for f in filings:
        by_q.setdefault(f["period_end"][:7], []).append(f["sue"])
    quarters = sorted(by_q)
    for f in filings:
        q = f["period_end"][:7]
        prior = [k for k in quarters if k < q]
        cut = float(np.percentile(by_q[prior[-1]], 90)) if prior and len(by_q[prior[-1]]) >= 10 else None
        f["cutoff"], f["top_decile"] = cut, cut is not None and f["sue"] >= cut
        f["nifty50"] = f["symbol"] in nifty50
        pub = datetime.fromtimestamp(f["published"], IST)
        d0 = pub.date() if pub.hour * 60 + pub.minute < 930 else pub.date() + timedelta(days=1)
        sbars = series(f["symbol"])
        sdays = sorted(sbars)
        after = [d for d in sdays if d >= d0]
        before = [d for d in sdays if d < d0]
        f["abnormal_2d"] = None
        if len(after) >= 2 and before and after[1] in nifty and before[-1] in nifty:
            r = sbars[after[1]]["c"] / sbars[before[-1]]["c"] - 1
            m = nifty[after[1]]["c"] / nifty[before[-1]]["c"] - 1
            f["abnormal_2d"] = r - m
            f["entry_day"] = after[2].isoformat() if len(after) > 2 else None
    return filings


def strategy5(ctx: Dict, now: Optional[datetime] = None) -> Dict:
    now = now or datetime.now(IST)
    events = pead_events()
    exchange_rows = service.read("exchange.json", {}).get("symbols", {})
    recent_cut = (now - timedelta(days=21)).timestamp()
    signals = []
    for f in sorted(events, key=lambda e: -e["published"]):
        if f["published"] < recent_cut:
            continue
        dlv = exchange_rows.get(f["symbol"], {}).get("delivery_pct")
        checks = {"top_decile_sue": f["top_decile"], "abnormal_2_12": f["abnormal_2d"] is not None and 0.025 <= f["abnormal_2d"] <= 0.12,
                  "delivery_50": dlv is not None and dlv >= 50, "ex_nifty50": not f["nifty50"], "pledge": None}
        signals.append({**{k: f.get(k) for k in ("symbol", "period_end", "sue", "cutoff", "abnormal_2d", "entry_day")},
                        "published": f["published"], "delivery_pct": dlv, "checks": checks,
                        "enter": all(v for k, v in checks.items() if k != "pledge")})
    today = now.date().isoformat()
    event_day = today in CFG.get("events", [])
    gates = [gate("PEAD: top-decile SUE (prior-quarter cutoff)", any(s["checks"]["top_decile_sue"] for s in signals) if signals else None,
                  f"{len(signals)} filings in 21 days"),
             gate("2-day abnormal return +2.5 % to +12 %", any(s["checks"]["abnormal_2_12"] for s in signals) if signals else None),
             gate("Delivery >= 50 %", any(s["checks"]["delivery_50"] for s in signals) if signals else None, "latest session (3-day average not stored)"),
             gate("Promoter pledge <= 15 %", None, None, "NSE pledge data (not in ZILLERS)"),
             gate("IV crush: Budget / RBI MPC day", event_day, today, "dates in config blueprint.events"),
             gate("IV crush: front ATM IV >= 1.25x next, BF25 > 80th pct", None, None, "option-chain term structure (not in ZILLERS)")]
    return {"id": "S5", "name": "Midcap PEAD-flow + scheduled IV crush", "sleeve": "C2", "gates": gates,
            "signal": {"pead": signals[:30], "entries": [s["symbol"] for s in signals if s["enter"]],
                       "rules": "enter next-day VWAP (close used), hold 45 sessions or T-3 before next results, trailing "
                                "2.5x ATR(20) stop", "events": CFG.get("events", [])}}


def backtest5() -> Dict:
    events = [e for e in pead_events() if e["top_decile"] and not e["nifty50"] and e["abnormal_2d"] is not None
              and 0.025 <= e["abnormal_2d"] <= 0.12 and e.get("entry_day")]
    nifty = series(NIFTY)
    cost = Q.round_trip_cost("delivery", 10_00_000, slip_bps=10)["all_in_bps"] / 1e4
    trades = []
    for e in events:
        b = bars(e["symbol"])
        days = [datetime.fromtimestamp(x["t"], IST).date().isoformat() for x in b]
        if e["entry_day"] not in days:
            continue
        i = days.index(e["entry_day"])
        entry = b[i]["c"]
        high = entry
        exit_i = min(len(b) - 1, i + 45)
        reason = "45 sessions" if i + 45 < len(b) else "open"
        for j in range(i + 1, min(len(b), i + 46)):
            trs = [max(x["h"], y["c"]) - min(x["l"], y["c"]) for x, y in zip(b[j - 19:j + 1], b[j - 20:j])]
            atr = sum(trs) / len(trs) if trs else 0
            high = max(high, b[j]["c"])
            if b[j]["c"] < high - 2.5 * atr:
                exit_i, reason = j, "ATR stop"
                break
        ret = b[exit_i]["c"] / entry - 1 - cost
        d0, d1 = datetime.fromtimestamp(b[i]["t"], IST).date(), datetime.fromtimestamp(b[exit_i]["t"], IST).date()
        bench = nifty[d1]["c"] / nifty[d0]["c"] - 1 if d0 in nifty and d1 in nifty else None
        trades.append({"symbol": e["symbol"], "entry": e["entry_day"], "exit": d1.isoformat(), "return": ret,
                       "excess": ret - bench if bench is not None else None, "reason": reason, "sue": e["sue"]})
    return trade_summary("S5", trades, periods=6, extra={"filters": "delivery % and pledge not applied historically (not stored)"})


# ---------------------------------------------------------------------------------------- summaries and DSR
def summarize(sid: str, curve: List[Tuple[date, float]], bench: List[Tuple[date, float]], extra: Optional[dict] = None) -> Dict:
    if len(curve) < 30:
        return {"error": "not enough history", **(extra or {})}
    nav = np.array([v for _, v in curve])
    rets = np.diff(nav) / nav[:-1]
    years = len(nav) / 252
    cagr = nav[-1] ** (1 / years) - 1
    peak = np.maximum.accumulate(nav)
    stats = Q.sharpe_stats(rets - CFG["rf"] / 252)
    dsr = Q.deflated_sharpe(stats["sharpe"] or 0, TRIALS.get(sid, 1), 0.25, stats["nobs"], stats["skew"], stats["kurt"]) \
        if stats["sharpe"] is not None else None
    b = np.array([v for _, v in bench]) if bench else None
    step = max(1, len(curve) // 160)
    return {"strategy": sid, "start": curve[0][0].isoformat(), "end": curve[-1][0].isoformat(), "cagr": float(cagr),
            "vol": float(np.std(rets) * math.sqrt(252)), "sharpe": stats["sharpe"], "max_dd": float((nav / peak - 1).min()),
            "benchmark_cagr": float((b[-1] / b[0]) ** (1 / years) - 1) if b is not None and len(b) > 1 else None,
            "dsr": dsr, "curve": [[curve[i][0].isoformat(), round(float(nav[i]), 5),
                                   round(float(b[i] / b[0]), 5) if b is not None and i < len(b) else None]
                                  for i in range(0, len(curve), step)], **(extra or {})}


def trade_summary(sid: str, trades: List[dict], periods: int, extra: Optional[dict] = None) -> Dict:
    if not trades:
        return {"strategy": sid, "trades": [], "count": 0, **(extra or {})}
    r = np.array([t["return"] for t in trades], float)
    wins, losses = r[r > 0], r[r <= 0]
    stats = Q.sharpe_stats(r, periods)
    dsr = Q.deflated_sharpe(stats["sharpe"] or 0, TRIALS.get(sid, 1), 0.25, len(r), stats["skew"], stats["kurt"], periods) \
        if stats["sharpe"] is not None and len(r) > 2 else None
    nav = np.cumprod(1 + r)
    return {"strategy": sid, "count": len(trades), "win_rate": float((r > 0).mean()), "avg_return": float(r.mean()),
            "profit_factor": float(wins.sum() / -losses.sum()) if losses.sum() < 0 else None,
            "sharpe": stats["sharpe"], "max_dd": float((nav / np.maximum.accumulate(nav) - 1).min()), "dsr": dsr,
            "total_pnl": float(sum(t.get("pnl", 0) for t in trades)) if "pnl" in trades[0] else None,
            "trades": trades[-30:], "curve": [[t.get("exit"), round(float(v), 5)] for t, v in zip(trades, nav)], **(extra or {})}


# ------------------------------------------------------------------------------------------------- portfolio
def portfolio(ledger_report: Optional[dict] = None, ctx: Optional[dict] = None, mc_paths: int = 4000) -> Dict:
    a = CFG["assumptions"]
    w = [CFG["sleeves"][k] for k in ("A", "B", "C")]
    stats = Q.portfolio_stats(w, a["mu"], a["vols"], a["corr"], CFG["rf"])
    capital = CFG["capital"]
    collateral = Q.collateral_5050(capital * w[0], capital * (1 - w[0]))
    mc = monte_carlo_cached(round(stats["return"], 6), round(stats["vol"], 6), mc_paths)
    ctx = ctx or {}
    vix, vix_prev = ctx.get("vix"), ctx.get("vix_prev")
    vix_jump = (vix / vix_prev - 1) if vix and vix_prev else None
    day_pnl = None
    if ledger_report:                                     # equity rows: day, opening, last, low, high
        today = datetime.now(IST).date().isoformat()
        row = next((r for r in ledger_report.get("equity", []) if r.get("day") == today), None)
        if row and row.get("opening"):
            day_pnl = (row["last"] - row["opening"]) / row["opening"]
    when = "today" if ctx.get("vix_live") else f"last session {ctx.get('vix_as_of') or ''}".strip()
    kills = [gate("Daily loss above -1.5 % of equity", None if day_pnl is None else day_pnl > -0.015,
                  None if day_pnl is None else f"{day_pnl * 100:.2f} %",
                  "sign in (paper ledger day P&L)" if ledger_report is None else "today's paper equity mark"),
             gate("India VIX not up > 18 % intraday", None if vix_jump is None else vix_jump <= 0.18,
                  None if vix_jump is None else f"{vix_jump * 100:+.1f} % ({when})"),
             gate("India VIX below 30", None if vix is None else vix < 30, vix),
             gate("Net short-option delta <= 25 % of NAV", True, "0 (no option positions: paper cash only)")]
    return {"sleeves": [{"sleeve": "A", "weight": w[0], "strategies": ["S1"], "mu": a["mu"][0], "vol": a["vols"][0]},
                        {"sleeve": "B", "weight": w[1], "strategies": ["S2", "S3"], "mu": a["mu"][1], "vol": a["vols"][1]},
                        {"sleeve": "C", "weight": w[2], "strategies": ["S4", "S5"], "mu": a["mu"][2], "vol": a["vols"][2]}],
            "stats": stats, "kelly": Q.kelly(a["mu"], a["vols"], a["corr"], CFG["rf"]),
            "quarter_kelly": Q.kelly(a["mu"], a["vols"], a["corr"], CFG["rf"], 0.25), "capital": capital,
            "collateral": collateral, "monte_carlo": mc, "kill_switches": kills,
            "deployment": ["Stage 1: bias-free validation, DSR >= 0.95 over <= 10 pre-registered variants",
                           "Stage 2: 60-day forward paper test over >= 8 expiry cycles (the journal below)",
                           "Stage 3: 25 % pilot capital for one quarter", "Stage 4: full scale within 15 % of Stage 1 slippage"]}


@lru_cache(maxsize=8)
def monte_carlo_cached(mu: float, vol: float, paths: int) -> Dict:
    return Q.monte_carlo(mu, vol, CFG["rf"], paths=paths)


# ------------------------------------------------------------------------------------------------ assembly
def evaluate(ledger_report: Optional[dict] = None) -> Dict:
    """Live state of all five strategies and the portfolio, journalled once a day (the Stage 2 forward record)."""
    now = datetime.now(IST)
    ctx = context(now)
    out = {"as_of": now.timestamp(), "session": session(now)["status"], "context": {k: v for k, v in ctx.items() if k != "allocation"},
           "strategies": []}
    for fn in (lambda: strategy1(ctx), lambda: strategy2(ctx, now), lambda: strategy3(ctx, now),
               lambda: strategy4(now), lambda: strategy5(ctx, now)):
        try:
            out["strategies"].append(fn())
        except Exception as exc:                      # one strategy's missing data never hides the others
            out["strategies"].append({"error": f"{type(exc).__name__}: {str(exc)[:160]}"})
    out["portfolio"] = portfolio(ledger_report, ctx)
    journal(out, now)
    out["journal"] = read_journal()[-20:]
    return out


def journal(doc: Dict, now: datetime) -> None:
    path = service.STATE / "quant_journal.jsonl"
    day = now.date().isoformat()
    for line in read_journal()[-1:]:
        if line.get("day") == day:
            return
    entry = {"day": day, "regime": doc["context"].get("regime"), "vix": doc["context"].get("vix"),
             "strategies": {s.get("id"): {"gates": [g["status"] for g in s.get("gates", [])],
                                          "signal": _short(s.get("signal"))} for s in doc["strategies"] if s.get("id")}}
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(entry) + "\n")


def _short(signal) -> Optional[str]:
    if not signal:
        return None
    if "holdings" in signal:
        return f"{len(signal['holdings'])} holdings, equity {signal['equity']:.0%}"
    if "credit_points" in signal:
        return f"credit {signal['credit_points']:.1f} pts"
    if "pairs" in signal:
        return f"{signal['qualified']} qualified pairs"
    if "pead" in signal:
        return f"{len(signal['entries'])} PEAD entries"
    return None


def read_journal() -> List[dict]:
    try:
        return [json.loads(x) for x in (service.STATE / "quant_journal.jsonl").read_text(encoding="utf-8").splitlines() if x.strip()]
    except (OSError, ValueError):
        return []


BACKTESTS = {"S1": backtest1, "S2": backtest2, "S4": backtest4, "S5": backtest5}


HISTORY_START = date(2023, 5, 6)           # FYERS serves daily history from this date


def ensure_history(broker, stocks: bool = False, per_day: int = 40, pool: int = 300) -> int:
    """Worker side. Nifty Bank daily history for the Bank Nifty / Nifty ratio (once); with `stocks`, two years of
    daily bars for up to `per_day` of the top `pool` universe stocks that lack a year (after the close: ~2 FYERS
    calls each, low priority). Returns how many series were requested."""
    if not hasattr(broker, "history"):
        return 0
    span = min(730, (date.today() - HISTORY_START).days)
    done = 0
    if len(data.candles(BANKNIFTY, "1d")) < 400:
        broker.history(BANKNIFTY, 1440, span)
        done += 1
    latest = datetime.now(IST).date() - timedelta(days=1)
    for sym in (NIFTY, VIX, BANKNIFTY):                    # keep the index closes current (VIX lagged by days)
        b = data.candles(sym, "1d")
        if b and datetime.fromtimestamp(b[-1]["t"], IST).date() < latest:
            broker.history(sym, 1440, 40)
            done += 1
    if stocks:
        for u in service.read("universe.json", {}).get("symbols", [])[:pool]:
            if done >= per_day:
                break
            if len(data.candles(u["symbol"], "1d")) < 252:
                try:
                    broker.history(u["symbol"], 1440, span)
                except Exception as exc:
                    print("daily history", u["symbol"], type(exc).__name__, str(exc)[:100], flush=True)
                done += 1
    _bars.cache_clear()
    return done
