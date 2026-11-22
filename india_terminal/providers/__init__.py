"""Market-data providers: FYERS, Angel One SmartAPI and Upstox (real time, your own free account) and Yahoo
(no account, may be delayed). All implement the broker interface in base.py.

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

NAMES = ("FYERS", "ANGEL", "UPSTOX", "YAHOO")
CHOICES = ("AUTO",) + NAMES
LABELS = {"FYERS": "FYERS", "ANGEL": "Angel One SmartAPI", "UPSTOX": "Upstox", "YAHOO": "Yahoo (no account, may be delayed)"}


def choice() -> str:
    from .. import service
    c = str(service.read("provider.json", {}).get("choice", "AUTO")).upper()
    return c if c in CHOICES else "AUTO"


def set_choice(name: str, actor: str = "") -> Dict[str, object]:
    from .. import service
    name = str(name).upper()
    if name not in CHOICES:
        raise ValueError("Choose AUTO, FYERS, ANGEL, UPSTOX or YAHOO")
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
    from .yahoo import Yahoo
    return Yahoo()


def build(name: Optional[str] = None) -> Tuple[Provider, Optional[str]]:
    """(provider, fallback reason or None). Worker process only: this loads the broker keys."""
    from ..env_loader import load_dotenv
    from ..market import ROOT
    load_dotenv(ROOT / ".env")
    want = (name or choice()).upper()
    order = ["FYERS", "ANGEL", "UPSTOX"] if want == "AUTO" else [want]
    reasons = []
    for n in order:
        if n == "YAHOO":
            break
        try:
            return _make(n), None
        except ProviderError as exc:
            reasons.append(str(exc))
    from .yahoo import Yahoo
    return Yahoo(), ("; ".join(reasons) or None)


def write_status(provider: Provider, fallback: Optional[str], error: Optional[str] = None) -> Dict[str, object]:
    """What the dashboard may know: provider name, real time or not, why it fell back. Never a key."""
    from .. import service
    doc = {"choice": choice(), "active": provider.name, "label": LABELS[provider.name], "realtime": provider.realtime,
           "fallback_reason": fallback, "error": error, "checked_at": time.time()}
    service.write("provider_status.json", doc)
    return doc
