"""FYERS: free real-time data for FYERS account holders. Wraps the existing read-only gateway
(india_terminal/broker.py), which already implements quotes, depth, history and market status."""
from __future__ import annotations

from .base import Provider, ProviderError


class FyersProvider(Provider):
    name = "FYERS"
    source = "FYERS"
    realtime = True

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        from ..broker import Fyers
        from ..fyers_history import FyersHistoryProvider
        if not FyersHistoryProvider.credentials_configured():
            raise ProviderError("FYERS keys missing in .env")
        self.gw = Fyers()

    def quotes(self, tickers):
        return self.gw.quotes(list(tickers))

    def history(self, symbol, tf, days, fresh=False):
        return self.gw.history(symbol, tf, days, fresh=fresh)

    def depth(self, tick):
        return self.gw.depth(tick)

    def halted(self):
        return self.gw.halted()

    def status(self):
        return {**self.gw.status(), "realtime": True, "provider": self.name}

    def call(self, path, query=None):
        return self.gw.call(path, query)
