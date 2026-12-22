"""Market-data providers: FYERS, Angel One SmartAPI, Upstox and Dhan (real time, your own account) and Yahoo
(no account, may be delayed). All implement the broker interface in base.py.

Multi-provider mode (mdconfig.py, System -> Data providers): build() wraps the chosen provider in
multi.MultiProvider with the secondaries (Angel One, Dhan) whose routes the owner switched to shadow or active.
In the default single mode nothing changes: one provider, exactly as before (the single switch back).

Choosing: the admin picks one on the System page ("provider.json" in the runtime state); "AUTO" takes the
first one whose keys are present (FYERS, Angel One, Upstox), else Yahoo. A chosen provider whose keys are
missing or rejected falls back to Yahoo, and the reason is shown.

Keys: build() loads .env. Only the worker process (python -m india_terminal check/sync) calls it; the
dashboard process never imports credentials. It learns provider state from provider_status.json, which
the worker writes without any secret.
"""
from __future__ import annotations

import time
from typing import Dict, Optional, Tuple

from .base import Provider, ProviderError, split, ticker

NAMES = ("FYERS", "ANGEL", "UPSTOX", "DHAN", "YAHOO")
CHOICES = ("AUTO",) + NAMES
LABELS = {"FYERS": "FYERS", "ANGEL": "Angel One SmartAPI", "UPSTOX": "Upstox", "DHAN": "Dhan (DhanHQ v2)",
          "YAHOO": "Yahoo (no account, may be delayed)"}
KEYS = {"FYERS": (("FYERS_APP_ID", "FYERS_CLIENT_ID"), ("FYERS_ACCESS_TOKEN",)),
        "ANGEL": (("ANGEL_API_KEY",), ("ANGEL_CLIENT_CODE",), ("ANGEL_PIN",), ("ANGEL_TOTP_SECRET",)),
        "DHAN": (("DHAN_CLIENT_ID",), ("DHAN_ACCESS_TOKEN",)), "UPSTOX": (("UPSTOX_ANALYTICS_TOKEN",),)}


def choice() -> str:
    from .. import service
    c = str(service.read("provider.json", {}).get("choice", "AUTO")).upper()
    return c if c in CHOICES else "AUTO"


def set_choice(name: str, actor: str = "") -> Dict[str, object]:
    from .. import service
    name = str(name).upper()
    if name not in CHOICES:
        raise ValueError("Choose AUTO, FYERS, ANGEL, UPSTOX, DHAN or YAHOO")
    doc = {"choice": name, "by": actor, "at": time.time()}
    service.write("provider.json", doc)
    return doc


def _make(name: str) -> Provider:
    if name == "FYERS":
        from .fyers import FyersProvider
        return FyersProvider()
    if name == "ANGEL":
        from .angel import Angel
        return Angel()
    if name == "UPSTOX":
        from .upstox import Upstox
        return Upstox()
    if name == "DHAN":
        from .dhan import Dhan
        return Dhan()
    from .yahoo import Yahoo
    return Yahoo()


def build(name: Optional[str] = None) -> Tuple[Provider, Optional[str]]:
    """(provider, fallback reason or None). Worker process only: this loads the broker keys."""
    from ..env_loader import load_dotenv
    from ..market import ROOT
    load_dotenv(ROOT / ".env")
    want = (name or choice()).upper()
    order = ["FYERS", "ANGEL", "UPSTOX", "DHAN"] if want == "AUTO" else [want]
    reasons = []
    for n in order:
        if n == "YAHOO":
            break
        try:
            return with_secondaries(_make(n)), None
        except ProviderError as exc:
            reasons.append(str(exc))
    from .yahoo import Yahoo
    return Yahoo(), ("; ".join(reasons) or None)


def with_secondaries(primary: Provider) -> Provider:
    """Multi-provider mode: the primary plus every secondary that has at least one route in shadow or active and
    whose keys work. Single mode (default), or nothing switched on: the primary alone, unchanged."""
    from .. import mdconfig
    try:
        s = mdconfig.settings()
    except Exception:
        return primary
    if not mdconfig.multi(s) or primary.name == "YAHOO":
        return primary
    secs = {}
    for n in mdconfig.PROVIDERS:
        if n == primary.name or all(v == "off" for v in (s["providers"].get(n) or {}).values()):
            continue
        try:
            secs[n] = _make(n)
        except ProviderError:
            continue
    if not secs:
        return primary
    from .multi import MultiProvider
    return MultiProvider(primary, secs)


def configured() -> Dict[str, bool]:
    """Which providers have their keys in the worker's environment (names only, never values)."""
    import os
    return {n: all(any(os.environ.get(k) for k in alts) for alts in keys) for n, keys in KEYS.items()}


def write_status(provider: Provider, fallback: Optional[str], error: Optional[str] = None) -> Dict[str, object]:
    """What the dashboard may know: provider name, real time or not, why it fell back. Never a key."""
    from .. import service
    doc = {"choice": choice(), "active": provider.name, "label": LABELS[provider.name], "realtime": provider.realtime,
           "fallback_reason": fallback, "error": error, "checked_at": time.time(), "configured": configured(),
           "multi": sorted(getattr(provider, "secondaries", {}) or {})}
    service.write("provider_status.json", doc)
    return doc
