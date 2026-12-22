"""The big-player radar's live feed: `python -m india_terminal radarfeed` (owner, 8 Dec 2026).

NOTIFICATION ONLY, like bigplayer.py: nothing here is read by the paper fleet, the ledger or any order path, and it
never writes the candle archive (the fleet, scanner and shadow evaluation read that); its snapshots go to their own
radar_live.db.

During the session it asks Upstox for one full-market quote of every radar stock (~300, one request, up to 500 a
request) twice a minute, at :02 and :32 -- about 760 requests a day on the UPSTOX:quote lane (app ceiling 200 a minute,
20,000 a day) at scanner priority, below the fleet's marks and entries. Right after the snapshot that closes a
15-minute bar it runs the radar once, so each alert's "first seen" time is recorded within seconds of its bar closing,
whether or not the Flow page is open. The web server starts it on session days between 09:00 and 15:35 IST
(__main__.radarfeed_supervisor); it stops by itself after the session. Status: radarfeed.json (never a credential).
"""
from __future__ import annotations

import math
import time
from datetime import datetime
from typing import Any, Dict, Optional

from . import bigplayer, fyers_limits, quota, service
from .fyers_limits import trading_hours
from .market import IST

try:                                  # one-way copy for the Big Player Paper Bot (owner, 22 Dec 2026); the radar never reads it
    from . import bigbot_tap
except Exception:                     # whatever is wrong there, the radar and its feed go on as before
    bigbot_tap = None

START_SLOT, END_SLOT = bigplayer.FIRST_SLOT, bigplayer.LAST_SLOT + 15    # 09:15 ... 15:30 (the last bar's close)
# Seconds a snapshot may wait for its Upstox quote slot. Further away and it is skipped (nothing is reserved): on
# 16 Dec 2026 a full hourly allowance made snapshots wait about 16 minutes, once an hour, and the late prices were
# stored under the earlier time. Under 30 s, so the feed never falls behind its next :02 / :32 snapshot, and inside
# the 45 s a bar edge accepts (bigplayer.LIVE_SLACK).
SNAPSHOT_WAIT = 25.0


def next_sample(now: float) -> float:
    """The next :02 / :32 snapshot time after `now`."""
    every, lag = bigplayer.LIVE_EVERY, bigplayer.LIVE_LAG
    return (math.floor((now - lag) / every) + 1) * every + lag


def in_window(ts: float) -> bool:
    d = datetime.fromtimestamp(ts, IST)
    minute = d.hour * 60 + d.minute
    return START_SLOT <= minute <= END_SLOT


def closes_bar(ts: float) -> bool:
    """Is the snapshot at `ts` the one that closes a 15-minute bar (taken LIVE_LAG seconds after the boundary)?"""
    return (ts - bigplayer.LIVE_LAG) % bigplayer.BAR == 0 and in_window(ts - bigplayer.BAR)


def _why(exc: Exception) -> str:
    kind = getattr(exc, "kind", None) or getattr(exc, "code", None)
    return f"{type(exc).__name__}" + (f" ({kind})" if kind else "")


def step(provider, symbols, at: float, status: Dict[str, Any], runtime=None) -> Dict[str, Any]:
    """One snapshot at the scheduled time `at`, then the radar when that snapshot closed a bar."""
    try:
        token = fyers_limits.MAX_WAIT.set(SNAPSHOT_WAIT)
        try:
            got = provider.snapshot([f"NSE:{s}-EQ" for s in symbols], priority="scanner")
        finally:
            fyers_limits.MAX_WAIT.reset(token)
        n = bigplayer.record_snapshot(got, at, runtime)
        status.update(last_sample=at, last_count=n, error=None, samples=int(status.get("samples") or 0) + 1)
    except quota.QuotaBusy:                      # the shared Upstox quote allowance is full: this snapshot is skipped
        status.update(error="Upstox quote allowance in use by other Avyakta requests: snapshot skipped",
                      error_at=time.time(), skipped=int(status.get("skipped") or 0) + 1)
        return status
    except Exception as exc:                     # Upstox paused, throttled or offline: the next snapshot tries again
        status.update(error=_why(exc), error_at=time.time())
        return status
    if bigbot_tap:
        status["bot_recorder"] = bigbot_tap.quotes(got, at, len(symbols), runtime)
    if closes_bar(at):
        try:
            doc = bigplayer.radar(runtime=runtime)
            status.update(last_scan=time.time(), alerts=len(doc["alerts"]),
                          big=sum(a["strength"] == "big" for a in doc["alerts"]))
            if bigbot_tap:
                status["bot_recorder"] = bigbot_tap.events(doc, got, at, runtime)
        except Exception as exc:
            status.update(scan_error=_why(exc))
    return status


def main(provider=None, clock=time.time, sleep=time.sleep, once: bool = False) -> Optional[Dict[str, Any]]:
    from .datafeed import single_instance
    from .market import RUNTIME
    lock = single_instance(RUNTIME / "radarfeed.lock")
    if lock is None:
        print("Another radar feed is already running", flush=True)
        return None
    import os
    status: Dict[str, Any] = {"pid": os.getpid(), "started": clock(), "every_s": bigplayer.LIVE_EVERY,
                              "source": "UPSTOX full-market quotes"}
    symbols, symbols_day = [], None
    print("Avyakta radar feed", flush=True)
    while True:
        now = clock()
        if not trading_hours(datetime.fromtimestamp(now, IST)):
            status.update(stopped="session over", stamp=now)
            service.write("radarfeed.json", {**status, "pid": None})
            return status
        at = next_sample(now)
        if not in_window(at):
            status.update(waiting="outside 09:15-15:30 IST", stamp=now)
            service.write("radarfeed.json", status)
            if once:
                return status
            sleep(min(30.0, max(1.0, at - now)))
            continue
        day = datetime.fromtimestamp(now, IST).date()
        if symbols_day != day:
            symbols, symbols_day = bigplayer.radar_symbols(), day
            bigplayer.prune_live()
            status["symbols"] = len(symbols)
        if provider is None:
            try:
                from . import providers
                from .env_loader import load_dotenv
                from .market import ROOT
                load_dotenv(ROOT / ".env")
                provider = providers._make("UPSTOX")
            except Exception as exc:
                status.update(error="Upstox unavailable: " + _why(exc), stamp=now)
                service.write("radarfeed.json", status)
                if once:
                    return status
                sleep(300)
                continue
        sleep(max(0.0, at - clock()))
        status.pop("waiting", None)
        step(provider, symbols, at, status)
        status["stamp"] = clock()
        service.write("radarfeed.json", status)
        if once:
            return status
