"""CNC holding rule (AVYAKTA_CNC_HOLD_AND_TARGET_DESIGN.md, "Broker mechanics and the chosen holding policy"):
**no sale of shares bought on this NSE trading date.** Paper only; one eligibility function for every CNC sell path.

Why: Zerodha treats an ordinary same-day CNC buy-and-sell as intraday, and a sale before the shares are in the demat
is a BTST sale with short-delivery risk. Six of Avyakta's ten closed CNC trades (25 Nov and 1 Dec 2026) were bought
and sold on the same day, five of them protective stops.

Lots. Every CNC buy FILL (partial fills included) is a lot: immutable fill id, quantity, execution time and the NSE
trading date of that fill from the exchange calendar (a special session such as Muhurat belongs to its own trading
date). Midnight, 24 elapsed hours or a product relabel never release a lot; a later NSE trading date does.

Release policies (config/india.json cnc.release):
  next_session (default)  a lot is sellable from the next NSE trading date (a T1 / BTST sale: Zerodha allows it for
                          ordinary EQ stocks; the paper rule records the short-delivery risk, it does not hide it).
                          Matches the design's example: buy 100 Friday, 40 Monday -> on Monday at most Friday's 100.
  settled                 a lot is sellable only after its T+1 settlement day (pay-out), i.e. from the second trading
                          date; a settlement holiday (cnc.settlement_holidays) moves the pay-out to the next working day.
Stocks that need delivery before sale (trade-to-trade series, BTST-blocked lists) always use `settled`.

Sellable quantity = eligible lots' remaining shares, oldest first (FIFO); a same-day top-up stays locked even when
older shares of the stock are eligible. MIS and shorts are untouched (their own product rules).
"""
from __future__ import annotations

from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Dict, Iterable, List, Optional

from .market import CONFIG, IST, session

DEFAULTS = {"lock": True, "release": "next_session", "settlement_holidays": [], "delivery_required": []}
LOCK_REASON = "PURCHASE_DAY_LOCK"
SETTLEMENT_REASON = "AWAITING_SETTLEMENT"


def settings() -> Dict[str, Any]:
    cfg = {**DEFAULTS, **(CONFIG.get("cnc") or {})}
    if cfg.get("release") not in ("next_session", "settled"):
        cfg["release"] = "next_session"
    return cfg


# ------------------------------------------------------------------------------------------- calendar
def _day(x) -> date:
    if isinstance(x, datetime):
        return x.astimezone(IST).date()
    if isinstance(x, date):
        return x
    return datetime.fromisoformat(str(x)).astimezone(IST).date() if "T" in str(x) else date.fromisoformat(str(x)[:10])


def is_trading_date(d) -> bool:
    d = _day(d)
    info = session(datetime.combine(d, dtime(12, 0), IST))
    return bool(info.get("open"))


def trading_date(at) -> date:
    """The NSE trading date of a fill: its IST calendar date (sessions never cross midnight; a special session keeps
    its own date)."""
    return _day(at)


def next_trading_date(d, limit: int = 30) -> Optional[date]:
    d = _day(d)
    for i in range(1, limit + 1):
        nd = d + timedelta(days=i)
        if is_trading_date(nd):
            return nd
    return None


def settlement_date(d, holidays: Iterable[str] = ()) -> Optional[date]:
    """T+1 pay-out: the next trading date that is not a settlement holiday."""
    hol = {str(h) for h in holidays}
    nd = next_trading_date(d)
    while nd is not None and nd.isoformat() in hol:
        nd = next_trading_date(nd)
    return nd


def release_date(trade_day, symbol: str = "", cfg: Optional[dict] = None) -> Optional[date]:
    """First NSE trading date on which a lot bought on trade_day may be sold."""
    cfg = cfg or settings()
    policy = "settled" if symbol in set(cfg.get("delivery_required") or []) else cfg["release"]
    if policy == "next_session":
        return next_trading_date(trade_day)
    paid = settlement_date(trade_day, cfg.get("settlement_holidays") or [])
    return next_trading_date(paid) if paid else None


# ------------------------------------------------------------------------------------------- lots
def new_lot(fill_id: str, qty: int, at: datetime, product: str = "CNC") -> Dict[str, Any]:
    return {"lot_id": fill_id, "qty": int(qty), "left": int(qty), "acquired_at": at.isoformat(), "product": product,
            "trade_date": trading_date(at).isoformat()}


def lots_of(p: Dict[str, Any]) -> List[Dict[str, Any]]:
    """The position's lots; a position opened before lots existed is reconstructed from its entry (one lot, flagged
    reconstructed) so the lock still applies to it."""
    lots = p.get("lots")
    if lots:
        return lots
    opened = p.get("opened")
    if not opened:
        return [{"lot_id": f"{p.get('position_id') or p.get('symbol')}-L?", "qty": int(p.get("qty") or 0),
                 "left": int(p.get("qty") or 0), "acquired_at": None, "trade_date": None, "reconstructed": True,
                 "review": "unknown acquisition date: treated as locked until reconciled"}]
    at = datetime.fromisoformat(opened)
    lot = new_lot(f"{p.get('order_id') or p.get('position_id') or p.get('symbol')}-1", int(p.get("qty") or 0), at)
    lot["reconstructed"] = True
    return [lot]


def applies(p: Dict[str, Any], cfg: Optional[dict] = None) -> bool:
    cfg = cfg or settings()
    return bool(cfg.get("lock")) and p.get("product") == "CNC" and (p.get("direction") or "LONG") == "LONG"


def sellable(p: Dict[str, Any], now: datetime, cfg: Optional[dict] = None) -> Dict[str, Any]:
    """{sellable, locked, release_date (earliest locked lot), reason, lots[...eligible]} at `now`."""
    cfg = cfg or settings()
    qty = int(p.get("qty") or 0)
    if not applies(p, cfg):
        return {"sellable": qty, "locked": 0, "release_date": None, "reason": None, "lots": []}
    today = trading_date(now)
    out, can, locked, first = [], 0, 0, None
    for lot in sorted(lots_of(p), key=lambda l: (l.get("acquired_at") or "", l.get("lot_id") or "")):
        left = int(lot.get("left", lot.get("qty", 0)) or 0)
        if left <= 0:
            continue
        rel = release_date(lot["trade_date"], p.get("symbol", ""), cfg) if lot.get("trade_date") else None
        ok = rel is not None and today >= rel
        out.append({**lot, "release_date": rel.isoformat() if rel else None, "eligible": ok})
        if ok:
            can += left
        else:
            locked += left
            if rel is not None and (first is None or rel < first):
                first = rel
    can = min(can, qty)
    reason = None
    if locked and not can:
        same_day = any(l.get("trade_date") == today.isoformat() for l in out if not l["eligible"])
        reason = LOCK_REASON if same_day else SETTLEMENT_REASON
    return {"sellable": can, "locked": max(0, qty - can), "release_date": first.isoformat() if first else None,
            "reason": reason, "lots": out}


def consume(p: Dict[str, Any], qty: int, now: datetime, cfg: Optional[dict] = None) -> List[Dict[str, Any]]:
    """Take `qty` sold shares off the eligible lots, oldest first. Returns [(lot_id, qty)] for the audit trail.
    Never takes from a locked lot: the caller has already capped the sale at sellable()."""
    if not applies(p, cfg):
        return []
    lots = [dict(l) for l in lots_of(p)]
    elig = {l["lot_id"] for l in sellable({**p, "lots": lots}, now, cfg)["lots"] if l["eligible"]}
    taken, left = [], int(qty)
    for lot in sorted(lots, key=lambda l: (l.get("acquired_at") or "", l.get("lot_id") or "")):
        if left <= 0:
            break
        if lot["lot_id"] not in elig:
            continue
        take = min(left, int(lot.get("left", lot.get("qty", 0)) or 0))
        if take <= 0:
            continue
        lot["left"] = int(lot.get("left", lot.get("qty"))) - take
        left -= take
        taken.append({"lot_id": lot["lot_id"], "qty": take})
    if left > 0:
        raise ValueError(f"CNC sale of {qty} exceeds the eligible lots by {left}")
    p["lots"] = lots
    return taken


def lock_text(st: Dict[str, Any]) -> str:
    if not st.get("locked"):
        return ""
    when = st.get("release_date")
    if not when:
        return (f"{st['locked']} CNC share{'s' if st['locked'] != 1 else ''} locked: the next NSE trading date is not in "
                "the calendar yet (add next year's NSE holidays to config/india.json calendar)")
    pretty = datetime.fromisoformat(when).strftime("%d %b %Y") if when else "a later trading date"
    why = "bought on this NSE trading date" if st.get("reason") == LOCK_REASON else "awaiting delivery"
    return f"{st['locked']} CNC share{'s' if st['locked'] != 1 else ''} {why}: sellable from {pretty}"
