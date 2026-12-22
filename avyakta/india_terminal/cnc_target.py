"""Adaptive profit target for eligible CNC longs: bounded target extension (AVYAKTA_CNC_HOLD_AND_TARGET_DESIGN.md,
"Adaptive target for eligible long positions"), built out with an explicit statistical edge test.

The decision: a held CNC long is a few ticks below its target. Sell there (fixed policy), or raise the target and
the stop together (extension)? Under a driftless random walk every stopping rule has the same expected value, and
the probability of reaching the new target before the new stop is exactly the break-even probability D / (U + D)
(the first-passage result for Brownian motion without drift). So an extension only pays when there is evidence of
continuation strong enough to beat D / (U + D) plus costs. This module therefore:

  1. processes exits first (pending exit, target already executable, observation gap -> no extension);
  2. requires the approach from below (0 < T - B <= 0.35 ATR, B > entry) on completed 15-minute bars;
  3. counts INDEPENDENT demand: BUY calls collapsed to signal families (trend, breakout, relative strength, Lab
     strategies by keyword), at least two families, fresh within the last two completed bars and after entry / the
     last revision, never reused (consumed ids); any opposing SELL family vetoes;
  4. confirms price and participation: close above session VWAP, above the close ten bars back, signed Kaufman
     efficiency ratio >= 0.50, same-slot relative volume (median of 20 prior sessions) >= 1.20;
  5. verifies one fresh, sized, uncrossed broker book: spread, band room and enough bid depth for the whole exit at
     the simulator's participation;
  6. sets the levels: new target = floor-to-tick(min(T + 0.75 ATR, T0 + 2 R0, upper band - tick, resistance)), a step of
     at least max(2 ticks, 0.25 ATR); new stop = max(S, floor-to-tick(B - ATR)) inside the band and below the bid;
  7. prices the trade-off on the executable book with CNC fees and an overnight gap stress measured from the stock's
     own daily opens (95th percentile adverse gap), giving the break-even probability p* = D / (U + D); then compares
     it with (a) the drift first-passage probability from recent bars (diagnostic) and (b) the empirical hit rate of
     the same rule in Avyakta's own 15-minute archive (cnc_research.py), using its one-sided Wilson lower bound:
     an extension is "edge-positive" only when that lower bound exceeds p* + margin;
  8. returns a complete audit record (inputs, every gate, signals consumed, book observation, economics).

Modes (config/india.json cnc.adaptive_target.mode): off, shadow (default: proposals are logged and evaluated
against the fixed target, the position keeps its levels), active (the ledger applies a proposal via auto_revise on the
next qualifying observation, with an optimistic version check). At most two revisions per position; the initial
risk and the holding deadline never change; a revision never adds shares; nothing is decided on the purchase day
(evidence only, the CNC holding rule).

Sources: Wilder ATR (brackets.wilder_atr; cross-checked with QuantConnect/Lean Indicators/AverageTrueRange.cs);
Kaufman efficiency ratio as in QuantConnect/Lean Indicators/KaufmanEfficiencyRatio.cs @ 4315b988 (signed here, per
the design); triple-barrier labelling after Lopez de Prado (2018) ch. 3, cross-checked with baobach/mlfinpy
labeling.py @ e21e4066 (MIT); two-barrier first passage for drifted Brownian motion (Anderson 1960); Wilson (1927)
score interval.
"""
from __future__ import annotations

import hashlib
import math
import statistics
from datetime import datetime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from . import brackets, cnc, execution
from .market import CONFIG, IST, charges_inr

POLICIES = ("bounded_trail", "extension")
STUDY_NAME = {"bounded_trail": "chandelier_trail_capped", "extension": "adaptive_extension"}
DEFAULTS: Dict[str, Any] = {
    "mode": "shadow", "intraday_mode": "shadow", "intraday_max_per_bar": 4, "intraday_min_allowance": 1500,
    "policy": "bounded_trail", "trail_k": 2.5, "max_revisions": 2, "approach_atr": 0.35, "extend_atr": 0.75, "cap_r": 2.0,
    "min_step_atr": 0.25, "min_step_ticks": 2, "stop_atr": 1.0, "atr_n": 14, "er_n": 10, "er_min": 0.50,
    "rvol_sessions": 20, "rvol_min": 1.20, "families_min": 2, "signal_bars": 2, "max_spread_bps": 25.0,
    "book_max_age_s": 5.0, "edge_margin": 0.02, "edge_min_events": 30, "edge_z": 0.84, "require_edge": True,
    "gap_quantile": 0.95, "min_bars_to_deadline": 4, "slippage_bps": 2.0, "bar_s": 900,
}
FAMILY_KEYWORDS = (("trend", ("ema", "sma", "macd", "trend", "adx", "supertrend", "moving")),
                   ("breakout", ("breakout", "donchian", "range", "orb", "high", "channel")),
                   ("relative_strength", ("relative", "rs ", "strength", "rotation")),
                   ("mean_reversion", ("rsi", "stoch", "reversion", "bollinger", "oversold")),
                   ("vwap", ("vwap",)))


def settings() -> Dict[str, Any]:
    cfg = {**DEFAULTS, **(((CONFIG.get("cnc") or {}).get("adaptive_target")) or {})}
    if cfg.get("mode") not in ("off", "shadow", "active"):
        cfg["mode"] = "shadow"
    if cfg.get("policy") not in POLICIES:
        cfg["policy"] = "bounded_trail"
    # Intraday (MIS) positions: off, shadow (evaluated and scored, never changed) or active (owner, 2 Dec 2026;
    # the intraday study's held-out verdict was ADOPT_CANDIDATE, +4.3 bp, DSR 0.96). Active
    # applies the same gates, mirrored for shorts; a short still needs a measured short-side edge before it changes.
    if cfg.get("intraday_mode") not in ("off", "shadow", "active"):
        cfg["intraday_mode"] = "shadow"
    return cfg


def mode_for(p: dict, cfg: Optional[dict] = None) -> str:
    """CNC longs follow `mode` (off / shadow / active); intraday positions `intraday_mode` (off / shadow / active)."""
    cfg = cfg or settings()
    if p.get("product") == "CNC":
        return cfg["mode"] if (p.get("direction") or "LONG") == "LONG" else "off"
    return cfg["intraday_mode"] if p.get("product") == "MIS" else "off"


# =========================================================================================== features
def floor_tick(price: float, tick: float) -> float:
    return round(math.floor(price / tick + 1e-9) * tick, 2)


def ceil_tick(price: float, tick: float) -> float:
    return round(math.ceil(price / tick - 1e-9) * tick, 2)


def ema(values: Sequence[float], n: int) -> List[float]:
    out, k = [], 2.0 / (n + 1)
    for i, v in enumerate(values):
        out.append(v if i == 0 else out[-1] + k * (v - out[-1]))
    return out


def efficiency(closes: Sequence[float], n: int = 10) -> Optional[float]:
    """Signed Kaufman efficiency ratio (C[t] - C[t-n]) / sum |C[i] - C[i-1]| over the last n bars; None when the
    path is flat (zero denominator) or too short."""
    if len(closes) < n + 1:
        return None
    window = closes[-(n + 1):]
    travel = sum(abs(b - a) for a, b in zip(window, window[1:]))
    if travel <= 0:
        return None
    return (window[-1] - window[0]) / travel


def sessions_of(bars: Sequence[dict]) -> Dict[str, List[dict]]:
    out: Dict[str, List[dict]] = {}
    for b in bars:
        out.setdefault(datetime.fromtimestamp(b["t"], IST).date().isoformat(), []).append(b)
    return out


def session_vwap(today: Sequence[dict]) -> Optional[float]:
    vol = sum(float(b.get("v") or 0) for b in today)
    if vol <= 0:
        return None
    return sum((b["h"] + b["l"] + b["c"]) / 3 * float(b.get("v") or 0) for b in today) / vol


def slot(t: int) -> str:
    return datetime.fromtimestamp(t, IST).strftime("%H:%M")


def relative_volume(bars: Sequence[dict], sessions: int = 20) -> Tuple[Optional[float], int]:
    """Last bar's volume / median volume of the same 15-minute slot over the previous `sessions` sessions.
    (None, n found) when fewer comparable sessions exist or the median is zero."""
    if not bars:
        return None, 0
    last = bars[-1]
    day = datetime.fromtimestamp(last["t"], IST).date()
    want = slot(last["t"])
    ref: Dict[str, float] = {}
    for b in bars[:-1]:
        d = datetime.fromtimestamp(b["t"], IST).date()
        if d < day and slot(b["t"]) == want:
            ref[d.isoformat()] = float(b.get("v") or 0)
    vols = [ref[k] for k in sorted(ref)[-sessions:]]
    if len(vols) < sessions:
        return None, len(vols)
    med = statistics.median(vols)
    return (float(last.get("v") or 0) / med if med > 0 else None), len(vols)


def contiguous_today(bars: Sequence[dict], open_hm: str = "09:15", bar_s: int = 900) -> bool:
    """The current session's bars run from the open without a hole (the design: a gap holds the current target)."""
    if not bars:
        return False
    today = datetime.fromtimestamp(bars[-1]["t"], IST)
    h, m = map(int, open_hm.split(":"))
    start = today.replace(hour=h, minute=m, second=0, microsecond=0).timestamp()
    ts = [b["t"] for b in bars if b["t"] >= start]
    return bool(ts) and ts[0] == int(start) and all(b - a == bar_s for a, b in zip(ts, ts[1:]))


def overnight_gap_stress(daily: Sequence[dict], quantile: float = 0.95, sessions: int = 250) -> Optional[float]:
    """The stock's own adverse opening gap at `quantile` (e.g. 0.012 = 1.2 % below the previous close), from the last
    `sessions` daily bars. Moves beyond 20 % (corporate-action artefacts outside NSE bands) are ignored."""
    gaps = []
    rows = list(daily)[-(sessions + 1):]
    for a, b in zip(rows, rows[1:]):
        if a.get("c") and b.get("o"):
            g = b["o"] / a["c"] - 1
            if abs(g) < 0.2:
                gaps.append(-g)
    if len(gaps) < 30:
        return None
    gaps.sort()
    return max(0.0, gaps[min(len(gaps) - 1, int(quantile * len(gaps)))])


# =========================================================================================== signals
def family_of(name: str) -> str:
    low = f" {str(name).lower()} "
    for fam, words in FAMILY_KEYWORDS:
        if any(w in low for w in words):
            return fam
    return "other:" + str(name).lower()[:24]


def call_id(family: str, symbol: str, side: str, bar_end: int) -> str:
    return hashlib.sha256(f"{family}|{symbol}|{side}|{bar_end}".encode()).hexdigest()[:16]


def family_calls(symbol: str, bars: Sequence[dict], bench: Optional[Sequence[dict]] = None, lookback: int = 2,
                 lab: Iterable[dict] = (), bar_s: int = 900) -> List[dict]:
    """BUY / SELL calls of the approved deterministic families on the last `lookback` completed bars, computed only
    from bars known at each bar's end:
      trend              close > EMA9 > EMA21 with the EMA spread widening -> BUY; close < EMA9 < EMA21 -> SELL
      breakout           close above the previous 20 bars' highest high -> BUY; below their lowest low -> SELL
      relative_strength  price / benchmark at a 20-bar high with a positive 10-bar change -> BUY; at a 20-bar low -> SELL
      Lab strategies     a promoted strategy's fresh long / exit transition, mapped to a family by its name
    Repeats collapse by (family, symbol, side, bar end)."""
    out: Dict[Tuple[str, str, int], dict] = {}
    closes = [b["c"] for b in bars]
    if len(bars) < 22:
        return []
    e9, e21 = ema(closes, 9), ema(closes, 21)
    bmap = {b["t"]: b["c"] for b in bench or []}
    for k in range(max(21, len(bars) - lookback), len(bars)):
        b = bars[k]
        end = int(b["t"]) + bar_s

        def add(fam, side):
            out.setdefault((fam, side, end), {"id": call_id(fam, symbol, side, end), "family": fam, "side": side,
                                              "bar_end": end, "known_at": end, "symbol": symbol})
        spread, prev = e9[k] - e21[k], e9[k - 1] - e21[k - 1]
        if b["c"] > e9[k] > e21[k] and spread > prev:
            add("trend", "BUY")
        elif b["c"] < e9[k] < e21[k]:
            add("trend", "SELL")
        hi = max(x["h"] for x in bars[k - 20:k])
        lo = min(x["l"] for x in bars[k - 20:k])
        if b["c"] > hi:
            add("breakout", "BUY")
        elif b["c"] < lo:
            add("breakout", "SELL")
        if bmap:
            rs = [(x["c"] / bmap[x["t"]]) for x in bars[max(0, k - 20):k + 1] if bmap.get(x["t"])]
            if len(rs) >= 21:
                if rs[-1] > max(rs[:-1]) and rs[-1] > rs[-11]:
                    add("relative_strength", "BUY")
                elif rs[-1] < min(rs[:-1]):
                    add("relative_strength", "SELL")
    for c in lab:
        fam = family_of(c.get("strategy") or c.get("family") or "lab")
        end = int(c["bar_end"])
        out.setdefault((fam, c["side"], end), {"id": call_id(fam, symbol, c["side"], end), "family": fam,
                                               "side": c["side"], "bar_end": end, "known_at": int(c.get("known_at") or end),
                                               "symbol": symbol, "strategy": c.get("strategy")})
    return sorted(out.values(), key=lambda c: (c["bar_end"], c["family"], c["side"]))


# =========================================================================================== statistics
def wilson(hits: int, n: int, z: float = 0.84) -> Tuple[Optional[float], Optional[float]]:
    """Wilson score interval (one-sided z: 0.84 ~ 80 %)."""
    if n <= 0:
        return None, None
    p = hits / n
    den = 1 + z * z / n
    mid = (p + z * z / (2 * n)) / den
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / den
    return max(0.0, mid - half), min(1.0, mid + half)


def first_passage(x: float, lower: float, upper: float, mu: float, sigma: float) -> Optional[float]:
    """P(a Brownian motion with drift mu and volatility sigma per step, started at x, reaches `upper` before
    `lower`) = (1 - exp(-2 mu (x - a) / s^2)) / (1 - exp(-2 mu (b - a) / s^2)); mu -> 0 gives (x - a) / (b - a)."""
    if not (lower < x < upper) or sigma <= 0:
        return None
    a, b = x - lower, upper - lower
    k = 2 * mu / (sigma * sigma)
    if abs(k * b) < 1e-9:
        return a / b
    try:
        return (1 - math.exp(-k * a)) / (1 - math.exp(-k * b))
    except OverflowError:
        return 1.0 if k > 0 else 0.0


def drift(bars: Sequence[dict], n: int = 20) -> Tuple[Optional[float], Optional[float]]:
    """Per-bar log-return drift (shrunk towards zero by t^2 / (1 + t^2)) and volatility over the last n bars."""
    closes = [b["c"] for b in bars[-(n + 1):]]
    if len(closes) < n + 1:
        return None, None
    r = [math.log(b / a) for a, b in zip(closes, closes[1:]) if a > 0 and b > 0]
    if len(r) < n:
        return None, None
    m, s = statistics.fmean(r), statistics.pstdev(r)
    if s <= 0:
        return None, None
    t = m / (s / math.sqrt(len(r)))
    return m * t * t / (1 + t * t), s


# =========================================================================================== economics
def sell_value(levels: Sequence[Tuple[float, Optional[int]]], qty: int, share: float, side: str = "SELL") -> Tuple[int, Optional[float]]:
    done, avg, _ = execution.walk(levels, qty, side, None, share)
    return done, avg


def exit_value(price: float, qty: int, product: str = "CNC", d: int = 1) -> float:
    """Signed cash of closing at `price`: a long's sale proceeds (+), a short's cover cost (-), after charges."""
    return d * price * qty - charges_inr(product, "SELL" if d > 0 else "BUY", price, qty)["total"]


def net_proceeds(price: float, qty: int) -> float:
    return exit_value(price, qty, "CNC", 1)


def economics(p: dict, exit_levels, new_target: float, new_stop: float, gap_stress: float, cfg: dict) -> dict:
    """Closing the whole position now (walking the visible exit side), at the new target, and at the stressed new stop
    (slippage + overnight gap for CNC): U, D and the break-even probability D / (U + D). Longs and shorts."""
    qty = int(p["qty"])
    d = -1 if (p.get("direction") or "LONG") == "SHORT" else 1
    product = p.get("product") or "CNC"
    done, avg = sell_value(exit_levels, qty, execution.participation(), "SELL" if d > 0 else "BUY")
    if done < qty or avg is None:
        return {"sellable_now": done, "ok": False}
    now_v = exit_value(avg, qty, product, d)
    stress = cfg["slippage_bps"] / 1e4 + max(gap_stress or 0.0, brackets.settings().get("stop_stress_bps", 5) / 1e4)
    stressed = new_stop * (1 - d * stress)
    up = exit_value(new_target, qty, product, d) - now_v
    down = now_v - exit_value(max(0.01, stressed), qty, product, d)
    out = {"ok": True, "close_now_avg": round(avg, 4), "close_now_value": round(now_v, 2), "upside": round(up, 2),
           "downside": round(down, 2), "stressed_stop": round(stressed, 4), "gap_stress": gap_stress}
    out["break_even"] = round(down / (up + down), 4) if up > 0 and down > 0 else None
    return out


# =========================================================================================== decision
def gate(gates: dict, name: str, ok: Optional[bool], value=None, need=None) -> bool:
    gates[name] = {"ok": ok, "value": value, "need": need}
    return bool(ok)


def decide(p: dict, now: datetime, bars: Sequence[dict], book: Optional[dict], *, bench: Optional[Sequence[dict]] = None,
           lab: Iterable[dict] = (), daily: Sequence[dict] = (), study: Optional[dict] = None,
           cfg: Optional[dict] = None, resistance: Optional[float] = None, continuous: bool = True) -> dict:
    """One adaptive-target evaluation for a held position: a CNC long (holding rule, overnight gap stress) or an
    intraday MIS long or short (intraday_mode). Pure: no I/O, no state change. Returns {"action", "reason", "gates",
    "proposal", "economics", "signals", "inputs"}; action is one of extend, hold, exit_first, evidence_only,
    ambiguous, skip. A short mirrors every rule: approach from above, SELL families as demand (BUY vetoes), below VWAP,
    falling efficiency, the asks as the exit side, levels moved down."""
    cfg = {**settings(), **(cfg or {})}
    product = p.get("product") or "CNC"
    d = -1 if (p.get("direction") or "LONG") == "SHORT" else 1
    mode = cfg["mode"] if product == "CNC" else cfg["intraday_mode"]
    gates: Dict[str, dict] = {}
    rec = {"action": "hold", "reason": None, "gates": gates, "proposal": None, "economics": None, "signals": [],
           "inputs": {}, "symbol": p.get("symbol"), "position_id": p.get("position_id"), "at": now.isoformat(),
           "version": int(p.get("revision_version") or 0), "mode": mode, "product": product,
           "direction": "SHORT" if d < 0 else "LONG"}

    def stop_(action, reason):
        rec.update(action=action, reason=reason)
        return rec
    if mode == "off" or not applies_to(p):
        return stop_("skip", "not an eligible position or mode off")
    # 1. exits first
    if p.get("pending_exit") or p.get("status") not in (None, "OPEN"):
        return stop_("exit_first", "an exit is pending: revisions frozen")
    revs = p.get("target_revisions") or []
    if not gate(gates, "revision_cap", len(revs) < cfg["max_revisions"], len(revs), cfg["max_revisions"]):
        return stop_("hold", "revision cap reached")
    if not continuous or not contiguous_today(bars, bar_s=cfg["bar_s"]):
        gate(gates, "continuous_observation", False)
        return stop_("ambiguous", "observation gap: touch order of the old target unknown, extension skipped")
    gate(gates, "continuous_observation", True)
    if book is None or not book.get("bids") or not book.get("asks"):
        gate(gates, "book", False, None, "fresh two-sided book")
        return stop_("hold", "no usable book")
    bid, ask = book["bids"][0][0], book["asks"][0][0]
    X = bid if d > 0 else ask                       # the executable exit side
    T, S, E = float(p["target"]), float(p["stop"]), float(p["entry"])
    if d * (X - T) >= 0:
        return stop_("exit_first", "the exit side already reaches the target: the existing limit is processed (latched)")
    atr = brackets.wilder_atr(bars, cfg["atr_n"])
    rec["inputs"] = {"bid": bid, "ask": ask, "exit_price": X, "target": T, "stop": S, "entry": E, "atr": atr,
                     "last_bar": bars[-1]["t"] if bars else None, "book_received_at": book.get("received_at"),
                     "book_observation": book.get("observation_id"), "book_source": book.get("source")}
    if not atr:
        gate(gates, "atr", False)
        return stop_("hold", "ATR unavailable")
    # 2. approach (from below for a long, from above for a short), eligibility, deadline
    if not gate(gates, "approach", 0 < d * (T - X) <= cfg["approach_atr"] * atr and d * (X - E) > 0, round(d * (T - X), 4),
                f"0 < distance to target <= {cfg['approach_atr']} ATR ({cfg['approach_atr'] * atr:.2f}), in profit"):
        return stop_("hold", "not approaching the target")
    purchase_day = False
    if product == "CNC":
        lock = cnc.sellable(p, now)
        purchase_day = lock["sellable"] < int(p["qty"])
    deadline = datetime.fromisoformat(p["expires"]) if p.get("expires") else None
    room = (deadline - now).total_seconds() / cfg["bar_s"] if deadline else None
    gate(gates, "deadline_room", room is None or room >= cfg["min_bars_to_deadline"], None if room is None else round(room, 1),
         cfg["min_bars_to_deadline"])
    last_rev = datetime.fromisoformat(revs[-1]["at"]).timestamp() if revs else None
    newest_end = int(bars[-1]["t"]) + cfg["bar_s"]
    gate(gates, "new_bar_since_revision", last_rev is None or newest_end > last_rev, newest_end, last_rev)
    # 3. independent demand in the position's direction; the opposite side vetoes
    want, against = ("BUY", "SELL") if d > 0 else ("SELL", "BUY")
    after = max(x for x in (datetime.fromisoformat(p["opened"]).timestamp() if p.get("opened") else 0, last_rev or 0))
    consumed = set(p.get("consumed_signals") or [])
    calls = [c for c in family_calls(p["symbol"], bars, bench, cfg["signal_bars"], lab, cfg["bar_s"])
             if c["known_at"] <= now.timestamp() and c["bar_end"] > after]
    opposing = sorted({c["family"] for c in calls if c["side"] == against})
    support = {}
    for c in calls:
        if c["side"] == want and c["id"] not in consumed:
            support.setdefault(c["family"], c)
    rec["signals"] = [{k: c[k] for k in ("id", "family", "side", "bar_end")} for c in calls]
    gate(gates, "no_opposing_call", not opposing, opposing, [])
    gate(gates, "independent_families", len(support) >= cfg["families_min"], sorted(support), cfg["families_min"])
    # 4. price and participation, signed by direction
    closes = [b["c"] for b in bars]
    today = sessions_of(bars).get(datetime.fromtimestamp(bars[-1]["t"], IST).date().isoformat(), [])
    vwap = session_vwap(today)
    er = efficiency(closes, cfg["er_n"])
    rvol, found = relative_volume(bars, cfg["rvol_sessions"])
    gate(gates, "vwap_side", vwap is not None and d * (closes[-1] - vwap) > 0, closes[-1], None if vwap is None else round(vwap, 2))
    gate(gates, "close_vs_10_back", len(closes) > cfg["er_n"] and d * (closes[-1] - closes[-1 - cfg["er_n"]]) > 0,
         closes[-1], closes[-1 - cfg["er_n"]] if len(closes) > cfg["er_n"] else None)
    gate(gates, "efficiency", er is not None and d * er >= cfg["er_min"], None if er is None else round(er, 3),
         ("+" if d > 0 else "-") + str(cfg["er_min"]))
    gate(gates, "relative_volume", rvol is not None and rvol >= cfg["rvol_min"], None if rvol is None else round(rvol, 3),
         f">= {cfg['rvol_min']} ({found} comparable sessions)")
    # 5. quote and controls
    age = (now.timestamp() - float(book.get("received_at") or 0))
    spread_bps = (ask - bid) / bid * 1e4
    lower, upper = book.get("lower") or 0, book.get("upper") or 1e12
    gate(gates, "fresh_book", 0 <= age <= cfg["book_max_age_s"] and book.get("evidence") == execution.QUOTE_BOOK,
         round(age, 2), cfg["book_max_age_s"])
    gate(gates, "spread", spread_bps <= cfg["max_spread_bps"], round(spread_bps, 2), cfg["max_spread_bps"])
    exit_levels = book["bids"] if d > 0 else book["asks"]
    depth, _ = sell_value(exit_levels, int(p["qty"]), execution.participation(), "SELL" if d > 0 else "BUY")
    gate(gates, "exit_depth", depth >= int(p["qty"]), depth, int(p["qty"]))
    # 6. levels (extension: T moved 0.75 ATR further; bounded_trail: T to its ceiling and a Chandelier stop exits)
    tick = execution.tick_size(X)
    T0 = float(p.get("initial_target") or T)
    R0 = d * (E - float(p.get("initial_stop") or S))
    if d > 0:
        caps = ([T + cfg["extend_atr"] * atr] if cfg["policy"] == "extension" else []) + [T0 + cfg["cap_r"] * R0, upper - tick]
        if resistance is not None and resistance > X:
            caps.append(resistance)
        new_t = floor_tick(min(caps), tick)
        new_s = max(S, floor_tick(X - cfg["stop_atr"] * atr, tick))
        stop_ok = lower <= new_s < X
    else:
        caps = ([T - cfg["extend_atr"] * atr] if cfg["policy"] == "extension" else []) + [T0 - cfg["cap_r"] * R0, (lower or 0) + tick]
        if resistance is not None and resistance < X:
            caps.append(resistance)
        new_t = ceil_tick(max(caps), tick)
        new_s = min(S, ceil_tick(X + cfg["stop_atr"] * atr, tick))
        stop_ok = X < new_s <= upper
    step = d * (new_t - T)
    gate(gates, "target_step", step >= max(cfg["min_step_ticks"] * tick, cfg["min_step_atr"] * atr), round(step, 4),
         round(max(cfg["min_step_ticks"] * tick, cfg["min_step_atr"] * atr), 4))
    gate(gates, "stop_inside_band_beyond_price", stop_ok, new_s, [lower, X, upper])
    rec["proposal"] = {"policy": cfg["policy"], "target": new_t, "stop": new_s, "old_target": T, "old_stop": S,
                       "tick": tick, "atr": round(atr, 4), "trail_k": cfg["trail_k"] if cfg["policy"] == "bounded_trail" else None,
                       "caps": [round(c, 4) for c in caps], "signal_ids": [c["id"] for c in support.values()],
                       "direction": rec["direction"], "product": product}
    # 7. economics and the edge test
    gap = overnight_gap_stress(daily, cfg["gap_quantile"]) if (daily and product == "CNC") else None
    econ = economics(p, exit_levels, new_t, new_s, gap or 0.0, cfg)
    mu, sigma = drift(bars)
    profile = (study or {}) if product == "CNC" else ((study or {}).get("intraday") or {})
    if econ.get("ok"):
        if mu is not None:
            lx, ls, lt = (d * math.log(v) for v in (X, max(0.01, econ["stressed_stop"]), new_t))
            econ["p_model"] = round(first_passage(lx, ls, lt, d * mu, sigma) or 0, 4)
        ev = profile.get("live_edge") or {}
        n, hits = int(ev.get("n") or 0), int(ev.get("hits") or 0)
        lo, hi = wilson(hits, n, cfg["edge_z"])
        econ.update(p_empirical=round(hits / n, 4) if n else None, p_empirical_lower=None if lo is None else round(lo, 4),
                    empirical_n=n)
        be = econ.get("break_even")
        pol = (profile.get("policies") or {}).get(STUDY_NAME[cfg["policy"]]) or {}
        hold = pol.get("holdout") or {}
        econ["study_policy"] = {"name": STUDY_NAME[cfg["policy"]], "profile": "cnc" if product == "CNC" else "intraday",
                                "verdict": pol.get("verdict"), "holdout_mean_bps": hold.get("mean_delta_bps"),
                                "holdout_ci90": hold.get("ci90"), "deflated_sharpe": pol.get("deflated_sharpe")}
        if d < 0:
            # the research replays long positions only: a short has no measured edge (unknown, not a failure)
            gate(gates, "statistical_edge", None, "long-only study", "a short-side study")
        elif not pol or int(hold.get("n") or 0) < cfg["edge_min_events"]:
            gate(gates, "statistical_edge", None if not cfg["require_edge"] else False,
                 f"n={hold.get('n') or 0}", f">= {cfg['edge_min_events']} held-out historical events (run CNC research)")
        elif cfg["policy"] == "extension" and (be is None or lo is None):
            gate(gates, "statistical_edge", False, "no break-even", None)
        elif cfg["policy"] == "extension":
            # a two-barrier bet: the historical hit rate's lower bound must beat this trade's break-even probability
            gate(gates, "statistical_edge", lo >= be + cfg["edge_margin"] and pol.get("verdict") == "ADOPT_CANDIDATE",
                 round(lo, 4), f">= {round(be + cfg['edge_margin'], 4)} and holdout verdict ADOPT_CANDIDATE")
        else:
            # a trailing exit has no single break-even: the paired held-out improvement over the fixed target must be
            # positive (90 % interval above zero) and survive the multiple-testing deflation
            gate(gates, "statistical_edge", pol.get("verdict") == "ADOPT_CANDIDATE", pol.get("verdict"), "ADOPT_CANDIDATE")
    else:
        gate(gates, "statistical_edge", False, "book cannot absorb the exit", None)
    rec["economics"] = econ
    hard = [k for k, g in gates.items() if g["ok"] is False]
    design = [k for k in hard if k != "statistical_edge"]
    rec["design_rule"] = not design                 # the design's eight steps all pass
    rec["edge_rule"] = not hard and (gates.get("statistical_edge", {}).get("ok") is not None or not cfg["require_edge"])
    if purchase_day:
        return stop_("evidence_only", "purchase day (CNC holding rule): evidence only, no revision")
    if design:
        return stop_("hold", "gates unmet: " + ", ".join(design))
    if hard or not rec["edge_rule"]:
        return stop_("hold", "design gates pass, but no proven statistical edge")
    rec.update(action="extend", reason="all gates passed, including the statistical edge")
    return rec


def applies_to(p: dict) -> bool:
    """CNC longs (mode) and intraday MIS longs and shorts (intraday_mode). Never a holding of the long-term rules
    (longterm.py): it has no target to revise and its own exits."""
    if p.get("exit_policy") == "longterm":
        return False
    if p.get("product") == "CNC":
        return (p.get("direction") or "LONG") == "LONG"
    return p.get("product") == "MIS"


def near(p: dict, cfg: Optional[dict] = None, slack: float = 1.5, atr: Optional[float] = None) -> bool:
    """Cheap pre-check from the last mark (no request): within slack x the approach window, using the last measured
    ATR, else the bracket's (CNC stop = 1.5 ATR, MIS stop = 1.2 ATR at entry)."""
    cfg = cfg or settings()
    d = -1 if (p.get("direction") or "LONG") == "SHORT" else 1
    try:
        k = 1.5 if p.get("product") == "CNC" else 1.2
        atr = float(atr or abs(float(p["entry"]) - float(p.get("initial_stop") or p["stop"])) / k)
        gap = d * (float(p["target"]) - float(p["mark"]))
    except (KeyError, TypeError, ValueError):
        return False
    return atr > 0 and 0 < gap <= cfg["approach_atr"] * atr * slack
