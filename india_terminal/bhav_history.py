"""Daily history for every NSE stock from the exchange's own full bhavcopies: no FYERS calls.

The scanner needs 200+ daily bars per stock, ending at the last session. FYERS history costs data calls (50 a
minute, 5,000 a day on Standard), so a 2,000-stock backfill cannot finish in a day; NSE publishes one file per
session (`sec_bhavdata_full_DDMMYYYY.csv`, ~400 KB) with every stock's open, high, low, close, volume and delivery.

Corporate actions: on an ex-date NSE sets PREV_CLOSE to the adjusted base price, so
    factor_t = PREV_CLOSE_t / CLOSE_(t-1)
is 1 on ordinary days and the split / bonus / rights ratio on an ex-date. Earlier bars are multiplied by the running
product of factors (volume divided), putting the whole series on today's share count, like broker history.
Existing bars are never overwritten; a stock whose last stored bar predates a corporate action in the gap is skipped
(the two series would not join). Run: python -m india_terminal.bhav_history [--sessions 260]
"""
from __future__ import annotations

import argparse
import csv
import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from io import StringIO
from typing import Callable, Dict, List, Optional, Tuple

from .candle_archive import CandleArchive
from .market import CONFIG, IST, RUNTIME

CACHE = RUNTIME / "bhav"
SERIES = ("EQ", "BE", "BZ")
ACTION = 0.005                        # |factor - 1| above this is a corporate action, not rounding


def parse(text: str, day: date) -> Dict[str, list]:
    """{symbol: [open, high, low, close, volume, prev_close]} for EQ (else BE / BZ) rows of one session."""
    out: Dict[str, list] = {}
    for raw in csv.DictReader(StringIO(text), skipinitialspace=True):
        r = {k.strip(): (v or "").strip() for k, v in raw.items() if k}
        if r.get("SERIES") not in SERIES:
            continue
        if datetime.strptime(r["DATE1"], "%d-%b-%Y").date() != day:
            raise ValueError("Bhavcopy session date mismatch")
        try:
            row = [float(r["OPEN_PRICE"]), float(r["HIGH_PRICE"]), float(r["LOW_PRICE"]), float(r["CLOSE_PRICE"]),
                   float(r["TTL_TRD_QNTY"]), float(r["PREV_CLOSE"])]
        except (KeyError, ValueError):
            continue
        if min(row[:4]) <= 0 or row[5] <= 0 or not all(math.isfinite(x) for x in row):
            continue
        if r["SYMBOL"] in out and r["SERIES"] != "EQ":
            continue                                       # EQ outranks trade-for-trade series
        out[r["SYMBOL"]] = row
    if not out:
        raise ValueError("No recognised NSE bhavcopy records")
    return out


def session(day: date, fetch: Callable[[str], str]) -> Optional[Dict[str, list]]:
    """One session's rows, cached on disk; None for a holiday or a file NSE has not published."""
    cached = CACHE / f"{day.isoformat()}.json"
    try:
        return json.loads(cached.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        pass
    from .exchange import BASE
    try:
        text = fetch(BASE + "products/content/sec_bhavdata_full_" + day.strftime("%d%m%Y") + ".csv")
    except OSError:                                        # 404 on holidays and weekends
        return None
    try:
        rows = parse(text, day)
    except ValueError:                                     # not yet published (NSE serves another session's file)
        return None
    CACHE.mkdir(parents=True, exist_ok=True)
    cached.write_text(json.dumps(rows, separators=(",", ":")), encoding="utf-8")
    return rows


def adjust(history: List[Tuple[date, list]]) -> List[dict]:
    """Oldest-first raw rows -> bars on today's share count (see the module docstring). Each bar keeps its factor."""
    out, factor = [], 1.0
    for i in range(len(history) - 1, -1, -1):
        day, (o, h, l, c, v, prev) = history[i]
        out.append({"day": day, "o": o * factor, "h": h * factor, "l": l * factor, "c": c * factor,
                    "v": v / factor if factor else v, "factor": factor})
        if i > 0:
            step = prev / history[i - 1][1][3]
            if abs(step - 1) > ACTION:
                factor *= step
    return out[::-1]


def bar_time(day: date) -> int:
    return int(datetime.combine(day, datetime.min.time(), IST).replace(hour=9, minute=15).timestamp())


def backfill(symbols: List[str], sessions: int = 260, end: Optional[date] = None, fetch=None, pause: float = 0.2,
             archive: Optional[CandleArchive] = None, log=print) -> Dict:
    """Fill missing daily bars for `symbols` from the last `sessions` NSE sessions up to `end` (default: today)."""
    from .exchange import download
    fetch = fetch or download
    archive = archive or CandleArchive(str(RUNTIME / "candles.db"))
    end = end or datetime.now(IST).date()
    days: List[Tuple[date, Dict[str, list]]] = []
    d, misses = end, 0
    while len(days) < sessions and misses < 15:
        if d.weekday() < 5 or d.isoformat() in CONFIG["calendar"]["special"]:
            rows = session(d, fetch)
            if rows is None:
                misses += 1
            else:
                misses = 0
                days.append((d, rows))
                if pause and not (CACHE / f"{d.isoformat()}.json").exists():
                    time.sleep(pause)
        d -= timedelta(days=1)
    days.reverse()
    if not days:
        raise ValueError("No NSE bhavcopy sessions found")
    from . import data
    wanted = set(symbols)
    added = skipped = untouched = 0
    skipped_names = []
    for sym in sorted(wanted):
        hist = [(day, rows[sym]) for day, rows in days if sym in rows]
        if len(hist) < 2:
            untouched += 1
            continue
        bars = adjust(hist)
        have = {datetime.fromtimestamp(b["t"], IST).date() for b in data.candles(sym, "1d", limit=4000)}
        last = max(have) if have else None
        if have and any(b["factor"] != bars[-1]["factor"] for b in bars if b["day"] > last):
            skipped += 1                                   # a corporate action after our last stored bar
            skipped_names.append(sym)
            continue
        new = [{"t": bar_time(b["day"]), "o": round(b["o"], 4), "h": round(b["h"], 4), "l": round(b["l"], 4),
                "c": round(b["c"], 4), "v": round(b["v"]), "closed": True} for b in bars if b["day"] not in have]
        if new:
            archive.archive_closed_candles(sym, 1440, new, source="NSE bhavcopy")
            added += 1
        else:
            untouched += 1
    result = {"sessions": len(days), "first": days[0][0].isoformat(), "last": days[-1][0].isoformat(),
              "stocks_filled": added, "unchanged": untouched, "skipped_corporate_action": skipped,
              "skipped": skipped_names[:20]}
    log(result)
    return result


def catch_up(symbols: List[str], now: datetime, fetch=None) -> Dict:
    """Bring `symbols` up to the last close at `now`: {"day", "missing", "of"}. NSE is asked only when bars are missing."""
    from .exchange import download
    from .scanner import last_close_date
    day, wanted = last_close_date(now), set(symbols)
    archive = CandleArchive(str(RUNTIME / "candles.db"))

    def missing() -> set:
        start = int(datetime.combine(day, datetime.min.time(), IST).timestamp())
        with closing(sqlite3.connect(archive.db_path)) as db:
            rows = db.execute("SELECT symbol FROM candles WHERE timeframe=1440 AND ts>=? AND ts<?", (start, start + 86400))
            return wanted - {symbol for symbol, in rows}
    behind = missing() if day else set()
    if behind and session(day, fetch or download) is not None:
        backfill(sorted(behind), sessions=10, end=day, fetch=fetch, archive=archive)
        behind = missing()
    return {"day": day, "missing": len(behind), "of": len(wanted)}


def main(argv=None) -> None:
    parser = argparse.ArgumentParser(description="Daily history from NSE bhavcopies for the top-N universe")
    parser.add_argument("--sessions", type=int, default=260)
    args = parser.parse_args(argv)
    from . import service
    symbols = [u["symbol"] for u in service.read("universe.json", {}).get("symbols", [])]
    backfill(symbols, args.sessions)


if __name__ == "__main__":
    main()
