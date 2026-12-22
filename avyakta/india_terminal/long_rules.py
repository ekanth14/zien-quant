"""Long-direction entry rules from the owner's review of the paper trades (8 Dec 2026: long trades only, changed
according to the data; short-direction trades are left exactly as they are).

Evidence: the 47 long fills / 42 long positions from 25 Nov to 7 Dec 2026 (all EMA 9/21; trades CSV of 8 Dec 00:53),
and separately the 23 positions priced with the bid/ask fill model (since 1 Dec). Net after charges:

* Entered at 13:00 IST or later: 1 of 6 won, -Rs 5,682 (bid/ask fills: 1 of 5, -Rs 4,026); before 13:00:
  +Rs 21,014 (bid/ask: +Rs 980). Mostly delivery (CNC) buys carried overnight from a late entry, and intraday buys
  with too little session left.
* Intraday (MIS) longs whose target sits on the 0.6 % floor next to a 0.6 % stop (reward:risk ~1.0, a quiet stock
  whose 1.5 x ATR is below the floor): 1 of 5 won on bid/ask fills (-Rs 1,450); 1 of 7 without the two legacy
  MIS positions that wrongly stayed open overnight and gapped up. MIS longs at reward:risk 1.2-1.25: +Rs 1,101.

A small sample (about 9 sessions): both rules are switchable here (config long_rules) and worth re-checking once
more sessions are recorded. They never touch a short.
"""
from __future__ import annotations

from datetime import datetime
from typing import Dict, Optional

from .market import CONFIG, IST

DEFAULTS = {"enabled": True, "last_entry": "13:00", "mis_min_reward_risk": 1.15}


def settings() -> Dict:
    return {**DEFAULTS, **(CONFIG.get("long_rules") or {})}


def veto(direction: str, product: str, entry: float, stop: float, target: float, now: datetime) -> Optional[str]:
    """The reason a LONG entry is skipped, or None. Shorts are never affected."""
    cfg = settings()
    if direction != "LONG" or not cfg.get("enabled"):
        return None
    last = cfg.get("last_entry")
    if last and now.astimezone(IST).strftime("%H:%M") >= last:
        return "LONG_AFTER_" + last.replace(":", "")
    floor = cfg.get("mis_min_reward_risk")
    if product == "MIS" and floor:
        risk = entry - stop
        if risk <= 0 or (target - entry) / risk < float(floor):
            return "LONG_MIS_REWARD_RISK"
    return None
