"""Big-player radar (Flow page): unusual buying / selling pressure, the short-reversal watch, and the bulk / block
deals NSE reports with the client's name. NOTIFICATION AND RESEARCH ONLY: the paper fleet, the ledger and every order
path never import this module (tests/test_bigplayer.py checks that); nothing here places, sizes or vetoes a trade.

Owner, 7 Dec 2026: notify when a big player seems to have bought a company's shares and the price has gone up. Rules from the owner's study
(Documents/finance/AVYAKTA_NSE_FLOW_RESEARCH.py, section 4), adapted to the data Avyakta has:

* Market data cannot name a buyer. An anonymous alert says "participant unknown"; a NAME only ever comes from NSE's
  own bulk / block deal report (published the same evening), shown on a separate card.
* The study's thresholds are applied to 15-minute bars: 1-minute bars have no 15-session history here yet, 15-minute
  bars have about a year for ~300 stocks. Each stock is compared with ITSELF at the same time of day:
      residual r = 10,000 x [ln(close / open) of the stock  -  the same for the market]   (basis points)
      market     = the median r of every archived stock in that same bar (always in step with the stock's bar;
                   the NIFTY 15-minute series is not kept up to date in the archive)
      z          = (r - median r of the previous 15-40 sessions at that time) / max(5, 1.4826 x their MAD)
      RVOL       = volume / median volume of the previous 15-40 sessions at that time
  A shock needs |r| >= 30 bp, sign(r) x z >= 3, RVOL >= 2.5 and the bar itself moving that way.
* Order-book confirmation, where Angel One's live book was sampled (the ~50 stocks the fleet watches): best-level
  order-flow imbalance (Cont, Kukanov & Stoikov) per minute, normalised by mean best-level depth, averaged over the
  bar's minutes; sign x OFI >= 0.65 turns "price/volume shock" into "unusual buying / selling pressure".
* Short-reversal watch, after an UPWARD shock only, over the next 4 bars of the same session: a bar that makes no
  new high, closes below the shock close, has given back >= 35 % of the rise from the peak toward the pre-shock price,
  is still above that price, and (with book data) shows OFI <= -0.40. A new upward shock resets the watch; a close
  through the pre-shock price ends it. Shown as "experimental, not traded".
* History check: the same rules over the archive's recent sessions, with what the market-adjusted price did next
  (15 / 30 / 60 minutes, before costs) -- the evidence for or against fading a rise, recomputed every bar.
"""
from __future__ import annotations

import bisect
import csv
import io
import json
import math
import sqlite3
import threading
import time
import urllib.request
from contextlib import closing
from datetime import datetime, timedelta
from statistics import median
from typing import Any, Dict, List, Optional

from . import data, peakwatch
from .market import IST

MIN_SESSIONS = 15          # prior sessions at the same time of day needed before a stock can alert
MAX_SESSIONS = 40
R_MIN_BPS = 30.0
R_MAD_FLOOR = 5.0
Z_MIN = 3.0
RVOL_MIN = 2.5
SHOCK_OFI = 0.65
REVERSAL_OFI = 0.40
RETRACE = 0.35
WATCH_BARS = 4
MAX_SPREAD_BPS = 18.0
MIN_DEPTH_NOTIONAL = 40_000
MIN_BOOK_SAMPLES = 4       # per minute
MIN_MARKET_STOCKS = 30     # stocks with a bar before the market median counts
BAR = 900
FIRST_SLOT, LAST_SLOT = 9 * 60 + 15, 15 * 60 + 15   # bar starts inside the continuous session (09:15 ... 15:15)
LOOKBACK_SESSIONS = 70     # loaded: 40 for baselines + ~30 testable sessions for the history check
HORIZONS = (1, 2, 4)       # bars after the shock / confirmation: 15, 30, 60 minutes
# The notification tier. The study's thresholds give ~160 alerts a day on 328 stocks' 15-minute bars (7 Dec 2026
# archive, 65 sessions); BIG (~7 up + ~4 down a day) is what the page flags as new. Measured on that archive, before
# costs: after BIG up-shocks the market-adjusted price kept RISING (median +12.6 bp at 60 min, n=370, it fell 45 %
# of the time) -- the opposite of the fade the owner planned; after the largest down-shocks it rebounded.
BIG_Z, BIG_RVOL, BIG_R_BPS = 8.0, 6.0, 100.0

NSE_FILES = {"BULK": "https://nsearchives.nseindia.com/content/equities/bulk.csv",
             "BLOCK": "https://nsearchives.nseindia.com/content/equities/block.csv"}
HEADERS = {"User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7)", "Accept": "text/csv,*/*"}

_LOCK = threading.Lock()
_CACHE: Dict[str, Any] = {"key": None, "value": None}
_DEALS = {"at": 0.0, "error": None}
_LIVE_USED = {"stocks": 0, "bars": 0}          # today's bars the last load took from the live snapshots


# ---------------------------------------------------------------------------------------------- storage
def _db(path=None):
    from .universe import DB
    conn = sqlite3.connect(path or DB, timeout=10)
    conn.row_factory = sqlite3.Row
    conn.execute("CREATE TABLE IF NOT EXISTS bigplayer_alerts(event_id TEXT PRIMARY KEY, day TEXT, symbol TEXT, "
                 "direction TEXT, bar_start INTEGER, first_seen REAL, data TEXT)")
    conn.execute("CREATE TABLE IF NOT EXISTS nse_deals(day TEXT, symbol TEXT, kind TEXT, client TEXT, side TEXT, "
                 "qty INTEGER, price REAL, name TEXT, remarks TEXT, first_seen REAL, last_seen REAL, revised INTEGER "
                 "DEFAULT 0, PRIMARY KEY(day, symbol, kind, client, side))")
    return conn


# ---------------------------------------------------------------------------------------------- bars
def ist_slot(ts: int) -> int:
    return int(((ts + 19800) % 86400) // 60)


def ist_day(ts: int) -> str:
    return datetime.fromtimestamp(ts, IST).date().isoformat()


def archive_stamp(runtime=None, sessions: int = LOOKBACK_SESSIONS) -> tuple:
    """(newest 15-minute bar, bar count, newest live bar boundary) of the window: a cheap check whether a rescan is
    needed. The live part moves once per 15 minutes (when the snapshot that closes a bar arrives), not every 30 s."""
    path = (runtime or data.RUNTIME) / "candles.db"
    if not path.exists():
        return (0, 0, 0)
    since = int(time.time()) - int(sessions * 1.6 + 7) * 86400
    with data.readonly(path) as db:
        row = db.execute("SELECT max(ts), count(*) FROM candles WHERE timeframe=15 AND ts>=?", (since,)).fetchone()
    live = live_path(runtime)
    newest = 0
    if live.exists():
        with data.readonly(live) as db:
            newest = db.execute("SELECT max(t) FROM ticks").fetchone()[0] or 0
    return (row[0] or 0, row[1] or 0, int(newest // BAR))


def load_bars(runtime=None, sessions: int = LOOKBACK_SESSIONS, now: Optional[float] = None) -> Dict[str, List[tuple]]:
    """{symbol: [(ts, o, h, l, c, v), ...]} of 15-minute session bars over the last `sessions` trading days: the
    candle archive, plus today's bars built from the live Upstox snapshots wherever the archive has none yet (the
    evening candle refresh later brings the exchange's own bars, which then take precedence)."""
    path = (runtime or data.RUNTIME) / "candles.db"
    if not path.exists():
        return {}
    since = int(time.time()) - int(sessions * 1.6 + 7) * 86400
    out: Dict[str, List[tuple]] = {}
    with data.readonly(path) as db:
        for r in db.execute("SELECT symbol, ts, o, h, l, c, v FROM candles WHERE timeframe=15 AND ts>=? AND "
                            "symbol NOT LIKE 'NSE:%' ORDER BY symbol, ts", (since,)):
            if FIRST_SLOT <= ist_slot(r[1]) <= LAST_SLOT and r[2] > 0 and r[5] > 0 and r[6] > 0:
                out.setdefault(r[0], []).append(tuple(r[1:]))
    used = {"stocks": 0, "bars": 0}
    for sym, rows in live_bars(runtime, now=now).items():
        if sym not in out:
            continue                                  # no archived history: no baseline to judge it against
        have = {r[0] for r in out[sym]}
        extra = [r for r in rows if r[0] not in have]
        if extra:
            out[sym] = sorted(out[sym] + extra)
            used["stocks"] += 1
            used["bars"] += len(extra)
    _LIVE_USED.update(used)
    return out


# ---------------------------------------------------------------------------------------------- live bars (Upstox)
# During the session the candle archive only gets today's 15-minute bars for the handful of stocks the paper fleet is
# watching; the rest arrive with the evening refresh. The radar's own worker (radarfeed.py) therefore asks Upstox for a
# full-market quote of every radar stock (one request, up to 500 stocks) twice a minute, at :02 and :32, and keeps the
# price, cumulative volume, the day's high / low and the 5-level book. A bar from S to S+15 min is then:
#   open = price at the S+2 s snapshot (the day's official open for the 09:15 bar)
#   close = price at the S+15 min+2 s snapshot; volume = the cumulative volume between those two snapshots
#   high / low = the snapshots' extremes, widened to the day's high / low whenever that moved inside the bar
# So an alert can appear about 2 seconds after its bar closes (the Flow page asks every 60 s).
LIVE_EVERY = 30            # seconds between snapshots
LIVE_LAG = 2               # seconds after the boundary the snapshot is taken
LIVE_SLACK = 45            # a bar edge needs a snapshot within this many seconds after it, else the bar is skipped
LEAN_MIN = 0.25            # 5-level depth lean (bids - asks) / (bids + asks), averaged over the bar: a starting
                           # threshold, not yet validated against outcomes (recheck once a few weeks are recorded)
LEAN_SAMPLES = 10          # snapshots with a two-sided book needed in the bar
LIVE_KEEP_DAYS = 60           # 30-second snapshots kept for the peak-watch research (~23 MB a session)


def live_path(runtime=None):
    return (runtime or data.RUNTIME) / "radar_live.db"


def _live_db(runtime=None):
    conn = sqlite3.connect(live_path(runtime), timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS ticks(symbol TEXT, t REAL, ltp REAL, vol REAL, day_open REAL, "
                 "day_high REAL, day_low REAL, b5 REAL, a5 REAL, PRIMARY KEY(symbol, t))")
    conn.execute("CREATE INDEX IF NOT EXISTS ticks_t ON ticks(t)")
    return conn


def radar_symbols(runtime=None, days: int = 10) -> List[str]:
    """The stocks the radar can judge: those with archived 15-minute bars in the last `days` days (~300)."""
    path = (runtime or data.RUNTIME) / "candles.db"
    if not path.exists():
        return []
    with data.readonly(path) as db:
        return [r[0] for r in db.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=15 AND ts>=? AND symbol "
                                         "NOT LIKE 'NSE:%' ORDER BY symbol", (int(time.time()) - days * 86400,))]


def record_snapshot(observations: Dict[str, dict], at: float, runtime=None) -> int:
    """Store one snapshot ({"NSE:SYM-EQ": book observation}) under its scheduled time `at`."""
    rows = []
    for tick, o in observations.items():
        if not (tick.startswith("NSE:") and tick.endswith("-EQ")) or not o.get("ltp"):
            continue
        meta = o.get("provider_meta") or {}
        b5 = sum(s for _, s in o.get("bids") or () if s)
        a5 = sum(s for _, s in o.get("asks") or () if s)
        rows.append((tick[4:-3], float(at), float(o["ltp"]), o.get("cumulative_volume"), meta.get("day_open"),
                     meta.get("day_high"), meta.get("day_low"), b5, a5))
    with closing(_live_db(runtime)) as db, db:
        db.executemany("INSERT OR REPLACE INTO ticks VALUES(?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def prune_live(runtime=None, keep_days: int = LIVE_KEEP_DAYS) -> None:
    with closing(_live_db(runtime)) as db, db:
        db.execute("DELETE FROM ticks WHERE t<?", (time.time() - keep_days * 86400,))


def _day_ticks(runtime, now: float, symbol: Optional[str] = None) -> Dict[str, List[tuple]]:
    path = live_path(runtime)
    if not path.exists():
        return {}
    d = datetime.fromtimestamp(now, IST)
    start = d.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    sql = "SELECT symbol, t, ltp, vol, day_open, day_high, day_low, b5, a5 FROM ticks WHERE t>=? AND t<?"
    args: tuple = (start, start + 86400)
    if symbol:
        sql, args = sql + " AND symbol=?", args + (symbol,)
    out: Dict[str, List[tuple]] = {}
    with data.readonly(path) as db:
        for r in db.execute(sql + " ORDER BY symbol, t", args):
            out.setdefault(r[0], []).append(tuple(r[1:]))
    return out


def _edge(times: List[float], at: float) -> Optional[int]:
    """Index of the first snapshot at or after `at`, if it is no more than LIVE_SLACK seconds after it."""
    i = bisect.bisect_left(times, at)
    return i if i < len(times) and times[i] <= at + LIVE_SLACK else None


def live_bars(runtime=None, now: Optional[float] = None) -> Dict[str, List[tuple]]:
    """Today's completed 15-minute bars built from the snapshots (see above), {symbol: [(ts, o, h, l, c, v)]}."""
    now = time.time() if now is None else now
    out: Dict[str, List[tuple]] = {}
    day0 = datetime.fromtimestamp(now, IST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    for sym, samples in _day_ticks(runtime, now).items():
        rows = []
        times = [s[0] for s in samples]
        for slot in range(FIRST_SLOT, LAST_SLOT + 1, BAR // 60):
            start = day0 + slot * 60
            i, j = _edge(times, start), _edge(times, start + BAR)
            if i is None or j is None or times[j] > now:
                continue
            t0, p0, v0, open0, hi0, lo0 = samples[i][:6]
            t1, p1, v1, _, hi1, lo1 = samples[j][:6]
            inside = [s[1] for s in samples[i:j + 1]]
            hi, lo = max(inside), min(inside)
            if slot == FIRST_SLOT:
                o = open0 or p0                                  # the session's official open
                vol = v1
                hi, lo = max(hi, hi1 or hi), min(lo, lo1 or lo)  # the day's extremes so far are this bar's
            else:
                o = p0
                vol = (v1 - v0) if v1 is not None and v0 is not None else None
                if hi1 and hi0 and hi1 > hi0:
                    hi = max(hi, hi1)                            # a new day high was printed inside the bar
                if lo1 and lo0 and lo1 < lo0:
                    lo = min(lo, lo1)
            if o and p1 and vol and vol > 0:
                rows.append((int(start), float(o), float(max(hi, o, p1)), float(min(lo, o, p1)), float(p1), float(vol)))
        if rows:
            out[sym] = rows
    return out


def live_lean(symbol: str, bar_start: int, runtime=None) -> Dict[str, Any]:
    """Mean 5-level depth lean over the bar's snapshots: +1 all bids, -1 all offers."""
    samples = _day_ticks(runtime, bar_start + 60, symbol).get(symbol, [])
    leans = [(s[6] - s[7]) / (s[6] + s[7]) for s in samples
             if bar_start <= s[0] <= bar_start + BAR and s[6] and s[7]]
    if len(leans) < LEAN_SAMPLES:
        return {"lean": None, "why": f"too few Upstox book snapshots in this bar ({len(leans)})"}
    return {"lean": round(sum(leans) / len(leans), 3), "samples": len(leans),
            "source": "Upstox 5-level depth, 2 snapshots a minute"}


def live_status() -> Dict[str, Any]:
    try:
        from . import service
        return service.read("radarfeed.json", {}) or {}
    except Exception:
        return {}


def _robust(values: List[float]):
    centre = median(values)
    return centre, max(R_MAD_FLOOR, 1.4826 * median(abs(v - centre) for v in values))


def scan(bars: Dict[str, List[tuple]]) -> Dict[str, Any]:
    """Every shock in the loaded window (each judged only against EARLIER sessions), its reversal watch and what the
    market-adjusted price did next. Pure function of the bars."""
    resid: Dict[str, Dict[int, float]] = {}
    by_bar: Dict[int, List[float]] = {}
    for sym, rows in bars.items():
        for ts, o, h, l, c, v in rows:
            by_bar.setdefault(ts, []).append(1e4 * math.log(c / o))
    market = {ts: median(rs) for ts, rs in by_bar.items() if len(rs) >= MIN_MARKET_STOCKS}
    shocks: List[dict] = []
    for sym, rows in bars.items():
        hist: Dict[int, List[tuple]] = {}            # slot -> [(day, residual, volume)] in day order
        res_of: Dict[int, float] = {}
        for ts, o, h, l, c, v in rows:
            if ts not in market:
                continue
            r = 1e4 * math.log(c / o) - market[ts]
            res_of[ts] = r
            prior = hist.setdefault(ist_slot(ts), [])
            past = prior[-MAX_SESSIONS:]
            if len(past) >= MIN_SESSIONS:
                centre, scale = _robust([p[1] for p in past])
                z = (r - centre) / scale
                rvol = v / median(p[2] for p in past)
                sign = 1 if r > 0 else -1
                if abs(r) >= R_MIN_BPS and sign * z >= Z_MIN and rvol >= RVOL_MIN and sign * (c - o) > 0:
                    big = sign * z >= BIG_Z and rvol >= BIG_RVOL and abs(r) >= BIG_R_BPS
                    shocks.append({"symbol": sym, "bar_start": ts, "day": ist_day(ts), "sign": sign, "open": o,
                                   "strength": "big" if big else "watch",
                                   "high": h, "low": l, "close": c, "volume": v, "residual_bps": round(r, 1),
                                   "z": round(z, 2), "rvol": round(rvol, 2), "prior_sessions": len(past)})
            prior.append((ist_day(ts), r, v))
        resid[sym] = res_of
    index = {sym: {r[0]: i for i, r in enumerate(rows)} for sym, rows in bars.items()}
    for s in shocks:
        rows, at = bars[s["symbol"]], index[s["symbol"]][s["bar_start"]]
        s["after"] = _forward(rows, at, s["day"], market)
        if s["sign"] > 0:
            s["watch"] = _watch(s, rows, at, resid[s["symbol"]], market)
    return {"shocks": shocks, "market_bars": len(market)}


def _forward(rows, at, day, market) -> Dict[str, Optional[float]]:
    """Market-adjusted move (bp) from this bar's close to the close k bars later, same session only."""
    out = {}
    for k in HORIZONS:
        j = at + k
        if j >= len(rows) or ist_day(rows[j][0]) != day or j - at != (rows[j][0] - rows[at][0]) // BAR:
            out[str(k * 15)] = None
            continue
        stock = 1e4 * math.log(rows[j][4] / rows[at][4])
        mkt = sum(market.get(rows[i][0], 0.0) for i in range(at + 1, j + 1))
        out[str(k * 15)] = round(stock - mkt, 1)
    return out


def _watch(s, rows, at, res_of, market, ofi_of=None) -> dict:
    """The short-reversal watch over the next WATCH_BARS consecutive bars of the shock's session."""
    peak, anchor = s["high"], s["open"]
    for k in range(1, WATCH_BARS + 1):
        j = at + k
        if j >= len(rows) or ist_day(rows[j][0]) != s["day"]:
            return {"state": "watching" if j >= len(rows) else "session ended", "bars_seen": k - 1}
        ts, o, h, l, c, v = rows[j]
        if (ts - s["bar_start"]) // BAR != k:
            return {"state": "data gap", "bars_seen": k - 1}
        if c <= anchor:
            return {"state": "ran through the pre-shock price", "bars_seen": k, "at": ts}
        ofi = ofi_of(ts) if ofi_of else None
        if (h <= peak and c < s["close"] and c <= peak - RETRACE * (peak - anchor) and c > anchor
                and (ofi is None or ofi <= -REVERSAL_OFI)):
            out = {"state": "confirmed", "bars_seen": k, "at": ts, "price": c, "peak": peak, "target_ref": anchor,
                   "retraced": round((peak - c) / (peak - anchor), 2) if peak > anchor else None,
                   "confirmation": "price + order book" if ofi is not None else "price only (no order-book data)",
                   "after": _forward(rows, j, s["day"], market)}
            if ofi is not None:
                out["ofi"] = round(ofi, 2)
            return out
        peak = max(peak, h)
    return {"state": "expired", "bars_seen": WATCH_BARS}


def history_check(shocks: List[dict], today: str, tier: str = "all") -> Dict[str, Any]:
    """What happened after past shocks (before today): the evidence for fading a rise, before costs."""
    def stats(values):
        vals = [v for v in values if v is not None]
        if not vals:
            return {"n": 0}
        return {"n": len(vals), "median_bps": round(median(vals), 1),
                "fell_share": round(sum(v < 0 for v in vals) / len(vals), 3)}
    past = [s for s in shocks if s["day"] < today and (tier == "all" or s["strength"] == tier)]
    up = [s for s in past if s["sign"] > 0]
    down = [s for s in past if s["sign"] < 0]
    conf = [s["watch"] for s in up if (s.get("watch") or {}).get("state") == "confirmed"]
    days = sorted({s["day"] for s in past})
    return {"sessions": len(days), "from": days[0] if days else None, "to": days[-1] if days else None,
            "up_shocks": len(up), "down_shocks": len(down),
            "after_up_shock": {m: stats([s["after"].get(m) for s in up]) for m in ("15", "30", "60")},
            "after_down_shock": {m: stats([s["after"].get(m) for s in down]) for m in ("15", "30", "60")},
            "reversal_confirmed": len(conf),
            "after_confirmed_reversal": {m: stats([c["after"].get(m) for c in conf]) for m in ("15", "30", "60")},
            "note": "market-adjusted moves in basis points from the bar's close, before costs and before the spread; "
                    "for a short, a negative move is the gain. Overlapping events, no out-of-sample split: a "
                    "description, not proof."}


# ---------------------------------------------------------------------------------------------- order book
def _book_rows(symbol: str, start: float, end: float, runtime=None) -> List[dict]:
    path = (runtime or data.RUNTIME) / "market_observations.db"
    if not path.exists():
        return []
    rows, seen = [], set()
    with data.readonly(path) as db:
        for r in db.execute("SELECT received_at, exchange_feed_at, bid, ask, cumulative_volume, payload FROM "
                            "observations WHERE instrument_id=? AND kind='book' AND source='ANGEL' AND received_at>=? "
                            "AND received_at<? ORDER BY received_at", ("NSE:CM:EQ:" + symbol, start, end)):
            feed = r["exchange_feed_at"]
            if feed is not None and feed in seen:            # the same exchange time twice: ignore the repeat
                continue
            seen.add(feed)
            try:
                p = json.loads(r["payload"] or "{}")
                bid, ask = float(r["bid"]), float(r["ask"])
                bq, aq = int(p["bid_qty"]), int(p["ask_qty"])
            except (TypeError, ValueError, KeyError):
                continue
            if 0 < bid < ask and bq > 0 and aq > 0:
                rows.append({"t": r["received_at"], "bid": bid, "ask": ask, "bq": bq, "aq": aq})
    return rows


def ofi_step(a: dict, b: dict) -> float:
    """One best-level transition (Cont, Kukanov & Stoikov 2014), quote adds and cancels included."""
    return ((b["bq"] if b["bid"] >= a["bid"] else 0) - (a["bq"] if b["bid"] <= a["bid"] else 0)
            - (b["aq"] if b["ask"] <= a["ask"] else 0) + (a["aq"] if b["ask"] >= a["ask"] else 0))


def minute_ofi(books: List[dict]) -> Optional[float]:
    """Normalised OFI of one minute's samples, or None when the minute's book is too sparse, wide or thin."""
    if len(books) < MIN_BOOK_SAMPLES:
        return None
    for b in books:
        if 1e4 * (b["ask"] - b["bid"]) / ((b["ask"] + b["bid"]) / 2) > MAX_SPREAD_BPS:
            return None
    if median(min(b["bid"] * b["bq"], b["ask"] * b["aq"]) for b in books) < MIN_DEPTH_NOTIONAL:
        return None
    depth = sum((b["bq"] + b["aq"]) / 2 for b in books) / len(books)
    return sum(ofi_step(a, b) for a, b in zip(books, books[1:])) / depth if depth else None


def bar_ofi(symbol: str, bar_start: int, runtime=None) -> Dict[str, Any]:
    """Mean per-minute normalised OFI over one 15-minute bar, from Angel One's sampled book."""
    rows = _book_rows(symbol, bar_start, bar_start + BAR, runtime)
    if not rows:
        return {"ofi": None, "why": "no order-book samples (only the stocks the fleet watches are streamed)"}
    minutes: Dict[int, List[dict]] = {}
    for r in rows:
        minutes.setdefault(int(r["t"] // 60), []).append(r)
    vals = [v for v in (minute_ofi(m) for m in minutes.values()) if v is not None]
    if len(vals) < 5:
        return {"ofi": None, "why": f"order book too sparse, wide or thin in this bar ({len(vals)} usable minutes)"}
    return {"ofi": round(sum(vals) / len(vals), 3), "minutes": len(vals)}


# ---------------------------------------------------------------------------------------------- NSE deals
def parse_deals(text: str, kind: str) -> List[dict]:
    rows = []
    for r in csv.DictReader(io.StringIO(text)):
        r = {(k or "").strip(): (v or "").strip() for k, v in r.items()}
        if not r.get("Symbol") or r.get("Date", "").upper().startswith("NO RECORD"):
            continue
        try:
            day = datetime.strptime(r["Date"], "%d-%b-%Y").date().isoformat()
            qty = int(float(r["Quantity Traded"].replace(",", "")))
            price = float(r["Trade Price / Wght. Avg. Price"].replace(",", ""))
            side = r["Buy/Sell"].upper()
        except (KeyError, ValueError):
            continue
        if side not in ("BUY", "SELL") or qty <= 0 or price <= 0:
            continue
        rows.append({"day": day, "symbol": r["Symbol"].upper(), "kind": kind, "client": r.get("Client Name", ""),
                     "side": side, "qty": qty, "price": price, "name": r.get("Security Name", ""),
                     "remarks": r.get("Remarks", "") if r.get("Remarks", "") not in ("-", "") else ""})
    return rows


def store_deals(rows: List[dict], now: float, path=None) -> int:
    """Insert new deals; a changed quantity or price for the same day/stock/client/side is kept as a revision."""
    new = 0
    with closing(_db(path)) as db, db:
        for r in rows:
            key = (r["day"], r["symbol"], r["kind"], r["client"], r["side"])
            old = db.execute("SELECT qty, price FROM nse_deals WHERE day=? AND symbol=? AND kind=? AND client=? AND "
                             "side=?", key).fetchone()
            if old is None:
                db.execute("INSERT INTO nse_deals VALUES(?,?,?,?,?,?,?,?,?,?,?,0)",
                           (*key, r["qty"], r["price"], r["name"], r["remarks"], now, now))
                new += 1
            elif (old["qty"], old["price"]) != (r["qty"], r["price"]):
                db.execute("UPDATE nse_deals SET qty=?, price=?, last_seen=?, revised=1 WHERE day=? AND symbol=? AND "
                           "kind=? AND client=? AND side=?", (r["qty"], r["price"], now, *key))
            else:
                db.execute("UPDATE nse_deals SET last_seen=? WHERE day=? AND symbol=? AND kind=? AND client=? AND "
                           "side=?", (now, *key))
    return new


def collect_deals(now: Optional[datetime] = None, force: bool = False, opener=None) -> Dict[str, Any]:
    """Download NSE's bulk and block deal files (public archive; NSE compiles them by 21:00 IST): every 30 minutes
    between 15:45 and 22:00 IST, otherwise at most every 6 hours."""
    now = now or datetime.now(IST)
    hm = now.strftime("%H:%M")
    gap = 1800 if "15:45" <= hm <= "22:00" else 6 * 3600
    if not force and time.time() - _DEALS["at"] < gap:
        return {"skipped": True}
    _DEALS["at"] = time.time()
    got, new = 0, 0
    try:
        for kind, url in NSE_FILES.items():
            raw = (opener or urllib.request.urlopen)(urllib.request.Request(url, headers=HEADERS), timeout=20).read(5_000_000)
            rows = parse_deals(raw.decode("utf-8", "replace"), kind)
            got += len(rows)
            new += store_deals(rows, time.time())
        _DEALS["error"] = None
    except Exception as exc:                      # NSE unreachable: keep what is stored, say so on the page
        _DEALS["error"] = f"{type(exc).__name__}: could not fetch NSE's deal files"
    return {"rows": got, "new": new, "error": _DEALS["error"]}


def deals(day: Optional[str] = None, path=None) -> Dict[str, Any]:
    with closing(_db(path)) as db:
        days = [r[0] for r in db.execute("SELECT DISTINCT day FROM nse_deals ORDER BY day DESC LIMIT 30")]
        day = day or (days[0] if days else None)
        rows = [dict(r) for r in db.execute("SELECT * FROM nse_deals WHERE day=? ORDER BY qty*price DESC", (day,))] if day else []
    sides: Dict[tuple, set] = {}
    for r in rows:
        sides.setdefault((r["symbol"], r["client"]), set()).add(r["side"])
    for r in rows:
        r["value"] = round(r["qty"] * r["price"], 2)
        r["both_sides"] = len(sides[(r["symbol"], r["client"])]) > 1      # bought AND sold: likely trading, not a stake
    return {"day": day, "days": days, "rows": rows, "error": _DEALS["error"]}


# ---------------------------------------------------------------------------------------------- the radar
def peak_view(symbol: str, day: str, runtime=None) -> Optional[Dict[str, Any]]:
    """The peak watch (peakwatch.py) of one stock for one session, from the radar's own 30-second snapshots, with the
    5-level book lean of the last 3 minutes. None when the stock had no spike that day (or no snapshots)."""
    noon = datetime.fromisoformat(day + "T12:00").replace(tzinfo=IST).timestamp()
    samples = _day_ticks(runtime, noon, symbol).get(symbol, [])
    if len(samples) < 20:
        return None
    bars = peakwatch.minute_bars([(s[0], s[1], s[2], s[4], s[5]) for s in samples])
    view = peakwatch.watch(bars)
    if view is None:
        return None
    last_t = samples[-1][0]
    leans = [(s[6] - s[7]) / (s[6] + s[7]) for s in samples if s[0] >= last_t - 180 and s[6] and s[7]]
    view["lean"] = round(sum(leans) / len(leans), 2) if len(leans) >= 4 else None
    view["as_of"] = last_t
    close = datetime.fromisoformat(day + "T15:30").replace(tzinfo=IST).timestamp()
    view["session_over"] = time.time() >= close
    return view


def radar(runtime=None, now: Optional[datetime] = None, path=None) -> Dict[str, Any]:
    """Today's alerts (live session) or the last session's, the reversal watches, the history check and the deals."""
    now = now or datetime.now(IST)
    key = archive_stamp(runtime)
    with _LOCK:
        if _CACHE["key"] != key or _CACHE["value"] is None:
            bars = load_bars(runtime)
            last = max((rows[-1][0] for rows in bars.values() if rows), default=0)
            _CACHE["value"], _CACHE["key"] = {**scan(bars), "last_ts": last, "stocks": len(bars),
                                              "live_used": dict(_LIVE_USED)}, key
        found = _CACHE["value"]
    today_live = found.get("live_used") or {}
    shocks, last_ts = found["shocks"], found["last_ts"]
    day = ist_day(last_ts) if last_ts else now.date().isoformat()
    todays = [s for s in shocks if s["day"] == day]
    alerts = []
    with closing(_db(path)) as db, db:
        for s in sorted(todays, key=lambda x: x["bar_start"], reverse=True):
            event_id = f"{s['symbol']}:{s['bar_start']}"
            row = db.execute("SELECT first_seen FROM bigplayer_alerts WHERE event_id=?", (event_id,)).fetchone()
            if row is None:
                first = time.time()
                db.execute("INSERT INTO bigplayer_alerts VALUES(?,?,?,?,?,?,?)",
                           (event_id, s["day"], s["symbol"], "UP" if s["sign"] > 0 else "DOWN", s["bar_start"],
                            first, json.dumps({k: s[k] for k in ("residual_bps", "z", "rvol")})))
            else:
                first = row["first_seen"]
            alerts.append(_card(s, event_id, first, runtime))
    likely = []
    views: Dict[str, Any] = {}
    placed = set()
    for a in alerts:          # newest first: the peak watch goes on each stock's latest rising card, and on its latest
        if a["direction"] != "UP":                    # BIG rising card too (the Big moves tab shows only those)
            continue
        slot = (a["symbol"], "any") if (a["symbol"], "any") not in placed else (a["symbol"], a["strength"])
        if slot in placed or (slot[1] != "any" and a["strength"] != "big"):
            continue
        placed.update({slot, (a["symbol"], a["strength"])} if slot[1] == "any" else {slot})
        if a["symbol"] not in views:
            try:
                views[a["symbol"]] = peak_view(a["symbol"], day, runtime)
            except Exception as exc:                  # the radar must never fail because of the peak watch
                views[a["symbol"]] = {"state": "error", "error": type(exc).__name__}
            pk = views[a["symbol"]] or {}
            if pk.get("state") in ("peak likely", "peak confirmed") and not pk.get("session_over"):
                c = pk["confirmed"] if pk["state"] == "peak confirmed" else pk["call"]
                likely.append({"symbol": a["symbol"], "at": c["at"], "top": pk["top"], "confirmed": pk["state"] == "peak confirmed"})
        a["peak"] = views[a["symbol"]]
    deal_doc = deals(path=path)
    by_stock = {}
    for a in alerts:
        by_stock.setdefault(a["symbol"], a)
    for r in deal_doc["rows"]:
        hit = by_stock.get(r["symbol"]) if r["day"] == day else None
        if hit:
            r["earlier_alert"] = {"bar_start": hit["bar_start"], "direction": hit["direction"]}
    return {"day": day, "last_bar": last_ts, "stocks": found["stocks"], "alerts": alerts,
            "history": {"big": history_check(shocks, day, "big"), "all": history_check(shocks, day)}, "deals": deal_doc,
            "rules": {"big_z": BIG_Z, "big_rvol": BIG_RVOL, "big_r_bps": BIG_R_BPS, "r_min_bps": R_MIN_BPS, "z_min": Z_MIN, "rvol_min": RVOL_MIN, "min_sessions": MIN_SESSIONS,
                      "shock_ofi": SHOCK_OFI, "reversal_ofi": REVERSAL_OFI, "retrace": RETRACE, "watch_bars": WATCH_BARS,
                      "lean_min": LEAN_MIN, "bar_minutes": 15},
            "live": {**live_status(), "today_bars": today_live},
            "peak_watch": {"likely": likely, "rule": {k: peakwatch.DEFAULTS[k] for k in ("spike", "run_minutes", "giveback",
                           "max_giveback", "min_minutes", "vol_fade", "last_signal")},
                           "confirm_rule": peakwatch.CONFIRM, "history": peakwatch.STATS},
            "not_traded": True}


def _card(s, event_id, first_seen, runtime) -> Dict[str, Any]:
    book = bar_ofi(s["symbol"], s["bar_start"], runtime)
    flow = book.get("ofi")
    if flow is None:
        lean = live_lean(s["symbol"], s["bar_start"], runtime)     # every radar stock, from the Upstox snapshots
        if lean.get("lean") is not None:
            book = lean
    if flow is not None:
        confirmed = s["sign"] * flow >= SHOCK_OFI
    else:
        confirmed = book.get("lean") is not None and s["sign"] * book["lean"] >= LEAN_MIN
    if confirmed:
        label = "UNUSUAL BUYING PRESSURE" if s["sign"] > 0 else "UNUSUAL SELLING PRESSURE"
    else:
        label = "PRICE/VOLUME SHOCK UP" if s["sign"] > 0 else "PRICE/VOLUME SHOCK DOWN"
    card = {"event_id": event_id, "symbol": s["symbol"], "bar_start": s["bar_start"], "first_seen": first_seen,
            "direction": "UP" if s["sign"] > 0 else "DOWN", "label": label + " · participant unknown",
            "strength": s["strength"],
            "flow_confirmed": confirmed, "book": book, "residual_bps": s["residual_bps"], "z": s["z"], "rvol": s["rvol"],
            "prior_sessions": s["prior_sessions"], "open": s["open"], "close": s["close"], "high": s["high"],
            "after": s["after"]}
    if s["sign"] > 0:
        w = s.get("watch") or {}
        if w.get("state") == "confirmed" and book.get("ofi") is not None:
            # the price-only confirmation, re-checked against the order book where it was sampled
            conf = bar_ofi(s["symbol"], w["at"], runtime).get("ofi")
            if conf is not None and conf > -REVERSAL_OFI:
                w = {**w, "state": "price turned, order book did not confirm", "ofi": round(conf, 2)}
            elif conf is not None:
                w = {**w, "confirmation": "price + order book", "ofi": round(conf, 2)}
        elif w.get("state") == "confirmed" and book.get("lean") is not None:
            conf = live_lean(s["symbol"], w["at"], runtime).get("lean")
            if conf is not None and conf > -LEAN_MIN:
                w = {**w, "state": "price turned, order book did not confirm", "lean": conf}
            elif conf is not None:
                w = {**w, "confirmation": "price + order book (depth lean)", "lean": conf}
        card["reversal"] = w
    return card
