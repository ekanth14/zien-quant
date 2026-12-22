"""QuantConnect LEAN's Algorithm Framework design, ported natively for NSE cash equities (paper research only).

LEAN splits a strategy into five swappable models (github.com/QuantConnect/Lean, Algorithm.Framework):
  Universe selection -> Alpha (insights) -> Portfolio construction (target weights) -> Risk management -> Execution.
This module keeps that structure and LEAN's model names, on daily NSE bars from the local archive:
  * Universe: an explicit list, or the top N of the ZILLERS potential ranking.
  * Alpha: EMA cross, RSI, historical returns (momentum), MACD (LEAN's stock alpha models), and NIFTY residual momentum
    (the Avyakta rule).
  * Portfolio construction: equal weighting, insight (confidence) weighting, risk parity (inverse volatility) and
    minimum variance (long-only), each capped at the account's per-position limit.
  * Risk management: maximum drawdown per security, trailing stop, maximum sector exposure, maximum portfolio drawdown.
  * Execution: immediate, at the next session's open, with volume-based slippage, the 1 %-of-volume cap and the NSE
    delivery (CNC) charge schedule, the same conventions as the ZILLERS Lab.
Statistics use LEAN's definitions (lean_stats.py). Past results do not predict future returns.
"""
import math
from dataclasses import dataclass
from datetime import datetime
from typing import Dict, List, Optional

import numpy as np

from . import data, india_rules, lean_stats, research_execution as execution, service
from .indicators import ema, macd, rsi
from .market import CONFIG, IST, charges_inr

LOOKBACK = 260          # sessions of history before the first rebalance
MIN_ORDER = 0.01        # smallest rebalance trade, as a share of the portfolio


@dataclass
class Insight:
    symbol: str
    direction: int          # 1 = up (long), 0 = flat
    confidence: float = 1.0


# ---------------------------------------------------------------- alpha models: per-symbol (direction, confidence) series
def _alpha_ema(bars, ctx):
    c = [b["c"] for b in bars]
    f, s = ema(c, 12), ema(c, 26)
    return [(1 if f[i] is not None and s[i] is not None and f[i] > s[i] else 0, 1.0) for i in range(len(c))]


def _alpha_rsi(bars, ctx):
    """LEAN RsiAlphaModel (14; oversold 30, overbought 70), long-only: up after RSI trips low, until it trips high
    or 14 sessions pass."""
    r = rsi([b["c"] for b in bars], 14)
    out, held = [], None
    for i, v in enumerate(r):
        if v is not None and v < 30:
            held = i
        if held is not None and ((v is not None and v > 70) or i - held > 14):
            held = None
        out.append((1 if held is not None else 0, 1.0))
    return out


def _alpha_momentum(bars, ctx):
    """LEAN HistoricalReturnsAlphaModel (lookback 63 sessions): up when the trailing return is positive;
    confidence grows with the return (used by insight weighting)."""
    c = [b["c"] for b in bars]
    out = []
    for i in range(len(c)):
        ret = c[i] / c[i - 63] - 1 if i >= 63 else None
        out.append((1 if ret is not None and ret > 0 else 0, min(1.0, max(0.05, ret or 0) * 4)))
    return out


def _alpha_macd(bars, ctx):
    """LEAN MacdAlphaModel (12/26/9): up when (MACD - signal) / price exceeds the bounce threshold."""
    c = [b["c"] for b in bars]
    line, sig, _ = macd(c)
    return [(1 if line[i] is not None and sig[i] is not None and (line[i] - sig[i]) / c[i] > 0.002 else 0, 1.0)
            for i in range(len(c))]


def _alpha_residual(bars, ctx):
    pos = india_rules.positions_daily(bars, ctx.get("nifty", ()))["resid_mom"]
    return [(int(p), 1.0) for p in pos]


ALPHAS = {
    "ema_cross": ("EMA cross 12/26 (LEAN EmaCrossAlphaModel)", _alpha_ema),
    "rsi": ("RSI 14, 30/70 (LEAN RsiAlphaModel)", _alpha_rsi),
    "momentum": ("Historical returns 63d (LEAN HistoricalReturnsAlphaModel)", _alpha_momentum),
    "macd": ("MACD 12/26/9 (LEAN MacdAlphaModel)", _alpha_macd),
    "residual_momentum": ("NIFTY residual momentum (Avyakta)", _alpha_residual),
}


# ---------------------------------------------------------------- cross-sectional alphas (see the whole universe at each date)
def _aligned_closes(bars, calendar, index):
    """{symbol: closes on every calendar day}, carrying the last close over days a stock did not trade (past only)."""
    out = {}
    for s, bs in bars.items():
        last, row = None, []
        for d in calendar:
            i = index[s].get(d)
            if i is not None:
                last = bs[i]["c"]
            row.append(last)
        out[s] = row
    return out


def _to_bars(by_day, bars, calendar, index):
    """Per-calendar-day (direction, confidence) -> per-symbol lists aligned to each stock's own bars."""
    pos = {d: k for k, d in enumerate(calendar)}
    out = {}
    for s, bs in bars.items():
        row = [(0, 1.0)] * len(bs)
        for d, i in index[s].items():
            k = pos.get(d)
            if k is not None:
                row[i] = by_day[s][k]
        out[s] = row
    return out


def _mom_12_1(px, k):
    a, b = (px[k - 21] if k >= 252 else None), (px[k - 252] if k >= 252 else None)
    return a / b - 1 if a and b else None


def cross_enhanced_momentum(bars, calendar, index, ctx):
    """Enhanced momentum (Sehgal et al. 2024, India): relative strength (top 30 % by 12-1 return) AND absolute
    momentum (12-1 return above zero). Confidence = the stock's percentile rank (used by insight weighting)."""
    px = _aligned_closes(bars, calendar, index)
    by_day = {s: [(0, 1.0)] * len(calendar) for s in bars}
    for k in range(len(calendar)):
        m = {s: r for s in bars if (r := _mom_12_1(px[s], k)) is not None}
        if len(m) < 3:
            continue
        ranked = sorted(m, key=m.get)
        for rank, s in enumerate(ranked):
            pctl = (rank + 1) / len(ranked)
            by_day[s][k] = (1 if pctl >= .7 and m[s] > 0 else 0, pctl)
    return _to_bars(by_day, bars, calendar, index)


def cross_fip(bars, calendar, index, ctx):
    """Frog-in-the-pan (Da, Gurun & Warachka 2014): among the top half by 12-1 return (and above zero), hold the
    third whose momentum came from the most continuous information (lowest ID)."""
    from .research_rules import info_discreteness
    px = _aligned_closes(bars, calendar, index)
    by_day = {s: [(0, 1.0)] * len(calendar) for s in bars}
    for k in range(252, len(calendar)):
        m = {s: r for s in bars if (r := _mom_12_1(px[s], k)) is not None}
        if len(m) < 4:
            continue
        top = sorted(m, key=m.get)[len(m) // 2:]
        ids = {s: info_discreteness(px[s], k) for s in top if m[s] > 0 and None not in px[s][k - 252:k + 1]}
        ids = {s: v for s, v in ids.items() if v is not None}
        if not ids:
            continue
        keep = sorted(ids, key=ids.get)[:max(1, len(ids) // 3)]
        for s in keep:
            by_day[s][k] = (1, 1.0)
    return _to_bars(by_day, bars, calendar, index)


def cross_pairs(bars, calendar, index, ctx, form=252, window=63, every=63):
    """Pairs mean reversion, distance method (Gatev et al. 2006; NSE: Sen 2022), long leg only (no delivery
    shorting for retail): each stock is paired with its most correlated partner over the past year (re-picked
    every quarter); buy it when log(P / P_partner) is 2 standard deviations below its 63-day mean, sell when the
    spread is back at the mean or after 20 sessions."""
    px = _aligned_closes(bars, calendar, index)
    syms = [s for s in bars]
    by_day = {s: [(0, 1.0)] * len(calendar) for s in syms}
    partner, held = {}, {s: 0 for s in syms}
    for k in range(form, len(calendar)):
        if (k - form) % every == 0:                               # re-pick partners on past data only
            rets = {}
            for s in syms:
                seg = px[s][k - form:k + 1]
                if None not in seg:
                    a = np.asarray(seg, float)
                    rets[s] = np.diff(np.log(a))
            partner = {}
            for s in rets:
                best = max(((float(np.corrcoef(rets[s], rets[o])[0, 1]), o) for o in rets if o != s), default=(None, None))
                if best[1] is not None and best[0] is not None and best[0] > .5:
                    partner[s] = best[1]
        for s in syms:
            o = partner.get(s)
            if not o or None in px[s][k - window:k + 1] or None in px[o][k - window:k + 1]:
                held[s] = 0
                continue
            spread = np.log(np.asarray(px[s][k - window:k + 1], float) / np.asarray(px[o][k - window:k + 1], float))
            sd = spread[:-1].std(ddof=1)
            z = (spread[-1] - spread[:-1].mean()) / sd if sd > 0 else 0
            if held[s]:
                held[s] = 0 if z >= 0 or held[s] >= 20 else held[s] + 1
            elif z <= -2:
                held[s] = 1
            by_day[s][k] = (1 if held[s] else 0, min(1.0, abs(z) / 3))
    return _to_bars(by_day, bars, calendar, index)


CROSS = {
    "enhanced_momentum": ("Enhanced momentum: relative + absolute 12-1 (Sehgal et al. 2024, India)", cross_enhanced_momentum),
    "fip": ("Frog-in-the-pan momentum, cross-sectional (Da, Gurun & Warachka 2014)", cross_fip),
    "pairs": ("Pairs mean reversion, distance method, long leg (Gatev et al.; NSE: Sen 2022)", cross_pairs),
}


# ---------------------------------------------------------------- portfolio construction models
def _returns(closes: Dict[str, List[float]], symbols, window=126):
    rows = []
    for s in symbols:
        c = np.asarray(closes[s][-window - 1:], float)
        rows.append(np.diff(c) / c[:-1])
    n = min(len(r) for r in rows)
    return np.array([r[-n:] for r in rows])


def pcm_equal(insights, closes):
    up = [i for i in insights if i.direction > 0]
    return {i.symbol: 1 / len(up) for i in up} if up else {}


def pcm_insight(insights, closes):
    up = [i for i in insights if i.direction > 0]
    total = sum(i.confidence for i in up)
    return {i.symbol: i.confidence / total for i in up} if total > 0 else {}


def pcm_risk_parity(insights, closes):
    """Inverse-volatility weights (the closed form of LEAN's RiskParityPortfolioOptimizer for uncorrelated assets)."""
    up = [i.symbol for i in insights if i.direction > 0]
    if not up:
        return {}
    vol = _returns(closes, up, 63).std(axis=1)
    inv = 1 / np.maximum(vol, 1e-6)
    return dict(zip(up, inv / inv.sum()))


def pcm_min_variance(insights, closes):
    """Long-only minimum variance (LEAN MinimumVariancePortfolioOptimizer), with 50 % shrinkage to the diagonal."""
    up = [i.symbol for i in insights if i.direction > 0]
    if len(up) < 2:
        return {s: 1.0 for s in up}
    r = _returns(closes, up, 126)
    cov = np.cov(r)
    cov = .5 * cov + .5 * np.diag(np.diag(cov))
    w = np.full(len(up), 1 / len(up))
    for _ in range(500):                                  # projected gradient on the simplex
        w = np.maximum(w - 0.5 * (cov @ w) / max(np.abs(cov).max(), 1e-12), 0)
        w = w / w.sum() if w.sum() > 0 else np.full(len(up), 1 / len(up))
    return dict(zip(up, w))


def pcm_vol_target(insights, closes, target=.15):
    """Equal weights scaled so the basket's recent volatility (63 sessions, annualised) is at most 15 %
    (risk-managed momentum: Barroso & Santa-Clara 2015; India: Singh & Walia 2022). The rest stays in cash."""
    w = pcm_equal(insights, closes)
    if not w:
        return {}
    basket = _returns(closes, list(w), 63).mean(axis=0)
    vol = float(basket.std(ddof=1) * math.sqrt(252)) if len(basket) > 2 else 0
    scale = min(1.0, target / vol) if vol > 0 else 1.0
    return {s: v * scale for s, v in w.items()}


PCMS = {
    "equal": ("Equal weighting (LEAN EqualWeightingPortfolioConstructionModel)", pcm_equal),
    "vol_target": ("Volatility target 15 % (risk-managed: Barroso & Santa-Clara; India: Singh & Walia)", pcm_vol_target),
    "insight": ("Insight weighting (LEAN InsightWeightingPortfolioConstructionModel)", pcm_insight),
    "risk_parity": ("Risk parity (LEAN RiskParityPortfolioConstructionModel)", pcm_risk_parity),
    "min_variance": ("Minimum variance (LEAN MeanVarianceOptimizationPortfolioConstructionModel)", pcm_min_variance),
}

RISKS = {
    "dd_security": "Maximum drawdown per security 5 % (LEAN MaximumDrawdownPercentPerSecurity)",
    "trailing": "Trailing stop 5 % (LEAN TrailingStopRiskManagementModel)",
    "sector": "Maximum sector exposure 30 % (LEAN MaximumSectorExposureRiskManagementModel)",
    "dd_portfolio": "Maximum portfolio drawdown 10 % (LEAN MaximumDrawdownPercentPortfolio)",
}


def options():
    return {"alphas": {**{k: v[0] for k, v in ALPHAS.items()}, **{k: v[0] for k, v in CROSS.items()}},
            "pcms": {k: v[0] for k, v in PCMS.items()}, "risks": RISKS}


def universe(top: int) -> List[str]:
    rows = service.potential().get("rows", [])
    if rows:
        return [r["symbol"] for r in rows[:top]]
    return [s["symbol"] for s in service.universe().get("symbols", [])[:top]]


def _day(t):
    return datetime.fromtimestamp(t, IST).date().isoformat()


def pit_members(bars, index, day, top, window=60):
    """Point-in-time universe (Qanat: a universe without membership dates flatters every screen with the names that
    survived): the `top` stocks by median traded value over the `window` sessions up to `day`, from data available
    on `day` only."""
    tov = {}
    for s, bs in bars.items():
        i = index[s].get(day)
        if i is None or i + 1 < window:
            continue
        vals = sorted(b["c"] * b["v"] for b in bs[i + 1 - window:i + 1])
        tov[s] = vals[len(vals) // 2]
    return set(sorted(tov, key=tov.get, reverse=True)[:top])


def run(symbols: List[str], alpha="momentum", pcm="equal", risks=("trailing",), rebalance=5, years=3.0,
        capital=1_000_000.0, history=None, pit_top: Optional[int] = None) -> Dict:
    """`pit_top`: treat `symbols` as a candidate pool and, at every rebalance, trade only its `pit_top` most liquid
    names as of that date (point-in-time universe) instead of a list chosen today."""
    """Daily framework backtest. `history` ({symbol: bars, 'NIFTY': bars}) replaces the archive in tests."""
    if (alpha not in ALPHAS and alpha not in CROSS) or pcm not in PCMS or any(r not in RISKS for r in risks):
        raise ValueError("Unknown alpha, portfolio construction or risk model")
    if not 2 <= len(symbols) <= (400 if pit_top else 40) or not 1 <= rebalance <= 63 or not .5 <= years <= 10:
        raise ValueError("2-40 stocks (a pool of up to 400 for a point-in-time universe), rebalance every 1-63 sessions, 0.5-10 years")
    if pit_top is not None and not 2 <= pit_top <= 40:
        raise ValueError("A point-in-time universe holds 2-40 stocks")
    if history is None:
        history = {s: service.records(s, "1d") for s in symbols}
        history["NIFTY"] = data.candles(india_rules.NIFTY, "1d")
    nifty = history.get("NIFTY") or []
    if len(nifty) < LOOKBACK + 20:
        raise ValueError(f"NIFTY 50 history is short ({len(nifty)} of {LOOKBACK + 20} days): on the System page press RUN CHECKS "
                         "(it downloads NIFTY 50 history from FYERS), then run this again")
    calendar = [_day(b["t"]) for b in nifty]
    first = max(LOOKBACK, len(calendar) - int(years * 252))
    bars = {s: history[s] for s in symbols if len(history.get(s) or []) > LOOKBACK}
    if len(bars) < 2:
        raise ValueError("Fewer than 2 of these stocks have a year of daily history")
    index = {s: {_day(b["t"]): i for i, b in enumerate(bs)} for s, bs in bars.items()}
    if alpha in CROSS:                                    # cross-sectional: sees the whole universe at each date
        signals = CROSS[alpha][1](bars, calendar, index, {"nifty": nifty})
    else:
        signals = {s: ALPHAS[alpha][1](bs, {"nifty": nifty}) for s, bs in bars.items()}
    sectors = {r["symbol"]: r.get("sector") for r in data.instruments()} if "sector" in risks else {}
    cap = float(CONFIG["risk"].get("position_cap", .15))

    cash, holdings, entry, high, last_px = capital, {}, {}, {}, {}
    equity, bench, fills, trade_returns = [], [], [], []
    fees = traded = 0.0
    blocked, peak = set(), capital
    pending, pending_exits = None, set()     # target weights (rebalance) / risk liquidations, executed at the next open

    def price(s, day, field):
        i = index[s].get(day)
        return bars[s][i][field] if i is not None else None

    for k in range(first, len(calendar)):
        day = calendar[k]
        # 1) Execution: yesterday's decisions fill at today's open (sells first, then buys).
        if pending is not None or pending_exits:
            nav_open = cash + sum(q * (price(s, day, "o") or last_px[s]) for s, q in holdings.items())
            if pending is not None:
                targets = {s: int(nav_open * w / px) for s, w in pending.items() if (px := price(s, day, "o"))}
            else:                                                  # risk exits only: other holdings untouched
                targets = {s: q for s, q in holdings.items() if s not in pending_exits}
            for s in sorted(set(holdings) | set(targets), key=lambda s: targets.get(s, 0) - holdings.get(s, 0)):
                i = index[s].get(day)
                if i is None:
                    continue
                want, have = targets.get(s, 0), holdings.get(s, 0)
                qty = want - have
                # LEAN's minimum order margin: skip adjustments under 1 % of the portfolio (full exits always trade).
                if qty == 0 or (want and abs(qty) * bars[s][i]["o"] < MIN_ORDER * nav_open):
                    continue
                vol = execution.volume_reference(bars[s], i)
                qty = max(-have, min(qty, execution.liquidity_cap(vol)))
                if qty == 0:
                    continue
                side = "BUY" if qty > 0 else "SELL"
                fill = execution.market_fill(bars[s][i]["o"], abs(qty), max(vol, 1), side)
                fee = charges_inr("CNC", side, fill, abs(qty))["total"]
                if side == "BUY" and qty * fill + fee > cash:
                    qty = int((cash - fee) / fill)
                    if qty <= 0:
                        continue
                cash -= qty * fill + fee
                fees += fee
                traded += abs(qty) * fill
                if side == "BUY":
                    old = holdings.get(s, 0)
                    entry[s] = (entry.get(s, fill) * old + fill * qty) / (old + qty)
                    high[s] = max(high.get(s, fill), fill)
                else:
                    trade_returns.append((fill / entry.get(s, fill) - 1) - fee / max(1.0, abs(qty) * fill))
                holdings[s] = holdings.get(s, 0) + qty
                if holdings[s] == 0:
                    holdings.pop(s)
                    entry.pop(s, None)
                    high.pop(s, None)
                fills.append({"day": day, "symbol": s, "side": side, "qty": abs(qty), "price": round(fill, 2), "fee": round(fee, 2)})
            pending, pending_exits = None, set()
        # 2) Mark to the close (a stock without a bar today keeps its last close).
        for s in bars:
            c = price(s, day, "c")
            if c is not None:
                last_px[s] = c
        closes_today = {s: price(s, day, "c") for s in holdings}
        nav = cash + sum(q * last_px[s] for s, q in holdings.items())
        equity.append(nav)
        bench.append(nifty[k]["c"])
        peak = max(peak, nav)
        # 3) Risk management on today's close: liquidations execute at the next open.
        exits = set()
        for s, q in holdings.items():
            c = closes_today.get(s)
            if c is None:
                continue
            high[s] = max(high.get(s, c), c)
            if "dd_security" in risks and c / entry[s] - 1 <= -.05:
                exits.add(s)
            if "trailing" in risks and c / high[s] - 1 <= -.05:
                exits.add(s)
        if "dd_portfolio" in risks and nav / peak - 1 <= -.10:
            exits |= set(holdings)
            peak = nav                                             # LEAN resets the high-water mark after acting
        blocked |= exits
        # 4) Alpha + portfolio construction on the rebalance schedule (decided on the close, filled next open).
        if (k - first) % rebalance:
            pending_exits = exits                                  # between rebalances only risk exits trade
        else:
            blocked = set(exits)                                   # risk exits stay out until the next rebalance
            insights = []
            members = pit_members(bars, index, day, pit_top) if pit_top else None
            for s in bars:
                i = index[s].get(day)
                if i is None or s in blocked or (members is not None and s not in members):
                    continue
                d, conf = signals[s][i]
                insights.append(Insight(s, d, conf))
            history_closes = {s: [b["c"] for b in bars[s][:index[s][day] + 1]] for s in bars if day in index[s]}
            weights = PCMS[pcm][1](insights, history_closes)
            weights = {s: min(cap, w) for s, w in weights.items() if w > 1e-4}
            if "sector" in risks:
                buckets: Dict[str, float] = {}
                for s, w in sorted(weights.items(), key=lambda x: -x[1]):
                    sec = sectors.get(s)
                    if sec:
                        room = max(0.0, .30 - buckets.get(sec, 0.0))
                        weights[s] = min(w, room)
                        buckets[sec] = buckets.get(sec, 0.0) + weights[s]
            pending = {s: w * .98 for s, w in weights.items() if w > 0}      # 2 % cash buffer for charges
    stats = lean_stats.statistics(equity, bench, trade_returns, fees, traded, CONFIG["risk"].get("risk_free", .065))
    days = calendar[first:]
    return {
        "models": {"universe": (f"top {pit_top} by liquidity at each rebalance, from a pool of {len(bars)} (point-in-time)"
                               if pit_top else f"{len(bars)} NSE stocks (fixed list)"), "alpha": (CROSS.get(alpha) or ALPHAS[alpha])[0], "portfolio": PCMS[pcm][0],
                   "risk": [RISKS[r] for r in risks], "execution": "Immediate at next open · slippage · NSE CNC charges"},
        "symbols": sorted(bars), "start": days[0], "end": days[-1], "capital": capital, "rebalance": rebalance,
        "curve": [{"day": d, "nav": round(v, 2), "nifty": round(capital * b / bench[0], 2)} for d, v, b in zip(days, equity, bench)],
        "statistics": stats, "fills": fills[-60:], "fill_count": len(fills),
        "holdings": {s: q for s, q in holdings.items()}, "sources": sorted({bars[s][-1].get("source", "archive") for s in bars}),
    }
