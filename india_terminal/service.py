"""Shared read models for the local dashboard and its broker worker."""
from collections import Counter
from datetime import datetime, timedelta
from functools import lru_cache
import json
import os
import threading
import time
from pathlib import Path
from . import data, decision, indicators, rustcore, scanner
from .market import CONFIG, INTERVALS, IST, RUNTIME, effective_actions, session

LOCK = threading.RLock()
# Unadjusted exchange prices from a broker. Yahoo closes are split-adjusted, so they never count.
VERIFIED_SOURCES = {"FYERS", "ANGEL", "UPSTOX", "DHAN", "KITE"}
STATE = RUNTIME/"india"
STATE.mkdir(parents=True,exist_ok=True)


def patiently(step,seconds=2.):
    """Windows refuses to open a file that another program is replacing, and to replace one that it is reading. Both last for
    milliseconds, so the step is tried again; a refusal that stays is raised."""
    end = time.monotonic()+seconds
    while True:
        try:
            return step()
        except PermissionError:
            if time.monotonic()>=end:
                raise
            time.sleep(.01)


def read(name,default):
    try:
        return json.loads(patiently(lambda:(STATE/name).read_text(encoding="utf8")))
    except FileNotFoundError:
        return default


def write(name,value):
    import tempfile
    with LOCK:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf8",dir=STATE,delete=False) as stream:
            json.dump(value,stream,allow_nan=False)
            temp = Path(stream.name)
        try:
            patiently(lambda:os.replace(temp,STATE/name))
        finally:
            temp.unlink(missing_ok=True)


def records(symbol,interval,limit=4000,db=None,now=None):
    if interval=="30s":                                   # chart-only: live bars built by the chart feed worker
        from . import chartfeed
        return chartfeed.read30(symbol)[-limit:]
    actions = read("corporate_actions.json",{}).get(symbol,{})
    return data.candles(symbol,interval,now=now,actions=actions.get("events",[]),limit=limit,db=db)


def desk(symbol,interval):
    bars = records(symbol,interval)
    if not bars:
        raise ValueError("No archived candles for this instrument and interval")
    c = [b["c"] for b in bars]
    votes = indicators.model_votes(bars)
    score = indicators.pm_scores(votes)[-1]
    overlay = scanner.flow(bars)
    series = {f"ema{n}":indicators.ema(c,n) for n in (20,50,200)}
    chart = []
    pv = vol = 0
    day = None
    for i,b in enumerate(bars):
        current = datetime.fromtimestamp(b["t"],IST).date()
        # Intraday VWAP resets at the session open. Daily bars show rolling 20-bar VWAP.
        if INTERVALS.get(interval,0)>=1440:
            window = bars[max(0,i-19):i+1]
            pv = sum((r["h"]+r["l"]+r["c"])/3*r["v"] for r in window)
            vol = sum(r["v"] for r in window)
        else:
            if current != day:
                pv = vol = 0
            pv += (b["h"]+b["l"]+b["c"])/3*b["v"]
            vol += b["v"]
        day = current
        if i>=len(bars)-120:
            chart.append({**b,**{k:v[i] for k,v in series.items()},"vwap":pv/vol if vol else None})
    bias = {1:"BUY",0:"HOLD",-1:"SELL",None:"INSUFFICIENT DATA"}[indicators.pm_vote(score)]
    return {"symbol":symbol,"chart":chart,"price":c[-1],"change":c[-1]/c[-2]-1 if len(c)>1 else None,
            "votes":[{**m,"vote":votes[m["key"]][-1]} for m in indicators.MODELS],
            "score":score,"rule_bias":bias,"overlay":decision.overlay(bars,bias),
            "flow":overlay,"source":bars[-1]["source"],"as_of":bars[-1]["t"],"count":len(bars)}


def markets():
    return _directory(int(time.time()//60))


@lru_cache(maxsize=1)
def _directory(bucket):
    return rustcore.run("markets",python_markets)


def python_markets(now=None):
    """The reference for rust/src/listing.rs, and the fallback. scripts/check_rust_core.py compares them."""
    rows = data.directory(now=now)
    controls = read("controls.json",{})
    exchange = read("exchange.json",{})
    snap = controls.get("symbols",{}) if controls.get("session_date","") >= exchange.get("session_date","") else {}
    public = exchange.get("symbols",{})
    quotes = read("quotes.json",{})
    reference = read("membership.json",{})
    members = {k:set(v) for k,v in reference.get("members",{}).items()}
    ranks = {u["symbol"]:u["rank"] for u in read("universe.json",{}).get("symbols",[])}
    for r in rows:
        r["universe_rank"] = ranks.get(r["symbol"])
        for key,symbols in members.items():
            r[key] = r["symbol"] in symbols
        r["membership_date"] = reference.get("date")
        report = public.get(r["symbol"],{})
        if report.get("series")==r["series"] and report.get("as_of",0)>=r.get("as_of",0):
            r.update(report)
        r.update(snap.get(r["symbol"],{}))
        quote = quotes.get(r["symbol"])
        if quote and r["series"]=="EQ" and quote.get("stamp") and quote["stamp"]>=r.get("as_of",0):
            r.update(price=quote["price"],as_of=quote["stamp"],source=quote.get("provider","Provider")+" quote",change=quote["change"]/100 if quote["change"] is not None else None)
    return rows


WATCHED = 20     # stocks the fleet watches unless the admin chose a number: the local AI judges about 25 in a quarter hour


def scan():
    return _scan(int(time.time()//75))


@lru_cache(maxsize=1)
def _scan(bucket):
    result = rustcore.run("scan",python_scan)
    result.setdefault("picks",[r for r in result["rows"] if not r["reasons"]][:5])
    _LAST_SCAN.update(value=result,at=time.time())
    return result


def python_scan(now=None):
    """The reference for rust/src/scan.rs, and the fallback."""
    items = python_markets(now) if now else markets()
    now = now or datetime.now(IST)
    snap = read("controls.json",{})
    expected = scanner.last_close_date(now)
    day = now.date() if session(now)["status"]=="Open" else expected
    regime = snap.get("regime",{}) if day and snap.get("session_date")==day.isoformat() else {}
    rows = []
    if any(r.get("universe_rank") for r in items):     # scan the top-N universe once it exists
        items = [r for r in items if r.get("universe_rank")]
    path = RUNTIME/"candles.db"
    with (data.readonly(path) if path.exists() else _nullctx()) as db:
        for item in items:
            # Only instruments with an observed daily close can produce daily factors.
            daily = records(item["symbol"],"1d",limit=260,db=db,now=now)[-252:] if item.get("as_of") and db else []
            micro = {**snap.get("symbols",{}).get(item["symbol"],{}),"session_date":snap.get("session_date")}
            intra = records(item["symbol"],"15m",limit=60,db=db,now=now)[-60:] if daily and day and datetime.fromtimestamp(daily[-1]["t"],IST).date()==expected else []
            rows.append(scanner.factors(item,daily,micro,regime.get("nifty_return_63"),now,intra))
    return scanner.rank(rows,regime)


_LAST_SCAN = {"value":None,"at":0.0}
_SCAN_THREAD = {"t":None}


class _nullctx:
    def __enter__(self):
        return None

    def __exit__(self,*exc):
        return False


def scan_cached():
    """The last completed scan without waiting (None before the first); refreshes in the background."""
    t = _SCAN_THREAD["t"]
    if (t is None or not t.is_alive()) and time.time()-_LAST_SCAN["at"]>75:
        _SCAN_THREAD["t"] = threading.Thread(target=scan,name="scan-warm",daemon=True)
        _SCAN_THREAD["t"].start()
    return _LAST_SCAN["value"]


def research_history(symbol,interval,limit=8000,*,broker_snapshot=False):
    bars = records(symbol,interval,limit=limit)
    if broker_snapshot:
        # Historical audit only. Never submit a truncated date to the active fleet.
        last = max((i+1 for i,b in enumerate(bars) if b["source"] in VERIFIED_SOURCES),default=0)
        bars = bars[:last]
    # Test on verified data only: when older non-broker bars (e.g. Yahoo) precede a broker-sourced run, use the
    # unbroken broker run if it is long enough for the gate (400 bars).
    first = next((i for i,b in enumerate(bars) if b["source"] in VERIFIED_SOURCES), None)
    if first is not None:
        span = bars[first:]
        kept = [b for b in span if b["source"] in VERIFIED_SOURCES]
        # Tolerate isolated non-broker observations inside a broker run, never drop newer public closes.
        if len(kept) >= 400 and len(kept) >= .95*len(span) and span[-1]["source"] in VERIFIED_SOURCES:
            bars = kept
    actions = read("corporate_actions.json",{}).get(symbol,{})
    # Verified = broker bars, NSE corporate actions covering them, and every split/bonus clearly either present
    # (a jump at the ex-date) or already adjusted in the data: an ambiguous one blocks promotion.
    ambiguous = bool(actions.get("events")) and bool(effective_actions(data.candles(symbol,interval,limit=limit),actions["events"])[1])
    issues = []
    if not bars or any(b["source"] not in VERIFIED_SOURCES for b in bars):
        issues.append("History includes bars without broker verification.")
    if ambiguous:
        issues.append("Unresolved corporate actions.")
    if bars and (actions.get("verified_from","9999")>datetime.fromtimestamp(bars[0]["t"],IST).date().isoformat()
                 or actions.get("verified_to","")<datetime.fromtimestamp(bars[-1]["t"],IST).date().isoformat()):
        issues.append("Corporate action checks do not cover the full history.")
    if interval=="1d" and issues and not broker_snapshot:
        from .nse_history import research_bars
        official = research_bars(symbol,limit)
        if len(official)>=400 and (not bars or official[-1]["t"]>=bars[-1]["t"]):
            return official, "NSE exchange history checked separately. Broker verification is required for promotion."
    return bars, " ".join(issues)


def research(symbol,interval,product):
    from . import lab
    bars, coverage = research_history(symbol,interval)
    verified = not coverage
    result = lab.run(bars,interval,product,verified=verified,catalog=True,symbol=symbol)
    result["coverage"] = coverage
    path = f"{symbol}.{interval}.{product}"
    with LOCK:
        promoted = read("promoted_strategies.json",{})
        promoted[path] = {"strategies":result["promoted"],"as_of":result["as_of"],"version":lab.PROMOTION_VERSION,
                          "coverage":coverage,"timing":result.get("timing"),"bars":len(bars),
                          "max_oos_trades":max((r["oos_trades"] for r in result["rows"]),default=0),
                          "rejections":dict(Counter(reason for r in result["rows"] for reason in r["reasons"]))}
        write("promoted_strategies.json",promoted)
    return result


def replay_portfolio(symbols, model, start, end, capital, stress):
    from .portfolio_replay import run
    directory = {row["symbol"]:row for row in data.instruments() if row["series"]=="EQ"}
    series,sectors = {},{}
    for symbol in symbols:
        instrument = directory.get(symbol)
        if (instrument is None or instrument.get("kind")=="fund" or
                instrument.get("sector") in (None,"","General")):
            raise ValueError(f"{symbol} needs an NSE EQ listing and a known sector")
        bars = data.candles(symbol,"1d")
        if len(bars)<146:
            raise ValueError(f"{symbol} needs at least 146 archived daily bars")
        series[symbol] = bars
        sectors[symbol] = instrument["sector"]
    return run(series,sectors,model,start,end,capital,stress)


# ---------------------------------------------------------------- ZILLERS India pages: chart data and live tiles
def candles(symbol, interval, limit=600):
    """Closed bars with EMA 20/50/200, session VWAP (rolling 20 on daily) and RSI 14 for the Desk chart."""
    bars = records(symbol, interval)[-max(60, min(int(limit), 4000)):]
    if not bars:
        raise ValueError("No archived candles for this stock and interval yet")
    c = [b["c"] for b in bars]
    series = {f"ema{n}": indicators.ema(c, n) for n in (20, 50, 200)}
    series["rsi"] = indicators.rsi(c, 14)
    macd_line, signal, hist = indicators.macd(c)
    out, pv, vol, day = [], 0.0, 0.0, None
    for i, b in enumerate(bars):
        current = datetime.fromtimestamp(b["t"], IST).date()
        if INTERVALS.get(interval, 0) >= 1440:
            window = bars[max(0, i - 19):i + 1]
            pv = sum((r["h"] + r["l"] + r["c"]) / 3 * r["v"] for r in window)
            vol = sum(r["v"] for r in window)
        else:
            if current != day:
                pv = vol = 0.0
            pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
            vol += b["v"]
        day = current
        out.append({"t": b["t"], "o": b["o"], "h": b["h"], "l": b["l"], "c": b["c"], "v": b["v"],
                    **{k: v[i] for k, v in series.items()}, "vwap": pv / vol if vol else None,
                    "macd": macd_line[i], "signal": signal[i], "hist": hist[i]})
    return {"symbol": symbol, "interval": interval, "bars": out, "source": bars[-1]["source"], "count": len(out)}


_live_cache = {"at": 0.0, "key": None, "quotes": {}}


def _yahoo_quotes(symbols):
    """Dashboard-side fallback quotes (no key, may be delayed), cached for 20 s."""
    key = tuple(sorted(symbols))
    if _live_cache["key"] == key and time.time() - _live_cache["at"] < 20:
        return _live_cache["quotes"]
    from . import providers
    try:
        got = providers.yahoo().quotes(["NSE:" + s + "-EQ" for s in symbols])
        quotes = {k[4:-3]: {**v, "source": "Yahoo · may be delayed", "delayed": True} for k, v in got.items()}
    except Exception:
        quotes = {}
    _live_cache.update(at=time.time(), key=key, quotes=quotes)
    return quotes


def watchlist():
    doc = read("watchlist.json", {})
    return [s for s in doc.get("pinned", []) if isinstance(s, str)]


def live(positions=None, picks=8):
    """Tiles for held positions, pinned stocks and the scanner's top picks: last price (broker quote when
    the worker's quotes are under 90 s old, else Yahoo marked delayed) and a 15-minute sparkline."""
    positions = positions or []
    held = [p["symbol"] for p in positions]
    pinned = watchlist()
    cached = scan_cached()                              # never block the Live page on a full scan
    top = [r["symbol"] for r in (cached or {}).get("picks", [])][:picks]
    liquid = [u["symbol"] for u in read("universe.json", {}).get("symbols", [])[:12]]
    symbols = list(dict.fromkeys(held + pinned + top))[:40]
    if len(symbols) < 8:                                  # nothing held or pinned yet: show the most liquid stocks
        symbols = list(dict.fromkeys(symbols + liquid))[:12]
    broker = read("quotes.json", {})
    fresh = {s: {**q, "source": q["provider"]+" quote", "delayed": False} for s, q in broker.items()
             if s in symbols and q.get("provider") in VERIFIED_SOURCES and q.get("stamp") and 0 <= time.time() - q["stamp"] < 90}
    missing = [s for s in symbols if s not in fresh]
    quotes = {**(_yahoo_quotes(missing) if missing else {}), **fresh}
    tiles = []
    for s in symbols:
        bars = records(s, "15m")[-40:]
        q = quotes.get(s) or {}
        pos = next((p for p in positions if p["symbol"] == s), None)
        price = q.get("price") or (bars[-1]["c"] if bars else None)
        tile = {"symbol": s, "price": price, "change": (q.get("change") / 100) if q.get("change") is not None else None,
                "stamp": q.get("stamp") or (bars[-1]["t"] if bars else None),
                "source": q.get("source") or ("Last archived close" if bars else "No data"), "delayed": q.get("delayed", True),
                "spark": [b["c"] for b in bars], "why": "held" if pos else "pinned" if s in pinned else "scanner pick" if s in top else "most liquid"}
        if pos:
            tile["position"] = {k: pos.get(k) for k in ("qty", "entry", "stop", "target", "tier", "product")}
            if price:
                tile["position"]["unrealised"] = (price - pos["entry"]) * pos["qty"] - pos.get("buy_fee", 0)
        tiles.append(tile)
    return {"tiles": tiles, "provider": read("provider_status.json", {}), "watchlist": pinned}


# ---------------------------------------------------------------- research: analytics and the potential ranking
def analytics(symbol):
    from . import analytics as qa, universe
    from .india_rules import NIFTY
    return {"symbol": symbol, **qa.analyze(records(symbol, "1d"), data.candles(NIFTY, "1d"), universe.delivery_series(symbol))}


_POTENTIAL = {"t": None}


def potential():
    """The cached ranking, or {'status': 'computing'} while a background pass runs (about 20 s)."""
    from . import potential as pot
    cached = pot._CACHE["value"]
    fresh = cached and time.time() - pot._CACHE["at"] < 1800
    t = _POTENTIAL["t"]
    if not fresh and (t is None or not t.is_alive()):
        _POTENTIAL["t"] = threading.Thread(target=pot.rank, name="potential", daemon=True)
        _POTENTIAL["t"].start()
    return cached or {"status": "computing", "rows": []}
