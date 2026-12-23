"""Top-N NSE universe from the exchange's own daily reports, plus the bar backfill that feeds it.

Universe (default 2,000 stocks):
  1. Download NSE's full bhavcopy (sec_bhavdata_full_DDMMYYYY.csv, public, no session) for the last
     20 sessions; every day is cached in nse_daily.db (close, turnover, delivery %), which also gives the
     delivery-% history the research strategies use.
  2. Keep EQ-series stocks seen on at least 10 of those sessions, priced >= Rs 20 on the latest one.
     Trade-to-trade series (BE / BZ), ETFs / funds and the config's exclusions are left out, each with
     its reason.
  3. Rank by median daily turnover and keep the top N. Rank = liquidity; "potential" is the scanner's job.

Backfill (worker, rate-limited, resumable): daily bars for every universe stock, 15-minute bars for the
first `intraday_top` by rank, written to the candle archive through the active provider, never from before the
provider's earliest date (FYERS: 6 May 2023).
"""
from __future__ import annotations

import argparse
import sqlite3
import time
from contextlib import closing
from datetime import date, datetime, timedelta
from statistics import median
from typing import Callable, Dict, List, Optional

from . import exchange, service
from .market import CONFIG, IST, RUNTIME, session

DB = RUNTIME / "nse_daily.db"
# A stock with this many daily bars only needs topping up; fewer -> fetch ~5.5 years (Lab needs >= 400).
DEEP_BARS = 1000
DEFAULTS = {"size": 2000, "sessions": 20, "min_sessions": 10, "min_price": 20.0, "intraday_top": 300}


def settings() -> Dict[str, float]:
    return {**DEFAULTS, **CONFIG.get("universe", {})}


def _db():
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS daily(day TEXT, symbol TEXT, series TEXT, close REAL, turnover REAL,"
                 " delivery_pct REAL, PRIMARY KEY(day, symbol))")
    conn.execute("CREATE TABLE IF NOT EXISTS days(day TEXT PRIMARY KEY, rows INTEGER, fetched REAL)")
    # Backfill bookkeeping: stocks whose daily history a provider has served from as far back as it goes.
    conn.execute("CREATE TABLE IF NOT EXISTS history_complete(symbol TEXT, provider TEXT, at REAL, PRIMARY KEY(symbol, provider))")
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
        if db.execute("SELECT 1 FROM days WHERE day=? AND EXISTS "
                      "(SELECT 1 FROM daily WHERE day=days.day AND delivery_pct IS NOT NULL)", (day.isoformat(),)).fetchone():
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
        else:
            candidates.append((median(p["turnover"]), sym, p))
    candidates.sort(reverse=True)
    for _, sym, _p in candidates[size:]:
        excluded[sym] = "outside the top by median turnover"
    members = [{"symbol": sym, "rank": i + 1, "median_turnover": round(t, 2), "price": p["price"],
                "delivery_pct": round(median(p["delivery"]), 2) if p["delivery"] else None}
               for i, (t, sym, p) in enumerate(candidates[:size])]
    doc = {"as_of": latest, "built_at": time.time(), "size": len(members), "target": size, "sessions": loaded,
           "missing_sessions": missing, "min_turnover_included": members[-1]["median_turnover"] if members else None,
           "symbols": members, "excluded": excluded, "excluded_count": len(excluded),
           "source": "NSE cash bhavcopies (full report or final UDiFF)"}
    service.write("universe.json", doc)
    return {k: doc[k] for k in ("as_of", "size", "target", "excluded_count", "missing_sessions", "min_turnover_included")}


def load_history(weekdays: int = 300, fetch: Callable[[str], str] = exchange.download) -> Dict[str, int]:
    """Cache older NSE bhavcopies (delivery-% history for the research strategies). The NSE calendar is only
    configured for recent years, so this walks back over weekdays: a holiday has no report and is skipped."""
    day = sessions(1)[0]
    got = skipped = 0
    for _ in range(weekdays):
        day -= timedelta(days=1)
        while day.weekday() >= 5 and day.isoformat() not in service.CONFIG["calendar"]["special"]:
            day -= timedelta(days=1)
        try:
            got += bool(load_day(day, fetch))
        except Exception:
            skipped += 1
    return {"loaded": got, "no_report": skipped}


def members() -> List[str]:
    return [r["symbol"] for r in service.read("universe.json", {}).get("symbols", [])]


def delivery_series(symbol: str) -> Dict[str, float]:
    """{session date: delivery %} for one stock, from every cached bhavcopy."""
    if not DB.exists():
        return {}
    with closing(_db()) as db:
        return {d: v for d, v in db.execute("SELECT day, delivery_pct FROM daily WHERE symbol=? AND delivery_pct IS NOT NULL",
                                            (symbol,))}


# ---------------------------------------------------------------------------------------------- backfill
def history_floor(provider) -> Optional[date]:
    """The earliest date `provider` serves history from, or None. FYERS refuses any request that starts earlier
    ("The chart history starts on 6 May 2023"), so asking it for 2,000 days failed every stock."""
    if getattr(provider, "name", "") == "FYERS":
        from .fyers_history import MIN_HISTORY_DATE
        return MIN_HISTORY_DATE
    return None


def _span(days: int, floor: Optional[date]) -> int:
    """`days` back from today (IST, as the providers count them), but never starting before `floor`."""
    if floor is None:
        return days
    return max(1, min(days, (datetime.now(IST).date() - floor).days))


def _fetch(provider, sym: str, tf: int, days: int, floor: Optional[date]):
    try:
        return provider.history(sym, tf, _span(days, floor))
    except Exception as exc:
        if floor is not None or "history starts on" not in str(exc):
            raise
    from .fyers_history import MIN_HISTORY_DATE           # a FYERS-backed provider under another name: from its floor
    return provider.history(sym, tf, _span(days, MIN_HISTORY_DATE))


def _complete(provider_name: str) -> set:
    with closing(_db()) as db:
        return {r[0] for r in db.execute("SELECT symbol FROM history_complete WHERE provider=?", (provider_name,))}


def _mark_complete(provider_name: str, sym: str) -> None:
    with closing(_db()) as db:
        with db:
            db.execute("INSERT OR REPLACE INTO history_complete VALUES(?,?,?)", (sym, provider_name, time.time()))


def _broker_hold(started: date, now: Optional[datetime] = None) -> Optional[str]:
    """Why a broker backfill must make no more data calls now (None: go on). FYERS' daily budget resets at midnight
    IST, and a run that went on overnight would spend the next session's calls before the paper fleet needs them."""
    now = now or datetime.now(IST)
    if session(now)["status"] == "Open":
        return "NSE session open: broker data calls are left to the paper fleet until the close"
    if now.date() != started:
        return "past midnight IST: the new day's FYERS budget is left for that day's session"
    return None


def _report(state: Dict, progress: Callable[[Dict], None]) -> None:
    """Derive the summary fields from `failed_symbols` ({symbol: reason}) and publish the state."""
    by_reason: Dict[str, List[str]] = {}
    for sym, why in state["failed_symbols"].items():
        by_reason.setdefault(why, []).append(sym)
    ranked = sorted(by_reason.items(), key=lambda kv: -len(kv[1]))
    state["failures"] = {why: len(s) for why, s in ranked}
    state["pending"] = state["total"] - state["done"] - state["skipped"] - state["failed"]
    lines = [f"Stopped with {state['pending']:,} stocks pending: {state['stopped']}"] if state.get("stopped") else []
    lines += [f"{why} ({len(s):,} stock{'s' if len(s) != 1 else ''}: {', '.join(s[:5])}{', ...' if len(s) > 5 else ''})"
              for why, s in ranked]
    lines += [f"{idx}: {why}" for idx, why in state["index_errors"].items()]
    state["errors"] = lines[:25]
    state["at"] = time.time()
    progress(state)


def backfill(provider, daily_days: int = 2000, intraday_days: int = 55, limit: Optional[int] = None,
             progress: Callable[[Dict], None] = lambda d: service.write("backfill.json", d)) -> Dict:
    """Daily bars for every universe stock, 15m for the top ranks, then the indices. Resumable: a stock the provider
    has already served from its earliest date (`history_complete`) is only topped up, and skipped when current.

    Requests never start before the provider's floor (FYERS: 6 May 2023). Every call goes through the shared FYERS
    budget; when it refuses (daily calls used, or no slot soon) or FYERS rejects the token, the run stops and the rest
    stay `pending` for the next run, as does everything while the NSE session is open or once the IST date has
    changed (a broker's calls then belong to the paper fleet / the next session).

    Progress (backfill.json): `done` stocks fetched, `skipped` already current, `failed` with `failed_symbols`
    {symbol: reason} and `failures` {reason: count}, `pending` not reached, `stopped` why the run ended early,
    and `errors` one readable line per reason (the System page lists these)."""
    from . import data, fyers_budget
    from .fyers_history import FyersHistoryAuthError, FyersHistoryNotConfigured
    from .providers.base import SignedOut
    # Not the stock's fault, and every later call would fail the same way (spending the shared budget on a dead token)
    fatal = (fyers_budget.BudgetExhausted, FyersHistoryAuthError, FyersHistoryNotConfigured, SignedOut)
    cfg = settings()
    syms = members()[:limit] if limit else members()
    if not syms:
        raise ValueError("Build the universe first")
    last_session = sessions(1)[0]
    floor = history_floor(provider)
    complete = _complete(provider.name)
    state = {"provider": provider.name, "since": floor.isoformat() if floor else None, "started": time.time(),
             "total": len(syms), "done": 0, "skipped": 0, "failed": 0, "pending": len(syms), "failures": {},
             "failed_symbols": {}, "index_errors": {}, "errors": [], "running": True}

    def provider_bars(bars):
        if not getattr(provider,"realtime",False):
            return bars
        return [b for b in bars if b.get("source",provider.name) in service.VERIFIED_SOURCES]

    def daily(sym: str) -> bool:
        """Fetch what `sym` lacks; False when its daily bars are already current."""
        bars = provider_bars(data.candles(sym, "1d"))
        deep = bool(bars) and (len(bars) >= DEEP_BARS or sym in complete)
        last = datetime.fromtimestamp(bars[-1]["t"], IST).date() if bars else None
        if deep and last >= last_session:
            return False
        if deep:                                           # top up from the last bar, so a gap is filled too
            _fetch(provider, sym, 1440, max(15, (datetime.now(IST).date() - last).days + 7), floor)
        else:                                              # everything the provider has (Lab needs >= 400 bars)
            _fetch(provider, sym, 1440, daily_days, floor)
            _mark_complete(provider.name, sym)
            complete.add(sym)
        return True

    started = datetime.now(IST).date()

    def stop_now() -> bool:
        hold = getattr(provider, "realtime", False) and not state.get("stopped") and _broker_hold(started)
        if hold:
            state["stopped"] = hold + "; the universe scheduler resumes the backfill after 18:00 IST"
        return bool(state.get("stopped"))

    _report(state, progress)
    try:
        for i, sym in enumerate(syms):
            if stop_now():
                break
            stage = ""
            try:
                fetched = daily(sym)
                if i < cfg["intraday_top"]:
                    stage = "15m bars: "
                    last15 = provider_bars(data.candles(sym, "15m"))
                    previous = datetime.fromtimestamp(last15[-1]["t"],IST).date() if last15 else None
                    if previous is None or previous < last_session:
                        span = intraday_days if len(last15)<100 else max(5,(datetime.now(IST).date()-previous).days+1)
                        _fetch(provider, sym, 15, min(intraday_days,span), floor)
                        fetched = True
                state["done" if fetched else "skipped"] += 1
            except fatal as exc:                           # this stock stays pending
                state["stopped"] = str(exc)
                break
            except Exception as exc:
                state["failed"] += 1
                state["failed_symbols"][sym] = stage + (str(exc).strip()[:120] or type(exc).__name__)
            if i % 25 == 0:
                _report(state, progress)
        from .providers.base import INDICES
        for idx in [f"NSE:{name}-INDEX" for name in INDICES]:     # NIFTY, India VIX and the sector indices
            if stop_now():
                break
            try:
                daily(idx)
            except fatal as exc:
                state["stopped"] = str(exc)
            except Exception as exc:
                state["index_errors"][idx] = str(exc).strip()[:120] or type(exc).__name__
    except BaseException as exc:
        state["stopped"] = f"aborted ({type(exc).__name__}: {str(exc)[:80]})"
        raise
    finally:
        state.update(running=False, finished=time.time())
        _report(state, progress)
    return state


FYERS_INTRADAY_DAYS = 360     # FYERS serves intraday (minute) history for a rolling ~1 year (measured Nov 2026)


def backfill_intraday(provider, top: int = 100, tf: int = 15, since: Optional[date] = None,
                      progress: Callable[[Dict], None] = lambda d: service.write("backfill_intraday.json", d),
                      pause: float = 0.25) -> Dict:
    """Deep intraday history (default: 15m for the ~1 year FYERS keeps) for the `top` most liquid universe stocks, so intraday
    strategies have years of bars for the Lab gate. Incremental: a stock whose archive already reaches back to
    `since` only fetches the last few days. Paced for FYERS' ~200 history requests a minute; a rate-limit error
    waits a minute and retries once."""
    from . import data
    syms = members()[:top]
    if not syms:
        raise ValueError("Build the universe first")
    today = datetime.now(IST).date()
    since = since or today - timedelta(days=FYERS_INTRADAY_DAYS)
    floor = history_floor(provider)
    if floor and since < floor:                          # FYERS refuses requests that start before its floor
        since = floor
    state = {"provider": provider.name, "interval": f"{tf}m", "since": since.isoformat(), "started": time.time(),
             "total": len(syms), "done": 0, "bars": 0, "failed": 0, "errors": [], "running": True}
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
        time.sleep(pause * (1 if deep else max(1, days // 100)))     # ~one pause per 100-day request
        state["at"] = time.time()
        progress(state)
    state.update(running=False, finished=time.time())
    progress(state)
    return state


FYERS_DAILY_FROM = date(2023, 5, 8)        # FYERS daily history starts here (measured Nov 2026)


def backfill_daily_broker(provider, top: int = 100, since: date = FYERS_DAILY_FROM,
                          progress: Callable[[Dict], None] = lambda d: service.write("backfill_daily.json", d)) -> Dict:
    """Broker (FYERS) daily bars for the top stocks since `since`, replacing Yahoo bars for the same sessions, so
    daily strategies can be tested on broker-verified data. NIFTY 50 and India VIX are included."""
    syms = members()[:top] + ["NSE:NIFTY50-INDEX", "NSE:INDIAVIX-INDEX"]
    today = datetime.now(IST).date()
    state = {"provider": provider.name, "since": since.isoformat(), "total": len(syms), "done": 0, "failed": 0,
             "errors": [], "running": True, "started": time.time()}
    for sym in syms:
        days = (today - since).days
        for attempt in (1, 2, 3):
            try:
                provider.history(sym, 1440, days)
                state["done"] += 1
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
