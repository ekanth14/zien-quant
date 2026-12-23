"""Market-data providers: Dhan (Data API plan), FYERS, Angel One SmartAPI, Upstox and Zerodha Kite (real time, your
own account) and Yahoo (no account, may be delayed). All implement the broker interface in base.py.

Choosing: the admin picks one on the System page ("provider.json" in the runtime state); "AUTO" takes the
first one that is set up (Dhan, FYERS, Angel One, Upstox, Kite), else Yahoo. Dhan comes first: it allows
1,000 stocks per quote call and 100,000 data calls a day, against FYERS' 50 symbols and 5,000 a day. A chosen provider whose keys are
missing or rejected falls back to Yahoo, and the reason is shown.

Keys: build() loads .env. Only the worker process (python -m india_terminal check/sync) calls it; the
dashboard process never imports credentials. It learns provider state from provider_status.json, which
the worker writes without any secret.
"""
from __future__ import annotations

import time
from typing import Dict, Optional, Tuple

from .base import Provider, ProviderError, split, ticker

NAMES = ("DHAN", "FYERS", "ANGEL", "UPSTOX", "KITE", "YAHOO")
CHOICES = ("AUTO",) + NAMES
LABELS = {"DHAN": "Dhan (Data API)", "FYERS": "FYERS", "ANGEL": "Angel One SmartAPI", "UPSTOX": "Upstox",
          "KITE": "Zerodha Kite (Kite CLI)", "YAHOO": "Yahoo (no account, may be delayed)"}


def choice() -> str:
    from .. import service
    c = str(service.read("provider.json", {}).get("choice", "AUTO")).upper()
    return c if c in CHOICES else "AUTO"


def set_choice(name: str, actor: str = "") -> Dict[str, object]:
    from .. import service
    name = str(name).upper()
    if name not in CHOICES:
        raise ValueError("Choose AUTO, DHAN, FYERS, ANGEL, UPSTOX, KITE or YAHOO")
    doc = {"choice": name, "by": actor, "at": time.time()}
    service.write("provider.json", doc)
    return doc


def _make(name: str) -> Provider:
    from . import core
    if core.ready():
        return core.make(name)
    if name == "DHAN":
        from .dhan import Dhan
        return Dhan()
    if name == "FYERS":
        from .fyers import FyersProvider
        return FyersProvider()
    if name == "ANGEL":
        from .angel import Angel
        return Angel()
    if name == "UPSTOX":
        from .upstox import Upstox
        return Upstox()
    if name == "KITE":
        from .kite import Kite
        return Kite()
    from .yahoo import Yahoo
    return Yahoo()


def yahoo() -> Provider:
    """Needs no key, so any process may use it."""
    return _make("YAHOO")


def build(name: Optional[str] = None) -> Tuple[Provider, Optional[str]]:
    """(provider, fallback reason or None). Worker process only: this loads the broker keys."""
    from ..env_loader import load_dotenv
    from ..market import ROOT
    load_dotenv(ROOT / ".env")
    want = (name or choice()).upper()
    order = ["DHAN", "FYERS", "ANGEL", "UPSTOX", "KITE"] if want == "AUTO" else [want]
    reasons = []
    for n in order:
        if n == "YAHOO":
            break
        try:
            return _make(n), None
        except ProviderError as exc:
            reasons.append(str(exc))
    return _make("YAHOO"), ("; ".join(reasons) or None)


def write_status(provider: Provider, fallback: Optional[str], error: Optional[str] = None) -> Dict[str, object]:
    """What the dashboard may know: provider name, real time or not, why it fell back. Never a key."""
    from .. import service
    doc = {"choice": choice(), "active": provider.name, "label": LABELS[provider.name], "realtime": provider.realtime,
           "fallback_reason": fallback, "error": error, "checked_at": time.time()}
    service.write("provider_status.json", doc)
    return doc
