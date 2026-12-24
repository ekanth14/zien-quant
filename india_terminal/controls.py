"""Collect dated exchange and broker observations before a fleet rotation."""
from datetime import datetime
import math
from statistics import correlation
import time
from urllib.error import HTTPError
from . import data, exchange, rustcore, scanner, service
from .market import CONFIG, IST, session


def max_correlation(symbol,held):
    """Highest correlation of daily returns with the holdings; None when one of them has too little common history."""
    return rustcore.run("correlation",lambda: python_max_correlation(symbol,held),symbol=symbol,held=held)


def python_max_correlation(symbol,held):
    def returns(sym):
        bars = data.candles(sym,"1d")[-100:]
        return {datetime.fromtimestamp(b["t"],IST).date() : math.log(b["c"]/a["c"]) for a,b in zip(bars,bars[1:])}
    base = returns(symbol)
    scores = []
    for name in held:
        other = returns(name)
        days = sorted(base.keys() & other.keys())[-63:]
        if len(days)<40:
            return None
        try:
            scores.append(correlation([base[d] for d in days],[other[d] for d in days]))
        except ValueError:
            return None
    return max(scores) if scores else 0.


def books(broker,liquid,pinned):
    """The order books of the liquid stocks, given most traded first. A broker that sends many at once (Kite) is asked for all.
    Elsewhere every book is a data call (FYERS Standard: 50 a minute, 5,000 a day), so only the most traded and pinned ones."""
    many = getattr(broker,"depths",None)
    if many:
        found = many(["NSE:"+s+"-EQ" for s in liquid])
        return {s:found["NSE:"+s+"-EQ"] for s in liquid if "NSE:"+s+"-EQ" in found}
    out = {}
    for s in dict.fromkeys(liquid[:int(CONFIG["scanner"].get("depth_sweep",25))]+[s for s in liquid if s in pinned]):
        try:
            out[s] = broker.depth("NSE:"+s+"-EQ")
        except (ValueError,KeyError):
            continue
    return out


def refresh(broker,now=None,clock=lambda:datetime.now(IST)):
    now = now or clock()
    trading = session(now)["status"]=="Open"
    latest = scanner.last_close_date(now)
    if latest is None:
        raise ValueError("Missing exchange calendar")
    # NSE's files of the day come one after another in the evening: the price report about 16:33, the surveillance list between
    # 19:00 and 20:00 (December 2026). Until then the files of the session before count, and only while the market is closed.
    before = scanner.last_close_date(datetime.combine(latest,datetime.min.time(),IST))
    reports = service.read("exchange.json",{})
    if reports.get("session_date") != latest.isoformat() or not reports.get("surveillance_available"):
        try:
            exchange.refresh(latest)
        except HTTPError as exc:
            if trading or exc.code!=404 or before is None:
                raise
            if reports.get("session_date") != before.isoformat():
                exchange.refresh(before)
        reports = service.read("exchange.json",{})
    behind = reports["session_date"] != latest.isoformat()
    try:
        band_pct = exchange.bands(latest)
    except ValueError:
        band_pct = {}
    day = now.date() if trading else latest
    flags,flags_day = reports["symbols"],before if behind else latest
    if trading:
        try:
            flags,flags_day = exchange.surveillance(day)[0],day
        except ValueError:
            # NSE publishes the day's REG_IND file during the session (still 404 at 09:21 on 1 Dec 2026). Until then
            # the last session's flags apply; every scan tries today's file again, and the snapshot names the date.
            pass
    elif not reports.get("surveillance_available") and before:
        try:
            flags,flags_day = exchange.surveillance(before)[0],before
        except ValueError:
            pass                                          # the flags stay unknown, and no stock qualifies
    # Restrict the market-status observation to the NSE equity normal segment.
    # FYERS / Upstox market status; Dhan / Angel One / Kite / Yahoo: NIFTY activity proxy. Only meaningful during the session:
    # after hours the cash market reports CLOSED / POSTCLOSE_CLOSED, which is the scheduled close, not a halt.
    halted = broker.halted() if trading else False
    if trading and halted is None:
        raise ValueError("NSE cash-market halt status unavailable")
    benchmark = broker.history("NSE:NIFTY50-INDEX",1440,130)
    if len(benchmark)<64:
        raise ValueError("Insufficient Nifty history")
    closes = [b["c"] for b in benchmark]
    quote_rows = {}
    instruments = [r for r in data.instruments() if r["series"]=="EQ"]
    # The FYERS budget paces this sweep (~57 calls) over several minutes, so during the session a quote counts as
    # current when it was received during this sweep, not only in its last 30 s (fleet.risk re-reads live depth and
    # circuits before every entry).
    sweep_started = clock().timestamp()
    batch = int(getattr(broker,"quote_batch",50) or 50)   # FYERS / Angel One: 50 symbols a call; Dhan: 1,000
    for i in range(0,len(instruments),batch):
        requested = ["NSE:"+r["symbol"]+"-EQ" for r in instruments[i:i+batch]]
        reply = broker.quotes(requested)
        quote_rows.update({key[4:-3]:dict(v,provider=getattr(broker,"name","Provider"))
                           for key,v in reply.items() if v.get("stamp")})
    if not quote_rows:
        raise ValueError("No confirmed broker quotes")
    idx = broker.quotes(["NSE:NIFTY50-INDEX","NSE:INDIAVIX-INDEX"])
    def current(q):
        # Closed market: the last price is the last session's close. FYERS stamps closed-day quotes with the current
        # date (00:00 UTC), not the trade time, so any stamp from the last session onwards counts.
        return q and (sweep_started-30<=q["stamp"]<=clock().timestamp()+5 if trading else
                      latest<=datetime.fromtimestamp(q["stamp"],IST).date()<=clock().date())
    changes = [q["change"] for q in quote_rows.values() if current(q) and q["change"] is not None]
    adv,dec = sum(c>0 for c in changes),sum(c<0 for c in changes)
    n,v = idx.get("NSE:NIFTY50-INDEX"),idx.get("NSE:INDIAVIX-INDEX")
    regime = {"nifty":n["price"] if current(n) else None,"vix":v["price"] if current(v) else None,
              "sma50":sum(closes[-50:])/50,"nifty_return_63":closes[-1]/closes[-64]-1,
              "breadth":adv/max(1,dec) if changes else None}
    rows,candidates = {},[]
    for item in instruments:
        sym = item["symbol"]
        ref = reports["symbols"].get(sym,{})
        info = {k:val for k,val in ref.items() if k in ("delivery_pct","turnover")}
        info["surveillance"] = flags.get(sym,{}).get("surveillance")
        rows[sym] = info
        quote = quote_rows.get(sym)
        if not current(quote):
            continue
        # Circuit status for every stock from NSE's price band and the reference close (no broker calls):
        # during the session the band applies to the last close; after it, to the close before that.
        prev = ref.get("price") if trading or behind else (ref["price"]/(1+ref["change"]) if ref.get("price") and
                                                 ref.get("change") is not None and ref["change"]>-1 else None)
        if prev and sym in band_pct:
            pct = band_pct[sym] if band_pct[sym] is not None else 10.0      # 'No Band' F&O stocks: 10 % dynamic band
            lower,upper = prev*(1-pct/100),prev*(1+pct/100)
            info.update(lower=round(lower,2),upper=round(upper,2),band_pct=band_pct[sym],
                        circuit_locked=not lower*1.001<quote["price"]<upper*.999)
        if info["surveillance"] is False and info.get("turnover",0)>=CONFIG["scanner"]["min_turnover"] and quote["price"]>=CONFIG["scanner"]["min_price"]:
            candidates.append(sym)
    # Exact order book (spread, depth, broker circuits) only while the market is open: closed-market books are empty.
    if trading:
        pinned = set(service.read("watchlist.json",{}).get("pinned",[]))
        for sym,depth in books(broker,sorted(candidates,key=lambda s:-rows[s].get("turnover",0)),pinned).items():
            depth = {k:v for k,v in depth.items() if k not in ("bids","asks")}         # the levels are old in a moment
            rows[sym].update(**depth,circuit_locked=not depth["lower"]<quote_rows[sym]["price"]<depth["upper"])
    finished = clock()
    if finished.date()!=now.date() or (session(finished)["status"]=="Open")!=trading:
        raise ValueError("Market session changed during scan")
    service.write("quotes.json",quote_rows)
    service.write("controls.json",{"session_date":day.isoformat(),"surveillance_date":flags_day.isoformat(),
                                  "regime":regime,"market_halt":halted,
                                  "stamp":time.time(),"symbols":rows})
    service._directory.cache_clear()
    service._scan.cache_clear()
    return len(quote_rows)
