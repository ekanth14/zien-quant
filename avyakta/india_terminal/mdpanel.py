"""System -> Data providers: what the website may show about every market-data account (multi-provider plan, section
5 "Operator view"). Read by the web server; it holds no credential and opens no broker connection.

Status per account: Pending verification (keys missing or no smoke test yet), Ready (smoke test passed, routes off),
Shadow, Active, Throttled (a lane is paused: retry time shown), Unavailable (failed login, no entitlement, repeated
network failures). Allowances are the app's own counters (labelled "app counter"); a provider-reported counter is
shown separately when a provider sends one.
"""
from __future__ import annotations

import time
from typing import Any, Dict, Optional

from . import fyers_limits, mdconfig, quota, service

UNAVAILABLE_KINDS = ("auth_required", "not_entitled", "network", "refused")
CANDLE_LANES = ("history", "intraday")


def status_of(name: str, s: dict, smoke: dict, configured: Dict[str, bool], q: dict) -> Dict[str, str]:
    routes = (s.get("providers") or {}).get(name) or {}
    sm = smoke.get(name) or {}
    lanes = q.get("lanes") or {}
    # only the candle lanes paused (Angel One's getCandleData 403): prices, books and the stream still work
    paused = max([l.get("paused_s") or 0 for n, l in lanes.items() if n not in CANDLE_LANES] or [0])
    candles_paused = max([l.get("paused_s") or 0 for n, l in lanes.items() if n in CANDLE_LANES] or [0])
    h = q.get("health") or {}
    kind = h.get("last_error_kind")
    # a rejected token or missing data plan stays a problem until the provider answers OK again (the Upstox adapter
    # stops re-sending a rejected token, so no new error would arrive to keep a 15-minute window open)
    sticky = kind in ("auth_required", "not_entitled") and float(h.get("last_error_at") or 0) > float(h.get("last_ok_at") or 0)
    recent_fail = (h.get("errors_in_row") or 0) >= 3 and kind in UNAVAILABLE_KINDS \
        and (sticky or time.time() - float(h.get("last_error_at") or 0) < 900)
    if configured.get(name) is False:
        return {"state": "Pending verification", "why": "keys not in .env yet"}
    if not sm:
        return {"state": "Pending verification", "why": "read-only smoke test not run yet"}
    if not sm.get("ok"):
        bad = next((c for c in sm.get("checks") or [] if c.get("status") == "fail"), {})
        if bad.get("name") == "Credentials":
            return {"state": "Pending verification", "why": "keys not in .env yet (last smoke test stopped there)"}
        return {"state": "Unavailable", "why": f"smoke test failed: {bad.get('name', '?')} — {bad.get('detail', '')}"[:200]}
    if paused > 0:
        return {"state": "Throttled", "why": f"provider asked us to slow down; resumes in {paused:.0f} s"}
    if recent_fail:
        fix = FIX.get((name, kind), "")
        return {"state": "Unavailable", "why": (f"{kind}: {h.get('last_error') or ''}"[:160] + (" — " + fix if fix else ""))}
    if s.get("mode") == "multi" and any(v == "active" for v in routes.values()):
        return {"state": "Active", "why": "used for: " + ", ".join(r for r, v in routes.items() if v == "active")
                + (f" · candle requests paused {candles_paused:.0f} s by its rate limiter (next provider serves them)"
                   if candles_paused > 0 else "")}
    if s.get("mode") == "multi" and any(v == "shadow" for v in routes.values()):
        return {"state": "Shadow", "why": "compared only: " + ", ".join(r for r, v in routes.items() if v == "shadow")}
    return {"state": "Ready", "why": "smoke test passed; every route off" + (" (single-provider mode)" if s.get("mode") != "multi" else "")}


FIX = {("UPSTOX", "auth_required"): "Upstox rejected the saved token. Generate the 1-year Analytics Token "
                                    "(account.upstox.com/developer/apps -> Analytics -> Generate Token) and run "
                                    "`marketdata --keys UPSTOX`; running workers pick it up without a restart",
       ("ANGEL", "auth_required"): "Angel One login failed: re-enter the keys with `marketdata --keys ANGEL`"}


def problem(name: str, q: dict) -> Optional[Dict[str, Any]]:
    """The account's last problem, worded for the owner: is it still going on or already recovered, and what it
    means. Angel One's candle endpoint answers its first request after a login with 403 "exceeding access rate" (a
    known SmartAPI issue): that is a candle-only refusal, quotes and the live feed are unaffected."""
    h = q.get("health") or {}
    kind, at = h.get("last_error_kind"), float(h.get("last_error_at") or 0)
    if not kind or not at:
        return None
    ok_at = float(h.get("last_ok_at") or 0)
    lane = next((e.get("lane") for e in q.get("events") or [] if e.get("lane")), "")
    text = f"{kind} ({h.get('last_error') or ''})".replace(" ()", "")
    if kind == "throttled" and lane == "history":
        text = ("candle request refused by the rate limiter" + (" (Angel One's known SmartAPI 403 after login)" if name == "ANGEL" else "")
                + "; candles come from the next provider in line, quotes and the live feed are unaffected")
    elif FIX.get((name, kind)):
        text += " — " + FIX[(name, kind)]
    recovered = ok_at > at or (kind == "throttled" and time.time() - at > 900)
    return {"kind": kind, "at": at, "recovered": recovered, "text": text[:320]}


def keys_present(name: str, smoke: dict, configured: Dict[str, bool], checked_at: float) -> Optional[bool]:
    """Are the provider's keys in .env? provider_status.json says so only as of the last RUN CHECKS / START ALL; a
    smoke test run after that (e.g. right after `marketdata --keys`) has seen the keys more recently, so its
    Credentials check decides. The web server never reads .env itself."""
    sm = smoke.get(name) or {}
    cred = next((c for c in sm.get("checks") or [] if c.get("name") == "Credentials"), None)
    if cred and float(sm.get("at") or 0) >= float(checked_at or 0):
        return cred.get("status") == "ok"
    return configured.get(name)


def panel() -> Dict[str, Any]:
    s = mdconfig.settings()
    smoke = service.read("market_data_smoke.json", {}) or {}
    prov = service.read("provider_status.json", {}) or {}
    configured = dict(prov.get("configured") or {})
    configured.update({n: keys_present(n, smoke, configured, prov.get("checked_at") or 0) for n in mdconfig.PROVIDERS})
    store_stats, agreement, sessions = {}, {"pairs": [], "suspended": []}, {}
    try:
        from .obsstore import store
        st = store()
        store_stats, agreement, sessions = st.stats(), st.agreement(), st.shadow_sessions()
    except Exception as exc:
        store_stats = {"error": type(exc).__name__}
    accounts = []
    for name in mdconfig.PROVIDERS:
        if mdconfig.dormant(name, s, smoke):
            continue                     # dormant (Dhan: replaced by Upstox; its market data needs the paid Data API)
        q = quota.snapshot(name)
        accounts.append({"name": name, "secondary": True, "supported": list(mdconfig.supported(name)),
                         "label": {"ANGEL": "Angel One SmartAPI", "UPSTOX": "Upstox (Analytics Token)",
                                   "DHAN": "Dhan (DhanHQ v2, paid Data API only)"}[name], "problem": problem(name, q),
                         **status_of(name, s, smoke, configured, q), "configured": configured.get(name),
                         "routes": (s.get("providers") or {}).get(name) or {}, "smoke": smoke.get(name),
                         "quota": q, "shadow_sessions": sessions.get(name, 0),
                         "sessions_needed": mdconfig.SHADOW_SESSIONS_NEEDED})
    fy = {}
    try:
        fy = fyers_limits.snapshot()
    except Exception:
        fy = {}
    fy_state = "Throttled" if (fy.get("wait") or 0) > 5 and (fy.get("cooldown_until") or 0) > time.time() else "Active"
    accounts.insert(0, {"name": "FYERS", "label": "FYERS (primary)", "state": fy_state,
                        "why": ("daily login and the backup behind the active providers (" + mdconfig.describe(s).split(": ", 1)[-1] + ")"
                                if s.get("mode") == "multi" else "every route") if prov.get("active") in (None, "FYERS")
                               else f"active provider: {prov.get('active')}",
                        "configured": configured.get("FYERS"), "routes": {r: "active" for r in mdconfig.ROUTES if r != "stream"},
                        "fyers": fy, "counter": "app counter"})
    y = s.get("yahoo") or {}
    accounts.append({"name": "YAHOO", "label": "Yahoo Finance", "state": "Display fallback" if y.get("automated") else "Off",
                     "why": ("labelled display / research fallback; never fill evidence; not in the multi-provider router"
                             if y.get("automated") else "automated use switched off until permission is verified")
                            + ("" if y.get("permission_verified") else " · permission for automated use NOT verified"),
                     "routes": {}, "permission_verified": bool(y.get("permission_verified"))})
    return {"mode": s["mode"], "summary": mdconfig.describe(s), "settings": {k: s[k] for k in ("mode", "providers", "yahoo", "shadow", "stream")},
            "accounts": accounts, "datafeed": service.read("datafeed.json", {}) or {}, "store": store_stats,
            "agreement": agreement, "routes": list(mdconfig.ROUTES), "states": list(mdconfig.STATES),
            "decision_routes": list(mdconfig.DECISION_ROUTES)}


def shadow_sessions() -> Dict[str, int]:
    try:
        from .obsstore import store
        return store().shadow_sessions()
    except Exception:
        return {}
