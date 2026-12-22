"""Normalised market observations shared by every provider (multi-provider plan, section 3).

One contract for FYERS, Angel One, Dhan and the archive, so the router, the shadow comparisons, the paper simulator
and the website read the same fields whatever the source:

  quote = instrument_id, source, endpoint, source_event_id, exchange_trade_at, exchange_feed_at, received_at,
          sequence, session_id, ltp, bid, ask, bid_qty, ask_qty, cumulative_volume, lower, upper, tick,
          data_quality (flags), adjustment_basis, clock_basis
  book  = quote fields + bids [(price, qty)], asks [(price, qty)], evidence_kind
  bar   = instrument_id, interval, bar_start, bar_end, session_id, open/high/low/close/volume, source,
          source_revision, known_at, complete, method, adjustment_basis, quality_flags

Rules kept here (and tested in tests/test_market_data.py):
  * Timestamps are UTC epoch seconds internally; NSE wall-clock (IST) only for display and session boundaries.
  * Unknown prices, quantities and times stay None. A fresh network reply proves the receipt time only, never an
    exchange event time (FYERS REST `tt` is a day marker and stays provider metadata).
  * A feed whose exchange times are IST wall-clock written as epoch (Dhan's live feed; the official SDK formats them
    in UTC to show IST) is detected from the data, recorded as clock_basis "ist_wallclock" and corrected; until
    the basis is known its exchange times stay None (flag clock_unverified).
  * Nothing averages prices across brokers or adds book quantities: three copies of an NSE update are three
    observations of one market, and a simulated fill uses one complete book from one source.
  * Cumulative volume deltas only within one continuous same-provider, same-session sequence.
"""
from __future__ import annotations

import contextvars
import hashlib
import math
import statistics
import time
from contextlib import contextmanager
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

from .market import IST, session

ADJ_UNADJUSTED = "unadjusted"            # exchange prices as traded (live feeds, broker candles)
ADJ_UNVERIFIED = "unverified"            # e.g. Yahoo chart OHLC
IST_SHIFT = 19800.0                      # seconds IST is ahead of UTC

# use -> (max receipt age s, max exchange-feed age s when known, cache reuse s). Execution uses short lifetimes,
# charts longer ones (plan section 4).
USES: Dict[str, Tuple[float, float, float]] = {
    "exit": (5.0, 15.0, 2.0),
    "book": (5.0, 15.0, 2.0),
    "mark": (30.0, 45.0, 5.0),
    "entry": (30.0, 45.0, 5.0),
    "scanner": (120.0, 180.0, 60.0),
    "chart": (60.0, 120.0, 15.0),
    "shadow": (10.0, 30.0, 0.0),
    "general": (30.0, 60.0, 5.0),
}
FUTURE_TOLERANCE = 5.0                    # an exchange or receipt time this far ahead of now is rejected
ALIGN_SECONDS = 2.0                       # observations compared only when their event times are this close
SOURCE_LABEL = {"FYERS": "FYERS", "ANGEL": "Angel One", "DHAN": "Dhan", "YAHOO": "Yahoo", "ARCHIVE": "archive"}

# What the current request is for (exit / book / mark / entry / scanner / chart / shadow / backfill / general). Callers
# set it around their data requests (fleet marks, entry checks, the market sweep, the chart feed, backfills); the
# multi-provider router picks routes and quota priorities from it. asyncio.to_thread carries it into worker threads.
USE = contextvars.ContextVar("market_data_use", default="general")


@contextmanager
def using(name: str):
    token = USE.set(name)
    try:
        yield
    finally:
        USE.reset(token)


def current_use() -> str:
    return USE.get()


# ------------------------------------------------------------------------------------------- identities
def split(ticker: str) -> Tuple[str, str]:
    t = str(ticker).strip().upper()
    if t.startswith("NSE:IDX:"):
        return "INDEX", t[8:]
    if t.startswith("NSE:CM:EQ:"):
        return "EQ", t[10:]
    from .providers.base import split as base_split
    return base_split(t)


def instrument_id(ticker: str) -> str:
    """Stable identity from exchange, segment and listing series: NSE:CM:EQ:RELIANCE, NSE:IDX:NIFTY50 (an index is
    kept apart from equities: its volume means something else)."""
    kind, sym = split(ticker)
    return f"NSE:IDX:{sym}" if kind == "INDEX" else f"NSE:CM:EQ:{sym}"


def ticker_of(iid: str) -> str:
    kind, sym = split(iid)
    return f"NSE:{sym}-{'INDEX' if kind == 'INDEX' else 'EQ'}"


def session_id(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, IST).date().isoformat()


# ------------------------------------------------------------------------------------------- numbers
def num(x) -> Optional[float]:
    if isinstance(x, bool) or x is None:
        return None
    try:
        v = float(x)
    except (TypeError, ValueError):
        return None
    return v if math.isfinite(v) else None


def qty(x) -> Optional[int]:
    v = num(x)
    if v is None or v < 0:
        return None
    return int(v)


def paise(x) -> Optional[float]:
    """Prices arrive as float32 (Dhan's feed) or paise integers (Angel One's feed): kept to the paisa."""
    v = num(x)
    return None if v is None else round(v, 2)


def on_tick(price: float, tick: Optional[float]) -> bool:
    if not tick or tick <= 0 or price is None:
        return True
    steps = price / tick
    return abs(steps - round(steps)) < 1e-6 * max(1.0, steps)


# ------------------------------------------------------------------------------------------- builders
def quote(source: str, endpoint: str, ticker: str, *, ltp=None, received_at: Optional[float] = None,
          exchange_trade_at=None, exchange_feed_at=None, bid=None, ask=None, bid_qty=None, ask_qty=None,
          cumulative_volume=None, lower=None, upper=None, tick=None, sequence=None, source_event_id=None,
          change_pct=None, adjustment_basis: str = ADJ_UNADJUSTED, clock_basis: str = "utc",
          provider_meta: Optional[dict] = None, flags: Iterable[str] = ()) -> Dict[str, Any]:
    received = num(received_at)
    return {"kind": "quote", "instrument_id": instrument_id(ticker), "ticker": ticker_of(instrument_id(ticker)),
            "source": source, "endpoint": endpoint, "source_event_id": source_event_id,
            "exchange_trade_at": num(exchange_trade_at), "exchange_feed_at": num(exchange_feed_at),
            "received_at": received, "sequence": sequence, "session_id": session_id(received),
            "ltp": paise(ltp), "bid": paise(bid), "ask": paise(ask), "bid_qty": qty(bid_qty), "ask_qty": qty(ask_qty),
            "cumulative_volume": num(cumulative_volume), "lower": paise(lower), "upper": paise(upper), "tick": num(tick),
            "change_pct": num(change_pct), "data_quality": list(flags), "adjustment_basis": adjustment_basis,
            "clock_basis": clock_basis, "provider_meta": provider_meta or {}}


def book(q: Dict[str, Any], bids: Sequence, asks: Sequence) -> Dict[str, Any]:
    """A book observation: the quote's metadata plus visible levels. Levels without a known size keep None and the
    book's evidence_kind says so (BEST_PRICE_SIZE_UNKNOWN)."""
    def levels(rows, reverse):
        out = []
        for row in rows or ():
            try:
                p, s = paise(row[0]), (qty(row[1]) if row[1] is not None else None)
            except (TypeError, IndexError):
                continue
            if p is None or p <= 0 or (s is not None and s <= 0):
                continue
            out.append((p, s))
        return sorted(out, key=lambda x: -x[0] if reverse else x[0])
    b, a = levels(bids, True), levels(asks, False)
    sized = bool(b and a) and all(s is not None for _, s in b + a)
    out = {**q, "kind": "book", "bids": b, "asks": a,
           "evidence_kind": "QUOTE_BOOK" if sized else "BEST_PRICE_SIZE_UNKNOWN"}
    if b and out.get("bid") is None:
        out["bid"], out["bid_qty"] = b[0]
    if a and out.get("ask") is None:
        out["ask"], out["ask_qty"] = a[0]
    return out


def bar(source: str, ticker: str, interval: int, bar_start: int, o, h, l, c, v, *, known_at: Optional[float] = None,
        complete: bool = True, method: str = "broker_history", adjustment_basis: str = ADJ_UNADJUSTED,
        source_revision: int = 0, flags: Iterable[str] = ()) -> Dict[str, Any]:
    end = bar_start + (int(interval) * 60 if int(interval) < 1440 else 86400)
    return {"kind": "bar", "instrument_id": instrument_id(ticker), "interval": int(interval), "bar_start": int(bar_start),
            "bar_end": int(end), "session_id": session_id(bar_start), "open": num(o), "high": num(h), "low": num(l),
            "close": num(c), "volume": num(v), "source": source, "source_revision": int(source_revision),
            "known_at": num(known_at) if known_at is not None else time.time(), "complete": bool(complete),
            "method": method, "adjustment_basis": adjustment_basis, "quality_flags": list(flags)}


def observation_id(obs: Dict[str, Any]) -> str:
    """Content-derived immutable id: the same reply stored twice gets the same id."""
    key = "|".join(str(obs.get(k)) for k in ("kind", "instrument_id", "source", "endpoint", "received_at", "sequence",
                                             "exchange_trade_at", "exchange_feed_at", "ltp", "bid", "ask"))
    if obs.get("kind") == "book":
        key += "|" + repr(obs.get("bids")) + repr(obs.get("asks"))
    return obs.get("source", "X")[:2].upper() + "-" + hashlib.sha256(key.encode()).hexdigest()[:20]


# ------------------------------------------------------------------------------------------- clocks
class ClockBasis:
    """Decides, from the data, whether a feed's exchange times are true UTC epoch or IST wall-clock written as epoch.
    A vote of several observations made during the session (receipt minus exchange time near 0 vs near -5:30 h);
    until it is decided the exchange times are not trusted (None + clock_unverified). An owner setting
    (market_data.clock_basis) overrides the vote."""

    def __init__(self, fixed: Optional[str] = None, votes_needed: int = 5):
        self.fixed = fixed if fixed in ("utc", "ist_wallclock") else None
        self.votes_needed = votes_needed
        self.votes = {"utc": 0, "ist_wallclock": 0}

    @property
    def basis(self) -> Optional[str]:
        if self.fixed:
            return self.fixed
        for k, v in self.votes.items():
            if v >= self.votes_needed and v > 2 * self.votes[("ist_wallclock" if k == "utc" else "utc")]:
                return k
        return None

    def observe(self, exchange_ts: Optional[float], received_at: float, recent: float = 120.0) -> None:
        if exchange_ts is None or self.fixed:
            return
        d = received_at - exchange_ts
        if -FUTURE_TOLERANCE <= d <= recent:
            self.votes["utc"] += 1
        elif -FUTURE_TOLERANCE <= d + IST_SHIFT <= recent:
            self.votes["ist_wallclock"] += 1

    def convert(self, exchange_ts: Optional[float], received_at: float) -> Tuple[Optional[float], Optional[str]]:
        """(UTC epoch or None, flag or None). Feeds a vote first."""
        if exchange_ts is None or exchange_ts <= 0:
            return None, None
        self.observe(exchange_ts, received_at)
        b = self.basis
        if b is None:
            return None, "clock_unverified"
        return (exchange_ts - IST_SHIFT if b == "ist_wallclock" else exchange_ts), None


# ------------------------------------------------------------------------------------------- validation
def validate(obs: Dict[str, Any], now: Optional[float] = None, use: str = "general",
             open_session: Optional[bool] = None) -> Tuple[bool, List[str], Optional[str]]:
    """(usable for `use`, quality flags, rejection reason). Checks: positive finite prices, quote ordering, the price
    band, the tick grid (flag), known sizes (book uses), receipt time, future / previous-session exchange times and
    freshness for the use."""
    now = time.time() if now is None else now
    flags = list(obs.get("data_quality") or [])
    max_receipt, max_feed, _ = USES.get(use, USES["general"])
    rec = num(obs.get("received_at"))
    if rec is None:
        return False, flags, "missing_receipt_time"
    if rec - now > FUTURE_TOLERANCE:
        return False, flags, "future_timestamp"
    for k in ("exchange_trade_at", "exchange_feed_at"):
        t = num(obs.get(k))
        if t is not None and t - max(now, rec) > FUTURE_TOLERANCE:
            return False, flags, "future_timestamp"
    if obs.get("exchange_trade_at") is None and obs.get("exchange_feed_at") is None:
        flags.append("receipt_time_only")
    ltp = obs.get("ltp")
    if obs.get("kind") != "book" and (ltp is None or ltp <= 0):
        return False, flags, "non_positive_price"
    lower, upper = obs.get("lower"), obs.get("upper")
    if ltp is not None and lower and upper and upper > lower and not lower <= ltp <= upper:
        return False, flags, "outside_band"
    bid, ask = obs.get("bid"), obs.get("ask")
    if bid is not None and ask is not None and bid >= ask:
        if obs.get("kind") == "book" or use in ("exit", "book"):
            return False, flags, "crossed_book"
        flags.append("crossed_top")
    tick = obs.get("tick")
    for p in [x for x in (ltp, bid, ask) if x]:
        if not on_tick(p, tick):
            flags.append("off_tick")
            break
    if obs.get("kind") == "book" or use in ("exit", "book"):
        if not obs.get("bids") or not obs.get("asks"):
            return False, flags, "one_sided_book" if (obs.get("bids") or obs.get("asks")) else "missing_book"
        if obs.get("evidence_kind") != "QUOTE_BOOK":
            flags.append("size_unknown")
    if now - rec > max_receipt:
        return False, flags, "stale"
    feed = num(obs.get("exchange_feed_at"))
    if feed is not None and now - feed > max_feed:
        return False, flags, "stale_feed"
    sess = session(datetime.fromtimestamp(now, IST))
    is_open = (sess.get("status") == "Open") if open_session is None else open_session
    ev = feed if feed is not None else num(obs.get("exchange_trade_at"))
    if is_open and ev is not None and session_id(ev) != session_id(now) and feed is not None:
        return False, flags, "previous_session"
    trade = num(obs.get("exchange_trade_at"))
    if trade is not None and now - trade > 300:
        flags.append("no_recent_trade")
    if not is_open:
        flags.append("outside_session")
    return True, sorted(set(flags)), None


def freshness(obj: Dict[str, Any], now: Optional[float] = None, use: str = "chart") -> str:
    """Fresh, Stale, Forming (an unfinished bar) or Archived (a completed bar) for the website."""
    now = time.time() if now is None else now
    if obj.get("kind") == "bar" or "bar_start" in obj:
        return "Archived" if obj.get("complete", True) else "Forming"
    ok, _, why = validate(obj, now, use)
    return "Fresh" if ok else "Stale" if why in ("stale", "stale_feed", "previous_session") else "Invalid"


def age(obs: Dict[str, Any], now: Optional[float] = None) -> Optional[float]:
    """Seconds since the observation: exchange feed time when known, else receipt time."""
    now = time.time() if now is None else now
    t = num(obs.get("exchange_feed_at")) or num(obs.get("received_at"))
    return None if t is None else round(now - t, 3)


# ------------------------------------------------------------------------------------------- comparisons
def threshold(price: float, tick: Optional[float] = None, spreads: Sequence[float] = ()) -> float:
    """Provisional disagreement threshold for liquid stocks: max(2 x tick, median spread, 5 bps x price)."""
    med = statistics.median(spreads) if spreads else 0.0
    return max(2 * (tick or 0.05), med, 5e-4 * price)


def compare(a: Dict[str, Any], b: Dict[str, Any], field: str = "ltp", spreads: Sequence[float] = ()) -> Dict[str, Any]:
    """Like with like: LTP with LTP at close exchange trade times (else receipt times, flagged), book top with book
    top. Result: comparable, basis, dt, diff, diff_ticks, threshold, agree (None when not comparable)."""
    out = {"field": field, "a_source": a.get("source"), "b_source": b.get("source"),
           "instrument_id": a.get("instrument_id"), "comparable": False, "agree": None}
    if a.get("instrument_id") != b.get("instrument_id"):
        return {**out, "why": "different instruments"}
    va, vb = num(a.get(field)), num(b.get(field))
    if va is None or vb is None:
        return {**out, "why": f"{field} missing"}
    ta, tb = num(a.get("exchange_trade_at")), num(b.get("exchange_trade_at"))
    if field == "ltp" and ta is not None and tb is not None:
        basis, dt = "exchange_trade_time", abs(ta - tb)
    else:
        ra, rb = num(a.get("received_at")), num(b.get("received_at"))
        if ra is None or rb is None:
            return {**out, "why": "no comparable times"}
        basis, dt = "receipt_time", abs(ra - rb)
    tick = num(a.get("tick")) or num(b.get("tick")) or 0.05
    if not spreads:
        spreads = [x["ask"] - x["bid"] for x in (a, b) if num(x.get("bid")) and num(x.get("ask")) and x["ask"] > x["bid"]]
    th = threshold((va + vb) / 2, tick, spreads)
    diff = abs(va - vb)
    out.update(basis=basis, dt=round(dt, 3), a=va, b=vb, diff=round(diff, 4), diff_ticks=round(diff / tick, 2),
               threshold=round(th, 4))
    if dt > ALIGN_SECONDS:
        return {**out, "why": f"event times {dt:.1f} s apart"}
    return {**out, "comparable": True, "agree": diff <= th + 1e-9}


def compare_bars(a: Dict[str, Any], b: Dict[str, Any]) -> Dict[str, Any]:
    """Closed candles with the same boundaries and adjustment basis: exact OHLC matches in ticks and the volume gap."""
    out = {"instrument_id": a.get("instrument_id"), "interval": a.get("interval"), "bar_start": a.get("bar_start"),
           "a_source": a.get("source"), "b_source": b.get("source"), "comparable": False}
    if (a.get("instrument_id"), a.get("interval"), a.get("bar_start")) != (b.get("instrument_id"), b.get("interval"), b.get("bar_start")):
        return {**out, "why": "different bars"}
    if a.get("adjustment_basis") != b.get("adjustment_basis"):
        return {**out, "why": "different adjustment basis"}
    if not (a.get("complete") and b.get("complete")):
        return {**out, "why": "forming bar"}
    tick = 0.05
    ticks = {k: round(abs((num(a.get(k)) or 0) - (num(b.get(k)) or 0)) / tick, 2) for k in ("open", "high", "low", "close")}
    va, vb = num(a.get("volume")) or 0.0, num(b.get("volume")) or 0.0
    return {**out, "comparable": True, "ohlc_ticks": ticks, "exact": all(v < 0.5 for v in ticks.values()),
            "volume_gap": round(abs(va - vb) / max(va, vb), 4) if max(va, vb) > 0 else 0.0}


# ------------------------------------------------------------------------------------------- selection
SUITABILITY = {"QUOTE_BOOK": 0, "BEST_PRICE_SIZE_UNKNOWN": 1, None: 2}


class Selector:
    """Keeps the most usable observation per instrument: validated for the use, the most suitable kind (a sized
    book for executions), the youngest exchange age, then provider health and priority. After a source recovers it
    must stay healthy for `hysteresis` seconds before it takes over again, so a symbol does not flip between sources
    every few seconds."""

    def __init__(self, priority: Sequence[str], hysteresis: float = 30.0):
        self.priority = list(priority)
        self.hysteresis = hysteresis
        self.current: Dict[str, str] = {}
        self.healthy_since: Dict[Tuple[str, str], float] = {}

    def choose(self, iid: str, cands: Sequence[Dict[str, Any]], use: str, now: Optional[float] = None,
               unhealthy: Iterable[str] = ()) -> Tuple[Optional[Dict[str, Any]], Dict[str, str]]:
        now = time.time() if now is None else now
        bad = set(unhealthy)
        why: Dict[str, str] = {}
        good = []
        for o in cands:
            ok, flags, reason = validate(o, now, use)
            src = o.get("source")
            if not ok or src in bad:
                why[src] = reason or "provider unhealthy"
                self.healthy_since.pop((iid, src), None)
                continue
            self.healthy_since.setdefault((iid, src), now)
            good.append(o)
        if not good:
            self.current.pop(iid, None)
            return None, why
        rank = {s: i for i, s in enumerate(self.priority)}
        good.sort(key=lambda o: (SUITABILITY.get(o.get("evidence_kind") if use in ("exit", "book") else None, 2),
                                 age(o, now) or 0.0, rank.get(o.get("source"), 99)))
        best = good[0]
        cur = self.current.get(iid)
        held = next((o for o in good if o.get("source") == cur), None)
        if held is not None and held is not best:
            # Switch back to a higher-priority source only once it has been healthy for the hysteresis period.
            since = self.healthy_since.get((iid, best.get("source")), now)
            better_kind = SUITABILITY.get(best.get("evidence_kind")) < SUITABILITY.get(held.get("evidence_kind")) \
                if use in ("exit", "book") else False
            if not better_kind and now - since < self.hysteresis:
                best = held
        self.current[iid] = best.get("source")
        return best, why


# ------------------------------------------------------------------------------------------- volume
class VolumeTracker:
    """Volume between two cumulative-volume readings, only inside one continuous same-provider, same-session
    sequence. A reconnect, a source change, a new session or a counter that went backwards re-baselines (the gap is
    flagged, no volume is invented)."""

    def __init__(self):
        self.state: Dict[str, Tuple[str, str, Any, float]] = {}

    def delta(self, iid: str, source: str, sess: Optional[str], cumulative: Optional[float],
              connection: Any = None) -> Tuple[Optional[float], Optional[str]]:
        if cumulative is None:
            return None, "volume_unknown"
        prev = self.state.get(iid)
        self.state[iid] = (source, sess, connection, cumulative)
        if prev is None:
            return None, "rebaseline:first"
        psrc, psess, pconn, pcum = prev
        if psrc != source:
            return None, "rebaseline:source_change"
        if psess != sess:
            return None, "rebaseline:new_session"
        if pconn != connection:
            return None, "rebaseline:reconnect"
        if cumulative < pcum:
            return None, "rebaseline:exchange_reset"
        return cumulative - pcum, None


# ------------------------------------------------------------------------------------------- legacy shapes
def from_legacy(source: str, endpoint: str, ticker: str, q: Dict[str, Any], received_at: Optional[float] = None,
                stamp_is: str = "receipt") -> Dict[str, Any]:
    """An existing provider quote dict ({"price","stamp","provider_stamp","change","volume","bid","ask"}) as an
    observation. stamp_is: what the legacy `stamp` means for this provider: 'receipt' (FYERS REST: the reply time),
    'trade' (Yahoo: last trade) or 'feed' (Angel One REST exchFeedTime)."""
    stamp = num(q.get("stamp"))
    rec = num(q.get("received_at")) or (stamp if stamp_is == "receipt" else None) or received_at or time.time()
    return quote(source, endpoint, ticker, ltp=q.get("price"), received_at=rec,
                 exchange_trade_at=q.get("exchange_trade_at") if stamp_is != "trade" else stamp,
                 exchange_feed_at=q.get("exchange_feed_at") if stamp_is != "feed" else stamp,
                 bid=q.get("bid"), ask=q.get("ask"), bid_qty=q.get("bid_qty"), ask_qty=q.get("ask_qty"),
                 cumulative_volume=q.get("volume"), change_pct=q.get("change"),
                 lower=q.get("lower"), upper=q.get("upper"), tick=q.get("tick"),
                 adjustment_basis=ADJ_UNVERIFIED if source == "YAHOO" else ADJ_UNADJUSTED,
                 provider_meta={"provider_stamp": q.get("provider_stamp")} if q.get("provider_stamp") else None)


def to_legacy(obs: Dict[str, Any]) -> Dict[str, Any]:
    """The quote shape the fleet, controls and chart feed already read. `stamp` is the time the observation stands for
    (the exchange feed time when the provider gives one, else the receipt time); the other clocks ride along."""
    stamp = num(obs.get("exchange_feed_at")) or num(obs.get("received_at"))
    out = {"price": obs.get("ltp"), "stamp": stamp, "provider_stamp": (obs.get("provider_meta") or {}).get("provider_stamp"),
           "change": obs.get("change_pct"), "volume": obs.get("cumulative_volume"),
           "received_at": obs.get("received_at"), "exchange_trade_at": obs.get("exchange_trade_at"),
           "exchange_feed_at": obs.get("exchange_feed_at"), "source": SOURCE_LABEL.get(obs.get("source"), obs.get("source")),
           "provider": obs.get("source"), "observation_id": obs.get("observation_id")}
    if num(obs.get("bid")) and num(obs.get("ask")) and obs["bid"] < obs["ask"]:
        out.update(bid=obs["bid"], ask=obs["ask"])
    return out


def to_depth(bk: Dict[str, Any]) -> Dict[str, Any]:
    """A book observation in the depth shape the fleet and execution.book() read (FYERS-compatible keys)."""
    bids, asks = bk.get("bids") or [], bk.get("asks") or []
    if not bids or not asks or bids[0][0] >= asks[0][0]:
        raise ValueError(f"One-sided or crossed {SOURCE_LABEL.get(bk.get('source'), bk.get('source'))} order book")
    bid, ask = bids[0][0], asks[0][0]
    mid = (bid + ask) / 2
    bv = sum(p * (q or 0) for p, q in bids if p >= mid * .998)
    av = sum(p * (q or 0) for p, q in asks if p <= mid * 1.002)
    return {"lower": float(bk.get("lower") or 0), "upper": float(bk["upper"]) if bk.get("upper") else 1e12,
            "bid": bid, "ask": ask, "spread": (ask - bid) / mid, "depth": min(bv, av),
            "imbalance": (bv - av) / (bv + av) if bv + av else None,
            "bids": [list(x) for x in bids], "asks": [list(x) for x in asks], "received_at": bk.get("received_at"),
            "exchange_trade_at": bk.get("exchange_trade_at"), "exchange_feed_at": bk.get("exchange_feed_at"),
            "provider": bk.get("source"), "observation_id": bk.get("observation_id"),
            "source_label": f"{SOURCE_LABEL.get(bk.get('source'), bk.get('source'))} {bk.get('endpoint') or 'depth'}"}
