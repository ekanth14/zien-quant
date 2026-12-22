"""Avyakta's paper execution model: one simulator for paper entries, paper exits, manual orders and the shadow /
replay evaluations (audit spec AVYAKTA_PAPER_TRADING_AUDIT_AND_UPGRADE_SPEC.json, PAPER-02 / PAPER-07 / PAPER-10).

What it simulates (and what it refuses to invent):
  * A sale executes against the visible BID side, a buy (or buy-to-cover) against the visible ASK side, level by
    level, never more than the quantity shown. What the book cannot absorb stays open (a partial fill).
  * A last-traded price (LTP) only marks a position and can trigger a stop. It is never a fill price: a stop that
    triggers on LTP fills at the next fresh executable side, so slippage beyond the stop is recorded, not hidden.
  * A target is a resting limit: it fills only when the executable side reaches it (long: bid >= target; short:
    ask <= target), at that side's prices, and only within the limit.
  * No fill from a stale, crossed, one-sided or pre-entry observation, or from a quote older than the trigger.
  * Session-open gaps (first observation of the session already beyond a level) are labelled open_gap_* ; an
    intraday crossing seen between two polls is labelled stop / target with its slippage recorded.

Adapted from, and cross-checked against, these public implementations (pinned revisions):
  * QuantConnect LEAN, Common/Orders/Fills/EquityFillModel.cs @ c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb
    (market orders fill at bid/ask, no fill on stale data or data before the order time, unfavourable-gap stops
    fill at the open) and its tests Tests/Common/Orders/Fills/EquityFillModelTests.cs (MarketOrderFillsAtBidAsk,
    StopLimitOrderDoesNotFillUsingDataBeforeSubmitTime, MarketOrderWaitsForFreshDataWhenStaleByMoreThanResolution).
  * nautilus_trader, crates/execution/src/matching_engine @ 0bc0c210c0f581e79ceedd51b76b64004f85db27
    (an L2 market order consumes only the levels it executes against, test_market_consumes_only_executed_levels;
    a mark price without liquidity does not create a market, test_mark_price_update_without_liquidity_...).
  * backtrader, backtrader/fillers.py @ b853d7c90b6721476eb5a5ea3135224e33db1f14 (FixedSize: executed size is
    min(available volume, remaining size); the remainder stays working).
  * empyrical-reloaded, src/empyrical/stats.py @ a470029f6d7f5932aebb6c6f710e694c2f4a8c0e (max drawdown from the
    running peak of the ordered value series).
NSE adaptations: the FYERS 5-level book (bids/asks with volumes, lower/upper circuit), NSE tick sizes, price bands,
MIS cut-off, the configured Zerodha fee schedule (market.charges_inr), and Avyakta's single position per stock.
"""
from __future__ import annotations

import hashlib
import json
import math
from typing import Dict, List, Optional, Sequence, Tuple

from .market import CONFIG

FILL_MODEL_VERSION = "avyakta-paper-fill-2 (bid/ask, visible size, partial fills)"
LEGACY_PROVENANCE = "LEGACY_LTP_OR_UNKNOWN"         # fills and trades written before this model existed
BAR_PROXY = "BAR_PROXY"                             # OHLC-only evaluation (shadow / replay): ambiguous order of H/L
QUOTE_BOOK = "QUOTE_BOOK"                           # a fresh broker order book with sizes
BEST_PRICE_NO_SIZE = "BEST_PRICE_SIZE_UNKNOWN"      # a provider book with prices but no sizes (labelled, not hidden)
QUOTE_MAX_AGE = 30.0                                # seconds: an older observation is stale
ENTRY_LIMIT = 0.002                                 # an entry is an IOC limit this far beyond the best price
RUN_MODES = ("FORWARD_PAPER", "HISTORICAL_REPLAY", "SHADOW", "LEGACY_IMPORTED")


# ---------------------------------------------------------------------------------------------- versions
def fee_version() -> str:
    return "fees-" + digest(CONFIG.get("fees") or {})


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, default=str).encode()).hexdigest()[:12]


def config_digest() -> str:
    """The settings that change a paper result: risk limits, fees, calendar, scanner thresholds, short rules."""
    keys = ("risk", "fees", "calendar", "scanner", "short_rules", "research_execution", "brackets", "execution")
    return digest({k: CONFIG.get(k) for k in keys})


# ---------------------------------------------------------------------------------------------- prices
def tick_size(price: float) -> float:
    """NSE equity tick by price level (the coarse steps the live mirror uses, valid at every level)."""
    for limit, step in ((1000, 0.05), (5000, 0.10), (10000, 0.50), (20000, 1.0)):
        if price < limit:
            return step
    return 5.0


def round_tick(price: float, mode: str = "near") -> float:
    step = tick_size(price)
    steps = price / step
    steps = math.ceil(steps - 1e-9) if mode == "up" else math.floor(steps + 1e-9) if mode == "down" else round(steps)
    return round(steps * step, 2)


def paise(x: float) -> float:
    """Money rounded to the paisa (half away from zero), the boundary every stored amount uses."""
    return math.copysign(math.floor(abs(x) * 100 + 0.5) / 100, x) if math.isfinite(x) else x


# ---------------------------------------------------------------------------------------------- books
def _levels(rows) -> List[Tuple[float, int]]:
    out = []
    for row in rows or []:
        try:
            p, q = float(row[0]), int(row[1])
        except (TypeError, ValueError, IndexError):
            continue
        if math.isfinite(p) and p > 0 and q > 0:
            out.append((p, q))
    return out


def book(depth: Optional[dict], received_at: Optional[float] = None, source: str = "FYERS depth") -> Optional[dict]:
    """A normalised book from a provider depth reply: bids high->low and asks low->high with visible quantities.
    Providers that give only best prices get one level each with quantity None (BEST_PRICE_SIZE_UNKNOWN)."""
    if not depth:
        return None
    bids, asks = _levels(depth.get("bids")), _levels(depth.get("asks"))
    sized = bool(bids or asks)
    if not sized:
        try:
            b, a = float(depth["bid"]), float(depth["ask"])
        except (KeyError, TypeError, ValueError):
            return None
        bids, asks = [(b, None)], [(a, None)]
    bids.sort(key=lambda x: -x[0])
    asks.sort(key=lambda x: x[0])
    stamp = received_at if received_at is not None else depth.get("received_at")
    return {"bids": bids, "asks": asks, "received_at": float(stamp) if stamp is not None else None,
            "lower": depth.get("lower"), "upper": depth.get("upper"), "source": source,
            "evidence": QUOTE_BOOK if sized else BEST_PRICE_NO_SIZE,
            # multi-provider plan: which provider's book, its exchange clock and the immutable observation it is
            "provider": depth.get("provider"), "observation_id": depth.get("observation_id"),
            "exchange_trade_at": depth.get("exchange_trade_at")}


def problem(bk: Optional[dict], now_ts: float, *, not_before: Optional[float] = None, max_age: float = QUOTE_MAX_AGE) -> Optional[str]:
    """Why this book cannot fill an order now, or None. not_before: the trigger / order time (no fill from data before it)."""
    if not bk:
        return "MISSING_OBSERVATION"
    if not bk["bids"] or not bk["asks"]:
        return "ONE_SIDED_BOOK"
    if bk["bids"][0][0] >= bk["asks"][0][0]:
        return "CROSSED_BOOK"
    at = bk.get("received_at")
    if at is None or not math.isfinite(at):
        return "UNKNOWN_OBSERVATION_TIME"
    if now_ts - at > max_age or at - now_ts > 5:
        return "STALE_OBSERVATION"
    if not_before is not None and at + 1e-6 < not_before:
        return "OBSERVATION_BEFORE_ORDER"
    return None


def participation() -> float:
    """Share of each displayed level a paper order may take (others queue for it too). 1.0 = all of it (the audit's
    acceptance example); the adaptive stop/target engine suggests 0.5. config/india.json execution.participation."""
    try:
        x = float((CONFIG.get("execution") or {}).get("participation", 1.0))
    except (TypeError, ValueError):
        return 1.0
    return x if 0 < x <= 1 else 1.0


def walk(levels: Sequence[Tuple[float, Optional[int]]], qty: int, side: str, limit: Optional[float] = None,
         share: float = 1.0) -> Tuple[int, Optional[float], list]:
    """Consume visible levels for `qty` shares. side BUY eats asks (<= limit), SELL eats bids (>= limit), at most
    `share` of each level's displayed size. Returns (filled qty, average price, levels used). A level with unknown
    size fills the whole remainder."""
    left, cost, used = qty, 0.0, []
    for price, size in levels:
        if left <= 0:
            break
        if limit is not None and (price > limit + 1e-9 if side == "BUY" else price < limit - 1e-9):
            break
        take = left if size is None else min(left, int(size * share))
        if take <= 0:
            continue
        cost += take * price
        left -= take
        used.append([price, take, size])
    done = qty - left
    return done, (cost / done if done else None), used


def simulate(side: str, qty: int, bk: Optional[dict], now_ts: float, *, limit: Optional[float] = None,
             not_before: Optional[float] = None, trigger_price: Optional[float] = None) -> dict:
    """One simulated IOC order against a book. status FILLED / PARTIAL / NONE, with the evidence it used."""
    out = {"side": side, "requested": qty, "qty": 0, "price": None, "remaining": qty, "limit": limit,
           "fill_model_version": FILL_MODEL_VERSION}
    why = problem(bk, now_ts, not_before=not_before)
    if why:
        return {**out, "status": "NONE", "reason": why, "evidence": None}
    levels = bk["asks"] if side == "BUY" else bk["bids"]
    share = participation()
    done, avg, used = walk(levels, qty, side, limit, share)
    best_bid, best_ask = bk["bids"][0][0], bk["asks"][0][0]
    prov = {"quote_source": bk.get("source"), "provider": bk.get("provider"), "observation_id": bk.get("observation_id"),
            "received_at": bk.get("received_at"), "best_bid": best_bid,
            "best_ask": best_ask, "bid_size": bk["bids"][0][1], "ask_size": bk["asks"][0][1],
            "levels_used": used, "evidence": bk.get("evidence"), "age_s": round(now_ts - bk["received_at"], 3),
            "price_band": [bk.get("lower"), bk.get("upper")], "participation": share}
    if not done:
        return {**out, "status": "NONE", "reason": "NO_LIQUIDITY_WITHIN_LIMIT" if limit is not None else "NO_LIQUIDITY",
                "evidence": prov}
    price = round(avg, 4)
    mid = (best_bid + best_ask) / 2
    prov["execution_quality"] = {"vs_mid_bps": round(1e4 * (price - mid) / mid * (1 if side == "BUY" else -1), 2)}
    if trigger_price:
        # Positive = worse than the level that triggered the order (economic slippage beyond the stop / target).
        prov["estimated_slippage"] = round((price - trigger_price) * (1 if side == "BUY" else -1), 4)
    return {**out, "status": "FILLED" if done == qty else "PARTIAL", "qty": done, "price": price,
            "remaining": qty - done, "reason": None, "evidence": prov}


# ---------------------------------------------------------------------------------------------- triggers
def trigger(direction: str, stop: float, target: float, lp: Optional[float], bid: Optional[float], ask: Optional[float]) -> Optional[str]:
    """Which exit an observation triggers: 'stop' (stop-market: LTP or the executable side through the stop),
    'target' (resting limit: only the executable side reaching it), 'target_touched' (LTP only: mark, no fill), None."""
    short = direction == "SHORT"
    if short:
        if (lp is not None and lp >= stop) or (ask is not None and ask >= stop):
            return "stop"
        if ask is not None and ask <= target:
            return "target"
        if lp is not None and lp <= target:
            return "target_touched"
    else:
        if (lp is not None and lp <= stop) or (bid is not None and bid <= stop):
            return "stop"
        if bid is not None and bid >= target:
            return "target"
        if lp is not None and lp >= target:
            return "target_touched"
    return None


# ---------------------------------------------------------------------------------------------- bar proxy (shadow)
def bar_path(direction: str, entry: float, stop: float, target: float, bars: Sequence[dict], start_ts: float,
             end_ts: float, cost_bps: float = 0.0) -> dict:
    """First barrier on OHLC bars that START at or after start_ts (never the signal bar), ending by end_ts.
    Stop first when one bar touches both (the pessimistic ordering), gap fills at the open. BAR_PROXY evidence."""
    short = direction == "SHORT"
    path = [b for b in bars if b["t"] >= start_ts and b["t"] < end_ts]
    if not path:
        return {"outcome": "MISSING_OBSERVATION", "evidence": BAR_PROXY}
    for b in path:
        hit_stop = b["h"] >= stop if short else b["l"] <= stop
        hit_target = b["l"] <= target if short else b["h"] >= target
        gap_stop = b["o"] >= stop if short else b["o"] <= stop
        gap_target = b["o"] <= target if short else b["o"] >= target
        if gap_stop or hit_stop:
            exit_, outcome = (b["o"] if gap_stop else stop), "stop"
        elif gap_target or hit_target:
            exit_, outcome = (b["o"] if gap_target else target), "target"
        else:
            continue
        break
    else:
        exit_, outcome = path[-1]["c"], "time"
    gross_bps = 1e4 * (exit_ - entry) / entry * (-1 if short else 1)
    return {"outcome": outcome, "exit": exit_, "gross_bps": round(gross_bps, 2),
            "net_bps": round(gross_bps - cost_bps, 2), "bars": len(path), "evidence": BAR_PROXY,
            "ambiguous": any((b["h"] >= stop and b["l"] <= target) if short else (b["l"] <= stop and b["h"] >= target) for b in path)}


# ---------------------------------------------------------------------------------------------- reporting maths
def drawdown(values: Sequence[float]) -> dict:
    """Chronological peak-to-trough drawdown of an ORDERED value series: [100,110,90,105] -> 18.18 %."""
    peak, worst, at = None, 0.0, None
    for i, v in enumerate(values):
        if v is None or not math.isfinite(v):
            continue
        peak = v if peak is None else max(peak, v)
        dd = 1 - v / peak if peak > 0 else 0.0
        if dd > worst:
            worst, at = dd, i
    return {"max_drawdown": worst, "trough_index": at, "points": sum(1 for v in values if v is not None)}


def stats(nets: Sequence[float]) -> dict:
    nets = [float(x) for x in nets]
    n = len(nets)
    if not n:
        return {"n": 0, "net": 0.0, "wins": 0, "win_rate": None, "mean": None, "median": None, "best": None, "worst": None,
                "profit_factor": None}
    s = sorted(nets)
    wins, losses = [x for x in nets if x > 0], [x for x in nets if x <= 0]
    median = s[n // 2] if n % 2 else (s[n // 2 - 1] + s[n // 2]) / 2
    return {"n": n, "net": paise(sum(nets)), "wins": len(wins), "win_rate": len(wins) / n, "mean": paise(sum(nets) / n),
            "median": paise(median), "best": paise(s[-1]), "worst": paise(s[0]),
            "profit_factor": (sum(wins) / -sum(losses)) if losses and sum(losses) < 0 else None}


def stressed_net(trade: dict, bps_per_leg: float) -> float:
    """Net after an extra adverse price friction on both legs, size and booked charges unchanged (a sensitivity)."""
    notional = abs(trade["entry"] * trade["qty"]) + abs(trade["exit"] * trade["qty"])
    return trade["net"] - notional * bps_per_leg / 1e4
