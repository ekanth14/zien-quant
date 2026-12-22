"""Reverse view of the intraday book (owner, 15 Dec 2026): a switch that shows the same trades with their
direction reversed. The algorithms and the trades themselves stay as they are.

REVERSE · same fills, before charges: the exact mirror of the book as traded (the owner's display review of 17 Dec
2026, its Option 1, applied 18 Dec 2026). It is worked out from the SAME book of the very report the page gets, so both
views share one snapshot and one timestamp; the ledger is not read again.
  * Every fill keeps its stock, moment, price and quantity (partial fills and the current mark included); only the
    direction (LONG <-> SHORT) and the sides (BUY <-> SELL) change. An open position keeps only its open quantity.
  * P&L before charges is SAME's with the sign changed: REVERSE gross = -1 x SAME gross, since the start (realised and
    open) and today. Its return is over SAME's own denominators: today over SAME's opening value, since the start over
    the starting capital. The figures are SAME's full-precision totals; the page rounds each one once.
  * Charges, the result after charges, the book value, cash, margin, leverage, the limits, the win rate, the stops,
    targets and exit reasons and the value curve stay as recorded: the paper account as traded. A charge is never
    mirrored into income.
A missing or invalid SAME figure stays missing (the page shows it as unavailable), and a return needs a positive base.

Until 18 Dec 2026 this view repriced every fill on the other side of its recorded bid/ask, charged it again and rebuilt
its own value curve. At 14:00 on 17 Dec that showed +1.72 % on its own opening of 2,00,047.54, while SAME showed
-2.31 % on 1,89,657.24: Rs 937.32 of spread, slippage and rounding separated the two views, so they were not mirrors.

Delivery (CNC) is never reversed. The fleet, its decisions, its limits and the ledger are unchanged: the fleet trades
the same direction. Not the same as flip_mode (config flip_mode, 8 Dec 2026), which makes the fleet itself trade the
mirror from START ALL.
"""
from __future__ import annotations

import math
from typing import Optional

from . import directions
from .directions import LONG, SHORT, SIDES

BOOK = "intraday"
LABEL = "REVERSE · same fills, before charges"
OTHER = {LONG: SHORT, SHORT: LONG}
# What a mirrored open position keeps from the position as traded: what it is, its fill (price, quantity, moment) and
# mark, and the paper account's own orders and margin (shown as traded). Its figures after charges are left out.
KEEP = ("symbol", "position_id", "book", "product", "qty", "initial_qty", "entry", "mark", "opened", "status", "stop",
        "target", "margin", "leverage", "exposure")


def amount(x) -> Optional[float]:
    """A finite figure, or None for a missing or invalid one."""
    if isinstance(x, bool):
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def mirror(x) -> Optional[float]:
    """-1 x a SAME figure: exactly the same magnitude, never a negative zero. None when the figure is missing."""
    v = amount(x)
    return None if v is None else 0.0 - v


def ratio(x, base) -> Optional[float]:
    """x / base as a fraction, or None when either is missing or the base is not positive (no opening value, no %)."""
    a, b = amount(x), amount(base)
    return a / b if a is not None and b is not None and b > 0 else None


def position(p: dict) -> dict:
    """An open intraday position the other way round at the same fill: the same stock, open quantity, entry price,
    moment and mark; LONG <-> SHORT and BUY <-> SELL; its P&L before charges with the sign changed. Its stop, target,
    margin and leverage are those of the position as traded."""
    was = directions.direction_of(p)
    new = OTHER[was]
    out = {k: p[k] for k in KEEP if k in p}
    out.update(direction=new, entry_side=SIDES[new]["entry"], exit_side=SIDES[new]["exit"],
               gross_unrealised=mirror(p.get("gross_unrealised")),
               same={"direction": was, "gross_unrealised": p.get("gross_unrealised")})
    return out


def book(view: dict) -> dict:
    """The REVERSE figures of the intraday book as traded (Ledger.book_view's dict): its P&L before charges mirrored,
    with its returns over SAME's own opening value and starting capital, and its open positions the other way round."""
    capital, opening = amount(view.get("capital")), amount(view.get("opening"))
    since, today = mirror(view.get("net_before_charges")), mirror(view.get("today_before_charges"))
    return {"reverse": True, "label": LABEL, "capital": capital, "opening": opening,
            "net_before_charges": since, "net_before_charges_pct": ratio(since, capital),
            "today_before_charges": today, "today_before_charges_pct": ratio(today, opening),
            "gross": mirror(view.get("gross")), "gross_unrealised": mirror(view.get("gross_unrealised")),
            "positions": [position(p) for p in view.get("positions") or []],
            "same": {k: view.get(k) for k in ("net_before_charges", "today_before_charges", "gross", "gross_unrealised")}}


def attach(report: dict, path=None) -> dict:
    """Add the REVERSE view of the intraday book to a P&L report (Ledger.report()) as books.intraday.reverse, worked out
    from that report's own SAME book. `path` (the ledger) is no longer read. A failure leaves the report as it was, with
    the reason in place of the view."""
    B = report.get("books") or {}
    view = B.get(BOOK)
    if not view or not B.get("active"):
        return report
    try:
        view["reverse"] = book(view)
    except Exception as exc:                      # the page then says why the reverse view is missing
        view["reverse"] = {"error": f"{type(exc).__name__}: {exc}"[:200]}
    return report
