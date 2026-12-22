"""CNC adaptive-target research on Avyakta's own data: `python -m india_terminal cncresearch` (local files only).

1. Event study (triple-barrier, paired). On every completed 15-minute bar of the archive's liquid stocks a CNC long is
   assumed to sit just below its target, with the bracket Avyakta's CNC trades use (stop 1.5 ATR, target 2R): old
   target T = close + 0.175 ATR (the middle of the 0.35 ATR approach window), old stop S = T - 3 R0, R0 = 1.5 ATR.
   Two policies are run forward on the same bars, at most five sessions (the CNC holding deadline):
     fixed     sell at T (limit) or stop at S
     adaptive  T' = T + 0.75 ATR (capped at T0 + 2 R0), S' = max(S, close - 1 ATR)
   Bars, not ticks: a gap through a level fills at the open (gap loss or gain), a bar that touches both levels is
   AMBIGUOUS and resolved stop-first (pessimistic) and counted; stops pay 2 bp slippage; the sell leg pays CNC fees.
   Each event records the design gates (two independent BUY families with no opposing SELL, close above session
   VWAP and above the close ten bars back, signed efficiency ratio >= 0.5, same-slot relative volume >= 1.2), so the
   gated rule can be compared with ungated baselines. Events of one stock never overlap (purged until resolved).
2. Statistics. Paired difference adaptive - fixed (bp of the bid) per event; 90 % confidence intervals from a
   bootstrap that resamples whole trading dates (dependence within a day is kept); a chronological split
   (first 70 % of dates discovery, last 30 % holdout, never used to choose anything); the hit rate of T' before S'
   with a Wilson interval against the mean break-even probability; liquidity terciles; a 3 x 3 sensitivity grid
   (extension 0.5 / 0.75 / 1.0 ATR x new stop 0.75 / 1.0 / 1.5 ATR) and the Deflated Sharpe Ratio of the chosen
   setting given those nine trials (Bailey & Lopez de Prado 2014).
   Verdict: ADOPT_CANDIDATE only if the holdout interval is above zero with enough events and DSR > 0.95; NO_EDGE if
   the holdout interval is below zero; otherwise INSUFFICIENT_EVIDENCE.
3. Avyakta's CNC trades under the holding rule: each same-day CNC exit replayed with the lock (a purchase-day stop
   sells at the next session's opening price; a purchase-day target earns nothing and the position runs on with its
   bracket), next to the recorded result.
4. Shadow proposals logged by the fleet (TargetRevisionProposed), scored the same way once later bars exist.

The result (work/runtime/india/cnc_research.json) feeds the live edge test in cnc_target.decide (live_edge).
"""
from __future__ import annotations

import json
import math
import random
import sqlite3
import statistics
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from statistics import NormalDist
from typing import Any, Dict, List, Optional, Sequence, Tuple

from . import cnc, cnc_target, service
from .market import IST, RUNTIME, charges_inr

FILE = "cnc_research.json"
BAR = 900
APPROACH_U = 0.175           # target sits this many ATR above the close (mid approach window)
R0_ATR = 1.5                 # CNC stop distance at entry (lab.brackets: stop = 1.5 x ATR %, target = 2 x stop)
HORIZON = 125                # five sessions of 15-minute bars
SLIP = 2e-4
GRID_EXT = (0.5, 0.75, 1.0)
GRID_STOP = (0.75, 1.0, 1.5)
MIN_BARS = 2500


# =========================================================================================== data
def load(db, symbol: str) -> List[Tuple[int, float, float, float, float, float]]:
    return [tuple(r) for r in db.execute("SELECT ts,o,h,l,c,v FROM candles WHERE symbol=? AND timeframe=15 ORDER BY ts",
                                         (symbol,))]


def universe(db, limit: int = 100) -> List[str]:
    ranked = [u["symbol"] for u in (service.universe().get("symbols") or [])]
    counts = dict(db.execute("SELECT symbol, count(*) FROM candles WHERE timeframe=15 GROUP BY symbol"))
    pool = [s for s in ranked if counts.get(s, 0) >= MIN_BARS] or sorted(counts, key=lambda s: -counts[s])
    return [s for s in pool if counts.get(s, 0) >= MIN_BARS][:limit]


def market_index(db, symbols: Sequence[str]) -> Dict[int, float]:
    """Equal-weight market proxy at every 15-minute stamp (the archive has no 15-minute NIFTY): the average log return
    of the stocks that printed both bars, cumulated."""
    acc: Dict[int, List[float]] = {}
    for s in symbols:
        prev = None
        for t, c in db.execute("SELECT ts,c FROM candles WHERE symbol=? AND timeframe=15 ORDER BY ts", (s,)):
            if prev and prev[1] > 0 and c > 0 and t - prev[0] <= 86400 * 4:
                acc.setdefault(t, []).append(math.log(c / prev[1]))
            prev = (t, c)
    level, out = 0.0, {}
    for t in sorted(acc):
        level += statistics.fmean(acc[t])
        out[t] = math.exp(level)
    return out


def daily_gaps(db, symbol: str) -> List[dict]:
    return [{"o": o, "c": c} for o, c in db.execute("SELECT o,c FROM candles WHERE symbol=? AND timeframe=1440 ORDER BY ts",
                                                    (symbol,))]


# =========================================================================================== simulation
def walk(bars, start: int, target: float, stop: float, horizon: int = HORIZON) -> dict:
    """First touch from bar `start` on (bar tuples t,o,h,l,c,v). Gap through a level fills at the open; a bar touching
    both is ambiguous and resolved stop-first."""
    low = math.inf
    end = min(len(bars), start + horizon)
    for j in range(start, end):
        t, o, h, l, c, v = bars[j]
        if o <= stop:
            return {"exit": o * (1 - SLIP), "why": "gap_stop", "bars": j - start + 1, "ambiguous": False, "mae": min(low, l)}
        if o >= target:
            return {"exit": o, "why": "gap_target", "bars": j - start + 1, "ambiguous": False, "mae": min(low, l)}
        hit_s, hit_t = l <= stop, h >= target
        if hit_s:
            return {"exit": stop * (1 - SLIP), "why": "stop", "bars": j - start + 1, "ambiguous": hit_t, "mae": min(low, l)}
        if hit_t:
            return {"exit": target, "why": "target", "bars": j - start + 1, "ambiguous": False, "mae": min(low, l)}
        low = min(low, l)
    if end <= start or end < start + horizon:
        # the archive ends before either level or the deadline: unresolved, never counted as a time exit
        return {"exit": None, "why": "open", "bars": max(0, end - start), "ambiguous": False, "mae": None}
    return {"exit": bars[end - 1][4], "why": "time", "bars": end - start, "ambiguous": False, "mae": low}


def trail(bars, start: int, stop0: float, atr: float, k: float = 2.5, horizon: int = HORIZON,
          cap: Optional[float] = None) -> dict:
    """Chandelier exit (LeBeau; brackets.trail_path): no target; the stop is max(previous stop, highest high since
    the decision - k ATR), computed from completed bars only and applied from the next bar (no look-ahead)."""
    stop, hh = stop0, bars[start - 1][2] if start > 0 else 0.0
    end = min(len(bars), start + horizon)
    for j in range(start, end):
        t, o, h, l, c, v = bars[j]
        if o <= stop:
            return {"exit": o * (1 - SLIP), "why": "gap_stop", "bars": j - start + 1, "ambiguous": False}
        if cap is not None and o >= cap:
            return {"exit": o, "why": "gap_target", "bars": j - start + 1, "ambiguous": False}
        if l <= stop:
            return {"exit": stop * (1 - SLIP), "why": "trail_stop", "bars": j - start + 1,
                    "ambiguous": cap is not None and h >= cap}
        if cap is not None and h >= cap:
            return {"exit": cap, "why": "target", "bars": j - start + 1, "ambiguous": False}
        hh = max(hh, h)
        stop = max(stop, hh - k * atr)
    if end <= start or end < start + horizon:
        return {"exit": None, "why": "open", "bars": max(0, end - start), "ambiguous": False}
    return {"exit": bars[end - 1][4], "why": "time", "bars": end - start, "ambiguous": False}


def fee_bps(price: float, notional: float = 100000.0, product: str = "CNC") -> float:
    qty = max(1, int(notional / price))
    return charges_inr(product, "SELL", price, qty)["total"] / (price * qty) * 1e4


def net_bps(exit_price: float, bid: float, product: str = "CNC") -> float:
    return (exit_price / bid - 1) * 1e4 - fee_bps(exit_price, product=product)


# Bracket geometry per profile (lab.brackets): CNC stop 1.5 ATR, target 2 x stop, held up to five sessions;
# intraday (MIS) stop 1.2 ATR, target 1.5 ATR, squared off at the 15:00 bar (no overnight).
PROFILES = {"cnc": {"r0_atr": 1.5, "target_atr": 3.0, "product": "CNC"},
            "intraday": {"r0_atr": 1.2, "target_atr": 1.5, "product": "MIS"}}
SQUARE_OFF = "15:00"
MIN_ROOM = 4                   # bars to the deadline an extension needs (cnc_target min_bars_to_deadline)


# =========================================================================================== features
class Features:
    """Incremental features on completed bars, each computed from bars known at that bar's end."""

    def __init__(self, bars, bench: Dict[int, float]):
        self.bars, self.bench = bars, bench
        n = len(bars)
        c = [b[4] for b in bars]
        self.atr = [None] * n
        tr = []
        for i, b in enumerate(bars):
            prev = bars[i - 1][4] if i else None
            tr.append(b[2] - b[3] if prev is None else max(b[2] - b[3], abs(b[2] - prev), abs(b[3] - prev)))
            if i == 13:
                self.atr[i] = sum(tr[:14]) / 14
            elif i > 13:
                self.atr[i] = (self.atr[i - 1] * 13 + tr[i]) / 14
        self.e9, self.e21 = cnc_target.ema(c, 9), cnc_target.ema(c, 21)
        self.c = c
        self.day = [datetime.fromtimestamp(b[0], IST).date() for b in bars]
        self.slot = [datetime.fromtimestamp(b[0], IST).strftime("%H:%M") for b in bars]
        self.vwap = [None] * n
        pv = vol = 0.0
        for i, b in enumerate(bars):
            if i == 0 or self.day[i] != self.day[i - 1]:
                pv = vol = 0.0
            pv += (b[2] + b[3] + b[4]) / 3 * b[5]
            vol += b[5]
            self.vwap[i] = pv / vol if vol > 0 else None
        self.rvol = [None] * n
        hist: Dict[str, List[Tuple[Any, float]]] = {}
        for i, b in enumerate(bars):
            past = [v for d, v in hist.get(self.slot[i], []) if d < self.day[i]][-20:]
            if len(past) == 20:
                med = statistics.median(past)
                self.rvol[i] = b[5] / med if med > 0 else None
            hist.setdefault(self.slot[i], []).append((self.day[i], b[5]))
        self.rs = [(c[i] / bench[b[0]]) if bench.get(b[0]) else None for i, b in enumerate(bars)]

    def er(self, i: int, n: int = 10) -> Optional[float]:
        return cnc_target.efficiency(self.c[max(0, i - n):i + 1], n) if i >= n else None

    def families(self, i: int) -> Tuple[set, set]:
        buys, sells = set(), set()
        for k in (i - 1, i):
            if k < 21:
                continue
            b = self.bars[k]
            sp, prev = self.e9[k] - self.e21[k], self.e9[k - 1] - self.e21[k - 1]
            if b[4] > self.e9[k] > self.e21[k] and sp > prev:
                buys.add("trend")
            elif b[4] < self.e9[k] < self.e21[k]:
                sells.add("trend")
            hi = max(x[2] for x in self.bars[k - 20:k])
            lo = min(x[3] for x in self.bars[k - 20:k])
            if b[4] > hi:
                buys.add("breakout")
            elif b[4] < lo:
                sells.add("breakout")
            rs = [x for x in self.rs[k - 20:k + 1] if x is not None]
            if len(rs) == 21:
                if rs[-1] > max(rs[:-1]) and rs[-1] > rs[-11]:
                    buys.add("relative_strength")
                elif rs[-1] < min(rs[:-1]):
                    sells.add("relative_strength")
        return buys, sells

    def gates(self, i: int) -> Dict[str, bool]:
        buys, sells = self.families(i)
        er = self.er(i)
        return {"families": len(buys) >= 2, "no_sell": not sells, "vwap": self.vwap[i] is not None and self.c[i] > self.vwap[i],
                "momentum": i >= 10 and self.c[i] > self.c[i - 10], "efficiency": er is not None and er >= 0.5,
                "rvol": self.rvol[i] is not None and self.rvol[i] >= 1.2}


# =========================================================================================== study
def event(bars, i: int, atr: float, ext: float = 0.75, stop_atr: float = 1.0, profile: str = "cnc",
          horizon: int = HORIZON) -> Optional[dict]:
    prof = PROFILES[profile]
    product = prof["product"]
    bid = bars[i][4]
    T = bid + APPROACH_U * atr
    R0 = prof["r0_atr"] * atr
    S = T - (prof["target_atr"] + prof["r0_atr"]) * atr          # the entry's stop, seen from just below the target
    T2 = min(T + ext * atr, T + 2 * R0)
    S2 = max(S, bid - stop_atr * atr)
    fixed, adapt = walk(bars, i + 1, T, S, horizon), walk(bars, i + 1, T2, S2, horizon)
    trl = trail(bars, i + 1, S2, atr, horizon=horizon)
    capped = trail(bars, i + 1, S2, atr, horizon=horizon, cap=T + 2 * R0)   # bounded: never above T0 + 2 R0
    if fixed["exit"] is None or adapt["exit"] is None or trl["exit"] is None or capped["exit"] is None:
        return None
    up, down = T2 - bid, bid - S2 * (1 - SLIP)
    nb = lambda x: net_bps(x, bid, product)
    tb = nb(trl["exit"])
    return {"fixed": nb(fixed["exit"]), "adaptive": nb(adapt["exit"]), "trail": tb,
            "runner": 0.5 * nb(fixed["exit"]) + 0.5 * tb, "trail_capped": nb(capped["exit"]),
            "bars_fixed": fixed["bars"], "bars_trail": trl["bars"], "bars_adaptive": adapt["bars"],
            "fixed_why": fixed["why"], "adaptive_why": adapt["why"], "hit": adapt["why"] in ("target", "gap_target"),
            "ambiguous": fixed["ambiguous"] or adapt["ambiguous"], "bars": max(fixed["bars"], adapt["bars"]),
            "break_even": down / (up + down), "mae_bps": (adapt["mae"] / bid - 1) * 1e4 if adapt["mae"] else None,
            "resolved_at": i + 1 + max(fixed["bars"], adapt["bars"])}


def regime(bench: Dict[int, float], n: int = 21) -> Dict[int, bool]:
    """Market regime per stamp: the equal-weight proxy above its 21-bar EMA (uses only bars up to that stamp)."""
    ts = sorted(bench)
    e = cnc_target.ema([bench[t] for t in ts], n)
    return {t: bench[t] > e[k] for k, t in enumerate(ts)}


def intraday_room(f: "Features") -> List[int]:
    """For each bar, how many later bars of the same session start before the 15:00 square-off."""
    n = len(f.bars)
    room = [0] * n
    for i in range(n - 2, -1, -1):
        if f.day[i + 1] == f.day[i]:
            room[i] = room[i + 1] + (1 if f.slot[i + 1] < SQUARE_OFF else 0)
    return room


def study(db, symbols: Sequence[str], seed: int = 7, baseline_rate: float = 0.03,
          profiles: Sequence[str] = ("cnc", "intraday")) -> List[dict]:
    """Every profile on the same bars and features: CNC (five sessions, overnight gaps included) and intraday (to the
    15:00 square-off, events only with at least four bars left, as the live deadline gate requires)."""
    bench = market_index(db, symbols)
    up = regime(bench)
    rows: List[dict] = []
    for sym in symbols:
        bars = load(db, sym)
        if len(bars) < MIN_BARS:
            continue
        f = Features(bars, bench)
        room = intraday_room(f)
        turnover = statistics.median(b[4] * b[5] for b in bars[-2000:])
        for profile in profiles:
            rnd = random.Random(f"{seed}:{sym}:{profile}")
            free_g = free_b = 0
            for i in range(40, len(bars) - 2):
                atr = f.atr[i]
                if not atr or atr <= 0:
                    continue
                if profile == "intraday":
                    horizon = room[i]
                    if horizon < MIN_ROOM or f.slot[i] >= SQUARE_OFF:
                        continue
                else:
                    horizon = HORIZON
                g = f.gates(i)
                gated = all(g.values())
                if gated and i < free_g:
                    continue
                if not gated and (i < free_b or rnd.random() > baseline_rate):
                    continue
                ev = event(bars, i, atr, profile=profile, horizon=horizon)
                if ev is None:
                    continue
                if gated:
                    free_g = ev["resolved_at"]
                    grid = {f"{e}|{s}": (lambda x: None if x is None else x["adaptive"] - x["fixed"])(
                        event(bars, i, atr, e, s, profile=profile, horizon=horizon)) for e in GRID_EXT for s in GRID_STOP}
                else:
                    free_b = ev["resolved_at"]
                    grid = None
                rows.append({"profile": profile, "symbol": sym, "date": f.day[i].isoformat(), "t": bars[i][0], "gated": gated,
                             "gates_passed": sum(g.values()), "turnover": turnover, "delta": ev["adaptive"] - ev["fixed"],
                             "d_trail": ev["trail"] - ev["fixed"], "d_runner": ev["runner"] - ev["fixed"],
                             "d_trail_capped": ev["trail_capped"] - ev["fixed"], "bars_fixed": ev["bars_fixed"],
                             "bars_trail": ev["bars_trail"], "bars_adaptive": ev["bars_adaptive"],
                             "market_up": bool(up.get(bars[i][0])), "late": f.slot[i] >= "14:30",
                             **{k: ev[k] for k in ("fixed", "adaptive", "hit", "ambiguous", "bars", "break_even", "mae_bps",
                                                   "fixed_why", "adaptive_why")}, "grid": grid})
    return rows


# =========================================================================================== statistics
def block_bootstrap(rows: Sequence[dict], key: str = "delta", reps: int = 1000, seed: int = 11) -> Tuple[Optional[float], Optional[float]]:
    """90 % interval of the mean by resampling whole trading dates."""
    by: Dict[str, List[float]] = {}
    for r in rows:
        if r.get(key) is not None:
            by.setdefault(r["date"], []).append(r[key])
    days = list(by)
    if len(days) < 5:
        return None, None
    rnd = random.Random(seed)
    means = []
    for _ in range(reps):
        vals = []
        for _ in days:
            vals.extend(by[days[rnd.randrange(len(days))]])
        means.append(statistics.fmean(vals))
    means.sort()
    return means[int(0.05 * reps)], means[int(0.95 * reps) - 1]


def summary(rows: Sequence[dict]) -> Dict[str, Any]:
    n = len(rows)
    if not n:
        return {"n": 0}
    d = [r["delta"] for r in rows]
    lo, hi = block_bootstrap(rows)
    hits = sum(1 for r in rows if r["hit"])
    wl, wh = cnc_target.wilson(hits, n, 1.645)
    return {"n": n, "dates": len({r["date"] for r in rows}), "mean_delta_bps": round(statistics.fmean(d), 2),
            "median_delta_bps": round(statistics.median(d), 2), "ci90": [None if lo is None else round(lo, 2),
                                                                         None if hi is None else round(hi, 2)],
            "adaptive_better_share": round(sum(1 for x in d if x > 0) / n, 3),
            "fixed_mean_bps": round(statistics.fmean(r["fixed"] for r in rows), 2),
            "adaptive_mean_bps": round(statistics.fmean(r["adaptive"] for r in rows), 2),
            "hit_rate": round(hits / n, 4), "hit_ci90": [round(wl, 4), round(wh, 4)],
            "break_even_mean": round(statistics.fmean(r["break_even"] for r in rows), 4),
            "ambiguous_share": round(sum(1 for r in rows if r["ambiguous"]) / n, 4),
            "median_bars": statistics.median(r["bars"] for r in rows),
            "evidence": "OK" if n >= 30 and len({r["date"] for r in rows}) >= 10 else "INSUFFICIENT_EVIDENCE"}


def deflated_sharpe(series: Sequence[float], trial_sharpes: Sequence[float]) -> Optional[float]:
    """Bailey & Lopez de Prado (2014): probability that the observed Sharpe ratio beats the expected maximum of
    len(trial_sharpes) unskilled trials, corrected for skewness and kurtosis of the series."""
    n, k = len(series), len(trial_sharpes)
    if n < 10 or k < 2:
        return None
    m, s = statistics.fmean(series), statistics.pstdev(series)
    if s <= 0:
        return None
    sr = m / s
    skew = sum((x - m) ** 3 for x in series) / n / s ** 3
    kurt = sum((x - m) ** 4 for x in series) / n / s ** 4
    v = statistics.pvariance(trial_sharpes)
    if v <= 0:
        return None
    g = 0.5772156649
    z = NormalDist()
    sr0 = math.sqrt(v) * ((1 - g) * z.inv_cdf(1 - 1 / k) + g * z.inv_cdf(1 - 1 / (k * math.e)))
    den = 1 - skew * sr + (kurt - 1) / 4 * sr * sr
    if den <= 0:
        return None
    return round(z.cdf((sr - sr0) * math.sqrt(n - 1) / math.sqrt(den)), 4)


def analyse(rows: Sequence[dict]) -> Dict[str, Any]:
    gated = [r for r in rows if r["gated"]]
    base = [r for r in rows if not r["gated"]]
    dates = sorted({r["date"] for r in rows})
    cut = dates[int(len(dates) * 0.7)] if dates else ""
    disc = [r for r in gated if r["date"] < cut]
    hold = [r for r in gated if r["date"] >= cut]
    terc = sorted({r["turnover"] for r in gated})
    by_liq = {}
    if terc:
        a, b = terc[len(terc) // 3], terc[2 * len(terc) // 3]
        for name, keep in (("low", lambda x: x < a), ("mid", lambda x: a <= x < b), ("high", lambda x: x >= b)):
            by_liq[name] = summary([r for r in gated if keep(r["turnover"])])
    grid, sharpes = {}, []
    for e in GRID_EXT:
        for s in GRID_STOP:
            key = f"{e}|{s}"
            vals = [r["grid"][key] for r in gated if r.get("grid") and r["grid"].get(key) is not None]
            if len(vals) >= 2 and statistics.pstdev(vals) > 0:
                sharpes.append(statistics.fmean(vals) / statistics.pstdev(vals))
            grid[key] = {"extend_atr": e, "stop_atr": s, "n": len(vals),
                         "mean_delta_bps": round(statistics.fmean(vals), 2) if vals else None}
    policies = {}
    series = {}
    for name, key, held in (("adaptive_extension", "delta", "bars_adaptive"), ("chandelier_trail", "d_trail", "bars_trail"),
                            ("chandelier_trail_capped", "d_trail_capped", "bars_trail"), ("half_exit_runner", "d_runner", "bars_trail")):
        policies[name] = {}
        for label, part in (("all", gated), ("discovery", disc), ("holdout", hold), ("ungated_baseline", base)):
            vals = [r[key] for r in part if r.get(key) is not None]
            lo, hi = block_bootstrap(part, key)
            policies[name][label] = {
                "n": len(vals), "mean_delta_bps": round(statistics.fmean(vals), 2) if vals else None,
                "median_delta_bps": round(statistics.median(vals), 2) if vals else None,
                "better_share": round(sum(1 for x in vals if x > 0) / len(vals), 3) if vals else None,
                "ci90": [None if lo is None else round(lo, 2), None if hi is None else round(hi, 2)],
                "median_bars_held": statistics.median(r[held] for r in part if r.get(held) is not None) if vals else None,
                "median_bars_fixed": statistics.median(r["bars_fixed"] for r in part if r.get("bars_fixed") is not None) if vals else None}
        series[name] = [r[key] for r in gated if r.get(key) is not None]
        if len(series[name]) > 1 and statistics.pstdev(series[name]) > 0:
            sharpes.append(statistics.fmean(series[name]) / statistics.pstdev(series[name]))
    for name, v in policies.items():
        v["deflated_sharpe"] = deflated_sharpe(series[name], sharpes)
        h = v["holdout"]
        lo, hi = h["ci90"]
        v["verdict"] = ("ADOPT_CANDIDATE" if h["n"] >= 30 and lo is not None and lo > 0 and (v["deflated_sharpe"] or 0) > 0.95
                        else "NO_EDGE" if h["n"] >= 30 and hi is not None and hi < 0 else "INSUFFICIENT_EVIDENCE")
    slices = {}
    for label, keep in (("market_up", lambda r: r["market_up"]), ("market_down", lambda r: not r["market_up"]),
                        ("before_14_30", lambda r: not r["late"]), ("from_14_30_overnight", lambda r: r["late"]),
                        ("market_up_before_14_30", lambda r: r["market_up"] and not r["late"])):
        part = [r for r in gated if keep(r)]
        slices[label] = {"all": summary(part), "holdout": summary([r for r in part if r["date"] >= cut])}
    dsr = deflated_sharpe([r["delta"] for r in gated], sharpes)
    hs = summary(hold)
    lo = (hs.get("ci90") or [None])[0]
    hi = (hs.get("ci90") or [None, None])[1]
    if hs.get("n", 0) >= 30 and lo is not None and lo > 0 and (dsr or 0) > 0.95:
        verdict = "ADOPT_CANDIDATE"
    elif hs.get("n", 0) >= 30 and hi is not None and hi < 0:
        verdict = "NO_EDGE"
    else:
        verdict = "INSUFFICIENT_EVIDENCE"
    best = max(((n, v["holdout"]) for n, v in policies.items() if v["holdout"]["n"]),
               key=lambda x: x[1]["mean_delta_bps"] or -1e9, default=(None, {}))
    return {"gated": summary(gated), "baseline_ungated": summary(base), "discovery": summary(disc), "holdout": hs,
            "policies": policies, "slices": slices,
            "best_holdout_policy": {"name": best[0], **(best[1] or {})},
            "holdout_from": cut, "by_liquidity": by_liq, "grid": grid, "trials": len(sharpes), "deflated_sharpe": dsr,
            "by_gates_passed": {str(k): summary([r for r in base if r["gates_passed"] == k]) for k in range(7)},
            "verdict": verdict,
            "live_edge": {"n": len(gated), "hits": sum(1 for r in gated if r["hit"]),
                          "break_even_mean": summary(gated).get("break_even_mean")}}


# =========================================================================================== own trades
def own_trades(closed: Sequence[dict], db) -> List[dict]:
    """Avyakta's CNC trades: same-day exits replayed under the holding rule on the archive's 15-minute bars."""
    out = []
    for t in closed:
        if t.get("product") != "CNC" or not t.get("opened") or not t.get("closed"):
            continue
        o, c = datetime.fromisoformat(t["opened"]), datetime.fromisoformat(t["closed"])
        same = cnc.trading_date(o) == cnc.trading_date(c)
        row = {"symbol": t["symbol"], "opened": t["opened"][:16], "closed": t["closed"][:16], "reason": t.get("reason"),
               "recorded_net": round(float(t.get("net") or 0), 2), "same_day": same, "qty": t.get("qty")}
        if not same:
            row["under_rule"] = "unchanged (sold on a later trading date)"
            out.append(row)
            continue
        rel = cnc.release_date(cnc.trading_date(o), t["symbol"])
        start = datetime(rel.year, rel.month, rel.day, 9, 15, tzinfo=IST).timestamp() if rel else None
        bars = [b for b in load(db, t["symbol"]) if start and b[0] >= start]
        if not bars:
            row.update(under_rule="pending: no bars yet for " + (rel.isoformat() if rel else "the next session"))
            out.append(row)
            continue
        qty, entry = int(t["qty"]), float(t["entry"])
        if t.get("reason") in ("stop", "gap_stop", "open_gap_stop"):
            exit_price, why, held = bars[0][1] * (1 - SLIP), "deferred stop at the next session's open", 1
        else:
            deadline = datetime.fromisoformat(t["expires"]).timestamp() if t.get("expires") else start + 5 * 86400
            r = walk([b for b in bars if b[0] < deadline] or bars[:1], 0, float(t["target"]), float(t["stop"]))
            exit_price, why, held = r["exit"], "bracket kept from the next session: " + r["why"], r["bars"]
        fees = charges_inr("CNC", "BUY", entry, qty)["total"] + charges_inr("CNC", "SELL", exit_price, qty)["total"]
        net = (exit_price - entry) * qty - fees
        row.update(under_rule=why, lock_exit=round(exit_price, 2), lock_net=round(net, 2),
                   difference=round(net - row["recorded_net"], 2), bars_held=held,
                   note="bar proxy: the first eligible book is approximated by the session's opening price")
        out.append(row)
    return out


# =========================================================================================== shadow proposals
def shadow_scores(events: Sequence[dict], db) -> Dict[str, Any]:
    """Proposals the fleet logged (design rule passed), scored against the bars that followed: the proposed policy vs
    keeping the fixed target. CNC over five sessions with CNC fees; intraday to the 15:00 square-off with MIS fees.
    Shorts are counted but not scored (the bar replay models longs)."""
    rows, shorts = [], 0
    cache: Dict[str, list] = {}
    for e in events:
        d = e.get("detail") or {}
        prop = d.get("proposal") or {}
        if not d.get("design_rule") or not prop or d.get("action") == "evidence_only":
            continue                                     # purchase-day evidence cannot be acted on (holding rule)
        if (d.get("direction") or prop.get("direction")) == "SHORT":
            shorts += 1
            continue
        product = d.get("product") or prop.get("product") or "CNC"
        bars = cache.setdefault(e["symbol"], load(db, e["symbol"]))
        t0 = int((d.get("inputs") or {}).get("last_bar") or 0)
        idx = next((i for i, b in enumerate(bars) if b[0] > t0), None)
        if idx is None:
            continue
        horizon = HORIZON
        if product == "MIS":
            day = datetime.fromtimestamp(bars[idx][0], IST).date()
            horizon = sum(1 for b in bars[idx:idx + 30] if datetime.fromtimestamp(b[0], IST).date() == day
                          and datetime.fromtimestamp(b[0], IST).strftime("%H:%M") < SQUARE_OFF)
            if horizon <= 0:
                continue
        bid = float((d.get("inputs") or {}).get("exit_price") or (d.get("inputs") or {}).get("bid") or bars[idx - 1][4])
        fx = walk(bars, idx, float(prop["old_target"]), float(prop["old_stop"]), horizon)
        if prop.get("policy") == "bounded_trail" and prop.get("atr"):
            ad = trail(bars, idx, float(prop["stop"]), float(prop["atr"]), float(prop.get("trail_k") or 2.5), horizon,
                       cap=float(prop["target"]))
        else:
            ad = walk(bars, idx, float(prop["target"]), float(prop["stop"]), horizon)
        if fx["exit"] is None or ad["exit"] is None:
            continue                                     # still unresolved: scored on a later run
        nb = lambda x: net_bps(x, bid, product)
        rows.append({"date": e["stamp"][:10], "product": product, "policy": prop.get("policy") or "extension",
                     "delta": nb(ad["exit"]) - nb(fx["exit"]), "edge_rule": bool(d.get("edge_rule")),
                     "hit": ad["why"] in ("target", "gap_target"), "fixed": nb(fx["exit"]), "adaptive": nb(ad["exit"]),
                     "ambiguous": fx["ambiguous"] or ad["ambiguous"], "bars": max(fx["bars"], ad["bars"]),
                     "break_even": (d.get("economics") or {}).get("break_even") or 0.5})
    out = {"proposals": len(rows), "shorts_not_scored": shorts}
    for name, prod in (("cnc", "CNC"), ("intraday", "MIS")):
        part = [r for r in rows if r["product"] == prod]
        out[name] = {"design_rule": summary(part), "edge_rule": summary([r for r in part if r["edge_rule"]])}
    out["design_rule"], out["edge_rule"] = out["cnc"]["design_rule"], out["cnc"]["edge_rule"]
    return out


# =========================================================================================== run
def run(runtime: Path = RUNTIME, limit: int = 100, ledger=None) -> Dict[str, Any]:
    started = time.time()
    path = Path(runtime) / "candles.db"
    out: Dict[str, Any] = {"generated_at": started, "method": __doc__.split("\n\n")[1][:600]}
    with closing(sqlite3.connect(f"file:{path}?mode=ro", uri=True)) as db:
        symbols = universe(db, limit)
        rows = study(db, symbols)
        cnc_rows = [r for r in rows if r["profile"] == "cnc"]
        mis_rows = [r for r in rows if r["profile"] == "intraday"]
        out.update(analyse(cnc_rows))

        def data(part):
            return {"symbols": len(symbols), "events": len(part), "gated_events": sum(1 for r in part if r["gated"]),
                    "first_date": min((r["date"] for r in part), default=None),
                    "last_date": max((r["date"] for r in part), default=None),
                    "benchmark": "equal-weight 15-minute market proxy of the same stocks (no 15-minute NIFTY archived)"}
        out["data"] = data(cnc_rows)
        intraday = analyse(mis_rows)
        intraday["data"] = {**data(mis_rows), "horizon": "to the 15:00 square-off", "bracket": "stop 1.2 ATR, target 1.5 ATR, MIS fees"}
        out["intraday"] = {k: intraday.get(k) for k in ("data", "gated", "baseline_ungated", "discovery", "holdout",
                                                         "holdout_from", "policies", "slices", "trials", "live_edge",
                                                         "best_holdout_policy")}
        if ledger is not None:
            rep = ledger.report()
            out["own_trades"] = own_trades(rep.get("trades") or [], db)
            with ledger.tx() as ldb:
                evs = [{"stamp": r[0], "symbol": r[1], "detail": json.loads(r[2] or "{}")} for r in
                       ldb.execute("SELECT stamp, symbol, detail FROM events WHERE kind='TargetRevisionProposed'")]
            out["shadow"] = shadow_scores(evs, db)
    out["seconds"] = round(time.time() - started, 1)
    service.write(FILE, out)
    return out


def result() -> Dict[str, Any]:
    return service.read(FILE, {}) or {}
