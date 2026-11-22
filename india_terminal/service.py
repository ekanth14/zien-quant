"""Shared read models for the local dashboard and its broker worker."""
from datetime import datetime, timedelta
from functools import lru_cache
import json
import os
import threading
import time
from pathlib import Path
from . import data, decision, indicators, scanner
from .market import CONFIG, INTERVALS, IST, RUNTIME, session

LOCK = threading.RLock()
# Unadjusted exchange prices from a broker. Yahoo closes are split-adjusted, so they never count.
VERIFIED_SOURCES = {"FYERS", "ANGEL", "UPSTOX"}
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


def records(symbol,interval):
    actions = read("corporate_actions.json",{}).get(symbol,{})
    return data.candles(symbol,interval,actions=actions.get("events",[]))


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
        if INTERVALS[interval]>=1440:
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
    rows = data.directory()
    snap = read("controls.json",{}).get("symbols",{})
    public = read("exchange.json",{}).get("symbols",{})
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
    for item in markets():
        # Only instruments with an observed daily close can produce daily factors.
        daily = records(item["symbol"],"1d")[-252:] if item.get("as_of") else []
        micro = {**snap.get("symbols",{}).get(item["symbol"],{}),"session_date":snap.get("session_date")}
        intra = records(item["symbol"],"15m")[-60:] if daily and day and datetime.fromtimestamp(daily[-1]["t"],IST).date()==expected else []
        rows.append(scanner.factors(item,daily,micro,regime.get("nifty_return_63"),now,intra))
    return scanner.rank(rows,regime)


def research(symbol,interval,product):
    from . import lab
    bars = records(symbol,interval)
    actions = read("corporate_actions.json",{}).get(symbol,{})
    verified = bool(bars and actions.get("verified_from","9999")<=datetime.fromtimestamp(bars[0]["t"],IST).date().isoformat()
                    and actions.get("verified_to","")>=datetime.fromtimestamp(bars[-1]["t"],IST).date().isoformat()
                    and all(b["source"] in VERIFIED_SOURCES for b in bars))
    result = lab.run(bars,interval,product,verified=verified,catalog=True)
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
