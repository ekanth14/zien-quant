"""Top-N NSE universe from the exchange's own daily reports, plus the bar backfill that feeds it.

Universe (default 2,000 stocks):
  1. Download NSE's full bhavcopy (sec_bhavdata_full_DDMMYYYY.csv, public, no session) for the last
     20 sessions; every day is cached in nse_daily.db (close, turnover, delivery %), which also gives the
     delivery-% history the research strategies use.
  2. Keep EQ-series stocks with a verified Zerodha MIS leverage above 3x (leverage.py) seen on at least 10 of those sessions, priced >= Rs 20 on the latest one.
     Trade-to-trade series (BE / BZ), ETFs / funds and the config's exclusions are left out, each with
     its reason.
  3. Rank by median daily turnover and keep the top N. Rank = liquidity; "potential" is the scanner's job.

Backfill (worker, rate-limited, resumable): daily bars for every universe stock, 15-minute bars for the
first `intraday_top` by rank, written to the candle archive through the active provider.
"""
from __future__ import annotations

import argparse
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from statistics import median
from typing import Callable, Dict, List, Optional

from . import exchange, leverage, service
from .market import CONFIG, IST, RUNTIME, session

DB = RUNTIME / "nse_daily.db"
# A stock with this many daily bars only needs topping up; fewer -> fetch ~5.5 years (Lab needs >= 400).
DEEP_BARS = 1000
DEFAULTS = {"size": 2000, "sessions": 20, "min_sessions": 10, "min_price": 20.0, "intraday_top": 300}
HISTORY_START = date(2023, 5, 6)  # Keep provider requests within the app's supported chart-history window.


def settings() -> Dict[str, float]:
    return {**DEFAULTS, **CONFIG.get("universe", {})}


def _db():
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS daily(day TEXT, symbol TEXT, series TEXT, close REAL, turnover REAL,"
                 " delivery_pct REAL, PRIMARY KEY(day, symbol))")
    conn.execute("CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY, rows INTEGER, fetched REAL)")
    return conn


def sessions(n: int, end: Optional[date] = None) -> List[date]:
    """The last n NSE sessions on or before `end` (default: the last completed one), newest first."""
    from .scanner import last_close_date
    day = end or last_close_date(datetime.now(IST))
    if day is None:
        raise ValueError("NSE calendar unavailable for the current year")
    out = []
    for _ in range(n * 3):
        info = session(datetime(day.year, day.month, day.day, 12, tzinfo=IST))
        if info["status"] == "Calendar unavailable":
            break
        if info["open"]:
            out.append(day)
            if len(out) == n:
                break
        day -= timedelta(days=1)
    return out


def load_day(day: date, fetch: Callable[[str], str] = exchange.download) -> int:
    """Cache one session's bhavcopy in nse_daily.db (skipped when already cached)."""
    with closing(_db()) as db:
        if db.execute("SELECT 1 FROM days WHERE day=?", (day.isoformat(),)).fetchone():
            return 0
        rows = exchange.parse_bhav(fetch(exchange.BASE + "products/content/sec_bhavdata_full_" + day.strftime("%d%m%Y") + ".csv"), day)
        with db:
            db.executemany("INSERT OR REPLACE INTO daily VALUES(?,?,?,?,?,?)",
                           [(day.isoformat(), s, r["series"], r["price"], r["turnover"], r["delivery_pct"]) for s, r in rows.items()])
            db.execute("INSERT OR REPLACE INTO days VALUES(?,?,?)", (day.isoformat(), len(rows), time.time()))
        return len(rows)


def funds() -> Dict[str, str]:
    """ETFs and other funds (NSE lists them in the EQ series): FYERS master 'fund' rows, plus ETF-style names."""
    import re
    out: Dict[str, str] = {}
    path = RUNTIME / "fyers_nse_cm.csv"
    if path.exists():
        from .fyers_history import FyersHistoryProvider
        for r in FyersHistoryProvider(RUNTIME)._read_master(path.read_text(encoding="utf8")):
            if r["symbol"].endswith("-EQ") and (r["kind"] == "fund" or re.search(r"ETF|BEES", r["name"].upper())):
                out[r["short_symbol"]] = r["name"]
    return out


def is_fund(symbol: str, known: Dict[str, str]) -> bool:
    import re
    return symbol in known or bool(re.search(r"(BEES|IETF|ETF)$", symbol))


def build(size: Optional[int] = None, fetch: Callable[[str], str] = exchange.download, end: Optional[date] = None) -> Dict:
    cfg = settings()
    size = int(size or cfg["size"])
    days = sessions(int(cfg["sessions"]), end)
    loaded, missing = [], []
    for d in days:
        try:
            load_day(d, fetch)
            loaded.append(d.isoformat())
        except Exception as exc:                       # a missing report is recorded, never fatal
            missing.append(f"{d.isoformat()}: {type(exc).__name__}")
    if not loaded:
        raise ValueError("No NSE bhavcopy could be loaded")
    latest = max(loaded)
    with closing(_db()) as db:
        rows = db.execute(f"SELECT day, symbol, series, close, turnover, delivery_pct FROM daily WHERE day IN "
                          f"({','.join('?' * len(loaded))})", loaded).fetchall()
    per: Dict[str, Dict] = {}
    for day, sym, series, close, turnover, deliv in rows:
        p = per.setdefault(sym, {"turnover": [], "delivery": [], "series": None, "price": None, "day": ""})
        p["turnover"].append(turnover)
        if deliv is not None:
            p["delivery"].append(deliv)
        if day >= p["day"]:
            p.update(day=day, series=series, price=close)
    excluded: Dict[str, str] = {}
    candidates = []
    blocked = set(CONFIG["scanner"].get("exclude", []))
    fund_names = funds()
    lev = leverage.status()
    lev_eligible = lev["eligible"]
    for sym, p in per.items():
        if sym in blocked:
            excluded[sym] = "excluded in config"
        elif p["day"] != latest:
            excluded[sym] = "not traded on the latest session"
        elif is_fund(sym, fund_names):
            excluded[sym] = "ETF / fund, not a stock"
        elif p["series"] != "EQ":
            excluded[sym] = f"{p['series']} series (trade-to-trade)"
        elif len(p["turnover"]) < cfg["min_sessions"]:
            excluded[sym] = f"traded on {len(p['turnover'])} of {len(loaded)} sessions"
        elif p["price"] < cfg["min_price"]:
            excluded[sym] = f"price Rs {p['price']:.2f} < Rs {cfg['min_price']:g}"
        elif sym not in lev_eligible:
            excluded[sym] = ("no verified Zerodha MIS leverage above 3x" if lev["status"] == "ready"
                             else f"Zerodha leverage data {lev['status']}")
        else:
            candidates.append((median(p["turnover"]), sym, p))
    candidates.sort(reverse=True)
    for _, sym, _p in candidates[size:]:
        excluded[sym] = "outside the top by median turnover"
    members = [{"symbol": sym, "rank": i + 1, "leverage": lev_eligible[sym]["leverage"], "leverage_checked_at": lev_eligible[sym]["checked_at"], "median_turnover": round(t, 2), "price": p["price"],
                "delivery_pct": round(median(p["delivery"]), 2) if p["delivery"] else None}
               for i, (t, sym, p) in enumerate(candidates[:size])]
    doc = {"as_of": latest, "built_at": time.time(), "size": len(members), "target": size, "sessions": loaded,
           "missing_sessions": missing, "min_turnover_included": members[-1]["median_turnover"] if members else None,
           "symbols": members, "excluded": excluded, "excluded_count": len(excluded),
           "source": "NSE sec_bhavdata_full (nsearchives.nseindia.com/products/content/)", "leverage": {k: lev[k] for k in ("status", "threshold", "source_url", "checked_at", "source_updated_at")}}
    service.write("universe.json", doc)
    return {k: doc[k] for k in ("as_of", "size", "target", "excluded_count", "missing_sessions", "min_turnover_included")}


def load_history(weekdays: int = 300, fetch: Callable[[str], str] = exchange.download) -> Dict[str, int]:
    """Cache older NSE bhavcopies (delivery-% history for the research strategies). The NSE calendar is only
    configured for recent years, so this walks back over weekdays: a holiday has no report and is skipped."""
    day = sessions(1)[0]
    got = skipped = 0
    for _ in range(weekdays):
        day -= timedelta(days=1)
        while day.weekday() >= 5:
            day -= timedelta(days=1)
        try:
            got += bool(load_day(day, fetch))
        except Exception:
            skipped += 1
    return {"loaded": got, "no_report": skipped}


def members() -> List[str]:
    return [r["symbol"] for r in service.universe().get("symbols", [])]


def delivery_series(symbol: str) -> Dict[str, float]:
    """{session date: delivery %} for one stock, from every cached bhavcopy."""
    if not DB.exists():
        return {}
    with closing(_db()) as db:
        return {d: v for d, v in db.execute("SELECT day, delivery_pct FROM daily WHERE symbol=? AND delivery_pct IS NOT NULL",
                                            (symbol,))}


# ---------------------------------------------------------------------------------------------- backfill
NSE_TOPUP_SESSIONS = 5     # daily candles missing for at most this many sessions come from NSE's bhavcopy, not FYERS
CLOSE_FIX_MAX = 0.07       # a broker's close at most this far from NSE's is replaced by it; more is a split or bonus


def _deep(bars) -> bool:
    """Complete daily history: enough bars for the Lab gate, or the archive already starts at the provider's first date
    (FYERS keeps daily bars only from May 2023, so 1,000 bars is never reached): only recent days can be missing."""
    return len(bars) >= DEEP_BARS or bool(bars) and datetime.fromtimestamp(bars[0]["t"], IST).date() <= HISTORY_START + timedelta(days=31)


def official_closes(days: List[date]) -> Dict[tuple, float]:
    """{(symbol, day): NSE's official close} from the day files already cached in nse_daily.db (load_day), no download.
    Empty when the cache cannot be read: then nothing is corrected, and the rest of the refresh goes on."""
    if not days or not DB.exists():
        return {}
    try:
        with closing(sqlite3.connect(f"file:{DB}?mode=ro", uri=True, timeout=10)) as db:
            rows = db.execute("SELECT symbol, day, close FROM daily WHERE series='EQ' AND close>0 AND day IN "
                              f"({','.join('?' * len(days))})", [d.isoformat() for d in days]).fetchall()
    except sqlite3.Error:
        return {}
    return {(s, date.fromisoformat(d)): float(c) for s, d, c in rows}


def wrong_closes(sym: str, bars: List[Dict], official: Dict[tuple, float]) -> List[date]:
    """The sessions whose stored bar is a broker's with a close that is not the exchange's: read before the closing auction
    had ended, or the last trade in place of the auction price."""
    out = []
    for b in bars:
        d = datetime.fromtimestamp(b["t"], IST).date()
        close = official.get((sym, d))
        if close and b.get("source") != "NSE" and 0.005 <= abs(close - b["c"]) <= CLOSE_FIX_MAX * b["c"]:
            out.append(d)
    return out


def nse_topup(syms: List[str], last_session: date, fetch: Callable[[str], str] = exchange.download, archive=None,
              back: int = NSE_TOPUP_SESSIONS) -> Dict:
    """Daily candles from NSE's own full bhavcopy instead of one FYERS request per stock (about 600 a day): every stock
    with recent history that misses some of the last `back` sessions gets them from the exchange's file, one
    public download per session, written with source "NSE" (the exchange's official open, high, low, close and traded
    quantity). Missing sessions are filled only when the file has the stock's EQ bar for every one of them; otherwise the
    stock is left to the broker as before. An existing bar is replaced only when its close is not NSE's official one
    (wrong_closes). Returns {"days", "added", "fixed"}."""
    from . import data
    days = sessions(back + 1, end=last_session)                   # newest first
    if len(days) < 2 or days[0] != last_session:
        return {"days": [], "added": {}, "fixed": {}}
    floor, window = days[-1], sorted(days[:-1])                    # every session after `floor`, up to the last close
    wanted: Dict[str, List[date]] = {}
    official, wrong = official_closes(window), {}
    for sym in syms:
        try:
            bars = data.candles(sym, "1d")
        except Exception:
            continue
        differ = wrong_closes(sym, bars[-len(days):], official)
        if differ:
            wrong[sym] = differ
        # A new listing can have months of valid bars without meeting the deep-history
        # threshold. Its recent closes still count toward the delivery plan's coverage.
        if not bars or datetime.fromtimestamp(bars[0]["t"], IST).date() > floor:
            continue
        # A newer close can arrive before an earlier one. Repair gaps inside the
        # five-session window as well as missing days at the end of the series.
        recent = {datetime.fromtimestamp(b["t"], IST).date() for b in bars[-len(days):]}
        recent.intersection_update(days)
        if recent:
            first = min(recent)
            missing = [d for d in window if d > first and d not in recent]
            if missing:
                wanted[sym] = missing
    files = {}
    for d in sorted({d for part in (*wanted.values(), *wrong.values()) for d in part}):
        try:
            files[d] = exchange.parse_bhav_bars(fetch(exchange.BASE + "products/content/sec_bhavdata_full_"
                                                      + d.strftime("%d%m%Y") + ".csv"), d)
        except Exception:
            continue                                               # not published yet, or NSE unreachable
    if not files:
        return {"days": [], "added": {}, "fixed": {}}
    if archive is None:
        from .candle_archive import CandleArchive
        archive = CandleArchive(str(RUNTIME / "candles.db"))
    added = {}
    for sym, missing in wanted.items():
        bars = [files[d][sym] for d in missing if d in files and sym in files[d]]
        if len(bars) == len(missing) and archive.archive_closed_candles(sym, 1440, bars, source="NSE") == len(bars):
            added[sym] = len(bars)
    fixed = {}
    for sym, differ in wrong.items():
        bars = [files[d][sym] for d in differ if d in files and sym in files[d]]
        if bars and archive.archive_closed_candles(sym, 1440, bars, source="NSE") == len(bars):
            fixed[sym] = len(bars)
    return {"days": [d.isoformat() for d in sorted(files)], "added": added, "fixed": fixed}


def backfill(provider, daily_days: Optional[int] = None, intraday_days: int = 55, limit: Optional[int] = None,
             progress: Callable[[Dict], None] = lambda d: service.write("backfill.json", d), catch_up: bool = False,
             fetch: Callable[[str], str] = exchange.download) -> Dict:
    """Daily bars for every universe stock (skipping ones already current), 15m for the top ranks.
    catch_up=True (the pre-market catch-up): only bring stocks that already have deep history up to the last close,
    one small request each; the long first-time downloads wait for the evening run.
    NSE's bhavcopy supplies missing recent bars first. The broker still handles deep downloads and unresolved gaps."""
    from . import data
    # A hard-coded 2,000 calendar days reaches back before FYERS' supported start date and makes every
    # first-time daily request fail. Use the exact supported boundary unless the caller overrides it.
    if daily_days is None:
        daily_days = max(1, (datetime.now(IST).date() - HISTORY_START).days)
    cfg = settings()
    syms = members()[:limit] if limit else members()
    if not syms:
        raise ValueError("Build the universe first")
    last_session = sessions(1)[0]
    from .fyers_limits import FyersDataQuotaError
    state = {"provider": provider.name, "request_policy": "shared-45-per-minute-4500-per-day" if provider.name == "FYERS" else "provider-default",
             "started": time.time(), "total": len(syms), "done": 0, "skipped": 0,
             "failed": 0, "deferred": 0, "quota_deferred": False, "errors": [], "running": True, "catch_up": catch_up, "later": 0}
    progress(state)
    try:
        top = nse_topup(syms, last_session, fetch=fetch)
        state.update(nse=len(top["added"]), nse_days=top["days"], nse_fixed=len(top["fixed"]))
    except Exception as exc:                                       # never stops the broker backfill below
        state.update(nse=0, nse_error=f"{type(exc).__name__}: {str(exc)[:100]}")
    progress(state)
    for i, sym in enumerate(syms):
        try:
            bars = data.candles(sym, "1d")
            deep = _deep(bars)
            fresh = bars and datetime.fromtimestamp(bars[-1]["t"], IST).date() >= last_session and deep
            if fresh:
                state["skipped"] += 1
            elif catch_up and not deep:
                state["later"] += 1                 # a first-time deep download: left for the evening run
            else:
                provider.history(sym, 1440, daily_days if not deep else 15)
            if i < cfg["intraday_top"]:
                last15 = data.candles(sym, "15m")
                if not last15 or datetime.fromtimestamp(last15[-1]["t"], IST).date() < last_session:
                    provider.history(sym, 15, intraday_days if len(last15) < 100 else 5)
            state["done"] += 1
        except FyersDataQuotaError as exc:
            state.update(quota_deferred=True, deferred=len(syms)-i, quota_reason=str(exc), at=time.time())
            progress(state)
            break
        except Exception as exc:
            state["failed"] += 1
            if len(state["errors"]) < 25:
                state["errors"].append(f"{sym}: {str(exc)[:80]}")
        if i % 25 == 0 or i == len(syms) - 1:
            state["at"] = time.time()
            progress(state)
    from .providers.base import INDICES
    if not state["quota_deferred"]:
        for idx in [f"NSE:{name}-INDEX" for name in INDICES]: # NIFTY, India VIX and the sector indices
            try:
                provider.history(idx, 1440, daily_days)
            except FyersDataQuotaError as exc:
                state.update(quota_deferred=True, quota_reason=str(exc), at=time.time())
                break
            except Exception:
                pass
    state.update(running=False, finished=time.time())
    progress(state)
    return state


FYERS_INTRADAY_DAYS = 360     # FYERS serves intraday (minute) history for a rolling ~1 year (measured Nov 2026)


def backfill_intraday(provider, top: int = 100, tf: int = 15, since: Optional[date] = None,
                      progress: Callable[[Dict], None] = lambda d: service.write("backfill_intraday.json", d),
                      pause: float = 0.25) -> Dict:
    """Deep intraday history (default: 15m for the ~1 year FYERS keeps) for the `top` most liquid universe stocks, so intraday
    strategies have years of bars for the Lab gate. Incremental: a stock whose archive already reaches back to
    `since` only fetches the last few days. FYERS Standard's shared data-API limiter paces requests and stops
    this pass cleanly when the local daily allowance is reserved."""
    from . import data
    from .fyers_limits import FyersDataQuotaError
    syms = members()[:top]
    if not syms:
        raise ValueError("Build the universe first")
    today = datetime.now(IST).date()
    since = since or today - timedelta(days=FYERS_INTRADAY_DAYS)
    state = {"provider": provider.name, "interval": f"{tf}m", "since": since.isoformat(), "started": time.time(),
             "total": len(syms), "done": 0, "bars": 0, "failed": 0, "deferred": 0,
             "quota_deferred": False, "errors": [], "running": True}
    progress(state)
    label = {1: "1m", 5: "5m", 15: "15m", 60: "1h"}[tf]
    for i, sym in enumerate(syms):
        have = data.candles(sym, label, limit=200000)
        deep = have and datetime.fromtimestamp(have[0]["t"], IST).date() <= since + timedelta(days=7)
        days = 5 if deep else (today - since).days
        for attempt in (1, 2):
            try:
                before = len(have)
                provider.history(sym, tf, days)
                state["bars"] += max(0, len(data.candles(sym, label, limit=200000)) - before)
                state["done"] += 1
                break
            except FyersDataQuotaError as exc:
                state.update(quota_deferred=True, deferred=len(syms)-i, quota_reason=str(exc))
                break
            except Exception as exc:
                if attempt == 1 and ("limit" in str(exc).lower() or "429" in str(exc)):
                    time.sleep(60)
                    continue
                if attempt == 1 and "range" in str(exc).lower() and days > 60:
                    days = 60                            # recent listing: no bars that far back, take what exists
                    continue
                state["failed"] += 1
                if len(state["errors"]) < 25:
                    state["errors"].append(f"{sym}: {str(exc)[:80]}")
                break
        if state["quota_deferred"]:
            state["at"] = time.time()
            progress(state)
            break
        time.sleep(pause * (1 if deep else max(1, days // 100)))     # ~one pause per 100-day request
        state["at"] = time.time()
        progress(state)
    state.update(running=False, finished=time.time())
    progress(state)
    return state


FYERS_DAILY_FROM = HISTORY_START           # FYERS chart history starts 6 May 2023.


def backfill_daily_broker(provider, top: int = 100, since: date = FYERS_DAILY_FROM,
                          progress: Callable[[Dict], None] = lambda d: service.write("backfill_daily.json", d)) -> Dict:
    """Broker (FYERS) daily bars for the top stocks since `since`, replacing Yahoo bars for the same sessions, so
    daily strategies can be tested on broker-verified data. NIFTY 50 and India VIX are included."""
    from .fyers_limits import FyersDataQuotaError
    # Indices first: a FYERS allowance cut-off must never leave the NIFTY 50 benchmark (needed by the Lab) unfetched.
    syms = ["NSE:NIFTY50-INDEX", "NSE:INDIAVIX-INDEX"] + members()[:top]
    today = datetime.now(IST).date()
    state = {"provider": provider.name, "since": since.isoformat(), "total": len(syms), "done": 0, "failed": 0,
             "deferred": 0, "quota_deferred": False, "errors": [], "running": True, "started": time.time()}
    for i, sym in enumerate(syms):
        days = (today - since).days
        for attempt in (1, 2, 3):
            try:
                provider.history(sym, 1440, days)
                state["done"] += 1
                break
            except FyersDataQuotaError as exc:
                state.update(quota_deferred=True, deferred=len(syms)-i, quota_reason=str(exc))
                break
            except Exception as exc:
                text = str(exc).lower()
                if attempt < 3 and ("limit" in text or "429" in text):
                    time.sleep(30 * attempt)                     # FYERS ~200 history requests a minute
                    continue
                if attempt < 3 and "range" in text and days > 400:
                    days = 400                                   # recent listing
                    continue
                state["failed"] += 1
                if len(state["errors"]) < 25:
                    state["errors"].append(f"{sym}: {str(exc)[:80]}")
                break
        if state["quota_deferred"]:
            state["at"] = time.time()
            progress(state)
            break
        time.sleep(1.5)                                          # ~4 requests per stock -> ~150 a minute
        progress(state)
    state.update(running=False, finished=time.time())
    progress(state)
    return state


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--size", type=int)
    ap.add_argument("--backfill", action="store_true")
    ap.add_argument("--limit", type=int)
    ap.add_argument("--history", type=int, help="also cache this many weekdays of older bhavcopies (delivery %%)")
    ap.add_argument("--daily-broker", type=int, metavar="TOP", help="broker daily history (FYERS: since May 2023) for the TOP stocks")
    ap.add_argument("--intraday", type=int, metavar="TOP", help="deep 15m history (the ~1 year FYERS keeps) for the TOP stocks")
    a = ap.parse_args()
    if a.daily_broker:
        from . import providers
        p, why = providers.build()
        print(backfill_daily_broker(p, top=a.daily_broker))
        raise SystemExit(0)
    if a.intraday:
        from . import providers
        p, why = providers.build()
        print(backfill_intraday(p, top=a.intraday))
        raise SystemExit(0)
    print(build(a.size))
    if a.history:
        print(load_history(a.history))
    if a.backfill:
        from . import providers
        p, why = providers.build()
        providers.write_status(p, why)
        print(backfill(p, limit=a.limit))
