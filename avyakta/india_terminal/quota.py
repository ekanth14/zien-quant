"""Per-provider data-request allowances shared by every Avyakta process (multi-provider plan, section 4).

One limiter owns every authenticated data attempt per provider account. Each provider has its own lanes, e.g. Angel
One quotes, history and logins, or Dhan quotes, history and account calls. FYERS keeps its installed guard
(fyers_limits.py, 40 a minute and 4,500 a day with a 2,000-request trading reserve).
A lane enforces every window it has at once: the even spacing between requests (the per-second limit), a sliding
minute and hour, and the IST calendar day. A slot is reserved atomically (SQLite BEGIN IMMEDIATE, shared by all
processes) before the caller waits for it, so concurrent workers can never race past a limit.

* Priorities follow the dispatch order: exit evidence, open marks, candidate entry evidence, charts / scanner, shadow
  comparisons, backfill. Bulk work (charts and below) never takes the last `reserve` share of a window, so urgent
  paper-position work always finds room. Bulk work that would have to wait longer than allowed is deferred
  (QuotaBusy) without reserving anything.
* A provider-confirmed throttle (HTTP 429, Angel One's 403 "exceeding access rate", Dhan DH-904 / 805) pauses that
  lane for every process and lowers its per-minute ceiling for the rest of the day. A server Retry-After is honoured.
* Broker-published limits are hard ceilings: local settings (config/india.json market_data.lanes) can only lower them.
* Clock-safe: a slot recorded "in the future" after the wall clock stepped back counts as now, never as free room.

No secrets are stored here: provider name, lane, timestamps, counts and the endpoint path only.
"""
from __future__ import annotations

import json
import math
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, Optional

from . import fyers_limits
from .market import CONFIG, IST, RUNTIME

PRIORITY = {"exit": 0, "book": 0, "auth": 0, "mark": 1, "entry": 2, "smoke": 2, "chart": 3, "scanner": 3, "general": 3,
            "shadow": 4, "backfill": 5}
URGENT = 2                       # priorities up to this rank may use a window's reserve
STRIKE_SCALE = ((6, 0.4), (3, 0.6), (1, 0.8))     # throttles today -> share of the per-minute ceiling kept

# Initial app ceilings (plan section 4, "Initial app ceilings"). `spacing` is the minimum seconds between requests.
DEFAULT_LANES: Dict[str, dict] = {
    "ANGEL:quote": {"spacing": 1.15, "minute": 45, "hour": 2500, "day": 3500, "reserve": 0.25},
    "ANGEL:history": {"spacing": 0.45, "minute": 120, "hour": 3500, "day": 6000, "reserve": 0.25},
    "ANGEL:auth": {"spacing": 2.0, "minute": 5, "hour": 30, "day": 60, "reserve": 0.0},
    "DHAN:quote": {"spacing": 1.15, "minute": 45, "hour": None, "day": 3000, "reserve": 0.25},
    "DHAN:history": {"spacing": 0.35, "minute": 150, "hour": 8000, "day": 12000, "reserve": 0.25},
    "DHAN:auth": {"spacing": 1.0, "minute": 10, "hour": 60, "day": 200, "reserve": 0.0},
    # Upstox publishes 50/s, 500/min and 2,000 per 30 minutes, per API and per user. Lanes have no 30-minute window, so
    # the hour is held at 1,800: no 30 minutes can then exceed 2,000. Quotes carry 500 stocks a request.
    "UPSTOX:quote": {"spacing": 0.25, "minute": 200, "hour": 1800, "day": 20000, "reserve": 0.25},
    "UPSTOX:history": {"spacing": 0.25, "minute": 200, "hour": 1800, "day": 20000, "reserve": 0.25},
    "UPSTOX:intraday": {"spacing": 0.25, "minute": 200, "hour": 1800, "day": 20000, "reserve": 0.25},
    "UPSTOX:auth": {"spacing": 1.0, "minute": 20, "hour": 200, "day": 1000, "reserve": 0.0},
}
# Published broker limits (hard ceilings). Where two official pages disagree the stricter value is used:
# Angel One quote 1/s (endpoint announcement) vs 10/s (general table); Dhan Data API 20,000/day (product page) vs
# 1,00,000/day (API announcement). Sources and revisions: docs/MULTI_PROVIDER_MARKET_DATA.md.
PUBLISHED: Dict[str, dict] = {
    "ANGEL:quote": {"second": 1, "minute": 500, "hour": 5000, "day": None},
    "ANGEL:history": {"second": 3, "minute": 180, "hour": 5000, "day": None},
    "ANGEL:auth": {"second": 1, "minute": None, "hour": None, "day": None},
    "DHAN:quote": {"second": 1, "minute": None, "hour": None, "day": None},
    "DHAN:history": {"second": 5, "minute": None, "hour": None, "day": 20000},
    "DHAN:auth": {"second": 20, "minute": None, "hour": None, "day": None},
    "UPSTOX:quote": {"second": 50, "minute": 500, "hour": None, "day": None},
    "UPSTOX:history": {"second": 50, "minute": 500, "hour": None, "day": None},
    "UPSTOX:intraday": {"second": 50, "minute": 500, "hour": None, "day": None},
    "UPSTOX:auth": {"second": 50, "minute": 500, "hour": None, "day": None},
}
WINDOWS = (("minute", 60.0), ("hour", 3600.0))


class QuotaBusy(fyers_limits.FyersDataBusy):
    """The slot is further away than the caller may wait (a throttle pause, a full window, bulk work kept out of the
    reserve). Nothing was reserved. Subclass of FyersDataBusy so every existing 'data paused, retry soon' handler
    (the fleet's main loop, the chart feed) treats another provider's pause the same way."""

    def __init__(self, message: str, retry_at: Optional[float] = None):
        super().__init__(message)
        self.retry_at = retry_at


class QuotaExhausted(fyers_limits.FyersDataQuotaError):
    """The lane's daily allowance (or the bulk share of it) is used up until the next IST day."""


_LOCAL = threading.RLock()
_READY: Dict[str, bool] = {}


def db_path(runtime: Optional[Path] = None) -> Path:
    return Path(runtime or RUNTIME) / "market_data.db"


def _connect(runtime: Optional[Path] = None) -> sqlite3.Connection:
    path = db_path(runtime)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(str(path), timeout=15, isolation_level=None)
    db.row_factory = sqlite3.Row
    if not _READY.get(str(path)):
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript("""
            CREATE TABLE IF NOT EXISTS quota_slots(provider TEXT, lane TEXT, at REAL, made REAL, priority INTEGER, endpoint TEXT);
            CREATE INDEX IF NOT EXISTS quota_slots_i ON quota_slots(provider, lane, at);
            CREATE TABLE IF NOT EXISTS quota_day(provider TEXT, lane TEXT, day TEXT, used INTEGER DEFAULT 0,
                bulk INTEGER DEFAULT 0, PRIMARY KEY(provider, lane, day));
            CREATE TABLE IF NOT EXISTS quota_state(provider TEXT, lane TEXT, cooldown_until REAL DEFAULT 0,
                strikes INTEGER DEFAULT 0, strikes_day TEXT, last_throttle_at REAL, retry_after REAL, reported TEXT,
                PRIMARY KEY(provider, lane));
            CREATE TABLE IF NOT EXISTS quota_counts(provider TEXT, endpoint TEXT, day TEXT, kind TEXT, n INTEGER,
                PRIMARY KEY(provider, endpoint, day, kind));
            CREATE TABLE IF NOT EXISTS provider_health(provider TEXT PRIMARY KEY, last_ok_at REAL, last_ok_endpoint TEXT,
                last_error_at REAL, last_error_kind TEXT, last_error TEXT, errors_in_row INTEGER DEFAULT 0, updated_at REAL);
            CREATE TABLE IF NOT EXISTS provider_events(id INTEGER PRIMARY KEY, at REAL, provider TEXT, lane TEXT,
                kind TEXT, detail TEXT);
        """)
        _READY[str(path)] = True
    return db


@contextmanager
def _tx(runtime: Optional[Path] = None):
    with _LOCAL, closing(_connect(runtime)) as db:
        db.execute("BEGIN IMMEDIATE")
        try:
            yield db
            db.execute("COMMIT")
        except BaseException:
            db.execute("ROLLBACK")
            raise


def day_key(ts: Optional[float] = None) -> str:
    return datetime.fromtimestamp(time.time() if ts is None else ts, IST).date().isoformat()


def next_day_start(ts: float) -> float:
    d = datetime.fromtimestamp(ts, IST).date() + timedelta(days=1)
    return datetime(d.year, d.month, d.day, tzinfo=IST).timestamp()


def lane_limits(lane: str, cfg: Optional[dict] = None) -> dict:
    """The effective ceilings of a lane: local settings (defaults, then config market_data.lanes) clamped to the
    provider's published limits. `spacing` is at least 1 / published-per-second."""
    base = dict(DEFAULT_LANES.get(lane) or {"spacing": 1.0, "minute": 30, "hour": None, "day": 1000, "reserve": 0.25})
    over = ((cfg if cfg is not None else CONFIG.get("market_data") or {}).get("lanes") or {}).get(lane) or {}
    for k in ("spacing", "minute", "hour", "day", "reserve"):
        if k in over and over[k] is not None:
            try:
                base[k] = float(over[k]) if k in ("spacing", "reserve") else int(over[k])
            except (TypeError, ValueError):
                pass
    pub = PUBLISHED.get(lane) or {}
    if pub.get("second"):
        base["spacing"] = max(float(base.get("spacing") or 0), 1.0 / float(pub["second"]))
    for k in ("minute", "hour", "day"):
        if pub.get(k):
            base[k] = min(int(base[k]), int(pub[k])) if base.get(k) else int(pub[k])
    base["reserve"] = min(0.9, max(0.0, float(base.get("reserve") or 0)))
    base["published"] = pub
    return base


def _scaled_minute(lim: dict, strikes: int) -> Optional[int]:
    m = lim.get("minute")
    if not m:
        return m
    for after, share in STRIKE_SCALE:
        if strikes >= after:
            return max(1, int(m * share))
    return int(m)


def _state(db, provider: str, lane: str, today: str) -> dict:
    row = db.execute("SELECT * FROM quota_state WHERE provider=? AND lane=?", (provider, lane)).fetchone()
    st = dict(row) if row else {"cooldown_until": 0.0, "strikes": 0, "strikes_day": today}
    if st.get("strikes_day") != today:
        st["strikes"] = 0
    return st


def _slots(db, provider: str, lane: str, now: float) -> list:
    """Effective times of the lane's slots in the last hour. A slot reserved while the wall clock read later than it
    does now (the clock stepped back) is shifted back by that step, so it neither frees room early nor blocks the
    lane for the size of the step; a slot reserved for later (a caller waiting its turn) keeps its time."""
    rows = db.execute("SELECT at, made FROM quota_slots WHERE provider=? AND lane=? AND at>?",
                      (provider, lane, now - 4200)).fetchall()
    out = []
    for at, made in rows:
        shift = max(0.0, float(made if made is not None else at) - now)
        out.append(float(at) - shift)
    return sorted(out)


def _earliest(db, provider: str, lane: str, lim: dict, now: float, rank: int, cost: int, st: dict) -> tuple:
    """(when the request could go, why it is limited, exhausted?) honouring every window and the reserve."""
    bulk = rank > URGENT
    keep = 1.0 - lim["reserve"] if bulk else 1.0
    why, when = "", now
    cool = float(st.get("cooldown_until") or 0)
    if cool > when:
        when, why = cool, "throttle pause"
    stamps = _slots(db, provider, lane, now)
    if stamps:
        gap = stamps[-1] + float(lim["spacing"])
        if gap > when:
            when, why = gap, why or "even spacing"
    day = db.execute("SELECT used, bulk FROM quota_day WHERE provider=? AND lane=? AND day=?",
                     (provider, lane, day_key(now))).fetchone()
    used = int(day["used"]) if day else 0
    if lim.get("day"):
        cap = int(lim["day"] * keep)
        if used + cost > cap:
            return next_day_start(now), ("bulk share of the daily allowance used" if bulk and used + cost <= lim["day"]
                                         else "daily allowance used"), True
    minute = _scaled_minute(lim, int(st.get("strikes") or 0))
    for name, span in WINDOWS:
        limit = minute if name == "minute" else lim.get(name)
        if not limit:
            continue
        cap = max(1, int(limit * keep))
        # Slots inside the window that ends `span` after the candidate time: pushed later until it fits.
        for _ in range(3):
            inside = [x for x in stamps if x > when - span]
            if len(inside) + cost <= cap:
                break
            k = len(inside) + cost - cap                     # slots that must age out of the window first
            free_at = inside[k - 1] + span + 0.05
            if free_at <= when:
                break
            when, why = free_at, f"{name} window full"
    return when, why, False


def acquire(provider: str, lane: str, *, priority: str = "general", endpoint: str = "", cost: int = 1,
            max_wait: Optional[float] = None, runtime: Optional[Path] = None, cfg: Optional[dict] = None,
            clock=time.time, sleep=time.sleep) -> float:
    """Reserve `cost` request slots on provider:lane, then wait for them. Returns the reserved time.
    max_wait (seconds, or fyers_limits.MAX_WAIT when None): a slot further away raises QuotaBusy and reserves
    nothing. A used-up day raises QuotaExhausted."""
    key = f"{provider}:{lane}"
    lim = lane_limits(key, cfg)
    rank = PRIORITY.get(priority, PRIORITY["general"])
    if max_wait is None:
        max_wait = fyers_limits.MAX_WAIT.get()
    cost = max(1, int(cost))
    with _tx(runtime) as db:
        now = clock()
        today = day_key(now)
        st = _state(db, provider, lane, today)
        when, why, exhausted = _earliest(db, provider, lane, lim, now, rank, cost, st)
        if exhausted:
            _count(db, provider, endpoint or lane, today, "denied")
            raise QuotaExhausted(f"{provider} {lane}: {why} ({lim.get('day'):,} a day); resumes "
                                 f"{datetime.fromtimestamp(when, IST):%d %b %H:%M} IST")
        if max_wait is not None and when - now > max_wait:
            _count(db, provider, endpoint or lane, today, "deferred")
            raise QuotaBusy(f"{provider} {lane}: {why} for {when - now:.0f} s", retry_at=when)
        for i in range(cost):
            db.execute("INSERT INTO quota_slots VALUES(?,?,?,?,?,?)",
                       (provider, lane, when + i * float(lim["spacing"]), now, rank, endpoint[:80]))
        db.execute("INSERT INTO quota_day(provider, lane, day, used, bulk) VALUES(?,?,?,?,?) "
                   "ON CONFLICT(provider, lane, day) DO UPDATE SET used=used+excluded.used, bulk=bulk+excluded.bulk",
                   (provider, lane, today, cost, cost if rank > URGENT else 0))
        _count(db, provider, endpoint or lane, today, "charged", cost)
        if int(now * 10) % 97 == 0:
            db.execute("DELETE FROM quota_slots WHERE at<?", (now - 4200,))
    delay = when - clock()
    if delay > 0:
        sleep(delay)
    return when


def refund(provider: str, lane: str, endpoint: str = "", runtime: Optional[Path] = None, clock=time.time) -> None:
    """Give back the slot of a request that never reached the provider (no DNS, no route, connection refused: the
    Mac waking from sleep without a network). Until 4 Dec 2026 such failures still counted: an overnight backfill
    used Angel One's whole login allowance (60 a day) on logins that never left the Mac."""
    try:
        with _tx(runtime) as db:
            today = day_key(clock())
            row = db.execute("SELECT rowid FROM quota_slots WHERE provider=? AND lane=? ORDER BY made DESC, at DESC LIMIT 1",
                             (provider, lane)).fetchone()
            if row:
                db.execute("DELETE FROM quota_slots WHERE rowid=?", (row[0],))
            db.execute("UPDATE quota_day SET used=MAX(0, used-1) WHERE provider=? AND lane=? AND day=?",
                       (provider, lane, today))
            db.execute("UPDATE quota_counts SET n=MAX(0, n-1) WHERE provider=? AND endpoint=? AND day=? AND kind='charged'",
                       (provider, (endpoint or lane)[:80], today))
            _count(db, provider, endpoint or lane, today, "refunded")
    except sqlite3.Error:
        pass


def _count(db, provider: str, endpoint: str, day: str, kind: str, n: int = 1) -> None:
    db.execute("INSERT INTO quota_counts VALUES(?,?,?,?,?) ON CONFLICT(provider, endpoint, day, kind) "
               "DO UPDATE SET n=n+excluded.n", (provider, endpoint[:80], day, kind, n))


def count(provider: str, endpoint: str, kind: str, n: int = 1, runtime: Optional[Path] = None, clock=time.time) -> None:
    """Record a request that cost nothing (kind 'cached' or 'coalesced') or any other per-endpoint tally."""
    try:
        with _tx(runtime) as db:
            _count(db, provider, endpoint, day_key(clock()), kind, n)
    except sqlite3.Error:
        pass


def note_throttled(provider: str, lane: str, retry_after: Optional[float] = None, detail: str = "",
                   runtime: Optional[Path] = None, clock=time.time) -> float:
    """A provider-confirmed throttle: every process pauses this lane (61 s, then 3 and 5 minutes as they repeat, or
    the server's Retry-After if longer) and the per-minute ceiling drops for the rest of the IST day. Returns the
    pause in seconds."""
    with _tx(runtime) as db:
        now = clock()
        today = day_key(now)
        st = _state(db, provider, lane, today)
        strikes = int(st.get("strikes") or 0) + 1
        pause = 61.0 if strikes <= 2 else 180.0 if strikes <= 5 else 300.0
        if retry_after:
            pause = max(pause, float(retry_after))
        until = max(float(st.get("cooldown_until") or 0), now + pause)
        db.execute("INSERT INTO quota_state(provider, lane, cooldown_until, strikes, strikes_day, last_throttle_at, "
                   "retry_after) VALUES(?,?,?,?,?,?,?) ON CONFLICT(provider, lane) DO UPDATE SET "
                   "cooldown_until=excluded.cooldown_until, strikes=excluded.strikes, strikes_day=excluded.strikes_day, "
                   "last_throttle_at=excluded.last_throttle_at, retry_after=excluded.retry_after",
                   (provider, lane, until, strikes, today, now, retry_after))
        _count(db, provider, lane, today, "throttled")
        db.execute("INSERT INTO provider_events(at, provider, lane, kind, detail) VALUES(?,?,?,?,?)",
                   (now, provider, lane, "throttled", detail[:200]))
        return until - now


def note_reported(provider: str, lane: str, reported: dict, runtime: Optional[Path] = None) -> None:
    """A provider-reported counter (e.g. a remaining-requests header), kept apart from the app's own counter."""
    try:
        with _tx(runtime) as db:
            db.execute("INSERT INTO quota_state(provider, lane, reported) VALUES(?,?,?) ON CONFLICT(provider, lane) "
                       "DO UPDATE SET reported=excluded.reported", (provider, lane, json.dumps({**reported, "at": time.time()})))
    except sqlite3.Error:
        pass


def note_health(provider: str, ok: bool, endpoint: str = "", kind: str = "", detail: str = "",
                runtime: Optional[Path] = None, clock=time.time) -> None:
    """Last successful response / last failure of a provider (shown in System -> Data providers)."""
    try:
        with _tx(runtime) as db:
            now = clock()
            if ok:
                db.execute("INSERT INTO provider_health(provider, last_ok_at, last_ok_endpoint, errors_in_row, updated_at) "
                           "VALUES(?,?,?,0,?) ON CONFLICT(provider) DO UPDATE SET last_ok_at=excluded.last_ok_at, "
                           "last_ok_endpoint=excluded.last_ok_endpoint, errors_in_row=0, updated_at=excluded.updated_at",
                           (provider, now, endpoint[:80], now))
            else:
                db.execute("INSERT INTO provider_health(provider, last_error_at, last_error_kind, last_error, errors_in_row, "
                           "updated_at) VALUES(?,?,?,?,1,?) ON CONFLICT(provider) DO UPDATE SET "
                           "last_error_at=excluded.last_error_at, last_error_kind=excluded.last_error_kind, "
                           "last_error=excluded.last_error, errors_in_row=errors_in_row+1, updated_at=excluded.updated_at",
                           (provider, now, kind[:40], detail[:200], now))
                db.execute("INSERT INTO provider_events(at, provider, lane, kind, detail) VALUES(?,?,?,?,?)",
                           (now, provider, "", kind[:40], detail[:200]))
    except sqlite3.Error:
        pass


def snapshot(provider: str, runtime: Optional[Path] = None, cfg: Optional[dict] = None, clock=time.time) -> dict:
    """Read-only view for the System page: per lane the app's remaining allowance in every window, the pause and the
    reason, plus today's charged / denied / cached / coalesced counts per endpoint and the provider's health."""
    out = {"provider": provider, "lanes": {}, "endpoints": {}, "health": {}, "counter": "app"}
    try:
        with closing(_connect(runtime)) as db:
            now = clock()
            today = day_key(now)
            for key in [k for k in DEFAULT_LANES if k.startswith(provider + ":")]:
                lane = key.split(":", 1)[1]
                lim = lane_limits(key, cfg)
                st = _state(db, provider, lane, today)
                day = db.execute("SELECT used, bulk FROM quota_day WHERE provider=? AND lane=? AND day=?",
                                 (provider, lane, today)).fetchone()
                stamps = _slots(db, provider, lane, now)
                used = {name: sum(1 for x in stamps if now - span < x) for name, span in WINDOWS}
                minute = _scaled_minute(lim, int(st.get("strikes") or 0))
                reported = None
                try:
                    reported = json.loads(st.get("reported") or "null")
                except (TypeError, ValueError):
                    reported = None
                out["lanes"][lane] = {
                    "spacing_s": lim["spacing"], "reserve": lim["reserve"],
                    "minute": {"limit": minute, "used": used["minute"],
                               "remaining": None if not minute else max(0, minute - used["minute"])},
                    "hour": {"limit": lim.get("hour"), "used": used["hour"],
                             "remaining": None if not lim.get("hour") else max(0, lim["hour"] - used["hour"])},
                    "day": {"limit": lim.get("day"), "used": int(day["used"]) if day else 0,
                            "remaining": None if not lim.get("day") else max(0, lim["day"] - (int(day["used"]) if day else 0))},
                    "published": lim["published"], "strikes": int(st.get("strikes") or 0),
                    "paused_s": max(0.0, float(st.get("cooldown_until") or 0) - now),
                    "retry_after": st.get("retry_after"), "provider_reported": reported}
            for r in db.execute("SELECT endpoint, kind, n FROM quota_counts WHERE provider=? AND day=?", (provider, today)):
                out["endpoints"].setdefault(r["endpoint"], {})[r["kind"]] = r["n"]
            h = db.execute("SELECT * FROM provider_health WHERE provider=?", (provider,)).fetchone()
            out["health"] = dict(h) if h else {}
            out["events"] = [dict(r) for r in db.execute(
                "SELECT at, lane, kind, detail FROM provider_events WHERE provider=? ORDER BY id DESC LIMIT 8", (provider,))]
    except sqlite3.Error as exc:
        out["error"] = type(exc).__name__
    return out


def paused(provider: str, runtime: Optional[Path] = None, clock=time.time) -> float:
    """Seconds until the most-paused lane of a provider resumes (0 when none is paused)."""
    try:
        with closing(_connect(runtime)) as db:
            row = db.execute("SELECT max(cooldown_until) FROM quota_state WHERE provider=?", (provider,)).fetchone()
            return max(0.0, float(row[0] or 0) - clock())
    except sqlite3.Error:
        return 0.0


def prune(runtime: Optional[Path] = None, keep_days: int = 30) -> None:
    with _tx(runtime) as db:
        now = time.time()
        db.execute("DELETE FROM quota_slots WHERE at<?", (now - 4200,))
        db.execute("DELETE FROM provider_events WHERE at<?", (now - keep_days * 86400,))
        cutoff = (datetime.now(IST).date() - timedelta(days=keep_days)).isoformat()
        db.execute("DELETE FROM quota_counts WHERE day<?", (cutoff,))
        db.execute("DELETE FROM quota_day WHERE day<?", (cutoff,))


def finite(x) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)
