"""Two separately funded paper books (owner, 8 Dec 2026): one for intraday trades, about Rs 2 lakh with
leverage, and one for long-term CNC holdings, about Rs 10 lakh.

INTRADAY   MIS, long and short, flat by the square-off. Rs 2,00,000. Uses each stock's Zerodha MIS leverage (up to
           5x, while Leverage is ON): only the margin is blocked, so the book can carry up to `max_exposure` x its
           value in shares (4x: Rs 8 lakh on Rs 2 lakh, a fifth of the 5x buying power kept as a cushion for
           mark-to-market swings). Leverage enlarges the shares held, never the loss allowed: each trade still risks
           at most `risk_fraction` of the book at its stop.
DELIVERY   CNC, long only, held across sessions. Rs 10,00,000, cash only (no leverage), at most `max_exposure` of it
           invested (95 %: a reserve for charges), spread over at most `open_cap` stocks of at most `position_cap`
           each, built up at most `daily_cap` new holdings a day.

Each book has its own cash, value (NAV), risk budget per trade, caps, stop guard and loss limits: one book's losses
never size or pause the other. A book that loses `loss_limit` of its opening value in a day takes no new entries for
the rest of that day; one `drawdown_limit` below its peak takes none until its peak is re-based (`peak_from`, an
owner's decision after a review). Open positions are always managed (stops, targets, square-off) either way. The
fleet-wide halt latch (risk.loss_limit / drawdown_limit on the total) stays as the last line, set wider than both.

The books start at `since` with fresh capital. Trades closed before it ("before the books": one Rs 10 lakh pot,
25 Nov - 8 Dec 2026) stay on record and on the P&L page, but count in neither book. Positions still open at the
start move into their book at their entry prices. A position's book is its product: MIS intraday, CNC delivery.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Dict, Iterable, Optional

from .market import CONFIG, IST

ORDER = ("intraday", "delivery")
PRODUCTS = {"intraday": "MIS", "delivery": "CNC"}
DEFAULTS: Dict[str, Any] = {
    "enabled": False,
    "since": None,
    "intraday": {"label": "Intraday", "capital": 200000.0, "leverage": True, "risk_fraction": 0.005,
                 "position_cap": 1.0, "max_exposure": 4.0, "open_cap": 6, "sector_cap": 2, "daily_cap": 12,
                 "loss_limit": 0.025, "drawdown_limit": 0.10, "peak_from": None},
    "delivery": {"label": "Long-term (CNC)", "capital": 1000000.0, "leverage": False, "risk_fraction": 0.005,
                 "position_cap": 0.10, "max_exposure": 0.95, "open_cap": 12, "sector_cap": 3, "daily_cap": 4,
                 "loss_limit": 0.03, "drawdown_limit": 0.15, "peak_from": None},
}


def settings() -> Dict[str, Any]:
    cfg = CONFIG.get("books") or {}
    out = {**DEFAULTS, **{k: v for k, v in cfg.items() if k not in ORDER}}
    for name in ORDER:
        out[name] = {**DEFAULTS[name], **(cfg.get(name) or {})}
    return out


def since(cfg: Optional[Dict[str, Any]] = None) -> Optional[datetime]:
    raw = (cfg or settings()).get("since")
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(str(raw))
    except ValueError:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=IST)


def active(now: Optional[datetime] = None) -> bool:
    """True once the books have started: switched on and `since` reached (now: the caller's clock, else the wall)."""
    cfg = settings()
    start = since(cfg)
    if not cfg.get("enabled") or start is None:
        return False
    return (now or datetime.now(IST)) >= start


def book_of(item: Any) -> str:
    """The book of a position, trade, fill or product: MIS is intraday, everything else (CNC) delivery."""
    product = item if isinstance(item, str) else (item or {}).get("product")
    return "intraday" if product == "MIS" else "delivery"


def limits(name: str) -> Dict[str, Any]:
    """The fleet's risk settings with this book's own figures on top."""
    return {**CONFIG["risk"], **settings()[name]}


def total_capital() -> float:
    cfg = settings()
    return float(sum(float(cfg[n]["capital"]) for n in ORDER))


def counts(trade: Dict[str, Any], start: Optional[datetime]) -> bool:
    """Does a closed trade count in the books (closed at or after the start)? Before it: the old single pot."""
    if start is None:
        return True
    try:
        closed = datetime.fromisoformat(str(trade.get("closed")))
    except (TypeError, ValueError):
        return False
    return (closed if closed.tzinfo else closed.replace(tzinfo=IST)) >= start


def of(items: Iterable[Dict[str, Any]], name: str):
    return [x for x in items if book_of(x) == name]
