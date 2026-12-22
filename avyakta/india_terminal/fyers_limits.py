"""Conservative FYERS Standard data-API pacing shared by Avyakta worker processes.

FYERS Standard currently allows 50 data requests/minute and 5,000/day. Keep headroom
for requests made outside this installation and serialize reservations through one
runtime file so the server, chartfeed, and universe workers share the same budget.
Prime users can override the two limits in the worker environment after confirming
their plan's current limits.

40 a minute by default (45 until 1 Dec 2026, when FYERS refused seven times while a morning candle catch-up and
the START ALL checks ran together near that pace).
"""
from __future__ import annotations

import contextvars
import json
import os
import tempfile
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path

from .market import IST, RUNTIME, session

try:
    import fcntl
except ImportError:  # pragma: no cover - macOS/Linux use fcntl; Windows uses the local lock.
    fcntl = None


class FyersDataQuotaError(RuntimeError):
    """The conservative local daily FYERS data allowance has been reserved."""


class FyersDataBusy(RuntimeError):
    """A request made with MAX_WAIT set would have had to wait longer than that (a rate-limit pause, a full minute):
    nothing was reserved. The fleet's main loop uses it to check open positions with Yahoo prices meanwhile."""


# Seconds a request may wait for its slot before FyersDataBusy is raised instead (None: wait as long as needed).
# The trading fleet sets it around the requests of its main loop (fleet.Fleet.fast); asyncio.to_thread carries it
# into the worker thread.
MAX_WAIT = contextvars.ContextVar("fyers_max_wait", default=None)


_LOCAL_LOCK = threading.RLock()
_PROCESS_PRIORITY = "normal"


def set_process_priority(priority: str) -> None:
    """Mark this process's data requests as "low" priority (the Desk chart feed, universe backfills) or "normal"
    (the trading fleet, checks). During market hours low-priority requests leave the fleet a share of every minute
    and a daily reserve, so charts and backfills can never use up the data the automated trading needs."""
    global _PROCESS_PRIORITY
    _PROCESS_PRIORITY = "low" if str(priority).lower() == "low" else "normal"


def _positive_env(name: str, default: int, maximum: int) -> int:
    try:
        return max(1, min(maximum, int(os.getenv(name, str(default)))))
    except (TypeError, ValueError):
        return default


def _nonnegative_env(name: str, default: int, maximum: int) -> int:
    try:
        return max(0, min(maximum, int(os.getenv(name, str(default)))))
    except (TypeError, ValueError):
        return min(default, maximum)


def _limits() -> dict:
    rpm = _positive_env("FYERS_DATA_REQ_PER_MINUTE", 40, 500)
    cap = _positive_env("FYERS_DATA_REQ_PER_DAY", 4500, 500000)
    return {"rpm": rpm, "cap": cap,
            "reserve": _nonnegative_env("FYERS_DATA_TRADING_RESERVE", 2000, cap),
            "low_rpm": min(rpm, _positive_env("FYERS_DATA_LOW_PER_MINUTE", 20, 500))}


def slowed(lim: dict, strikes: int) -> tuple:
    """The per-minute rate after FYERS answered 'rate limited' (HTTP 429) today: the app stays slower for the rest of
    the day instead of resuming at full speed and being refused again. On 1 Dec 2026 five refusals between 09:08 and
    09:30 held the fleet's first stock choice up from 09:20 to 09:36. At most 35 a minute after the first refusal,
    25 after the third, 15 after the sixth; charts and backfills then get at most a third, so the fleet comes first.
    Returns (requests a minute, low-priority requests a minute)."""
    rpm = lim["rpm"]
    for after, cap in ((6, 15), (3, 25), (1, 35)):
        if strikes >= after:
            rpm = min(rpm, cap)
            break
    low = min(lim["low_rpm"], max(1, rpm // 3)) if strikes else lim["low_rpm"]
    return rpm, low


def _earliest(state: dict, rpm: int, now: float, recent: list | None = None) -> float:
    """When the next request may go: after the last reserved slot plus the even gap, after a rate-limit pause, and
    with at most `rpm` requests in any 60 seconds."""
    if recent is None:
        recent = sorted(float(x) for x in state.get("requests", []) if float(x) >= now - 60.0)
    wait_until = max(now, float(state.get("last_slot", 0.0)) + 60.0 / rpm, float(state.get("cooldown_until", 0.0)))
    if len(recent) >= rpm:
        wait_until = max(wait_until, recent[-rpm] + 60.05)
    return wait_until


def trading_hours(now: datetime | None = None) -> bool:
    """09:00-15:35 IST on an NSE session day: when the fleet's share of the data allowance is protected."""
    now = (now or datetime.now(IST)).astimezone(IST)
    try:
        open_day = session(now)["open"] is not None
    except Exception:
        open_day = now.weekday() < 5
    minute = now.hour * 60 + now.minute
    return open_day and 9 * 60 <= minute < 15 * 60 + 35


@contextmanager
def _budget(root: Path):
    """The shared budget, read and written back atomically under one exclusive lock for all app processes."""
    root.mkdir(parents=True, exist_ok=True)
    state_path = root / "fyers_data_api_budget.json"
    lock_path = root / "fyers_data_api_budget.lock"
    with _LOCAL_LOCK:
        with lock_path.open("a+", encoding="utf-8") as lock:
            if fcntl is not None:
                fcntl.flock(lock.fileno(), fcntl.LOCK_EX)
            try:
                try:
                    state = json.loads(state_path.read_text(encoding="utf-8"))
                except (OSError, ValueError, TypeError):
                    state = {}
                if not isinstance(state, dict):
                    state = {}
                day = datetime.now(IST).date().isoformat()
                if state.get("day") != day:
                    state = {"day": day, "used": 0, "last_slot": 0.0, "requests": []}
                before = json.dumps(state, sort_keys=True)
                yield state
                if json.dumps(state, sort_keys=True) != before:
                    fd, temporary = tempfile.mkstemp(prefix="fyers-budget-", dir=str(root))
                    try:
                        with os.fdopen(fd, "w", encoding="utf-8") as stream:
                            json.dump(state, stream)
                        os.replace(temporary, state_path)
                    finally:
                        try:
                            os.unlink(temporary)
                        except FileNotFoundError:
                            pass
            finally:
                if fcntl is not None:
                    fcntl.flock(lock.fileno(), fcntl.LOCK_UN)


def acquire_data_api_slot(runtime: Path | None = None, priority: str | None = None, endpoint: str | None = None) -> None:
    """Reserve a request slot at a safe Standard-plan rate across app processes.

    The default is 40/minute and 4,500/day, leaving margin below FYERS's Standard
    limits for other clients and non-dashboard requests. Each reservation is saved
    before waiting, so concurrent workers cannot race past the local cap. With MAX_WAIT
    set, a slot further away than that is not reserved: FyersDataBusy is raised.

    Low-priority processes (set_process_priority) get at most FYERS_DATA_LOW_PER_MINUTE (20) of the per-minute
    slots during market hours, and none of the last FYERS_DATA_TRADING_RESERVE (2,000) requests of the day before
    15:35 IST. After a FYERS rate-limit reply every process waits out the same pause (note_rate_limited).
    endpoint (e.g. "data/quotes", "data/depth", "data/history"): today's requests are also counted per endpoint, the
    baseline the multi-provider plan compares new routes against.
    """
    root = Path(runtime or RUNTIME)
    low = (priority or _PROCESS_PRIORITY) == "low"
    lim = _limits()
    while True:
        pause = 0.0
        with _budget(root) as state:
            now = time.time()
            rpm, low_rpm = slowed(lim, int(state.get("strikes", 0)))
            used = int(state.get("used", 0))
            if used >= lim["cap"]:
                next_day = (datetime.now(IST).date() + timedelta(days=1)).isoformat()
                raise FyersDataQuotaError(
                    f"Local FYERS data allowance ({lim['cap']:,} requests) reached; resumes on {next_day} IST."
                )
            protected = low and trading_hours()
            if protected and lim["reserve"] and used >= lim["cap"] - lim["reserve"]:
                raise FyersDataQuotaError(
                    f"Chart and backfill data requests wait until 15:35 IST: the last {lim['reserve']:,} of today's "
                    f"{lim['cap']:,} FYERS data requests are kept for the trading fleet."
                )
            recent = sorted(float(x) for x in state.get("requests", []) if float(x) >= now - 60.0)
            low_recent = sorted(float(x) for x in state.get("low_requests", []) if float(x) >= now - 60.0)
            if protected and len(low_recent) >= low_rpm:
                pause = low_recent[-low_rpm] + 60.05 - now      # wait without holding a slot
            else:
                wait_until = _earliest(state, rpm, now, recent)
                limit = MAX_WAIT.get()
                if limit is not None and wait_until - now > limit:
                    raise FyersDataBusy(f"FYERS data requests are paused for {wait_until - now:.0f} s "
                                        f"(rate-limit pause or a full minute)")
                state["requests"] = [x for x in recent if x >= wait_until - 60.0] + [wait_until]
                state["low_requests"] = [x for x in low_recent if x >= wait_until - 60.0] + ([wait_until] if low else [])
                state["last_slot"] = wait_until
                state["used"] = used + 1
                if endpoint:
                    counts = state.setdefault("endpoints", {})
                    key = str(endpoint).split("?", 1)[0][:40]
                    counts[key] = int(counts.get(key, 0)) + 1
        if pause > 0:
            time.sleep(min(pause, 61.0))
            continue
        break

    delay = wait_until - time.time()
    if delay > 0:
        time.sleep(delay)


def note_rate_limited(runtime: Path | None = None) -> float:
    """Record a FYERS rate-limit reply (HTTP 429) and make every app process pause its data requests together:
    61 s for the first two of the day, 5 minutes after that. FYERS can block the data API for the rest of the day
    after repeated per-minute violations, so one process hitting the limit must not let the others hit it again.
    Returns the pause in seconds."""
    with _budget(Path(runtime or RUNTIME)) as state:
        strikes = int(state.get("strikes", 0)) + 1
        until = time.time() + (61.0 if strikes <= 3 else 180.0 if strikes <= 6 else 300.0)    # the rate also drops
        state["strikes"] = strikes
        state["cooldown_until"] = max(float(state.get("cooldown_until", 0.0)), until)
        return state["cooldown_until"] - time.time()


def snapshot(runtime: Path | None = None) -> dict:
    """Today's shared FYERS data-request count, read only (for the dashboard and the fleet's pacing)."""
    lim = _limits()
    try:
        state = json.loads((Path(runtime or RUNTIME) / "fyers_data_api_budget.json").read_text(encoding="utf-8"))
    except (OSError, ValueError, TypeError):
        state = {}
    day = datetime.now(IST).date().isoformat()
    today = isinstance(state, dict) and state.get("day") == day
    used = int(state.get("used", 0)) if today else 0
    strikes = int(state.get("strikes", 0)) if today else 0
    wait = 0.0
    if today:
        try:
            now = time.time()
            wait = max(0.0, _earliest(state, slowed(lim, strikes)[0], now) - now)
        except (TypeError, ValueError):
            wait = 0.0
    return {"day": day, "used": used, "cap": lim["cap"], "remaining": max(0, lim["cap"] - used),
            "endpoints": dict(state.get("endpoints") or {}) if today else {},
            "reserve": lim["reserve"], "per_minute": slowed(lim, strikes)[0], "strikes": strikes,
            "cooldown_until": float(state.get("cooldown_until", 0.0)) if today else 0.0,
            "wait": wait}
