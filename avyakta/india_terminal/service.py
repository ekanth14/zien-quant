"""Shared read models for the local dashboard and its broker worker."""
from datetime import datetime, timedelta
from functools import lru_cache
import json
import os
import threading
import time
from pathlib import Path
from . import data, decision, indicators, scanner
from .market import CONFIG, INTERVALS, IST, RUNTIME, effective_actions, session

LOCK = threading.RLock()
# Unadjusted exchange prices from a broker. Yahoo closes are split-adjusted, so they never count.
VERIFIED_SOURCES = {"FYERS", "ANGEL", "UPSTOX", "DHAN", "NSE"}     # NSE: daily bars from the exchange's own bhavcopy
STATE = RUNTIME/"india"
STATE.mkdir(parents=True,exist_ok=True)


def read(name,default):
    try:
        return json.loads((STATE/name).read_text(encoding="utf8"))
    except FileNotFoundError:
        return default


def write(name,value):
    import tempfile
    with LOCK:
        with tempfile.NamedTemporaryFile(mode="w",encoding="utf8",dir=STATE,delete=False) as stream:
            json.dump(value,stream,allow_nan=False)
            temp = Path(stream.name)
        try:
            os.replace(temp,STATE/name)
        finally:
            temp.unlink(missing_ok=True)


def records(symbol,interval,limit=4000,db=None):
    if interval=="30s":                                   # chart-only: live bars built by the chart feed worker
        from . import chartfeed
        return chartfeed.read30(symbol)[-limit:]
    actions = read("corporate_actions.json",{}).get(symbol,{})
    return data.candles(symbol,interval,actions=actions.get("events",[]),limit=limit,db=db)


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


def universe():
    """The verified top-N universe: only stocks with a fresh Zerodha MIS leverage above 3x."""
    from . import leverage
    return leverage.apply(read("universe.json", {}))


def markets():
    return _directory(int(time.time()//60))


@lru_cache(maxsize=1)
def _directory(bucket):
    rows = data.directory()
    snap = read("controls.json",{}).get("symbols",{})
    public = read("exchange.json",{}).get("symbols",{})
    quotes = read("quotes.json",{})
    reference = read("membership.json",{})
    members = {k:set(v) for k,v in reference.get("members",{}).items()}
    ranks = {u["symbol"]:u["rank"] for u in universe().get("symbols",[])}
    from . import leverage as lev_gate
    levs = lev_gate.status()["eligible"]
    for r in rows:
        r["universe_rank"] = ranks.get(r["symbol"])
        if r["symbol"] in levs:
            r.update(leverage=levs[r["symbol"]]["leverage"], leverage_checked_at=levs[r["symbol"]]["checked_at"])
        for key,symbols in members.items():
            r[key] = r["symbol"] in symbols
        r["membership_date"] = reference.get("date")
        report = public.get(r["symbol"],{})
        if report.get("series")==r["series"] and report.get("as_of",0)>=r.get("as_of",0):
            r.update(report)
        r.update(snap.get(r["symbol"],{}))
        quote = quotes.get(r["symbol"])
        if quote and r["series"]=="EQ" and quote["stamp"]>=r.get("as_of",0):
            r.update(price=quote["price"],as_of=quote["stamp"],source="FYERS quote",change=quote["change"]/100 if quote["change"] is not None else None)
    return rows


def scan():
    return _scan(int(time.time()//75))


@lru_cache(maxsize=1)
def _scan(bucket):
    now = datetime.now(IST)
    snap = read("controls.json",{})
    expected = scanner.last_close_date(now)
    day = now.date() if session(now)["status"]=="Open" else expected
    regime = snap.get("regime",{}) if day and snap.get("session_date")==day.isoformat() else {}
    rows = []
    items = markets()
    if any(r.get("universe_rank") for r in items):     # scan the top-N universe once it exists
        items = [r for r in items if r.get("universe_rank")]
    path = RUNTIME/"candles.db"
    with (data.readonly(path) if path.exists() else _nullctx()) as db:
        for item in items:
            # Only instruments with an observed daily close can produce daily factors.
            daily = records(item["symbol"],"1d",limit=260,db=db)[-252:] if item.get("as_of") and db else []
            micro = {**snap.get("symbols",{}).get(item["symbol"],{}),"session_date":snap.get("session_date")}
            intra = records(item["symbol"],"15m",limit=60,db=db)[-60:] if daily and day and datetime.fromtimestamp(daily[-1]["t"],IST).date()==expected else []
            rows.append(scanner.factors(item,daily,micro,regime.get("nifty_return_63"),now,intra))
    result = scanner.rank(rows,regime)
    _LAST_SCAN.update(value=result,at=time.time())
    return result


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


def history_coverage(now=None):
    """Can the stock choice judge the market? Of the most-traded universe stocks (as many as the scan reads order
    books for), how many have daily candles up to the last close. The fleet buys nothing new until at least
    min_history_share of them do: with fewer, the ranking only compares a handful of stocks. (On 30 Nov 2026 the
    evening candle refresh had failed, only ICICIBANK was up to date, and it was bought as the 'best' of one.)
    Reads the local candle archive only: no broker requests."""
    import math
    now = now or datetime.now(IST)
    cfg = CONFIG["scanner"]
    last = scanner.last_close_date(now)
    syms = [m["symbol"] for m in universe().get("symbols",[])][:int(cfg.get("depth_sweep",150))]
    share = min(1.,max(0.,float(cfg.get("min_history_share",.8))))
    out = {"as_of":last.isoformat() if last else None,"top":len(syms),"needed":math.ceil(share*len(syms)),
           "current":0,"behind":[],"missing":[],"ok":False}
    if not last or not syms:
        out["reason"] = "the stock universe has not been built yet" if last else "the exchange calendar is unavailable"
        return out
    latest = {}
    path = RUNTIME/"candles.db"
    if path.exists():
        # The newest daily candle on or before the last close (today's unfinished candle does not count).
        cutoff = datetime.combine(last+timedelta(days=1),datetime.min.time(),IST).timestamp()
        with data.readonly(path) as db:
            marks = ",".join("?"*len(syms))
            for row in db.execute(f"SELECT symbol,max(ts) FROM candles WHERE timeframe=1440 AND ts<? AND symbol IN ({marks}) "
                                  "GROUP BY symbol",(cutoff,*syms)):
                latest[row[0]] = datetime.fromtimestamp(row[1],IST).date()
    for sym in syms:
        day = latest.get(sym)
        if day is None:
            out["missing"].append(sym)
        elif day<last:
            out["behind"].append(sym)
        else:
            out["current"] += 1
    out["ok"] = out["current"]>=out["needed"]>0
    return out


def history_text(cov):
    """One line for the checks, the alert and the pages, e.g. '139 of the 150 most-traded stocks have daily candles
    up to 27 Nov (needs 120)'."""
    if cov.get("reason") or not cov.get("as_of"):
        return "candle history unknown: "+str(cov.get("reason") or "no exchange calendar")
    day = datetime.fromisoformat(cov["as_of"])
    return (f"{cov['current']} of the {cov['top']} most-traded stocks have daily candles up to {day.day} {day:%b} "
            f"(needs {cov['needed']})")


def history_coverage_cached():
    """history_coverage at most every 20 seconds (the System and Scanner pages poll it)."""
    return _history_coverage(int(time.time()//20))


@lru_cache(maxsize=1)
def _history_coverage(bucket):
    return history_coverage()


def research(symbol,interval,product):
    from . import lab
    bars = records(symbol,interval)
    # Test on verified data only: when older non-broker bars (e.g. Yahoo) precede a broker-sourced run, use the
    # unbroken broker run if it is long enough for the gate (400 bars).
    first = next((i for i,b in enumerate(bars) if b["source"] in VERIFIED_SOURCES), None)
    if first:
        span = bars[first:]
        kept = [b for b in span if b["source"] in VERIFIED_SOURCES]
        # Stray other-source bars inside the broker period (e.g. a Yahoo bar on an NSE holiday) are dropped.
        if len(kept) >= 400 and len(kept) >= .95*len(span):
            bars = kept
    actions = read("corporate_actions.json",{}).get(symbol,{})
    # Verified = broker bars, NSE corporate actions covering them, and every split/bonus clearly either present
    # (a jump at the ex-date) or already adjusted in the data: an ambiguous one blocks promotion.
    ambiguous = bool(actions.get("events")) and bool(effective_actions(data.candles(symbol,interval),actions["events"])[1])
    verified = bool(bars and not ambiguous and actions.get("verified_from","9999")<=datetime.fromtimestamp(bars[0]["t"],IST).date().isoformat()
                    and actions.get("verified_to","")>=datetime.fromtimestamp(bars[-1]["t"],IST).date().isoformat()
                    and all(b["source"] in VERIFIED_SOURCES for b in bars))
    result = lab.run(bars,interval,product,verified=verified,catalog=True,symbol=symbol)
    path = f"{symbol}.{interval}.{product}"
    with LOCK:
        promoted = read("promoted_strategies.json",{})
        promoted[path] = {"strategies":result["promoted"],"as_of":result["as_of"],"version":lab.PROMOTION_VERSION}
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


# ---------------------------------------------------------------- Avyakta pages: chart data and live tiles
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
    return {"symbol": symbol, "interval": interval, "bars": out, "source": bars[-1]["source"], "count": len(out),
            **chart_status(interval, bars[-1])}


def chart_status(interval, last):
    """Fresh / Stale / Archived for the Desk chart (multi-provider plan, section 5): during the session an intraday
    chart is Fresh while its newest closed bar ended within two bar lengths (plus a minute for the provider to publish
    it), else Stale; outside the session, or for daily bars, it is Archived. The forming bar is never shown.
    `behind`: the newest bar is from before the last closed session (a stock nobody had opened for a month showed its
    25 November bars as its last close on 22 December), so the page says so instead of showing an old price as today's.
    A daily candle is given 8 hours after the close to arrive; weekly bars are not judged."""
    minutes = INTERVALS.get(interval) or (0.5 if interval == "30s" else 1440)
    seconds = minutes * 60
    end = float(last["t"]) + seconds
    now = time.time()
    if minutes >= 1440 or session(datetime.now(IST))["status"] != "Open":
        status = "Archived"
    else:
        status = "Fresh" if now - end <= 2 * seconds + 60 else "Stale"
    due = scanner.last_close_date(datetime.fromtimestamp(now - (8 * 3600 if minutes == 1440 else 0), IST)) if minutes <= 1440 else None
    behind = bool(due and datetime.fromtimestamp(last["t"], IST).date() < due)
    return {"status": status, "last_bar_end": end, "behind": behind, "method": last.get("method") or "exchange candles"}


_live_cache = {"at": 0.0, "key": None, "quotes": {}}


def _yahoo_quotes(symbols):
    """Dashboard-side fallback quotes (no key, may be delayed), cached for 20 s."""
    key = tuple(sorted(symbols))
    if _live_cache["key"] == key and time.time() - _live_cache["at"] < 20:
        return _live_cache["quotes"]
    from .providers.yahoo import Yahoo
    try:
        got = Yahoo().quotes(["NSE:" + s + "-EQ" for s in symbols])
        quotes = {k[4:-3]: {**v, "source": "Yahoo · may be delayed", "delayed": True} for k, v in got.items()}
    except Exception:
        quotes = {}
    _live_cache.update(at=time.time(), key=key, quotes=quotes)
    return quotes


def _feed_quotes(symbols):
    """Latest prices the data worker's active live feeds published (no broker request from the dashboard), under
    90 s old, labelled with their provider."""
    from . import mdconfig
    try:
        s = mdconfig.settings()
        active = mdconfig.providers_for("stream", "active", s)
        if not active:
            return {}
        from . import marketdata as md
        from .obsstore import store
        latest = store().latest([md.instrument_id(x) for x in symbols], "quote", active)
    except Exception:
        return {}
    out = {}
    for sym in symbols:
        rows = [r for r in latest.get(md.instrument_id(sym), []) if r.get("ltp") and time.time() - (r.get("received_at") or 0) < 90]
        if rows:
            r = max(rows, key=lambda x: x.get("received_at") or 0)
            out[sym] = {"price": r["ltp"], "stamp": r.get("exchange_feed_at") or r["received_at"], "change": r.get("change_pct"),
                        "source": f"{md.SOURCE_LABEL.get(r['source'], r['source'])} live feed", "delayed": False}
    return out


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
    liquid = [u["symbol"] for u in universe().get("symbols", [])[:12]]
    symbols = list(dict.fromkeys(held + pinned + top))[:40]
    if len(symbols) < 8:                                  # nothing held or pinned yet: show the most liquid stocks
        symbols = list(dict.fromkeys(symbols + liquid))[:12]
    broker = read("quotes.json", {})
    fresh = {s: {**q, "source": "Broker quote", "delayed": False} for s, q in broker.items()
             if s in symbols and q.get("stamp") and time.time() - q["stamp"] < 90}
    missing = [s for s in symbols if s not in fresh]
    feed = _feed_quotes(missing) if missing else {}      # multi-provider: the data worker's live feed, when active
    missing = [s for s in missing if s not in feed]
    from . import mdconfig
    yahoo = _yahoo_quotes(missing) if missing and mdconfig.yahoo_allowed() else {}
    quotes = {**yahoo, **feed, **fresh}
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
            from . import directions
            tile["position"] = {k: pos.get(k) for k in ("qty", "entry", "stop", "target", "tier", "product")}
            tile["position"].update(leverage=directions.leverage(pos), margin=directions.margin(pos))
            tile["position"]["direction"] = directions.direction_of(pos)
            if price:
                tile["position"]["unrealised"] = directions.gross(pos, price) - directions.entry_fee(pos)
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
