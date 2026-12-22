"""Cut-off recovery: settle an intraday (MIS) position that could not be squared off because the app had no prices.

Owner, 8 Dec 2026: on 7 Dec the laptop slept from 14:44; at the 15:06 square-off every book read failed
(MISSING_OBSERVATION) and 12 MIS positions were left UNRESOLVED_AT_CUTOFF. Without this module they would be closed
at the NEXT session's first fresh book -- overnight gap included -- while a real broker squares MIS off the same
afternoon. Automatic: once that session has ended (and again at the next open, before that fallback), the fleet
replays the missing minutes from 1-minute bars and settles what the paper rules would have done:

* window: from the minute after the position's last live quote (mark_at) to the square-off -- the scheduled MIS
  flat time of the trade day (calendar.mis_flat), or the recorded trigger if that came first;
* inside it, execution.bar_path on 1-minute bars: the stop first when a bar touches both, a gap fills at the bar's
  open; a stop or the square-off is a market order and crosses half the last observed spread (capped), a target is a
  resting limit and fills at the target;
* the fill goes through Ledger.exit_fill with a book reconstructed from that price (evidence BAR_PROXY, source
  "1-minute bars"), dated at the event's own time, so charges, the closed trade, the fills and the NAV marks are the
  same as for any other exit.

Only for a DATA gap (no book, stale book, or never tried). A cut-off that failed for a market reason (no liquidity,
one-sided or crossed book: a circuit) is left to the existing fallback -- a real broker could not have closed it
either. Bars that do not cover the window yet (the provider's history lags) mean: try again later.
"""
from __future__ import annotations

import math
from datetime import datetime, time as dtime, timedelta
from typing import Any, Dict, List, Optional

from . import directions, execution
from .ledger import CUTOFF_REASONS, UNRESOLVED
from .market import CONFIG, IST

DATA_GAP = {None, "MISSING_OBSERVATION", "STALE_OBSERVATION", "UNKNOWN_OBSERVATION_TIME", "OBSERVATION_BEFORE_ORDER"}
SESSION_END = dtime(15, 30)
MAX_GAP_S = 180                   # the longest hole allowed in the 1-minute bars of the window
MAX_HALF_SPREAD_BPS = 25.0        # a stale or odd last book never costs more than this
ACTOR = "cut-off recovery (no prices at the square-off)"


def trade_day(p: dict):
    try:
        return datetime.fromisoformat(p["opened"]).astimezone(IST).date()
    except (KeyError, TypeError, ValueError):
        return None


def why_not(p: dict, now: datetime) -> Optional[str]:
    """None when this position should be recovered from bars now, else the reason it is left alone."""
    if p.get("status") != UNRESOLVED or p.get("product") != "MIS":
        return "not an unresolved intraday position"
    if (p.get("pending_exit") or {}).get("reason") not in CUTOFF_REASONS:
        return "its pending exit is not a cut-off"
    if p.get("last_exit_problem") not in DATA_GAP:
        return f"the cut-off failed for a market reason ({p.get('last_exit_problem')}), not missing data"
    day = trade_day(p)
    if day is None:
        return "no trade date"
    if now.astimezone(IST) < datetime.combine(day, SESSION_END, IST):
        return "its session has not ended yet"
    return None


def window(p: dict) -> tuple:
    """(start, cutoff) in epoch seconds: the first unobserved minute and the square-off instant."""
    day = trade_day(p)
    hh, mm = map(int, CONFIG["calendar"]["mis_flat"].split(":"))
    flat = datetime.combine(day, dtime(hh, mm), IST).timestamp()
    trig = float((p.get("pending_exit") or {}).get("triggered_at") or flat)
    seen = float(p.get("mark_at") or datetime.fromisoformat(p["opened"]).timestamp())
    cutoff = min(trig, flat)
    if seen >= cutoff:                     # prices still came in after the flat time: the order went in at its trigger
        cutoff = max(trig, seen)
    start = math.ceil(seen / 60.0) * 60
    return start, cutoff


def plan(p: dict, bars: List[dict]) -> Dict[str, Any]:
    """What the paper rules would have done in the unobserved window, or {"wait": why} when the bars cannot tell yet."""
    start, cutoff = window(p)
    bars = sorted((b for b in bars if b.get("t") is not None), key=lambda b: b["t"])
    path = [b for b in bars if start <= b["t"] and b["t"] + 60 <= cutoff]       # minutes wholly before the square-off
    last_before = [b for b in bars if b["t"] <= cutoff]
    if not last_before or cutoff - last_before[-1]["t"] > MAX_GAP_S:
        return {"wait": "the 1-minute bars do not reach the square-off yet"}
    edges = [start] + [b["t"] for b in path] + [cutoff]
    if path and max(b - a for a, b in zip(edges, edges[1:])) > MAX_GAP_S:
        return {"wait": "the 1-minute bars have a hole in the unobserved window"}
    d, short = p["direction"], p["direction"] == "SHORT"
    bid, ask = p.get("last_bid"), p.get("last_ask")
    half = (ask - bid) / 2 if bid and ask and ask > bid else 0.0
    ref = last_before[-1]["c"]
    half = min(half, ref * MAX_HALF_SPREAD_BPS / 1e4)
    out: Dict[str, Any] = {"window": [start, cutoff], "bars": len(path), "half_spread": round(half, 4)}
    r = execution.bar_path(d, p["entry"], p["stop"], p["target"], path, start, cutoff) if path else {"outcome": "time"}
    if r["outcome"] in ("stop", "target"):
        level = p[r["outcome"]]
        def touched(b):
            if r["outcome"] == "stop":
                return b["h"] >= level if short else b["l"] <= level
            return b["l"] <= level if short else b["h"] >= level
        at = min(next(b for b in path if touched(b))["t"] + 30, cutoff)
        if r["outcome"] == "stop":
            price = r["exit"] + (half if short else -half)          # stop-market: crosses the spread
            action = {"reason": "stop", "kind": "market", "limit": None, "trigger_price": level}
        else:
            price = r["exit"]                                       # resting limit: fills at the target
            action = {"reason": "target", "kind": "limit", "limit": level}
        out.update(ambiguous=r.get("ambiguous", False), bar_exit=r["exit"])
    else:
        # the square-off: the price at that instant -- the open of the minute containing it (else the last close)
        b = last_before[-1]
        price = b["o"] if b["t"] + 60 > cutoff else b["c"]
        out["bar_exit"] = price
        price = price + (half if short else -half)
        at = cutoff
        action = {"reason": (p.get("pending_exit") or {}).get("reason") or "square_off", "kind": "market", "limit": None}
    price = round(price, 2)
    gross = directions.sign(d) * (price - p["entry"]) * int(p["qty"])
    out.update(outcome=action["reason"], at=at, price=price, action={**action, "triggered_at": at, "recovered": True},
               gross=round(gross, 2))
    return out


def book(plan_: Dict[str, Any], direction: str) -> Dict[str, Any]:
    """A one-level book at the recovered price on the side the exit takes (BUY to cover eats asks, SELL hits bids)."""
    px, gap = plan_["price"], max(2 * plan_["half_spread"], 0.05)
    if direction == "SHORT":
        bids, asks = [(round(px - gap, 2), None)], [(px, None)]
    else:
        bids, asks = [(px, None)], [(round(px + gap, 2), None)]
    return {"bids": bids, "asks": asks, "received_at": plan_["at"], "source": "1-minute bars (cut-off recovery)",
            "provider": plan_.get("provider"), "observation_id": None, "evidence": execution.BAR_PROXY}


def settle(ledger, p: dict, bars: List[dict], now: datetime, provider: Optional[str] = None) -> Dict[str, Any]:
    """Recover one position: {"status": "FILLED", ...} or {"wait"/"skip": why}. Never raises for a data problem."""
    why = why_not(p, now)
    if why:
        return {"skip": why}
    pl = plan(p, bars)
    if "wait" in pl:
        return pl
    pl["provider"] = provider
    return ledger.recover_cutoff(p["symbol"], pl, book(pl, p["direction"]), ACTOR)
