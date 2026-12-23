"""Unusual buying and selling, on 15-minute bars. It only informs: nothing here places, sizes or blocks a trade.

Each stock is compared with itself at the same time of day over its last 15 to 40 sessions, after taking out the move of the whole
market (the median of all stocks in that bar). A bar stands out when its price moved far more than usual on far more volume than usual.
Market data does not say who traded, so an alert never names a buyer.

The rules come from pull request 6 by chethanchintu. `history` shows what happened after past alerts on this archive, before costs, so
nobody has to believe that they predict anything. Rust (rust/src/radar.rs) does the work; `python_scan` is the reference."""
from collections import defaultdict
from datetime import datetime
import json
import math
from statistics import median
import time

from . import data, peakwatch, rustcore, service, universe
from .market import CONFIG, IST

BAR = 900
LOAD = 1750                                                  # 15-minute bars a stock: 70 sessions
FIRST,LAST = 9*60+15,15*60+15                                # minutes after midnight at which a bar may start
AFTER = (1,2,4)                                              # bars after an alert: 15, 30 and 60 minutes
LIVE = "radar_live.json"
LEAST = 100                                                  # past alerts behind a further-rise estimate
_CACHE = {"key":None,"value":None}


def _clock(t):
    at = datetime.fromtimestamp(t,IST)
    return at.date().isoformat(),at.hour*60+at.minute


def _high(row):
    return row[4] if len(row)>4 else max(row[1],row[2])


def alerts(bars, rules):
    """(alerts, market moves): every bar that stands out, judged by earlier sessions only. `bars` maps stocks to (t, open, close,
    volume, high) in time order; without a high, the higher of open and close counts.

    `lift` is the bar's own rise from open to high, `reach` how far above its close the price got in the hour after it."""
    moves = defaultdict(list)
    for rows in bars.values():
        for t,o,c,*_ in rows:
            moves[t].append(1e4*math.log(c/o))
    market = {t:median(m) for t,m in moves.items() if len(m)>=rules["min_stocks"]}
    found = []
    for symbol,rows in bars.items():
        before = defaultdict(list)
        for i,(t,o,c,v,*_) in enumerate(rows):
            if t not in market:
                continue
            day,slot = _clock(t)
            move,past = 1e4*math.log(c/o)-market[t],before[slot][-rules["most_sessions"]:]
            before[slot].append((move,v))
            if len(past)<rules["least_sessions"]:
                continue
            centre = median(m for m,_ in past)
            spread = max(rules["least_spread"],1.4826*median(abs(m-centre) for m,_ in past))
            unusual,volume = (move-centre)/spread,v/median(w for _,w in past)
            sign = 1 if move>0 else -1
            tier = next((name for name in ("big","watch") if abs(move)>=rules[name]["move"] and sign*unusual>=rules[name]["unusual"]
                         and volume>=rules[name]["volume"] and sign*(c-o)>0),None)
            if tier:
                after = []
                for k in AFTER:
                    j = i+k
                    same = j<len(rows) and rows[j][0]-t==k*BAR and _clock(rows[j][0])[0]==day
                    after.append(1e4*math.log(rows[j][2]/c)-sum(market.get(r[0],0.0) for r in rows[i+1:j+1]) if same else None)
                found.append({"symbol":symbol,"t":t,"day":day,"side":"buying" if sign>0 else "selling","tier":tier,"price":c,
                              "move":move,"unusual":sign*unusual,"volume":volume,"after":after,"lift":_high(rows[i])/o-1,
                              "reach":None if after[-1] is None else max(_high(r) for r in rows[i+1:i+1+AFTER[-1]])/c-1})
    return found,market


def _further(found, today):
    """Adds to today's big buying alerts how far the price may still go within the hour: the reach of earlier ones (the first of a day
    for each stock), measured against their own rise. Only while that hour lies before the close."""
    seen,ratios,again = set(),[],set()
    for a in found:
        if a["side"]=="buying" and a["tier"]=="big" and (a["symbol"],a["day"]) not in seen:
            seen.add((a["symbol"],a["day"]))
            if a["day"]<today and a["reach"] is not None and a["lift"]>0:
                ratios.append(a["reach"]/a["lift"])
    ratios.sort()

    def share(at_least):
        return sum(r>=at_least for r in ratios)/len(ratios)

    def point(p):
        at = p*(len(ratios)-1)
        low = int(at)
        return ratios[low]+(at-low)*(ratios[min(low+1,len(ratios)-1)]-ratios[low])

    for a in found:
        a["further"] = None
        if a["day"]==today and a["side"]=="buying" and a["tier"]=="big":
            if len(ratios)>=LEAST and a["lift"]>0 and _clock(a["t"])[1]<=14*60+15:
                a["further"] = {"count":len(ratios),**{k:a["lift"]*point(p) for k,p in (("low",.25),("middle",.5),("high",.75),("top",.9))},
                                "one":share(.01/a["lift"]),"two":share(.02/a["lift"]),"again":a["symbol"] in again}
            again.add(a["symbol"])


def python_scan(live=None, now=None):
    rules,bars,live = CONFIG["radar"],{},live or {}
    path = data.RUNTIME / "candles.db"
    if path.exists():
        with data.readonly(path) as db:
            for symbol in universe.members():
                rows = {b["t"]:(b["t"],b["o"],b["c"],b["v"],b["h"]) for b in service.records(symbol,"15m",limit=LOAD,db=db,now=now)
                        if FIRST<=_clock(b["t"])[1]<=LAST and b["v"]>0}
                if rows:
                    for bar in live.get(symbol,[]):
                        rows.setdefault(bar[0],tuple(bar))
                    bars[symbol] = [rows[t] for t in sorted(rows)]
    found,market = alerts(bars,rules)
    newest = max(market,default=None)
    today = _clock(newest)[0] if newest else None
    past = [a for a in found if a["day"]<today] if today else []
    _further(found,today)

    def outcome(side, tier):
        group = [a for a in past if a["side"]==side and tier in (a["tier"],"all")]
        rows = []
        for k in range(len(AFTER)):
            after = [a["after"][k] for a in group if a["after"][k] is not None]
            rows.append({"minutes":15*AFTER[k],"count":len(after),"median":median(after) if after else None,
                         "rose":sum(x>0 for x in after)/len(after) if after else None})
        return {"side":side,"tier":tier,"alerts":len(group),"after":rows}

    days = sorted({a["day"] for a in past})
    shown = sorted((a for a in found if a["day"]==today),key=lambda a:(-a["t"],-a["unusual"]))
    return {"day":today,"newest":newest,"stocks":len(bars),"alerts":shown,"sessions":len(days),"from":days[0] if days else None,
            "history":[outcome(side,tier) for side in ("buying","selling") for tier in ("big","all")]}


def scan(live=None):
    return rustcore.run("radar",lambda: python_scan(live),live=live or {},rules=CONFIG["radar"])


def view():
    """The latest session's alerts for the Flow page, worked out again when prices have come in, at most once a minute."""
    path = data.RUNTIME / "candles.db"
    key = (str(path),path.stat().st_mtime if path.exists() else 0,service.read(LIVE,{}).get("last"),time.time()//60)
    if _CACHE["key"]!=key:
        live = service.read(LIVE,{})
        found = scan(live.get("bars"))
        found["peaks"] = peaks(found)
        _CACHE.update(key=key,value={**found,"rules":CONFIG["radar"],"live":live.get("day")})
    return _CACHE["value"]


def peaks(found):
    """The peak watch of every share with a buying alert that day, the newest spike first."""
    bought = list(dict.fromkeys(a["symbol"] for a in found["alerts"] if a["side"]=="buying"))
    if not bought:
        return []
    spikes = peakwatch.cards(bought,found["day"])
    return sorted(({"symbol":s,**card,"past":peakwatch.past(card)} for s,card in spikes.items()),key=lambda c:-c["start"])


def watched(now):
    """The shares the radar can judge: the most traded ones with 15-minute prices of the last days."""
    with data.readonly(data.RUNTIME / "candles.db") as db:
        known = {r[0] for r in db.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=15 AND ts>?",(now.timestamp()-15*86400,))}
    return [s for s in universe.members() if s in known][:CONFIG["radar"]["stocks"]]


class Watch:
    """Today's 15-minute bars of the radar's stocks, from one round of batched quotes at each quarter hour."""
    SLACK = 45                                               # seconds after the quarter hour in which quotes still count for it

    def __init__(self):
        self.day,self.names,self.last,self.quarter = None,[],{},None

    def due(self, now):
        quarter = int(now.timestamp()//BAR*BAR)
        return CONFIG["radar"]["live"] and now.timestamp()-quarter<=self.SLACK and quarter!=self.quarter

    def step(self, broker, now):
        quarter = self.quarter = int(now.timestamp()//BAR*BAR)
        day,slot = _clock(quarter)
        if day!=self.day:
            self.day,self.names,self.last = day,watched(now),{}
        batch,quotes = int(getattr(broker,"quote_batch",50) or 50),{}
        tickers = [f"NSE:{s}-EQ" for s in self.names]
        for i in range(0,len(tickers),batch):
            quotes.update(broker.quotes(tickers[i:i+batch]))
        seen = {s:(quotes[t]["price"],quotes[t].get("volume") or 0) for s,t in zip(self.names,tickers)
                if t in quotes and 0<=now.timestamp()-(quotes[t].get("stamp") or 0)<=BAR}
        kept = service.read(LIVE,{})
        bars = kept.get("bars",{}) if kept.get("day")==day else {}
        if slot>FIRST:
            tops = peakwatch.highest(quarter-BAR,quarter)
            for s,(price,volume) in seen.items():
                at,opened,before = self.last.get(s,(None,None,None))
                if at==quarter-BAR and volume>before:
                    bars.setdefault(s,[]).append([at,opened,price,float(volume-before),max(opened,price,tops.get(s,0.0))])
        self.last = {s:(quarter,price,volume if slot>FIRST else 0) for s,(price,volume) in seen.items()}
        service.write(LIVE,{"day":day,"last":quarter,"bars":bars})
