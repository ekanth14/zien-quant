"""Flip mode (owner, 8 Dec 2026): an experiment that trades the mirror image of every automatic intraday signal.
OFF by default (config flip_mode.enabled); while off nothing in the fleet changes.

When on, every automatic INTRADAY (MIS) entry becomes its exact mirror image before the trade intent: the direction
is reversed and the stop and target LEVELS swap places. A long at 100 with stop 99.4 / target 101 becomes a short at
the bid with stop 101 / target 99.4, so each flipped trade wins exactly where the original would have lost, at the
same levels and the same square-off time. The strategy is recorded as "<name> (flipped)" so its P&L stays separate.

Not flipped:
* delivery (CNC) entries: a short cannot be carried overnight in this simulator;
* the morning short setups (short_rules: their own structural levels and cover-by time) -- left exactly as they are;
* manual orders.
The long rules (long_rules.veto) judge the ORIGINAL entry before it is flipped, so the flipped trades are the mirror
of the trades the fleet would really have taken. A flipped short still needs the stock to be shortable intraday.

Evidence before switching it on (docs: ~/Documents/finance/AVYAKTA_LOSS_FLIP_RESEARCH_2026-12-08.md): on a year of
15-minute bars (330 stocks, 932,522 simulated trades) no strategy, the fleet's own EMA 9/21 included, made money when
flipped, after ~12.7 bp of costs per round trip: flipping reverses the gross P&L but every trade still pays the costs.
Paper only.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from .market import CONFIG

DEFAULTS: Dict[str, Any] = {"enabled": False}
SUFFIX = " (flipped)"


def settings() -> Dict[str, Any]:
    return {**DEFAULTS, **(CONFIG.get("flip_mode") or {})}


def enabled() -> bool:
    return bool(settings().get("enabled"))


def mirror(direction: str, product: str, setup: Optional[dict], depth: Dict[str, Any], stop: float,
           target: float) -> Optional[Dict[str, Any]]:
    """The flipped entry {"direction", "price", "stop", "target"}, or None when this entry is not flipped (switch off,
    delivery, a short-rule setup, or no two-sided book to price it)."""
    if not enabled() or product != "MIS" or setup:
        return None
    new = "SHORT" if direction == "LONG" else "LONG"
    side = "bid" if new == "SHORT" else "ask"                 # a short sells at the bid, a long buys at the ask
    try:
        price = float(depth[side])
    except (KeyError, TypeError, ValueError):
        return None
    stop, target = float(target), float(stop)                 # the levels swap places
    # the mirror must still be a valid bracket around the new entry price
    if (new == "SHORT" and not target < price < stop) or (new == "LONG" and not stop < price < target):
        return None
    return {"direction": new, "price": price, "stop": stop, "target": target}
