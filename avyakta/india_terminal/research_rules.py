"""Research-backed candidates added after the Nov 2026 literature review (docs/INDIA_ALGOS_RESEARCH.md, section 8).

Every rule here is a Lab candidate like any other: it must pass the same gate (≥100 OOS trades, DSR p < 0.05,
PBO < 0.3, positive expectancy after Indian charges, broker-verified bars) before the paper fleet may use it.
Positions are decided at a bar's close from that bar and earlier ones only (calendar/clock rules use dates that are
published in advance), so `positions(bars[:k]) == positions(bars)[:k]`.

Daily
  fip_mom      Frog-in-the-pan momentum (Da, Gurun & Warachka, RFS 2014): 12-1 momentum that built up through many
               small up-days ("continuous information") rather than a few jumps; investors under-react to it.
               ID = sign(PRET) x (%down days - %up days) over months t-12..t-1. Long when PRET > 10 % and ID <= -0.08.
  rm_mom       Risk-managed momentum (Barroso & Santa-Clara 2015; India: Singh & Walia 2022): 12-1 momentum above the
               200-day average, but only while the stock's 21-day volatility is below its own 1-year 80th
               percentile; steps aside when volatility spikes (where momentum crashes cluster).
  st_reversal  Short-term reversal in an up-trend (Jegadeesh 1990; India: mixed evidence, Dhankar & Maheshwari):
               a 5-session drop below -2 standard deviations of 5-session returns while above the 200-day average.
  pre_holiday  Pre-holiday effect (Indian index holiday effects persistent, 2025): in the market for the last session
               before an NSE trading holiday. Holidays: config/india.json plus weekdays the NIFTY archive skipped
               (NSE publishes its holiday calendar in advance, so the dates are known beforehand).
Intraday (15m, MIS)
  intraday_mom First-hour momentum (Gao, Han, Li & Zhou, JFE 2018; Da et al. 1974-2020 across markets): if the first
               hour (previous close -> 10:15) is up at least 0.3 % and the stock is still above its open at 14:00,
               hold from 14:00 until the MIS square-off. Untested on NSE in the literature: the Lab decides.
"""
import math
from datetime import date, datetime, timedelta
from typing import Dict, List, Optional, Sequence

import numpy as np

from .india_rules import _hold
from .indicators import sma
from .market import CONFIG, IST

NAMES = {"fip_mom": "Frog-in-the-pan momentum", "rm_mom": "Risk-managed momentum", "st_reversal": "Short-term reversal (up-trend)",
         "pre_holiday": "Pre-holiday session", "intraday_mom": "First-hour intraday momentum",
         "pead": "Post-earnings drift (point-in-time results)"}


def _d(t) -> date:
    return datetime.fromtimestamp(t, IST).date()


def _rets(close):
    return [close[i] / close[i - 1] - 1 if i and close[i - 1] > 0 else 0.0 for i in range(len(close))]


def info_discreteness(close: Sequence[float], i: int, look: int = 252, skip: int = 21) -> Optional[float]:
    """Da et al.'s ID over months t-12..t-1: sign(PRET) * (%negative days - %positive days)."""
    if i < look:
        return None
    window = [close[j] / close[j - 1] - 1 for j in range(i - look + 1, i - skip + 1)]
    pret = close[i - skip] / close[i - look] - 1
    pos = sum(r > 0 for r in window) / len(window)
    neg = sum(r < 0 for r in window) / len(window)
    return (1 if pret > 0 else -1 if pret < 0 else 0) * (neg - pos)


def fip_momentum(close: Sequence[float]) -> List[int]:
    n = len(close)
    pret = [close[i - 21] / close[i - 252] - 1 if i >= 252 else None for i in range(n)]
    ids = [info_discreteness(close, i) for i in range(n)]
    return _hold(n, lambda i: pret[i] is not None and pret[i] > .10 and ids[i] is not None and ids[i] <= -.08,
                 lambda i, h: pret[i] is None or pret[i] < 0 or (ids[i] is not None and ids[i] > 0) or h >= 63)


def realized_vol(close: Sequence[float], n: int = 21) -> List[Optional[float]]:
    r = _rets(close)
    return [float(np.std(r[i - n + 1:i + 1], ddof=1)) if i >= n else None for i in range(len(close))]


def risk_managed_momentum(close: Sequence[float]) -> List[int]:
    n = len(close)
    s200 = sma(close, 200)
    vol = realized_vol(close)
    pret = [close[i - 21] / close[i - 252] - 1 if i >= 252 else None for i in range(n)]

    def pct(i, q):
        past = [v for v in vol[max(0, i - 251):i + 1] if v is not None]
        return float(np.quantile(past, q)) if len(past) >= 120 else None

    def calm(i, q):
        p = pct(i, q)
        return p is not None and vol[i] is not None and vol[i] <= p
    return _hold(n, lambda i: pret[i] is not None and pret[i] > 0 and s200[i] is not None and close[i] > s200[i] and calm(i, .8),
                 lambda i, h: pret[i] is None or pret[i] < 0 or s200[i] is None or close[i] < s200[i] or not calm(i, .9))


def short_term_reversal(close: Sequence[float]) -> List[int]:
    n = len(close)
    s200 = sma(close, 200)
    r5 = [close[i] / close[i - 5] - 1 if i >= 5 else None for i in range(n)]

    def z(i):
        if i < 252 or r5[i] is None:
            return None
        past = np.array([v for v in r5[i - 251:i] if v is not None])
        sd = past.std(ddof=1) if len(past) > 50 else 0
        return (r5[i] - past.mean()) / sd if sd > 0 else None
    return _hold(n, lambda i: (z(i) or 0) < -2 and s200[i] is not None and close[i] > s200[i],
                 lambda i, h: h >= 5 or (r5[i] is not None and r5[i] > 0))


def holidays(nifty: Sequence[dict] = ()) -> set:
    """NSE trading holidays: configured years plus weekdays the NIFTY archive skipped between its first and last bar."""
    out = {date.fromisoformat(d) for d in CONFIG["calendar"].get("holidays", [])}
    days = sorted({_d(b["t"]) for b in nifty})
    if len(days) > 20:
        have, d = set(days), days[0]
        while d < days[-1]:
            if d.weekday() < 5 and d not in have:
                out.add(d)
            d += timedelta(days=1)
    return out


def _next_session(d: date, closed: set) -> date:
    d += timedelta(days=1)
    while d.weekday() >= 5 or d in closed:
        d += timedelta(days=1)
    return d


def pre_holiday(bars: Sequence[dict], closed: set) -> List[int]:
    """Signal at the close of session t when session t+1 is the last one before a holiday; the Lab then enters at
    t+1's open (its usual next-open convention)."""
    out = []
    for b in bars:
        d = _d(b["t"])
        nxt = _next_session(d, closed)
        after = nxt + timedelta(days=1)
        while after.weekday() >= 5:
            after += timedelta(days=1)
        out.append(int(after in closed))
    return out


def intraday_momentum(bars: Sequence[dict], interval_minutes: int = 15, start: str = "14:00", flat_by: str = "15:00",
                      threshold: float = .003) -> List[int]:
    sh, sm = map(int, start.split(":"))
    fh, fm = map(int, flat_by.split(":"))
    enter_at, cutoff = sh * 60 + sm - interval_minutes, fh * 60 + fm     # signal bar ends at `start`
    out = [0] * len(bars)
    day = prev_close = open_ = first_hour = None
    last_close = None
    held = 0
    for i, b in enumerate(bars):
        dt = datetime.fromtimestamp(b["t"], IST)
        minute = dt.hour * 60 + dt.minute
        if dt.date() != day:
            day, prev_close, open_, first_hour, held = dt.date(), last_close, b["o"], None, 0
        if minute + interval_minutes == 10 * 60 + 15 and prev_close:       # bar ending 10:15 closes the first hour
            first_hour = b["c"] / prev_close - 1
        if minute == enter_at and first_hour is not None and first_hour >= threshold and b["c"] > open_:
            held = 1
        if minute + 2 * interval_minutes > cutoff:                         # flat before the square-off
            held = 0
        out[i] = held
        last_close = b["c"]
    return out


def pead(bars: Sequence[dict], results: Sequence[dict], growth: float = .15, jump: float = .01, hold: int = 40) -> List[int]:
    """Post-earnings-announcement drift on point-in-time NSE results (india_terminal/fundamentals.py).
    The reaction session is the first session that opens AFTER the broadcast time (most results come out after
    the close, so it is the next morning). At that session's close: profit up >= 15 % and revenue up year on year,
    using only results public by then, and the stock closed >= 1 % higher (the market read it as a positive
    surprise). Held up to 40 sessions. India: drift and pre-announcement leakage (NSE-IGIDR WP4 14-15)."""
    from bisect import bisect_left
    from .fundamentals import as_of, metrics
    n = len(bars)
    stamps = [b["t"] for b in bars]
    entries = set()
    for r in results or ():
        pub = r.get("published")
        if pub is None:
            continue
        i = bisect_left(stamps, pub)                   # first daily bar (keyed 09:15 IST) at or after publication
        if i <= 0 or i >= n:
            continue
        m = metrics(as_of(results, pub), None)
        if (m["profit_yoy"] or 0) >= growth and (m["revenue_yoy"] or 0) > 0 and bars[i]["c"] / bars[i - 1]["c"] - 1 >= jump:
            entries.add(i)
    return _hold(n, lambda i: i in entries, lambda i, h: h >= hold)


def positions(bars: Sequence[dict], interval: str, context: Optional[dict] = None) -> Dict[str, tuple]:
    ctx = context or {}
    if interval == "1d":
        close = [b["c"] for b in bars]
        got = {"fip_mom": fip_momentum(close), "rm_mom": risk_managed_momentum(close),
               "st_reversal": short_term_reversal(close), "pre_holiday": pre_holiday(bars, holidays(ctx.get("nifty") or ())),
               "pead": pead(bars, ctx.get("results") or ())}        # no results stored: a trial that never trades
    elif interval == "15m":
        got = {"intraday_mom": intraday_momentum(bars, 15, flat_by=CONFIG["calendar"].get("mis_flat", "15:00"))}
    else:
        return {}
    return {k: (NAMES[k], v) for k, v in got.items()}
