"""Desk: Big Player Radar practice, a replay of 1 Sep - 30 Nov 2026 with manual practice trades.

Owner, 9 Dec 2026: replace the Desk with a trading simulator for the big player radar. Pick a trading day; the radar
alerts its companies when it would have that day, each company's chart fills in minute by minute (like a Kite 1-minute
chart) and trades are placed by hand with Rs 2,50,000 of practice money, long (BUY then SELL) or short (SELL SHORT then
BUY BACK).

Server side (this file, read-only once built):
* build(): picks four radar companies a day with the radar's own scan (bigplayer.scan) on the 15-minute candle archive,
  fetches their 1-minute candles from Upstox's historical API, checks them against the archive and writes
  work/runtime/practice.db. Run once:  venv/bin/python -m india_terminal.practice build
* calendar() and replay() back the Desk's two GET routes. replay(day, until) returns only what was known at `until`:
  candles that had closed, the open of the minute then trading, and the alerts whose 15-minute bar had closed. A
  company appears only once the radar has alerted it.

Practice trades never reach the server: the Desk keeps them in the browser (static/practice-engine.js, localStorage).
This module never writes to the ledger and no trading module imports it (tests/test_practice.NotTraded).

Limits, shown on the page: the alerts are rebuilt from archived candles (the live radar saved its alerts only from
7 Dec 2026), there are no ticks or order books for these days, and price and volume cannot name a buyer or seller.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Tuple

from .market import CONFIG, IST, ROOT, RUNTIME

VERSION = 1
FIRST, LAST = date(2026, 9, 1), date(2026, 11, 30)
PICKS = 4                    # companies a practice day
BAR = 900                    # the radar's 15-minute bars
MINUTE = 60
LAST_ANCHOR_BARS = 3         # a company is picked only on an alert that leaves at least 45 minutes of trading
START_CASH = 250_000         # rupees, every practice day starts afresh
SLIP_BPS = 3.0               # adverse, on every fill (no bid / ask for these days): half-spread plus impact
ENTRY_CUTOFF = "15:10"       # no new positions after this; exits until the end of continuous trading
WARMUP_DAYS = 115            # calendar days of history before 1 Sep for the radar's 15-session baselines
MAX_CLOSE_GAP_BPS = 50.0     # a 1-minute day whose 15-minute closes miss the archive by more falls back to 15 minutes
MAX_BAD_MINUTES = 2          # malformed 1-minute candles dropped (and reported) before the day falls back

SELECTION = ("Picked after the fact: on each day the first four companies (in time order) with a BIG radar alert, "
             "then, if fewer than four, the earliest companies with a watch alert; the picking alert must leave at "
             "least 45 minutes of trading. Every alert of a picked company that day is shown when its 15-minute bar "
             "closed. Because the four are chosen knowing the whole day, the days are busier than a random day, and "
             "the live radar would also have listed other companies (counted under 'Also on the radar').")
FILLS = ("A market order fills at the open of the next candle that starts at or after the moment you click (the "
         "first archived price after the click), moved 3 bp against you for spread and slippage, and is charged "
         "the app's MIS fee schedule (config/india.json). Positions use the full order value (no leverage). New "
         "positions close at 15:10; at 15:15, when the continuous market of closing-auction stocks ends, anything "
         "still open is squared off at the 15:14 candle's close, 3 bp against you.")


def path(runtime: Optional[Path] = None) -> Path:
    return (runtime or RUNTIME) / "practice.db"


def _stamp(day: date, hm: str) -> int:
    h, m = map(int, hm.split(":"))
    return int(datetime(day.year, day.month, day.day, h, m, tzinfo=IST).timestamp())


def _ist(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, IST)


def _hm(ts: float) -> str:
    return _ist(ts).strftime("%H:%M")


# ----------------------------------------------------------------------------------------------- the calendar
def sessions(cfg: Optional[dict] = None) -> List[dict]:
    """Every weekday (and special session) from 1 Sep to 30 Nov 2026 with its kind and times."""
    cfg = cfg or CONFIG["calendar"]
    out, day = [], FIRST
    while day <= LAST:
        key = day.isoformat()
        special = cfg["special"].get(key)
        if special:
            out.append({"day": key, "kind": "special", "open": _stamp(day, special[1]), "close": _stamp(day, special[2])})
        elif day.weekday() < 5 and key in cfg["holidays"]:
            out.append({"day": key, "kind": "holiday"})
        elif day.weekday() < 5:
            pre, start, end = cfg["regular"]
            trade_end = min(end, cfg["cas_close"]) if key >= cfg["cas_from"] else end
            out.append({"day": key, "kind": "regular", "open": _stamp(day, start), "close": _stamp(day, end),
                        "trade_end": _stamp(day, trade_end), "entry_end": _stamp(day, min(ENTRY_CUTOFF, trade_end))})
        day += timedelta(days=1)
    return out


# ----------------------------------------------------------------------------------------------- picking (pure)
def pick(shocks: List[dict], complete: Iterable[str], start: int, trade_end: int, n: int = PICKS) -> Dict[str, dict]:
    """{symbol: picking shock}: the first `n` companies with a BIG alert in time order, then the earliest with a watch
    alert. Only companies with a complete day of archived bars, and only alerts that leave LAST_ANCHOR_BARS bars."""
    complete = set(complete)
    events = sorted((s for s in shocks if s["symbol"] in complete and start <= s["bar_start"]
                     and s["bar_start"] + BAR <= trade_end - LAST_ANCHOR_BARS * BAR),
                    key=lambda s: (s["bar_start"], -abs(s["z"]), s["symbol"]))
    chosen: Dict[str, dict] = {}
    for tier in ("big", "watch"):
        for s in events:
            if len(chosen) >= n:
                break
            if s["strength"] == tier:
                chosen.setdefault(s["symbol"], s)
    return chosen


def alerts_for(symbol: str, shocks: List[dict], close: int) -> List[dict]:
    """Every alert the radar's rules give `symbol` that day, each timed at the close of its 15-minute bar."""
    out = []
    for s in shocks:
        if s["symbol"] != symbol:
            continue
        up = s["sign"] > 0
        out.append({"at": s["bar_start"] + BAR, "bar_start": s["bar_start"], "kind": "shock",
                    "tier": s["strength"].upper(), "sign": s["sign"],
                    "label": "Price/volume shock " + ("up" if up else "down"),
                    "residual_bps": s["residual_bps"], "z": s["z"], "rvol": s["rvol"],
                    "open": s["open"], "close": s["close"], "high": s["high"], "low": s["low"],
                    "prior_sessions": s["prior_sessions"]})
        w = s.get("watch") or {}
        if w.get("state") == "confirmed" and w.get("at") and w["at"] + BAR <= close:
            out.append({"at": w["at"] + BAR, "bar_start": w["at"], "kind": "reversal", "tier": "WATCH", "sign": -1,
                        "label": "Reversal watch (price only, experimental)", "residual_bps": None, "z": None,
                        "rvol": None, "open": s["high"], "close": w.get("price"), "high": w.get("peak"),
                        "low": None, "prior_sessions": None, "retraced": w.get("retraced")})
    out.sort(key=lambda a: (a["at"], a["kind"] != "shock"))
    return out


# ----------------------------------------------------------------------------------------------- checks (pure)
def check_minutes(rows: List[list], open_t: int, close_t: int) -> Tuple[List[list], Dict[str, Any]]:
    """Clean 1-minute candles of one stock-day: [(t, o, h, l, c, v)] on minute boundaries inside the session, strictly
    in time order, finite, low <= open, close <= high. Malformed candles are dropped and counted, never repaired."""
    good, bad, last = [], [], None
    for r in sorted(rows, key=lambda r: r[0]):
        t, o, h, l, c, v = r[:6]
        ok = (isinstance(t, int) and (t - open_t) % MINUTE == 0 and open_t <= t < close_t and t != last
              and all(isinstance(x, (int, float)) and math.isfinite(x) for x in (o, h, l, c, v))
              and 0 < l <= min(o, c) and max(o, c) <= h and v >= 0)
        (good if ok else bad).append([t, o, h, l, c, v])
        if ok:
            last = t
    expected = (close_t - open_t) // MINUTE
    have = {r[0] for r in good}
    missing = [t for t in range(open_t, close_t, MINUTE) if t not in have]
    return good, {"candles": len(good), "expected": expected, "dropped": len(bad), "missing": len(missing),
                  "first_missing": [_hm(t) for t in missing[:5]]}


def aggregate(rows: List[list], start: int, end: int, step: int) -> List[list]:
    """Candles of `step` seconds built from finer ones (open of the first, high / low extremes, close of the last,
    volume sum). Buckets with no candle are left out, not filled."""
    out: Dict[int, list] = {}
    for t, o, h, l, c, v in rows:
        if not start <= t < end:
            continue
        b = start + (t - start) // step * step
        if b not in out:
            out[b] = [b, o, h, l, c, v]
        else:
            x = out[b]
            x[2], x[3], x[4], x[5] = max(x[2], h), min(x[3], l), c, x[5] + v
    return [out[k] for k in sorted(out)]


def compare(minutes: List[list], archive: List[list], open_t: int) -> Dict[str, Any]:
    """How far the 1-minute candles, summed to 15 minutes, are from the radar's own 15-minute archive."""
    ours = {r[0]: r for r in aggregate(minutes, open_t, open_t + 10 ** 6, BAR)}
    gaps, vol = [], []
    for t, o, h, l, c, v in archive:
        m = ours.get(t)
        if not m:
            continue
        gaps.append(abs(1e4 * math.log(m[4] / c)))
        if v > 0:
            vol.append(m[5] / v)
    vol.sort()
    return {"bars": len(gaps), "max_close_gap_bps": round(max(gaps), 1) if gaps else None,
            "median_volume_ratio": round(vol[len(vol) // 2], 3) if vol else None}


# ----------------------------------------------------------------------------------------------- build (offline)
def _archive(runtime: Path, since: int, until: int):
    from . import bigplayer
    from .data import readonly
    names: Dict[str, str] = {}
    with readonly(runtime / "stock_master.db") as db:
        for r in db.execute("SELECT symbol, name FROM stocks WHERE exchange IN ('NSE','NSE/BSE') AND series='EQ'"):
            names[r[0]] = r[1]
    bars: Dict[str, List[tuple]] = {}
    source: Dict[Tuple[str, int], str] = {}
    with readonly(runtime / "candles.db") as db:
        # the same rows the live radar loads (bigplayer.load_bars), over a longer window
        for sym, ts, o, h, l, c, v, src in db.execute(
                "SELECT symbol, ts, o, h, l, c, v, source FROM candles WHERE timeframe=15 AND ts>=? AND ts<? AND "
                "symbol NOT LIKE 'NSE:%' ORDER BY symbol, ts", (since, until)):
            if bigplayer.FIRST_SLOT <= bigplayer.ist_slot(ts) <= bigplayer.LAST_SLOT and o > 0 and c > 0 and v > 0:
                bars.setdefault(sym, []).append((ts, o, h, l, c, v))
                source[(sym, ts)] = src
    return names, bars, source


def select(runtime: Optional[Path] = None, log=print) -> Dict[str, Any]:
    """The practice roster from the archive: per day its status, the four companies, their alerts and archive bars."""
    from . import bigplayer
    runtime = runtime or RUNTIME
    days = sessions()
    since = _stamp(FIRST - timedelta(days=WARMUP_DAYS), "00:00")
    names, bars, source = _archive(runtime, since, _stamp(LAST + timedelta(days=1), "00:00"))
    log(f"archive: {len(bars)} stocks of 15-minute bars since {FIRST - timedelta(days=WARMUP_DAYS)}; radar scan ...")
    shocks = bigplayer.scan(bars)["shocks"]
    by_day: Dict[str, List[dict]] = {}
    for s in shocks:
        by_day.setdefault(s["day"], []).append(s)
    index: Dict[str, Dict[int, Dict[int, str]]] = {}         # symbol -> IST day number -> {bar start: source}
    for sym, rows in bars.items():
        per = index.setdefault(sym, {})
        for r in rows:
            per.setdefault((r[0] + 19800) // 86400, {})[r[0]] = source[(sym, r[0])]
    out = []
    for d in days:
        if d["kind"] == "holiday":
            out.append({**d, "status": "holiday", "note": "NSE holiday: no trading.", "picks": {}, "others": []})
            continue
        if d["kind"] == "special":
            out.append({**d, "status": "unavailable", "picks": {}, "others": [],
                        "note": "Special (Muhurat) session: its bars are off the regular 15-minute grid, so the radar has "
                                "no same-time history to judge them by. No practice companies."})
            continue
        start, trade_end = d["open"], d["trade_end"]
        times = list(range(start, trade_end, BAR))
        day_shocks = by_day.get(d["day"], [])
        number = (start + 19800) // 86400
        complete = []
        for sym, per in index.items():
            have = per.get(number) or {}
            if sym in names and all(t in have for t in times) and len({have[t] for t in times}) == 1:
                complete.append(sym)
        chosen = pick(day_shocks, complete, start, trade_end)
        picks = {}
        for sym, anchor in chosen.items():
            alerts = alerts_for(sym, day_shocks, d["close"])
            archive = [list(r) for r in bars[sym] if d["open"] <= r[0] < d["close"]]
            picks[sym] = {"name": names[sym], "anchor": anchor["bar_start"] + BAR, "tier": anchor["strength"].upper(),
                          "alerts": alerts, "archive": archive, "archive_source": source[(sym, times[0])]}
        others = sorted(({"at": s["bar_start"] + BAR, "symbol": s["symbol"], "tier": s["strength"].upper(),
                          "sign": s["sign"]} for s in day_shocks if s["symbol"] not in picks),
                        key=lambda x: (x["at"], x["symbol"]))
        note = "" if len(picks) == PICKS else f"Only {len(picks)} companies met the radar and complete-chart rules."
        out.append({**d, "status": "ready" if len(picks) == PICKS else ("partial" if picks else "unavailable"),
                    "note": note, "picks": picks, "others": others, "complete": len(complete)})
    log(f"picked {sum(len(x['picks']) for x in out)} company-days over {sum(1 for x in out if x['picks'])} days")
    return {"days": out, "shocks": len(shocks)}


def fetch_minutes(day: str, symbol: str, upstox) -> List[list]:
    """One stock-day of Upstox's historical 1-minute candles: [[t, o, h, l, c, v], ...] (read-only market data)."""
    from urllib.parse import quote
    key = quote(upstox.key("EQ", symbol), safe="")
    data = upstox._get(f"/v3/historical-candle/{key}/minutes/1/{day}/{day}", lane="history",
                       endpoint="/v3/historical-candle")
    rows = upstox._parse((data or {}).get("candles") or [], 1)
    return [[int(r["t"]), float(r["o"]), float(r["h"]), float(r["l"]), float(r["c"]), float(r["v"])] for r in rows
            if _ist(r["t"]).date().isoformat() == day]


_SCHEMA = """
CREATE TABLE meta(key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE days(day TEXT PRIMARY KEY, kind TEXT, status TEXT, note TEXT, open_t INTEGER, entry_end INTEGER,
                  trade_end INTEGER, close_t INTEGER, stocks INTEGER, minute_stocks INTEGER);
CREATE TABLE stocks(day TEXT, symbol TEXT, name TEXT, interval INTEGER, source TEXT, unlock_t INTEGER, tier TEXT,
                    checks TEXT, PRIMARY KEY(day, symbol));
CREATE TABLE bars(day TEXT, symbol TEXT, t INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, PRIMARY KEY(day, symbol, t));
CREATE TABLE alerts(day TEXT, symbol TEXT, at INTEGER, data TEXT);
CREATE INDEX alerts_day ON alerts(day, at);
CREATE TABLE others(day TEXT, at INTEGER, symbol TEXT, tier TEXT, sign INTEGER);
CREATE INDEX others_day ON others(day, at);
"""


def build(runtime: Optional[Path] = None, fetch: bool = True, log=print, minutes_cache: Optional[Path] = None) -> Path:
    """Write practice.db (atomically): roster, checked candles (1-minute where Upstox has them, else the archive's
    15-minute bars, marked), alerts and the day's other radar alerts."""
    runtime = runtime or RUNTIME
    roster = select(runtime, log=log)
    upstox = None
    if fetch:
        from .env_loader import load_dotenv
        load_dotenv(ROOT / ".env")
        from .providers.upstox import Upstox
        upstox = Upstox(runtime)
    cache = {}
    if minutes_cache and minutes_cache.exists():
        with closing(sqlite3.connect(minutes_cache)) as db:
            cache = {(r[0], r[1]): json.loads(r[2]) for r in db.execute("SELECT day, symbol, bars FROM m")}
    target = path(runtime)
    tmp = target.with_suffix(".building")
    tmp.unlink(missing_ok=True)
    fetched = failed = 0
    with closing(sqlite3.connect(tmp)) as db:
        db.executescript(_SCHEMA)
        for d in roster["days"]:
            minute_stocks = 0
            for sym, p in d["picks"].items():
                rows, error = cache.get((d["day"], sym)), None
                if rows is None and upstox is not None:
                    try:
                        rows = fetch_minutes(d["day"], sym, upstox)
                        fetched += 1
                        if minutes_cache:
                            with closing(sqlite3.connect(minutes_cache)) as c:
                                c.execute("CREATE TABLE IF NOT EXISTS m(day TEXT, symbol TEXT, bars TEXT, PRIMARY KEY(day, symbol))")
                                c.execute("INSERT OR REPLACE INTO m VALUES(?,?,?)", (d["day"], sym, json.dumps(rows)))
                                c.commit()
                        time.sleep(0.15)
                    except Exception as exc:                  # noqa: BLE001 - one failed stock-day falls back to 15 minutes
                        failed += 1
                        error = f"{type(exc).__name__}: {str(exc)[:120]}"
                good, checks = check_minutes(rows or [], d["open"], d["close"])
                checks.update(compare(good, p["archive"], d["open"]) if good else {})
                usable = (good and checks["dropped"] <= MAX_BAD_MINUTES and checks["candles"] >= 0.8 * checks["expected"]
                          and (checks.get("max_close_gap_bps") or 0) <= MAX_CLOSE_GAP_BPS)
                if usable:
                    interval, candles, src = MINUTE, good, "Upstox historical 1-minute candles"
                    minute_stocks += 1
                else:
                    interval, candles = BAR, p["archive"]
                    src = f"Avyakta 15-minute candle archive ({p['archive_source']})"
                    checks["fallback"] = error or ("no 1-minute candles" if not good else "1-minute candles failed checks")
                checks["archive_source"] = p["archive_source"]
                unlock = min(a["at"] for a in p["alerts"])
                db.execute("INSERT INTO stocks VALUES(?,?,?,?,?,?,?,?)",
                           (d["day"], sym, p["name"], interval, src, unlock, p["tier"], json.dumps(checks)))
                db.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?,?)", [(d["day"], sym, *r) for r in candles])
                db.executemany("INSERT INTO alerts VALUES(?,?,?,?)",
                               [(d["day"], sym, a["at"], json.dumps(a, allow_nan=False)) for a in p["alerts"]])
            db.executemany("INSERT INTO others VALUES(?,?,?,?,?)",
                           [(d["day"], o["at"], o["symbol"], o["tier"], o["sign"]) for o in d["others"]])
            status = d["status"]
            if status == "ready" and minute_stocks < PICKS:
                status = "partial"
            note = d["note"]
            if d["picks"] and minute_stocks < len(d["picks"]):
                short = len(d["picks"]) - minute_stocks
                note = (note + " " if note else "") + (f"{short} of {len(d['picks'])} companies "
                                                       f"{'has' if short == 1 else 'have'} only 15-minute candles.")
            db.execute("INSERT INTO days VALUES(?,?,?,?,?,?,?,?,?,?)",
                       (d["day"], d["kind"], status, note, d.get("open"), d.get("entry_end"), d.get("trade_end"),
                        d.get("close"), len(d["picks"]), minute_stocks))
            if d["picks"]:
                log(f"{d['day']}: {', '.join(d['picks'])} ({minute_stocks} with 1-minute candles)")
        meta = {"version": VERSION, "built": time.time(), "first": FIRST.isoformat(), "last": LAST.isoformat(),
                "picks": PICKS, "start_cash": START_CASH, "slippage_bps": SLIP_BPS, "selection": SELECTION,
                "fills": FILLS, "radar_shocks_scanned": roster["shocks"], "fetched": fetched, "fetch_failed": failed}
        db.executemany("INSERT INTO meta VALUES(?,?)", [(k, json.dumps(v)) for k, v in meta.items()])
        db.commit()
    tmp.replace(target)
    log(f"wrote {target} ({fetched} stock-days fetched, {failed} failed)")
    return target


# ----------------------------------------------------------------------------------------------- serving (read-only)
def _open(runtime: Optional[Path] = None):
    p = path(runtime)
    if not p.exists():
        raise ValueError("The practice data is not built yet. Run: venv/bin/python -m india_terminal.practice build")
    conn = sqlite3.connect(p.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def fee_schedule() -> Dict[str, Any]:
    f = CONFIG["fees"]
    return {"MIS": dict(f["MIS"]), **{k: f[k] for k in ("brokerage_cap", "exchange", "sebi", "ipft", "gst")}}


def calendar(runtime: Optional[Path] = None) -> Dict[str, Any]:
    """The day picker: every weekday of the range with its status. Company names are not listed here: a company
    appears in the replay only once the radar has alerted it."""
    with _open(runtime) as db:
        meta = {r["key"]: json.loads(r["value"]) for r in db.execute("SELECT key, value FROM meta")}
        if meta.get("version") != VERSION:
            raise ValueError("The practice data is from another version. Rebuild it: venv/bin/python -m india_terminal.practice build")
        days = [{"day": r["day"], "kind": r["kind"], "status": r["status"], "note": r["note"], "open": r["open_t"],
                 "entry_end": r["entry_end"], "trade_end": r["trade_end"], "close": r["close_t"], "stocks": r["stocks"],
                 "minute_stocks": r["minute_stocks"]} for r in db.execute("SELECT * FROM days ORDER BY day")]
    return {"days": days, "meta": meta, "fees": fee_schedule(), "start_cash": START_CASH, "slippage_bps": SLIP_BPS}


def _int(value, name) -> Optional[int]:
    if value in (None, ""):
        return None
    try:
        out = int(float(value))
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a time in seconds") from None
    return out


def replay(day: str, until, since=None, runtime: Optional[Path] = None) -> Dict[str, Any]:
    """What the Desk may show at `until` (epoch seconds) of `day`: nothing later. With `since` (the previous `until`)
    only what became known after it, plus the whole morning of a company first alerted in between."""
    try:
        date.fromisoformat(day)
    except (TypeError, ValueError):
        raise ValueError("Choose a practice day (YYYY-MM-DD)") from None
    until, since = _int(until, "until"), _int(since, "since")
    with _open(runtime) as db:
        d = db.execute("SELECT * FROM days WHERE day=?", (day,)).fetchone()
        if d is None:
            raise ValueError(f"{day} is outside the practice range (1 Sep - 30 Nov 2026)")
        if d["status"] not in ("ready", "partial"):
            raise ValueError(f"{day}: {d['note'] or 'no practice data'}")
        until = d["open_t"] if until is None else max(d["open_t"], min(until, d["close_t"]))
        if since is not None and not d["open_t"] <= since <= until:
            since = None
        stocks = []
        for s in db.execute("SELECT * FROM stocks WHERE day=? AND unlock_t<=? ORDER BY unlock_t, symbol", (day, until)):
            fresh = since is None or s["unlock_t"] > since
            lo = -1 if fresh else since
            # closed candles only: a candle is known once its interval has passed
            rows = [list(r) for r in db.execute(
                "SELECT t, o, h, l, c, v FROM bars WHERE day=? AND symbol=? AND t+?<=? AND t+?>? ORDER BY t",
                (day, s["symbol"], s["interval"], until, s["interval"], lo))]
            forming = db.execute("SELECT t, o FROM bars WHERE day=? AND symbol=? AND t<? AND t+?>? ORDER BY t DESC LIMIT 1",
                                 (day, s["symbol"], until, s["interval"], until)).fetchone()
            checks = json.loads(s["checks"])
            stocks.append({"symbol": s["symbol"], "name": s["name"], "interval": s["interval"], "source": s["source"],
                           "unlocked_at": s["unlock_t"], "tier": s["tier"], "full": fresh, "bars": rows,
                           "forming": list(forming) if forming else None,
                           "checks": {k: checks.get(k) for k in ("candles", "expected", "missing", "dropped",
                                                                 "max_close_gap_bps", "fallback")}})
        lo = -1 if since is None else since
        alerts = [{"symbol": r["symbol"], **json.loads(r["data"]), "origin": "reconstructed"} for r in db.execute(
            "SELECT symbol, data FROM alerts WHERE day=? AND at<=? AND at>? ORDER BY at, symbol", (day, until, lo))]
        others = [dict(r) for r in db.execute(
            "SELECT at, symbol, tier, sign FROM others WHERE day=? AND at<=? AND at>? ORDER BY at, symbol", (day, until, lo))]
        total_others = db.execute("SELECT count(*) FROM others WHERE day=? AND at<=?", (day, until)).fetchone()[0]
    return {"day": day, "until": until, "since": since, "status": d["status"], "note": d["note"],
            "open": d["open_t"], "entry_end": d["entry_end"], "trade_end": d["trade_end"], "close": d["close_t"],
            "stocks": stocks, "alerts": alerts, "others": others, "others_total": total_others}


if __name__ == "__main__":
    import argparse
    ap = argparse.ArgumentParser(description="Build the Desk's radar practice data (work/runtime/practice.db).")
    ap.add_argument("command", choices=["build"])
    ap.add_argument("--no-fetch", action="store_true", help="use only the 15-minute archive (no Upstox requests)")
    ap.add_argument("--cache", type=Path, default=RUNTIME / "practice_minutes.db",
                    help="fetched 1-minute candles are kept here, so a rebuild does not ask Upstox again")
    a = ap.parse_args()
    build(fetch=not a.no_fetch, minutes_cache=a.cache)
