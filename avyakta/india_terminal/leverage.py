"""Zerodha MIS leverage gate: the terminal lists only NSE stocks whose verified Zerodha leverage is above 3x.

Source: Zerodha's published equity margin calculator (https://zerodha.com/margin-calculator/Equity/), copied
into the runtime cache by the Zien Quant checker (marketscope/intraday_margins.py). Nothing here guesses or
hard-codes a leverage value. A stock is included only when the cache is fresh (checked within 24 hours) and
its own published record passes the rule below. Stale, missing or invalid data excludes every stock.
"""
from __future__ import annotations

import json
import math
import os
import re
from datetime import datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Dict, Optional

from .market import IST, RUNTIME

SOURCE_URL = "https://zerodha.com/margin-calculator/Equity/"
THRESHOLD = Decimal("3")
MAX_AGE = timedelta(hours=24)
SYMBOL = re.compile(r"[A-Z0-9&._-]{1,40}")

def cache_path() -> Path:
    override = os.environ.get("ZILLERS_MARGIN_CACHE")
    return Path(override) if override else RUNTIME / "zerodha-equity-margins.json"


def _eligible(margin, leverage) -> Optional[dict]:
    """The published margin % and multiplier must agree, and both must be strictly above 3x."""
    if isinstance(margin, bool) or isinstance(leverage, bool):
        return None
    try:
        m = Decimal(str(margin).strip().removesuffix("%").strip())
        lev = Decimal(str(leverage).strip().lower().removesuffix("x").removesuffix("×").strip())
    except (InvalidOperation, ValueError):
        return None
    if not m.is_finite() or not lev.is_finite() or not (0 < m <= 100) or not (1 <= lev <= 5):
        return None
    computed = Decimal("100") / m
    if abs(computed - lev) > Decimal("0.02"):
        return None
    if not (computed > THRESHOLD and lev > THRESHOLD):
        return None
    return {"leverage": float(lev), "margin_percent": float(m)}


def _load(path: Path, now: datetime) -> dict:
    out = {"status": "missing", "source_url": SOURCE_URL, "threshold": 3, "checked_at": None,
           "source_updated_at": None, "eligible": {}}
    if not path.exists():
        return out
    try:
        snap = json.loads(path.read_text(encoding="utf-8"))
        if snap.get("provider") != "Zerodha" or snap.get("product") != "MIS" or snap.get("source_url") != SOURCE_URL:
            raise ValueError("provenance")
        checked = datetime.fromisoformat(str(snap.get("checked_at")).replace("Z", "+00:00"))
        if checked.tzinfo is None:
            raise ValueError("timezone")
    except (OSError, ValueError, TypeError):
        out["status"] = "invalid"
        return out
    checked = checked.astimezone(timezone.utc)
    out["checked_at"] = checked.astimezone(IST).isoformat(timespec="minutes")
    out["source_updated_at"] = snap.get("source_updated_at")
    if now - checked >= MAX_AGE or checked > now + timedelta(minutes=5):
        out["status"] = "stale"
        return out
    eligible: Dict[str, dict] = {}
    for sym, row in (snap.get("records") or {}).items():
        symbol = str(sym).strip().upper()
        if not isinstance(row, dict) or not SYMBOL.fullmatch(symbol):
            continue
        rec = _eligible(row.get("margin_percent"), row.get("leverage"))
        if rec:
            eligible[symbol] = {**rec, "checked_at": out["checked_at"]}
    out["eligible"] = eligible
    out["status"] = "ready" if eligible else "empty"
    return out


def status() -> dict:
    """Current verdict on the cache: status, check time, and each eligible stock's leverage.
    Read on every call (a small file), so a refreshed or stale cache is never masked by a memo."""
    return _load(cache_path(), datetime.now(timezone.utc))


def apply(doc: dict) -> dict:
    """A universe document with only verified members; each keeps its original liquidity rank."""
    st = status()
    kept = []
    for m in doc.get("symbols", []):
        rec = st["eligible"].get(m.get("symbol"))
        if rec:
            kept.append({**m, "leverage": rec["leverage"], "leverage_checked_at": rec["checked_at"]})
    return {**doc, "symbols": kept, "size": len(kept),
            "leverage": {k: st[k] for k in ("status", "threshold", "source_url", "checked_at", "source_updated_at")}}


MAX_LEVERAGE = 5.0          # SEBI's minimum intraday margin for cash equities is 20 %: never more than 5x


def table(st: Optional[dict] = None) -> Dict[str, float]:
    """symbol -> Zerodha's published MIS leverage (5.0 = a 20 % margin buys the shares), for a fresh, ready list only."""
    st = st if st is not None else status()
    if st.get("status") != "ready":
        return {}
    out = {}
    for sym, rec in (st.get("eligible") or {}).items():
        try:
            lev = float(rec["leverage"])
        except (TypeError, ValueError, KeyError):
            continue
        if math.isfinite(lev) and 1.0 <= lev <= MAX_LEVERAGE:
            out[sym] = lev
    return out


def intraday(symbol: str, levels: Optional[Dict[str, float]] = None) -> float:
    """Zerodha's MIS leverage for one stock, or 1.0 (no leverage: the full price is paid) when the list is stale or
    missing or the stock is not on it. Delivery (CNC) trades never use leverage; callers apply it to MIS only."""
    try:
        levels = table() if levels is None else levels
    except Exception:
        return 1.0
    return float(levels.get(str(symbol or "").strip().upper(), 1.0))
