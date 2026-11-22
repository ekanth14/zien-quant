"""Collect dated exchange and broker observations before a fleet rotation."""
from datetime import datetime
import math
from statistics import correlation
import time
from . import data, exchange, scanner, service
from .market import CONFIG, IST, session


def max_correlation(symbol,held):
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


def refresh(broker,now=None,clock=lambda:datetime.now(IST)):
    now = now or clock()
    trading = session(now)["status"]=="Open"
    latest = scanner.last_close_date(now)
    if latest is None:
        raise ValueError("Missing exchange calendar")
    reports = service.read("exchange.json",{})
    if reports.get("session_date") != latest.isoformat():
        exchange.refresh(latest)
        reports = service.read("exchange.json",{})
    day = now.date() if trading else latest
    flags = exchange.parse_surveillance(exchange.download(exchange.BASE+"archives/equities/mkt/REG_IND"+day.strftime("%d%m%y")+".csv")) if trading else reports["symbols"]
    # Restrict the market-status observation to the NSE equity normal segment.
    market = broker.call("data/marketStatus")
    normal = [r for r in market.get("marketStatus",[]) if r.get("exchange")==10 and r.get("segment")==10 and str(r.get("market_type","")).upper()=="NORMAL"]
    if trading and not normal:
        raise ValueError("NSE cash-market halt status unavailable")
    halted = any(str(r.get("status","")).upper()!="OPEN" for r in normal) if normal else None
    benchmark = broker.history("NSE:NIFTY50-INDEX",1440,130)
    if len(benchmark)<64:
        raise ValueError("Insufficient Nifty history")
    closes = [b["c"] for b in benchmark]
    quote_rows = {}
    instruments = [r for r in data.instruments() if r["series"]=="EQ"]
    for i in range(0,len(instruments),40):
        requested = ["NSE:"+r["symbol"]+"-EQ" for r in instruments[i:i+40]]
        reply = broker.quotes(requested)
        quote_rows.update({key[4:-3]:v for key,v in reply.items()})
        time.sleep(.25)
    if not quote_rows:
        raise ValueError("No confirmed broker quotes")
    idx = broker.quotes(["NSE:NIFTY50-INDEX","NSE:INDIAVIX-INDEX"])
    def current(q):
        return q and (0<=clock().timestamp()-q["stamp"]<=30 if trading else datetime.fromtimestamp(q["stamp"],IST).date()==latest)
    changes = [q["change"] for q in quote_rows.values() if current(q) and q["change"] is not None]
    adv,dec = sum(c>0 for c in changes),sum(c<0 for c in changes)
    n,v = idx.get("NSE:NIFTY50-INDEX"),idx.get("NSE:INDIAVIX-INDEX")
    regime = {"nifty":n["price"] if current(n) else None,"vix":v["price"] if current(v) else None,
              "sma50":sum(closes[-50:])/50,"nifty_return_63":closes[-1]/closes[-64]-1,
              "breadth":adv/max(1,dec) if changes else None}
    rows = {}
    for item in instruments:
        sym = item["symbol"]
        info = {k:val for k,val in reports["symbols"].get(sym,{}).items() if k in ("delivery_pct","turnover")}
        info["surveillance"] = flags.get(sym,{}).get("surveillance")
        rows[sym] = info
        quote = quote_rows.get(sym)
        if not current(quote) or info["surveillance"] is not False or info.get("turnover",0)<CONFIG["scanner"]["min_turnover"] or quote["price"]<CONFIG["scanner"]["min_price"]:
            continue
        try:
            depth = broker.depth("NSE:"+sym+"-EQ")
        except (ValueError,KeyError):
            continue
        info.update(**depth,circuit_locked=not depth["lower"]<quote["price"]<depth["upper"])
        time.sleep(.25)
    finished = clock()
    if finished.date()!=now.date() or (session(finished)["status"]=="Open")!=trading:
        raise ValueError("Market session changed during scan")
    service.write("quotes.json",quote_rows)
    service.write("controls.json",{"session_date":day.isoformat(),"regime":regime,"market_halt":halted,
                                  "stamp":time.time(),"symbols":rows})
    service._directory.cache_clear()
    service._scan.cache_clear()
    return len(quote_rows)
