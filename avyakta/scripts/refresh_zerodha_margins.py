#!/usr/bin/env python3
"""Refresh Zerodha's published MIS leverage table into Avyakta's runtime cache.

The leverage filter (india_terminal/leverage.py) lists a stock only while this cache is under 24 hours old,
so the terminal start script runs this once at start and then hourly. Read-only HTTPS GET of a public page;
no login, no orders. Exit code 0 only when the cache is fresh.

    python scripts/refresh_zerodha_margins.py            # refresh once
    python scripts/refresh_zerodha_margins.py --loop 3600  # refresh every hour (the start script does this)
"""
import argparse
import sys
import time
from pathlib import Path

APP = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(APP))
from marketscope.intraday_margins import IntradayMarginsService  # noqa: E402

CACHE = APP / "work" / "runtime" / "zerodha-equity-margins.json"


def once() -> bool:
    service = IntradayMarginsService(cache_path=CACHE, seed_path=APP / "marketscope" / "no-seed.json")
    out = service.refresh()
    ok = not out.get("last_error") and not out.get("stale") and out.get("record_count", 0) > 0
    print(f"zerodha margins: {out.get('status')} · {out.get('eligible_count')} above 3x of {out.get('record_count')} · "
          f"checked {out.get('checked_at')}" + ("" if ok else f" · {out.get('last_error') or 'stale'}"), flush=True)
    return ok


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--loop", type=int, default=0, help="seconds between refreshes (waits first); 0 = once")
    args = ap.parse_args()
    if not args.loop:
        sys.exit(0 if once() else 1)
    while True:
        time.sleep(max(300, args.loop))
        once()
