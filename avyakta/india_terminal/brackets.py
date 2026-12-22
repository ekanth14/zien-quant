"""Stop / target economics and the adaptive bracket policy.

Adapted from ~/Documents/finance/AVYAKTA_ADAPTIVE_STOP_TARGET.py (v1.0.0, research snapshot 2026-12-01; its 26
self-tests pass and its audit claim reproduces on the paper ledger: the 9 intraday closes had a median planned
reward/risk of 1.06 before charges and 0.91 after them, 5 of 9 under 1). Re-implemented for Avyakta's fee model
(market.charges_inr), NSE tick grid (execution.round_tick) and paper execution model (execution.py).

LIVE in paper trading since 1 Dec 2026, because they only make paper results more honest:
  * levels on the tick grid: a stop is rounded AWAY from the entry, a target TOWARD it (round_levels);
  * size from the STRESSED loss: the stop plus slippage and a stress allowance, with both legs' charges, must fit
    the risk budget (size_for_risk). It used to be the entry-to-stop distance alone;
  * every position records its planned gross and net reward/risk after path-specific charges (economics).
SHADOW from 1 Dec 2026, LIVE since 2 Dec 2026 at the owner's request, each behind
its own switch (config/india.json brackets: adaptive_bracket, net_r_gate, chandelier_trail; code default off).
shadow.py keeps scoring every policy on the same recorded candidates:
  * the adaptive bracket: Wilder ATR distance, beyond the last swing low / high, wider than 2 spreads and 3 ticks,
    target 2R (adaptive), computed on the strategy's own bars (daily strategies: daily bars; entry_levels). Manual
    orders and the morning short setups keep their own levels;
  * the minimum net reward/risk gate (config min_net_r: 1.2 until 7 Dec 2026, then 1.0, because paper trades planned at
    1.0-1.2 net R did best: +Rs 1,306 average, n=9, against -Rs 283 below 1.0, n=20) on every automatic entry
    (ledger.entry: NET_R_BELOW_MIN; fleet.prescreen skips the model debate for setups that cannot pass);
  * a Chandelier trailing stop from completed post-entry bars, one-way, after 1R (trail_path for the scoring,
    chandelier_level for open positions: fleet.chandelier_trails).
Evidence when switched on (271 recorded candidates, only 4 dates: INSUFFICIENT_EVIDENCE): mean net +2.6 bp for the
recorded brackets, +1.0 adaptive, +1.9 adaptive with the trail; the gate kept 35 of 271 on the recorded brackets and
227 on the adaptive ones.
The engine's portfolio allocation (cushion^2 x payoff weights) is not used: it is a batch allocator, the fleet
enters one candidate at a time, and the engine itself records that no improved return has been measured.
"""
from __future__ import annotations

import math
from typing import Optional, Sequence

from . import execution
from .market import CONFIG, charges_inr

DEFAULTS = {
    "round_levels": True,          # live: stops away from the entry, targets toward it, on the tick grid
    "stressed_sizing": True,       # live: the stressed loss (slippage + stress + both charges) fits the risk budget
    "slippage_bps": 2.0,           # modelled adverse slippage beyond an executable price
    "stop_stress_bps": 5.0,        # extra allowance for a stop filled through its level (gap, thin book)
    "open_risk_cap": None,         # fraction of NAV for all open stressed losses together; None = report only
    "min_risk_room": 0.1,          # under the cap, a new trade needs this share of the per-trade risk budget left
    # the adaptive policy (shadow.py scores it; the switches below make each part live)
    "atr_n": 14, "swing_n": 6, "atr_k": 1.2, "spread_k": 2.0, "min_ticks": 3, "buffer_ticks": 1, "target_r": 2.0,
    "min_net_r": 1.2, "trail_n": 5, "trail_k": 2.5, "trail_after_r": 1.0,
    "adaptive_bracket": False,     # new automatic entries use the adaptive bracket (entry_levels)
    "net_r_gate": False,           # automatic entries need a planned net reward/risk of at least min_net_r
    "chandelier_trail": False,     # open positions trail after 1R (chandelier_level, fleet.chandelier_trails)
}


def settings() -> dict:
    return {**DEFAULTS, **(CONFIG.get("brackets") or {})}


def _d(direction: str) -> int:
    return -1 if direction == "SHORT" else 1


def _sides(direction: str):
    return ("SELL", "BUY") if direction == "SHORT" else ("BUY", "SELL")


# ---------------------------------------------------------------------------------------------- levels
def round_levels(direction: str, stop: float, target: float):
    """Stop rounded away from the entry, target toward it: a long rounds both down, a short both up."""
    mode = "up" if direction == "SHORT" else "down"
    return execution.round_tick(stop, mode), execution.round_tick(target, mode)


def stressed_stop(direction: str, stop: float, cfg: Optional[dict] = None) -> float:
    """The price a stop is assumed to fill at in the loss scenario: beyond the stop by slippage + stress, on the tick
    grid, rounded the adverse way (a long sells lower, a short buys higher)."""
    cfg = cfg or settings()
    slip = (float(cfg["slippage_bps"]) + float(cfg["stop_stress_bps"])) / 1e4
    if direction == "SHORT":
        return execution.round_tick(stop * (1 + slip), "up")
    return execution.round_tick(stop * (1 - slip), "down")


# ---------------------------------------------------------------------------------------------- economics
def economics(direction: str, product: str, entry: float, stop: float, target: float, qty: int,
              cfg: Optional[dict] = None) -> dict:
    """Planned money on both paths for `qty` shares: the stressed loss (stop filled beyond its level, entry and exit
    charges) and the net target reward (target as its limit price, entry and exit charges). net_r = reward / loss.
    The loss is a scenario, not a maximum: gaps, halts and unresolved covers can exceed it."""
    cfg = cfg or settings()
    d = _d(direction)
    entry_side, exit_side = _sides(direction)
    qty = int(qty)
    if qty < 1 or not all(isinstance(x, (int, float)) and math.isfinite(x) and x > 0 for x in (entry, stop, target)):
        return {"qty": qty, "net_r": None, "gross_r": None}
    stress = stressed_stop(direction, stop, cfg)
    fee_in = charges_inr(product, entry_side, entry, qty)["total"]
    fee_stop = charges_inr(product, exit_side, stress, qty)["total"]
    fee_target = charges_inr(product, exit_side, target, qty)["total"]
    risk, gain = d * (entry - stop), d * (target - entry)
    loss = d * (entry - stress) * qty + fee_in + fee_stop
    reward = gain * qty - fee_in - fee_target
    return {"qty": qty, "stressed_stop": stress, "stressed_loss": execution.paise(loss),
            "target_reward": execution.paise(reward), "gross_r": round(gain / risk, 4) if risk > 0 else None,
            "net_r": round(reward / loss, 4) if loss > 0 else None,
            "fees": {"entry": fee_in, "stop_exit": fee_stop, "target_exit": fee_target},
            "slippage_bps": float(cfg["slippage_bps"]), "stop_stress_bps": float(cfg["stop_stress_bps"])}


def size_for_risk(direction: str, product: str, entry: float, stop: float, budget: float, cap: int,
                  cfg: Optional[dict] = None) -> int:
    """The largest whole-share quantity <= cap whose stressed loss fits the budget (0 when even one share does not).
    The stressed loss grows with the quantity, so a binary search finds it."""
    cfg = cfg or settings()
    cap = int(max(0, cap))
    if cap < 1 or budget <= 0 or _d(direction) * (entry - stop) <= 0:
        return 0
    target = entry * (1.02 if direction != "SHORT" else 0.98)       # the target does not change the loss path
    lo, hi = 0, cap
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if economics(direction, product, entry, stop, target, mid, cfg)["stressed_loss"] <= budget:
            lo = mid
        else:
            hi = mid - 1
    return lo


# ---------------------------------------------------------------------------------------------- volatility
def wilder_atr(bars: Sequence[dict], n: int = 14) -> Optional[float]:
    """Wilder ATR on ordered bars (dicts with h, l, c): seeded with the mean of the first n true ranges (the first
    bar's range is H-L), then ((n-1) x ATR + TR) / n. Gaps between bars count in the true range."""
    n = int(n)
    if len(bars) < n or n < 1:
        return None
    ranges = []
    for i, b in enumerate(bars):
        prev = bars[i - 1]["c"] if i else None
        ranges.append(b["h"] - b["l"] if prev is None else max(b["h"] - b["l"], abs(b["h"] - prev), abs(b["l"] - prev)))
    atr = sum(ranges[:n]) / n
    for tr in ranges[n:]:
        atr = (atr * (n - 1) + tr) / n
    return atr if atr > 0 else None


def adaptive(direction: str, entry: float, bars: Sequence[dict], spread_inr: Optional[float] = None,
             cfg: Optional[dict] = None) -> Optional[dict]:
    """The engine's initial bracket: the stop beyond BOTH the volatility distance (max of ATR x k, the stop floor,
    spread x k, minimum ticks) and the last swing extreme (plus a buffer tick), target = target_r x the stop
    distance. `bars` must be completed bars from before the decision. None while ATR / structure warm up."""
    cfg = cfg or settings()
    d = _d(direction)
    atr = wilder_atr(bars, cfg["atr_n"])
    swing_n = int(cfg["swing_n"])
    if atr is None or len(bars) < swing_n or not entry or entry <= 0:
        return None
    recent = bars[-swing_n:]
    swing = min(b["l"] for b in recent) if d == 1 else max(b["h"] for b in recent)
    tick = execution.tick_size(entry)
    dist = max(atr * float(cfg["atr_k"]), entry * float(CONFIG["risk"]["stop_floor"]),
               (spread_inr or 0.0) * float(cfg["spread_k"]), tick * int(cfg["min_ticks"]))
    raw = min(entry - dist, swing - tick * int(cfg["buffer_ticks"])) if d == 1 else \
        max(entry + dist, swing + tick * int(cfg["buffer_ticks"]))
    stop = execution.round_tick(raw, "down" if d == 1 else "up")
    target = entry + d * float(cfg["target_r"]) * abs(entry - stop)
    stop, target = round_levels(direction, stop, target)
    if not (stop > 0 and target > 0 and d * (entry - stop) > 0 and d * (target - entry) > 0):
        return None
    return {"stop": stop, "target": target, "atr": atr, "swing": swing, "distance": abs(entry - stop),
            "structure_wider": d * (entry - stop) > dist + 1e-9}


def entry_levels(direction: str, price: float, bars: Sequence[dict], spread_inr: Optional[float], stop: float,
                 target: float, cfg: Optional[dict] = None) -> dict:
    """A new automatic entry's stop and target: the adaptive bracket when `adaptive_bracket` is on and ATR / structure
    are warm (`bars`: COMPLETED bars of the strategy's own timeframe, before the decision), else the strategy's own
    levels. Returns {"stop", "target", "policy", "strategy": {stop, target}, "adaptive": details or None}."""
    cfg = cfg or settings()
    out = {"stop": stop, "target": target, "policy": "strategy", "strategy": {"stop": stop, "target": target},
           "adaptive": None}
    if not cfg.get("adaptive_bracket"):
        return out
    a = adaptive(direction, price, bars, spread_inr, cfg)
    if a is None:
        out["policy"] = "strategy (adaptive bracket warming up)"
        return out
    out.update(stop=a["stop"], target=a["target"], policy="adaptive",
               adaptive={k: (round(a[k], 4) if isinstance(a[k], float) else a[k])
                         for k in ("atr", "swing", "distance", "structure_wider")})
    return out


# ---------------------------------------------------------------------------------------------- trailing
def chandelier_level(direction: str, entry: float, initial_stop: float, bars: Sequence[dict], post: Sequence[dict],
                     cfg: Optional[dict] = None) -> Optional[float]:
    """The live Chandelier stop of an open position (the same rule as trail_path): None until trail_n post-entry bars
    have COMPLETED and one of them closed trail_after_r x the initial risk in profit; then the extreme of the last
    trail_n post-entry bars minus (long) / plus (short) trail_k x Wilder ATR of all completed bars, on the tick grid (a
    long rounds down, a short up), and only while it is on the safe side of the last close. The ledger keeps it
    one-way (never looser than the current stop)."""
    cfg = cfg or settings()
    d = _d(direction)
    r0 = d * (entry - initial_stop)
    n = int(cfg["trail_n"])
    if r0 <= 0 or len(post) < n:
        return None
    if max(d * (b["c"] - entry) for b in post) < float(cfg["trail_after_r"]) * r0:
        return None
    atr = wilder_atr(bars, cfg["atr_n"])
    if not atr:
        return None
    tail = post[-n:]
    extreme = max(b["h"] for b in tail) if d == 1 else min(b["l"] for b in tail)
    level = execution.round_tick(extreme - d * float(cfg["trail_k"]) * atr, "down" if d == 1 else "up")
    return level if d * (post[-1]["c"] - level) > 0 else None


def trail_path(direction: str, entry: float, stop: float, target: float, history: Sequence[dict], bars: Sequence[dict],
               start_ts: float, end_ts: float, cost_bps: float = 0.0, cfg: Optional[dict] = None) -> dict:
    """execution.bar_path with a Chandelier trailing stop: once a COMPLETED post-entry bar closes trail_after_r x the
    initial risk in profit, the stop moves to the extreme of the last trail_n post-entry bars minus trail_k x Wilder
    ATR, one way only, from the NEXT bar. Stop first when a bar touches both levels; gaps fill at the open."""
    cfg = cfg or settings()
    d = _d(direction)
    path = [b for b in bars if start_ts <= b["t"] < end_ts]
    if not path:
        return {"outcome": "MISSING_OBSERVATION", "evidence": execution.BAR_PROXY}
    initial_r = abs(entry - stop)
    current, moves, best = stop, 0, 0.0
    seen, post = list(history), []
    exit_, outcome = None, None
    for b in path:
        gap_stop = b["o"] <= current if d == 1 else b["o"] >= current
        hit_stop = b["l"] <= current if d == 1 else b["h"] >= current
        gap_target = b["o"] >= target if d == 1 else b["o"] <= target
        hit_target = b["h"] >= target if d == 1 else b["l"] <= target
        if gap_stop or hit_stop:
            exit_, outcome = (b["o"] if gap_stop else current), ("trail_stop" if moves else "stop")
            break
        if gap_target or hit_target:
            exit_, outcome = (b["o"] if gap_target else target), "target"
            break
        seen.append(b)
        post.append(b)
        best = max(best, d * (b["c"] - entry))                    # on closes: conservative for a bar proxy
        if best >= float(cfg["trail_after_r"]) * initial_r and len(post) >= int(cfg["trail_n"]):
            atr = wilder_atr(seen, cfg["atr_n"])
            if atr:
                tail = post[-int(cfg["trail_n"]):]
                extreme = max(x["h"] for x in tail) if d == 1 else min(x["l"] for x in tail)
                cand = execution.round_tick(extreme - d * float(cfg["trail_k"]) * atr, "down" if d == 1 else "up")
                if d * (cand - current) > 0 and d * (b["c"] - cand) > 0:
                    current, moves = cand, moves + 1
    if exit_ is None:
        exit_, outcome = path[-1]["c"], "time"
    gross_bps = 1e4 * d * (exit_ - entry) / entry
    return {"outcome": outcome, "exit": exit_, "gross_bps": round(gross_bps, 2), "net_bps": round(gross_bps - cost_bps, 2),
            "bars": len(path), "trail_moves": moves, "final_stop": current, "evidence": execution.BAR_PROXY}
