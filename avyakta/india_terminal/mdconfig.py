"""Multi-provider settings: defaults here, config/india.json `market_data`, then the owner's choices made on the
System page (runtime market_data.json, administrator only). No credentials live here.

mode      "single" (default): exactly the installed behaviour, one provider (FYERS) for everything. This is the single
          switch back. "multi": FYERS stays primary and Angel One / Upstox (/ Dhan) join route by route.
providers Angel One (free SmartAPI: every route, including its live feed), Upstox (free Analytics Token, read-only,
          1 year; 2 Dec 2026: the owner replaced Dhan with it; REST routes only: its live feed is protobuf, which this
          app does not decode, so its stream route stays off) and Dhan (dormant: market data needs its paid Data API).
routes    per provider: history (completed candles), scanner (broad snapshots), marks (open-position prices and
          stop triggers), books (executable order books for paper fills), stream (live feed in the data worker).
          Each route is "off", "shadow" (observed and compared, never used for a decision) or "active".
Rules: every new route starts off; a route can go shadow or active only after that provider passed its read-only smoke
test (wrong keys must never cut off prices). The plan also held the paper-decision routes (marks, books) back until two
complete NSE sessions of shadow comparisons; the owner removed that wait on 2 Dec 2026:
any route may go straight to active. FYERS stays the primary for marks and books (the active providers are
its failovers, after the live feed), and SHADOW_SESSIONS_NEEDED is now only the panel's guide to a meaningful comparison.
"""
from __future__ import annotations

import copy
import time
from typing import Any, Dict, Optional

from .market import CONFIG

ROUTES = ("history", "scanner", "marks", "books", "stream")
STATES = ("off", "shadow", "active")
PROVIDERS = ("ANGEL", "UPSTOX", "DHAN")
STREAMING = ("ANGEL", "DHAN")                  # providers with a live-feed client in feeds.py (the data worker)


def supported(provider: str) -> tuple:
    """The routes a provider can serve here: every route, minus the live feed where there is no feed client."""
    return ROUTES if provider in STREAMING else tuple(r for r in ROUTES if r != "stream")
DECISION_ROUTES = ("marks", "books")
SHADOW_SESSIONS_NEEDED = 2
FILE = "market_data.json"

DEFAULT: Dict[str, Any] = {
    "mode": "single",
    "providers": {p: {r: "off" for r in ROUTES} for p in PROVIDERS},
    "shadow": {"symbols": 30, "max_task_age_s": 1.5, "queue": 64},
    "stream": {"max_instruments": 1500, "angel_max": 50},
    "hysteresis_s": 30,
    # Asked BEFORE FYERS (when active on that route) for open-position prices, paper-fill order books and decision
    # candles: Upstox has ~40x FYERS's room (50/s, 2,000 per 30 min vs FYERS's 4,500 a day), so FYERS becomes the
    # backup and stops running out (2 Dec 2026: 4,500 of 4,500 used). Angel One stays a failover (quotes 1/s).
    "lead": ["UPSTOX"],
    "clock_basis": {},
    # Yahoo: no verified authorised quota for automated use (Yahoo India terms need permission for automated
    # extraction). automated=True keeps today's uses (labelled display fallback, chart 30 s quotes, the held-stock
    # mark while FYERS pauses); it is never fill evidence and never used by the multi-provider router.
    "yahoo": {"automated": True, "permission_verified": False},
}


def _merge(base: dict, over: Optional[dict]) -> dict:
    out = copy.deepcopy(base)
    for k, v in (over or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k] = _merge(out[k], v)
        else:
            out[k] = v
    return out


def settings(read=None) -> Dict[str, Any]:
    if read is None:
        from .service import read
    s = _merge(DEFAULT, CONFIG.get("market_data") or {})
    s = _merge(s, {k: v for k, v in (read(FILE, {}) or {}).items() if k in ("mode", "providers", "yahoo", "clock_basis", "lead")})
    if s.get("mode") not in ("single", "multi"):
        s["mode"] = "single"
    for p in PROVIDERS:
        for r in ROUTES:
            if s["providers"].setdefault(p, {}).get(r) not in STATES or r not in supported(p):
                s["providers"][p][r] = "off"
    return s


def multi(s: Optional[dict] = None) -> bool:
    return (s or settings())["mode"] == "multi"


def route_state(provider: str, route: str, s: Optional[dict] = None) -> str:
    s = s or settings()
    if s["mode"] != "multi":
        return "off"
    return ((s.get("providers") or {}).get(provider) or {}).get(route, "off")


# Bulk routes ask the roomiest provider first: Upstox (500 stocks a quote request, 50 requests/s, 2,000 per 30 min per
# API), then Dhan (1,000 a request, paid Data API only), then Angel One (50 a request, candles 3/s and known to refuse).
PREFERRED = {"history": ("UPSTOX", "DHAN", "ANGEL"), "scanner": ("UPSTOX", "DHAN", "ANGEL")}


def lead_for(route: str, s: Optional[dict] = None) -> list:
    """Providers asked before the primary on a decision route (marks, books, history for every use)."""
    s = s or settings()
    return [p for p in (s.get("lead") or []) if p in PROVIDERS and route_state(p, route, s) == "active"]


def providers_for(route: str, state: str, s: Optional[dict] = None) -> list:
    """The providers in that state for the route, in the order the router asks them."""
    s = s or settings()
    return [p for p in PREFERRED.get(route, PROVIDERS) if route_state(p, route, s) == state]


def yahoo_allowed(s: Optional[dict] = None) -> bool:
    return bool(((s or settings()).get("yahoo") or {}).get("automated", True))


def change(doc: dict, actor: str, smoke: dict, shadow_sessions: Dict[str, int], read=None, write=None) -> dict:
    """Apply an owner's change ({"mode"}, {"provider","route","state"} or {"yahoo_automated"}) after the plan's
    gates. Returns the new runtime document; raises ValueError with the reason when a gate refuses."""
    if read is None or write is None:
        from .service import read as r, write as w
        read, write = read or r, write or w
    cur = read(FILE, {}) or {}
    new = copy.deepcopy(cur)
    if "mode" in doc:
        if doc["mode"] not in ("single", "multi"):
            raise ValueError("Mode is single or multi")
        new["mode"] = doc["mode"]
    if "provider" in doc:
        p, route, state = str(doc.get("provider")).upper(), str(doc.get("route")), str(doc.get("state"))
        if p not in PROVIDERS or route not in ROUTES or state not in STATES:
            raise ValueError("Choose a provider (" + ", ".join(PROVIDERS) + "), a route and off / shadow / active")
        if state != "off" and route not in supported(p):
            raise ValueError(f"{p} has no live feed in Avyakta (its feed is protobuf); Angel One streams prices instead")
        if state != "off" and not (smoke.get(p) or {}).get("ok"):
            raise ValueError(f"{p}: run its read-only smoke test first (System -> Data providers -> TEST)")
        new.setdefault("providers", {}).setdefault(p, {})[route] = state
    if "yahoo_automated" in doc:
        new.setdefault("yahoo", {})["automated"] = bool(doc["yahoo_automated"])
        if "yahoo_permission_verified" in doc:
            new["yahoo"]["permission_verified"] = bool(doc["yahoo_permission_verified"])
    new["by"], new["at"] = actor, time.time()
    write(FILE, new)
    return new


LABEL = {"ANGEL": "Angel One", "UPSTOX": "Upstox", "DHAN": "Dhan", "FYERS": "FYERS"}


def describe(s: Optional[dict] = None) -> str:
    """Who serves what, in the router's real order (status lines, the System page). FYERS is the account the bot trades
    and logs in with every day and the last fallback, not the first source, once Upstox / Angel One are active."""
    s = s or settings()
    if s.get("mode") != "multi":
        return "single provider: everything from FYERS"
    name = lambda ps: " -> ".join(LABEL[p] for p in ps)
    feed = [p for p in STREAMING if route_state(p, "stream", s) == "active"]
    marks = lead_for("marks", s)
    books = lead_for("books", s)
    bulk = providers_for("history", "active", s)
    if not (feed or marks or books or bulk):
        return "multi-provider switched on, but no extra provider route is active: everything from FYERS"
    parts = []
    if feed or marks:
        parts.append("prices " + name(feed + [p for p in marks if p not in feed] + ["FYERS"]))
    parts.append("order books " + name(books + ["FYERS"]))
    parts.append("candles & scanner " + name(bulk + ["FYERS"]))
    return "multi-provider: " + " · ".join(parts)


def dormant(provider: str, s: Optional[dict] = None, smoke: Optional[dict] = None) -> bool:
    """A provider with every route off and no passed test (Dhan on the free plan): hidden from status and panel."""
    s = s or settings()
    return all(v == "off" for v in ((s.get("providers") or {}).get(provider) or {}).values()) and \
        not ((smoke or {}).get(provider) or {}).get("ok")
