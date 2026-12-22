"""Paper / research isolation (audit PAPER-01).

The paper fleet, the historical replay and the shadow evaluations only ever READ market data: they reach the broker
through DataOnly, which exposes quotes, depth, history, market status and instrument lists and refuses everything
else. A replay or shadow run also refuses to start when it is handed anything that can place orders
(assert_paper_only). The real-money mirror (live_trading.LiveMirror) is a separate, owner-armed component with its
own order client; it is never given to a replay, and nothing here can reach it.
"""
from __future__ import annotations

DATA_METHODS = frozenset({"quotes", "depth", "history", "halted", "instruments", "status", "name", "realtime", "entry_ok", "data_health",
                          "label", "archive", "source"})
# Anything that looks like an order, account or position capability. A paper/replay runner refuses to start with one.
ORDER_CAPABILITIES = frozenset({"place_order", "place_orders", "modify_order", "cancel_order", "cancel_orders",
                                "exit_positions", "convert_position", "orders", "order_book", "trade_book", "positions_book",
                                "funds", "holdings", "basket_orders", "gtt", "submit", "send_order", "flatten", "arm"})


class PaperIsolationError(RuntimeError):
    """A paper or replay run was given an order, account or live-trading capability."""


class DataOnly:
    """A read-only view of a market-data provider. Order-like attributes raise PaperIsolationError."""

    def __init__(self, provider):
        object.__setattr__(self, "_provider", provider)

    def __getattr__(self, name):
        if name in ORDER_CAPABILITIES or name not in DATA_METHODS:
            raise PaperIsolationError(f"Paper execution has no '{name}': only market data ({', '.join(sorted(DATA_METHODS))})")
        return getattr(self._provider, name)

    def __setattr__(self, name, value):
        raise PaperIsolationError("The paper market-data view is read-only")

    @property
    def unwrapped_name(self):
        return getattr(self._provider, "name", type(self._provider).__name__)


def data_only(provider):
    return provider if isinstance(provider, DataOnly) else DataOnly(provider)


def capabilities(obj) -> set:
    """The order-like capabilities an object exposes (public attributes only)."""
    if isinstance(obj, DataOnly):
        return set()
    return {name for name in ORDER_CAPABILITIES if callable(getattr(obj, name, None))}


def assert_paper_only(*components, mirror=None, live_settings=None):
    """Refuse a replay/shadow start when any component can route orders or a live mirror is attached or armed."""
    found = set()
    for c in components:
        found |= capabilities(c)
    if found:
        raise PaperIsolationError("Refusing to start a paper/replay run with order capabilities: " + ", ".join(sorted(found)))
    if mirror is not None:
        raise PaperIsolationError("Refusing to start a paper/replay run with a live mirror attached")
    if (live_settings or {}).get("armed"):
        raise PaperIsolationError("Refusing to start a paper/replay run while real trading is armed")
