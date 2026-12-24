"""How the fast desk's rules did on a year of one-minute prices, after charges. The Bots page shows the result (fast_study.json).

    python -m india_terminal.fast_study --download     reads the prices from Kite, about 13 minutes, into work/fast-history
    python -m india_terminal.fast_study --search       every rule of fast.py with its best exit
    python -m india_terminal.fast_study                the rules in config/india.json, written for the page

The stocks are the 70 most traded of the quarter BEFORE the year, so the choice owes nothing to hindsight. An exit is chosen on the first two
thirds of the days, and only the last third, which no exit has seen, counts. A trade starts at the open of the minute after the signal. A
minute that reaches both the stop and the target counts as the stop. The rules about the order book can't be tested: no archive has one."""
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from datetime import datetime
import itertools
import json
import math
import sys
import time

import numpy as np

from . import fast
from .market import CONFIG, IST, ROOT, charges_inr

HOME = ROOT/"work"/"fast-history"
INDEX = "NIFTY50"
YEAR = datetime(2025,12,24,9,15,tzinfo=IST),datetime(2026,12,23,15,30,tzinfo=IST)
BEFORE = datetime(2025,9,24,tzinfo=IST),datetime(2025,12,23,tzinfo=IST)
SIZE = 200_000                                             # rupees in a trade
UNTIL_FLAT = 999
EXITS = list(itertools.product((.25,.5,1.0),(None,1.5,3.0),(15,30,60,120,UNTIL_FLAT)))        # stop in daily ranges, target in stops, minutes


def fee():
    """Both charges of a trade, as a part of its size."""
    return sum(charges_inr("MIS",side,1000,SIZE//1000)["total"] for side in ("BUY","SELL"))/SIZE


def sessions(name):
    """{day: array of (minute of the day, o, h, l, c, v)}"""
    kept = np.load(HOME/f"{name}.npz")
    local = kept["t"]+19800
    day,minute = local//86400,local%86400//60
    trading = (minute>=fast.OPEN)&(minute<930)
    return {int(d):np.column_stack([minute[k],kept["b"][k]]) for d in np.unique(day[trading]) for k in [trading&(day==d)]}


def outcome(path, minute, side, away, target, minutes):
    """What a trade over the bars `path` makes, before charges. Slippage is paid on every fill but a target."""
    flat,slip = _flat(),CONFIG["fast"]["slippage"]
    entry = path[0,1]
    limit,aim = entry*(1-side*away),entry*(1+side*away*target) if target else None
    worst,best = (path[:,3],path[:,2]) if side>0 else (path[:,2],path[:,3])
    end = int(np.searchsorted(path[:,0],min(flat,minute+1+minutes)))
    stopped = np.flatnonzero(side*(worst[:end]-limit)<=0)
    reached = np.flatnonzero(side*(best[:end]-aim)>=0) if aim else stopped[:0]
    if len(stopped) and (not len(reached) or stopped[0]<=reached[0]):
        price,fills = (min if side>0 else max)(path[stopped[0],1],limit),2
    elif len(reached):
        price,fills = aim,1
    else:
        price,fills = path[min(end,len(path)-1),1],2
    return side*(price/entry-1)-slip*fills


def _flat():
    hour,minute = CONFIG["calendar"]["mis_flat"].split(":")
    return int(hour)*60+int(minute)


def trades(name):
    """[(rule, side, day, what each of EXITS made of it)]"""
    index = {d:{int(r[0]):r[4]/s[0][1]-1 for r in s} for d,s in sessions(INDEX).items()}
    days = sessions(name)
    order,rows,out = sorted(days),{d:[tuple(r) for r in a.tolist()] for d,a in days.items()},[]
    for i,d in enumerate(order):
        if i<15 or len(rows[d])<300:                       # a short session, such as Diwali's
            continue
        past = fast.before([rows[x] for x in order[i-15:i]])
        if not past or not past["range"] or abs(rows[d][0][1]/past["close"]-1)>.15:      # a split
            continue
        live,market = fast.Day(past),index.get(d,{})
        for k,(minute,*bar) in enumerate(rows[d][:-1]):
            for rule,side in live.add(int(minute),*bar,market.get(int(minute))):
                path = days[d][k+1:]
                out.append((rule,side,d,[outcome(path,minute,side,stop*past["range"],target,minutes) for stop,target,minutes in EXITS]))
    return out


def measure(found, exit_, cost):
    """The average over `found`. Its error counts days, because one day's trades rise and fall together."""
    by = defaultdict(list)
    for _,_,day,made in found:
        by[day].append(made[exit_]-cost)
    nets,means = [x for d in by.values() for x in d],[float(np.mean(d)) for d in by.values()]
    return {"trades":len(nets),"days":len(by),"won":float(np.mean(np.array(nets)>0)),"gross":float(np.mean(nets))+cost,
            "net":float(np.mean(nets)),"error":float(np.std(means,ddof=1)/math.sqrt(len(means)))} if len(means)>2 else {"trades":len(nets)}


def every():
    names = sorted(p.stem for p in HOME.glob("*.npz") if p.stem!=INDEX)
    with ProcessPoolExecutor(4) as pool:
        found = [x for part in pool.map(trades,names) for x in part]
    days = sorted({x[2] for x in found})
    cut = days[len(days)*2//3]
    return names,days,[x for x in found if x[2]<cut],[x for x in found if x[2]>=cut],cut


def search():
    _,_,seen,unseen,_ = every()
    cost = fee()
    for rule in fast.RULES:
        for sides in ((1,-1),(1,),(-1,)):
            pick = lambda part: [x for x in part if x[0]==rule and x[1] in sides]
            a,b = pick(seen),pick(unseen)
            best = max(range(len(EXITS)),key=lambda e: measure(a,e,cost).get("net",-9))
            s,u = measure(a,best,cost),measure(b,best,cost)
            print(f"{rule:14}{'both' if len(sides)>1 else 'buy' if sides[0]>0 else 'short':6}{str(EXITS[best]):18} chosen on {s['trades']:5}: {100*s['net']:+.3f} %   "
                  f"unseen {u['trades']:5}: won {100*u['won']:.0f} %, {100*u['gross']:+.3f} before and {100*u['net']:+.3f} % after charges, error {100*u['error']:.3f}")


def study():
    names,days,seen,unseen,cut = every()
    cost,out = fee(),[]
    date = lambda d: datetime.fromtimestamp(d*86400,IST).date().isoformat()
    for rule in CONFIG["fast"]["rules"]:
        if rule["signal"] not in fast.RULES or "lean" in rule:       # about the order book
            out.append({"key":rule["key"],"trades":0})
            continue
        exit_ = EXITS.index((rule["stop_ranges"],rule.get("target_stops"),rule.get("minutes",UNTIL_FLAT)))
        pick = lambda part: [x for x in part if x[0]==rule["signal"] and x[1]==rule.get("side",x[1])]
        out.append({"key":rule["key"],**measure(pick(unseen),exit_,cost),"chosen_net":measure(pick(seen),exit_,cost)["net"]})
    result = {"from":date(days[0]),"cut":date(cut),"to":date(days[-1]),"stocks":len(names),"signals":len(seen)+len(unseen),"cost":cost,"rules":out}
    fast.STUDY.write_text(json.dumps(result,indent=1)+"\n",encoding="utf-8",newline="\n")
    return result


def download():
    """One-minute bars of the year. Only reads, and leaves most of Kite's pace to the running bots."""
    from . import data
    from .providers.base import ProviderError
    from .providers.kite import Kite
    HOME.mkdir(parents=True,exist_ok=True)
    with data.readonly(data.RUNTIME/"candles.db") as db:
        top = [s for s, in db.execute("SELECT symbol FROM candles WHERE timeframe=1440 AND ts BETWEEN ? AND ? AND symbol NOT LIKE '%INDEX%' AND "
               "symbol NOT LIKE '%BEES%' AND symbol NOT LIKE '%ETF%' GROUP BY symbol HAVING count(*)>=40 ORDER BY avg(c*v) DESC LIMIT 90",
               [int(d.timestamp()) for d in BEFORE])]
    broker,want = Kite(),[(INDEX,"INDEX")]
    for symbol in top:
        try:
            broker.instrument("EQ",symbol)
            want.append((symbol,"EQ"))
        except ProviderError:
            continue
    for symbol,kind in want[:71]:
        path = HOME/f"{symbol}.npz"
        if path.exists():
            continue
        rows = {int(b["t"]):[b[k] for k in "ohlcv"] for b in broker._history(kind,symbol,1,*YEAR)}
        time.sleep(1)
        times = sorted(rows)
        np.savez_compressed(path,t=np.array(times),b=np.array([rows[t] for t in times],dtype=np.float64))
        print(symbol,len(times),flush=True)


if __name__=="__main__":
    if "--download" in sys.argv:
        download()
    elif "--search" in sys.argv:
        search()
    else:
        print(json.dumps(study(),indent=1))
