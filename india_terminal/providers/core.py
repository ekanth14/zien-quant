"""Providers whose network calls are made by the Rust core (rust/src/brokers/).

Each class is its Python provider with the calls replaced. Python still resolves instruments, keeps the candle archive, reloads
`.env`, and makes the call itself when the core fails. A broker's refusal is an answer: it is raised as the exception that the
Python version raises, and the call is not repeated.

Windows only: Rust uses the HTTPS client that is part of Windows, and elsewhere the core runs in a helper process that would hold
up the ledger during a slow call.
"""
from __future__ import annotations

import itertools
import sys
from typing import Any, Callable, Dict, List

from .. import fyers_budget, rustcore
from ..broker import Fyers
from ..fyers_history import (FyersHistoryAuthError, FyersHistoryError, FyersHistoryNotConfigured, FyersHistoryProvider,
                             FyersHistoryRateLimitError)
from .angel import Angel
from .base import Provider, ProviderError, split
from .dhan import Dhan
from .fyers import FyersProvider
from .kite import Kite
from .kite_mcp import KiteMcp
from .upstox import Upstox
from .yahoo import Yahoo, yahoo_symbol

ERRORS = {"gateway": ValueError, "budget": fyers_budget.BudgetExhausted, "not_configured": FyersHistoryNotConfigured,
          "history": FyersHistoryError, "history_auth": FyersHistoryAuthError, "history_limit": FyersHistoryRateLimitError}
OPTIONS: Dict[str, Any] = {}                                   # tests let pauses pass at once: {"waiting": 0}
_connections = itertools.count(1)


def ready() -> bool:
    return sys.platform == "win32" and rustcore.direct()


def ask(provider: str, op: str, python: Callable[[], Any], **fields: Any) -> Any:
    reply = rustcore.run("broker", lambda: {"value": python()}, provider=provider, op=op, **fields, **OPTIONS)
    if "failed" in reply:
        error = ERRORS.get(reply["kind"], ProviderError)(reply["failed"])
        error.kind = reply["kind"]
        raise error
    return reply["value"]


class _Core:
    """Quotes, depth and history for the providers that share base.Provider."""

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._connection = next(_connections)

    def _instrument(self, kind: str, symbol: str) -> str:
        """The broker's own name for an instrument; ProviderError if it has none."""
        raise NotImplementedError

    def _ask(self, op: str, python: Callable[[], Any], **fields: Any) -> Any:
        return ask(self.name, op, python, connection=self._connection, **fields)

    def _instruments(self, tickers) -> List[list]:
        out = []
        for t in tickers:
            try:
                out.append([t, self._instrument(*split(t))])
            except ProviderError:
                out.append([t, None])
        return out

    def quotes(self, tickers):
        tickers, python = list(dict.fromkeys(tickers)), super().quotes
        return self._ask("quotes", lambda: python(tickers), instruments=self._instruments(tickers))

    def _history(self, kind, symbol, tf, start, end):
        python = super()._history
        return self._ask("history", lambda: python(kind, symbol, tf, start, end), instrument=self._instrument(kind, symbol),
                         tf=tf, start=start.timestamp(), end=end.timestamp())


class _Depth(_Core):
    def depth(self, tick):
        python = super().depth
        try:
            instrument = self._instrument(*split(tick))
        except ProviderError:
            return python(tick)                                # the provider's own message, without a call
        return self._ask("depth", lambda: python(tick), instrument=instrument)

    def status(self):
        return self._ask("status", super().status)


class CoreDhan(_Depth, Dhan):
    def _instrument(self, kind, symbol):
        return "{}|{}".format(*self.security(kind, symbol))

    def _ask(self, op, python, **fields):
        return super()._ask(op, python, db=str(self.db_path), **fields)

    def ohlc_rows(self, tickers):
        tickers, python = list(dict.fromkeys(tickers)), super().ohlc_rows
        return self._ask("ohlc_rows", lambda: python(tickers), instruments=self._instruments(tickers))


class CoreAngel(_Depth, Angel):
    def _instrument(self, kind, symbol):
        return self.token(kind, symbol)


class CoreUpstox(_Depth, Upstox):
    def _instrument(self, kind, symbol):
        return self.key(kind, symbol)

    def halted(self):
        try:
            return self._ask("halted", super().halted)
        except ProviderError:
            return Provider.halted(self)


class CoreYahoo(_Core, Yahoo):
    def _instrument(self, kind, symbol):
        return yahoo_symbol(kind, symbol)


def _budget() -> Dict[str, Any]:
    """The limits as this process has set them (the chart feed lowers its share)."""
    b = fyers_budget
    return {"path": str(b.PATH), "per_second": b.PER_SECOND, "per_minute": b.PER_MINUTE, "per_day": b.PER_DAY,
            "spacing": b.SPACING, "min_cap": b.MIN_CAP, "cooldown": b.COOLDOWN, "share": b.SHARE, "reserve": b.DAY_RESERVE}


class _FyersHistory(FyersHistoryProvider):
    def _fetch(self, symbol, resolution, start, end):
        python = super()._fetch
        return ask("FYERS", "candles", lambda: python(symbol, resolution, start, end), budget=_budget(), symbol=symbol,
                   resolution=resolution, start=start, end=end)


class CoreGateway(Fyers):
    def __init__(self):
        super().__init__()
        self.provider = _FyersHistory()

    def _ask(self, op, python, **fields):
        try:
            return ask("FYERS", op, python, budget=_budget(), **fields)
        except ProviderError as exc:
            if getattr(exc, "kind", "") != "auth" or not self.reload_token():  # an expired token: once more with a renewed one from .env
                raise ValueError(str(exc)) from None
        return ask("FYERS", op, python, budget=_budget(), **fields)

    def call(self, path, query=None):
        python = super().call
        return self._ask("call", lambda: python(path, query), path=path, query=query or {})

    def quotes(self, tickers):
        python = super().quotes
        return self._ask("quotes", lambda: python(tickers), instruments=[[t, t] for t in tickers])

    def depth(self, symbol):
        python = super().depth
        return self._ask("depth", lambda: python(symbol), symbol=symbol)

    def halted(self):
        return self._ask("halted", super().halted)

    def status(self):
        return self._ask("status", super().status)


class CoreFyers(FyersProvider):
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.gw = CoreGateway()


_CLASSES = {"DHAN": CoreDhan, "FYERS": CoreFyers, "ANGEL": CoreAngel, "UPSTOX": CoreUpstox, "YAHOO": CoreYahoo,
            "KITE": Kite,                                     # its network calls are made by the Kite CLI, itself in Rust
            "KITE_MCP": KiteMcp}


def make(name: str) -> Provider:
    return _CLASSES[name]()
