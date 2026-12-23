"""NSE sessions, FYERS paper costs and point-in-time adjustments."""
import calendar
import json
import math
import os
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CONFIG = json.loads((ROOT / "config/india.json").read_text())
IST = timezone(timedelta(hours=5, minutes=30))
# INDIA_RUNTIME lets a second copy (e.g. a development preview) keep its own ledger and state.
RUNTIME = Path(os.environ["INDIA_RUNTIME"]).resolve() if os.environ.get("INDIA_RUNTIME") else ROOT / "work/runtime"
INTERVALS = {"1m": 1, "5m": 5, "15m": 15, "1h": 60, "1d": 1440, "1wk": 10080}
# Chart-only intervals (not archived, never used by the Lab): built live from quotes by chartfeed.py
CHART_ONLY = {"30s": 0.5}


def holiday_dates(payload, year):
    """Require a full NSE capital-market calendar, never infer holidays from weekdays."""
    rows = payload.get("CM") if isinstance(payload,dict) else None
    if not isinstance(rows,list) or not rows:
        raise ValueError("NSE cash calendar unavailable")
    dates = set()
    for row in rows:
        if not isinstance(row,dict):
            raise ValueError("Malformed NSE calendar")
        day = datetime.strptime(str(row.get("tradingDate")), "%d-%b-%Y").date()
        if day.year != year:
            raise ValueError("Wrong NSE calendar year")
        dates.add(day)
    anchors = {date(year,m,d) for m,d in ((1,26),(8,15),(10,2),(12,25))}
    if not anchors <= dates or len(dates)<10:
        raise ValueError("Incomplete NSE calendar")
    return sorted(d.isoformat() for d in dates if d.weekday()<5)


def apply_calendar(payload,year):
    dates = holiday_dates(payload,year)
    cfg = CONFIG["calendar"]
    # Keep the bundled holidays and manually confirmed special sessions.
    CONFIG["calendar"] = {**cfg,"years":sorted(set(cfg["years"])|{year}),
                          "holidays":sorted(set(cfg["holidays"])|set(dates))}
    return dates


for calendar_file in (RUNTIME/"india").glob("nse_calendar_????.json"):
    try:
        apply_calendar(json.loads(calendar_file.read_text(encoding="utf8")),int(calendar_file.stem[-4:]))
    except (OSError,ValueError):
        continue


def session(now, cas=None, config=None):
    if now.tzinfo is None:
        raise ValueError("A timezone-aware clock is required")
    cfg = config or CONFIG["calendar"]
    now = now.astimezone(IST)
    day = now.date().isoformat()
    status = "Closed"
    times = cfg["special"].get(day)
    if now.year not in cfg["years"]:
        status = "Calendar unavailable"
    elif times or (now.weekday() < 5 and day not in cfg["holidays"]):
        pre, start, end = times or cfg["regular"]
        # Until 4 December 2026 shares with a closing auction stopped at 15:15; without knowing which, the earlier time counts.
        # Since 7 December every share trades until 15:30, and the auction follows until 15:40.
        if cas is not False and cfg["cas_from"] <= day <= cfg["cas_to"]:
            end = min(end, cfg["cas_close"])
        minute = now.strftime("%H:%M")
        if pre <= minute < start:
            status = "Pre-open"
        elif start <= minute < end:
            status = "Open"
        return {"status": status, "date": day, "open": start, "close": end,
                "mis_entry": status == "Open" and minute < cfg["mis_cutoff"],
                "square_off": status == "Open" and minute >= cfg["mis_flat"]}
    elif day in cfg["holidays"]:
        status = "Holiday"
    return {"status": status, "date": day, "open": None, "close": None,
            "mis_entry": False, "square_off": False}


def next_session_event(now):
    now = now.astimezone(IST)
    for offset in range(16):
        day = now + timedelta(days=offset)
        info = session(day)
        if not info["open"]:
            continue
        for label,hm in (("Opens",info["open"]),("Closes",info["close"])):
            hour,minute = map(int,hm.split(":"))
            at = day.replace(hour=hour,minute=minute,second=0,microsecond=0)
            if at>now:
                return {"label":label,"at":at.timestamp()}
    return None


def charges_inr(segment, side, price, qty, broker_profile=None, *, dp_due=True):
    cfg = broker_profile or CONFIG["fees"]
    if segment not in ("CNC", "MIS") or side not in ("BUY", "SELL"):
        raise ValueError("Choose CNC or MIS and BUY or SELL")
    if type(qty) is not int or qty < 1 or not math.isfinite(price) or price <= 0:
        raise ValueError("A positive price and whole-share quantity are required")
    def number(value):
        return Decimal(str(value))
    value = number(price) * qty
    rates = cfg[segment]
    parts = {"brokerage": min(number(cfg["brokerage_cap"]), value * number(rates["brokerage"])),
             "stt": value * number(rates["stt_" + side.lower()]),
             "exchange": value * number(cfg["exchange"]), "sebi": value * number(cfg["sebi"]),
             "ipft": value * number(cfg["ipft"]),
             "stamp": value * number(rates["stamp"]) if side == "BUY" else Decimal(0),
             "dp": number(cfg["dp"]) if dp_due and side == "SELL" and segment == "CNC" else Decimal(0)}
    taxable = ("brokerage", "exchange", "sebi", "ipft", "dp")
    parts["gst"] = sum(parts[k] for k in taxable) * number(cfg["gst"])
    # Per-fill estimates. A broker may aggregate and round statutory levies on a contract note.
    total = sum(parts.values())
    parts["total"] = total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return {k: float(v) for k, v in parts.items()}


def annual_tax(trades):
    """Estimate before cess/surcharge. Intraday business income needs personal tax inputs."""
    years = {}
    for t in trades:
        opened, closed = (date.fromisoformat(t[k][:10]) for k in ("opened", "closed"))
        year = closed.year - int(closed.month < 4)
        buckets = years.setdefault(year, {"short": 0., "long": 0., "business": 0.})
        anniversary = opened.replace(year=opened.year + 1, day=min(opened.day, calendar.monthrange(opened.year+1, opened.month)[1]))
        key = "business" if t["product"] == "MIS" else "long" if closed > anniversary else "short"
        buckets[key] += t["net"]
    cfg = CONFIG["tax"]
    for buckets in years.values():
        buckets["estimate"] = max(0, buckets["short"]) * cfg["stcg"] + max(0, buckets["long"]-cfg["ltcg_exemption"]) * cfg["ltcg"]
    return years


def effective_actions(bars, actions):
    """Splits/bonuses that `bars` still need, decided from the data itself: broker and Yahoo history usually arrive
    already split-adjusted (FYERS does: no jump at the ex-date), raw exchange prices do not. For each event the
    jump from the last close before the ex-date to the first open on/after it is compared with the ratio:
      jump ~ ratio -> raw series, apply it;  jump ~ 1 -> already adjusted, skip it;  otherwise ambiguous.
    Returns (events to apply, ambiguous event dates). Dividends pass through (flag only)."""
    days = [datetime.fromtimestamp(b["t"], IST).date().isoformat() for b in bars]
    keep, ambiguous = [], []
    for a in actions:
        if a["kind"] not in ("split", "bonus"):
            keep.append(a)
            continue
        before = [i for i, d in enumerate(days) if d < a["date"]]
        after = [i for i, d in enumerate(days) if d >= a["date"]]
        if not before or not after:
            continue                       # all bars on one side of the ex-date: they share one price basis
        jump = bars[before[-1]]["c"] / bars[after[0]]["o"]
        to_ratio, to_one = abs(math.log(jump / a["ratio"])), abs(math.log(jump))
        if to_ratio < .1 and to_ratio < to_one:
            keep.append(a)                 # raw prices: back-adjust
        elif to_one < .1 and to_one < to_ratio:
            continue                       # already adjusted by the data provider
        else:
            ambiguous.append(a["date"])
    return keep, ambiguous


def adjusted_bars(bars, actions, as_of):
    """Back-adjust prices and volumes for known splits/bonuses, keeping raw records immutable."""
    events = sorted((a for a in actions if a["date"] <= as_of), key=lambda a: a["date"])
    out = []
    for bar in bars:
        day = datetime.fromtimestamp(bar["t"], IST).date().isoformat()
        if day > as_of:
            continue
        ratio = math.prod(a["ratio"] for a in events if a["kind"] in ("split", "bonus") and day < a["date"])
        if not math.isfinite(ratio) or ratio <= 0:
            raise ValueError("Invalid corporate-action ratio")
        out.append({**bar, **{k: bar[k] / ratio for k in ("o","h","l","c")}, "v": bar["v"] * ratio,
                    "dividend_ex": any(a["kind"] == "dividend" and day == a["date"] for a in events)})
    return out
