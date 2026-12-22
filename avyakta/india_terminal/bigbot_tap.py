"""One-way recorder between the big-player radar and the Big Player Paper Bot (owner, 22 Dec 2026).

The radar's own feed (radarfeed.py) hands over what it already has: each snapshot it fetched and each alert its scan
returned. This module writes them to a separate file, bigbot_stream.db. Nothing flows back: the radar never reads that
file, and no trading module does. It asks no provider for anything, places nothing and decides nothing.

Why it exists: the radar's alert table keeps no tier, and its price table keeps no bid or ask. An alert's strength
depends on an archive that keeps growing, so it can only be proven at the moment of detection. Here
  * events    the first answer wins: symbol, side, tier, bar, first seen, when it was copied, inputs, scanner version, and
              the clues the research rules need (the day's average price, the stock's usual daily range, how steadily the
              price moved inside the bar); a later different
              tier is only noted in `revisions` and never replaces it
  * quotes    the 5-level book, last trade time and receipt time of each stock with a BIG alert today, from that alert on
  * snaps     one row per snapshot: how many stocks answered and how many had traded in the last minute (halt check)

It must never slow or stop the radar: every public function catches its own errors and gives up after two seconds when
the file is locked. It is OFF until the owner starts a paper session or switches it on under the panel's Data health tab;
the switch is the file work/runtime/bigbot_recorder.on. It then stays on between sessions, so that later alerts too can be
scored with the strength they had when they were seen.
"""
from __future__ import annotations

import hashlib
import json
import sqlite3
import time
from contextlib import closing
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Iterable, Optional

from . import bigbot_rules as R
from .market import IST, RUNTIME

BAR = 900
KEEP_DAYS = 180              # quotes; events are kept
ACTIVE_WITHIN = 60           # seconds: a stock counts as trading when its last trade is at most this old
SCHEMA = """
CREATE TABLE IF NOT EXISTS events(seq INTEGER PRIMARY KEY AUTOINCREMENT, event_id TEXT NOT NULL UNIQUE, day TEXT NOT NULL,
  symbol TEXT NOT NULL, direction TEXT NOT NULL, tier TEXT NOT NULL, bar_start INTEGER NOT NULL, bar_end INTEGER NOT NULL,
  first_seen REAL NOT NULL, captured_at REAL NOT NULL, snapshot_t REAL, residual_bps REAL, z REAL, rvol REAL,
  prior_sessions INTEGER, open REAL, high REAL, close REAL, flow_confirmed INTEGER, book TEXT, source TEXT, model TEXT,
  clues TEXT);
CREATE INDEX IF NOT EXISTS events_day ON events(day, seq);
CREATE TABLE IF NOT EXISTS revisions(event_id TEXT, tier TEXT, seen_at REAL, residual_bps REAL, z REAL, rvol REAL,
  PRIMARY KEY(event_id, tier));
CREATE TABLE IF NOT EXISTS snaps(t REAL PRIMARY KEY, received_at REAL, stored_at REAL, asked INTEGER, got INTEGER,
  active INTEGER, quotes INTEGER);
CREATE TABLE IF NOT EXISTS quotes(symbol TEXT, t REAL, received_at REAL, trade_at REAL, feed_at REAL, ltp REAL, volume REAL,
  bids TEXT, asks TEXT, lower REAL, upper REAL, tick REAL, source TEXT, vwap REAL, PRIMARY KEY(symbol, t));
CREATE INDEX IF NOT EXISTS quotes_t ON quotes(t);
"""
_STATE: Dict[str, Any] = {}          # one per file: {"day", "tiers": {event_id: tier}, "big": {symbols}}


def path(runtime=None) -> Path:
    return Path(runtime or RUNTIME) / "bigbot_stream.db"


def on_flag(runtime=None) -> Path:
    return Path(runtime or RUNTIME) / "bigbot_recorder.on"


def enabled(runtime=None) -> bool:
    return on_flag(runtime).exists()


def set_enabled(on: bool, runtime=None) -> bool:
    if on:
        on_flag(runtime).write_text("The Big Player Paper Bot's recorder is on. Delete this file to switch it off.\n", encoding="utf8")
    else:
        on_flag(runtime).unlink(missing_ok=True)
    return enabled(runtime)


def model_version(rules: Optional[dict] = None) -> str:
    """Which scanner decided the tier: the code of bigplayer.py and the thresholds it reported."""
    code = (Path(__file__).parent / "bigplayer.py").read_bytes()
    limits = json.dumps(rules or {}, sort_keys=True, default=str).encode()
    return f"bigplayer-{hashlib.sha256(code).hexdigest()[:10]}/{hashlib.sha256(limits).hexdigest()[:6]}"


def _open(runtime) -> sqlite3.Connection:
    db = sqlite3.connect(path(runtime), timeout=2)
    db.executescript(SCHEMA)
    return db


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, IST).date().isoformat()


def _state(db, runtime, day: str) -> Dict[str, Any]:
    key = str(path(runtime))
    st = _STATE.get(key)
    if st is None or st["day"] != day:
        rows = db.execute("SELECT event_id, tier, symbol FROM events WHERE day=?", (day,)).fetchall()
        st = _STATE[key] = {"day": day, "tiers": {r[0]: r[1] for r in rows}, "big": {r[2] for r in rows if r[1] == "big"}}
        db.execute("DELETE FROM quotes WHERE t<?", (time.time() - KEEP_DAYS * 86400,))
    return st


def _put_quotes(db, got: Dict[str, dict], at: float, symbols: Iterable[str]) -> int:
    rows = []
    for sym in symbols:
        o = got.get(f"NSE:{sym}-EQ")
        if not o or not o.get("ltp"):
            continue
        rows.append((sym, float(at), o.get("received_at"), o.get("exchange_trade_at"), o.get("exchange_feed_at"), o["ltp"],
                     o.get("cumulative_volume"), json.dumps(o.get("bids") or []), json.dumps(o.get("asks") or []),
                     o.get("lower"), o.get("upper"), o.get("tick"), o.get("source") or "UPSTOX",
                     (o.get("provider_meta") or {}).get("average_price")))
    db.executemany("INSERT OR IGNORE INTO quotes VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
    return len(rows)


def quotes(got: Dict[str, dict], at: float, asked: int, runtime=None) -> Dict[str, Any]:
    """Copy one snapshot (scheduled time `at`): its summary, and the quotes of today's BIG stocks. Never raises."""
    try:
        if not enabled(runtime):
            return {"on": False}
        now = time.time()
        stamps = [o["received_at"] for o in got.values() if o.get("received_at")]
        active = sum(1 for o in got.values() if o.get("received_at") and o.get("exchange_trade_at")
                     and o["received_at"] - o["exchange_trade_at"] <= ACTIVE_WITHIN)
        with closing(_open(runtime)) as db, db:
            st = _state(db, runtime, _day(at))
            n = _put_quotes(db, got, at, sorted(st["big"]))
            db.execute("INSERT OR IGNORE INTO snaps VALUES(?,?,?,?,?,?,?)",
                       (float(at), max(stamps) if stamps else None, now, asked, len(got), active, n))
        return {"on": True, "ok": True, "at": now, "stocks": len(st["big"]), "quotes": n, "events": len(st["tiers"])}
    except Exception as exc:
        return {"on": True, "ok": False, "at": time.time(), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}


def _archive(symbol: str, bar_start: int, runtime) -> Dict[str, Any]:
    """From the candle archive, read only: did the scan's bar come from there or from the radar's own snapshots, and the
    stock's usual daily range over the 14 sessions before today."""
    out: Dict[str, Any] = {"source": "15-minute bar, origin not recorded"}
    midnight = datetime.fromtimestamp(bar_start, IST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
    try:
        with closing(sqlite3.connect(f"file:{Path(runtime or RUNTIME) / 'candles.db'}?mode=ro", uri=True, timeout=1)) as db:
            row = db.execute("SELECT 1 FROM candles WHERE symbol=? AND timeframe=15 AND ts=?", (symbol, bar_start)).fetchone()
            days = db.execute("SELECT ts, h, l, c FROM candles WHERE symbol=? AND timeframe=1440 AND ts<? ORDER BY ts DESC LIMIT 15",
                              (symbol, midnight)).fetchall()[::-1]
        out["source"] = "15-minute bar from the candle archive" if row else "15-minute bar from the radar's Upstox snapshots"
        if days and midnight - days[-1][0] <= 7 * 86400:            # an archive that stopped a week ago says nothing about today
            atr = R.average_range([d[1:] for d in days])
            out.update(atr=float(atr) if atr else None, atr_until=_day(days[-1][0]), prev_close=days[-1][3])
    except (sqlite3.Error, ArithmeticError, ValueError):
        pass
    return out


def inside(db: sqlite3.Connection, symbol: str, bar_start: float) -> Dict[str, Any]:
    """How the price moved inside the alert's own bar (bigbot_rules.inside_bar), from the feed's 30-second prices. db: an
    open radar_live.db."""
    minutes: Dict[int, list] = {}
    before = seen = None
    for t, price, volume in db.execute("SELECT t, ltp, vol FROM ticks WHERE symbol=? AND t>=? AND t<? AND ltp>0 ORDER BY t",
                                       (symbol, bar_start - 90, bar_start + BAR)):
        traded = max(0.0, volume - seen) if volume is not None and seen is not None else 0.0
        seen = volume if volume is not None else seen
        if t < bar_start:
            before = price
            continue
        row = minutes.setdefault(int(t // 60), [price, 0.0])
        row[0] = price
        row[1] += traded
    return R.inside_bar([tuple(minutes[k]) for k in sorted(minutes)], before)


def _inside(symbol: str, bar_start: int, runtime) -> Dict[str, Any]:
    try:
        with closing(sqlite3.connect(f"file:{Path(runtime or RUNTIME) / 'radar_live.db'}?mode=ro", uri=True, timeout=1)) as db:
            return inside(db, symbol, bar_start)
    except sqlite3.Error:
        return {"smooth": None, "buying": None}


def events(doc: Dict[str, Any], got: Dict[str, dict], at: float, runtime=None) -> Dict[str, Any]:
    """Copy the alerts of today's session that the scan at snapshot `at` returned. The first tier seen is final.
    Never raises."""
    try:
        if not enabled(runtime):
            return {"on": False}
        now, day = time.time(), _day(at)
        cards = [a for a in doc.get("alerts") or [] if _day(a["bar_start"]) == day]
        with closing(_open(runtime)) as db, db:
            st = _state(db, runtime, day)
            model, fresh = None, []
            for a in sorted(cards, key=lambda a: (a["first_seen"], a["event_id"])):
                eid, tier = a["event_id"], a["strength"]
                if eid not in st["tiers"]:
                    model = model or model_version(doc.get("rules"))
                    past = _archive(a["symbol"], a["bar_start"], runtime)
                    meta = (got.get(f"NSE:{a['symbol']}-EQ") or {}).get("provider_meta") or {}
                    clues = {"open": a.get("open"), "close": a.get("close"), "vwap": meta.get("average_price"), "atr": past.get("atr"),
                             "atr_until": past.get("atr_until"), "prev_close": past.get("prev_close"), "day_open": meta.get("day_open"),
                             "day_high": meta.get("day_high"), "day_low": meta.get("day_low"),
                             **_inside(a["symbol"], a["bar_start"], runtime)}
                    db.execute("INSERT OR IGNORE INTO events(event_id, day, symbol, direction, tier, bar_start, bar_end, "
                               "first_seen, captured_at, snapshot_t, residual_bps, z, rvol, prior_sessions, open, high, close, "
                               "flow_confirmed, book, source, model, clues) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                               (eid, day, a["symbol"], a["direction"], tier, a["bar_start"], a["bar_start"] + BAR, a["first_seen"],
                                now, float(at), a.get("residual_bps"), a.get("z"), a.get("rvol"), a.get("prior_sessions"),
                                a.get("open"), a.get("high"), a.get("close"), int(bool(a.get("flow_confirmed"))),
                                json.dumps(a.get("book") or {}), past["source"], model, json.dumps(clues)))
                    fresh.append((eid, tier, a["symbol"]))
                elif st["tiers"][eid] != tier:
                    db.execute("INSERT OR IGNORE INTO revisions VALUES(?,?,?,?,?,?)",
                               (eid, tier, now, a.get("residual_bps"), a.get("z"), a.get("rvol")))
            new_big = {s for _, tier, s in fresh if tier == "big"} - st["big"]
            _put_quotes(db, got, at, sorted(new_big))          # the price at the alert; an entry still needs a later one
        st["tiers"].update({eid: tier for eid, tier, _ in fresh})
        st["big"] |= new_big
        return {"on": True, "ok": True, "at": now, "stocks": len(st["big"]), "events": len(st["tiers"]), "new": len(fresh),
                "big": sum(t == "big" for t in st["tiers"].values())}
    except Exception as exc:
        _STATE.pop(str(path(runtime)), None)                   # read back from the file next time
        return {"on": True, "ok": False, "at": time.time(), "error": f"{type(exc).__name__}: {str(exc)[:120]}"}
