"""Seven changes to the main paper account that nobody has shown to help. Each is off until it is switched on, on the System page.

    net_reward    refuse a trade whose target, after all charges, is less than 1 times what its stop would cost
    open_risk     refuse or shrink a trade when all open positions together could lose more than 1.5 % at their stops
    own_levels    set stop and target from the stock's usual range and last low instead of the usual formula
    trail         once a trade is up by its first risk, let the stop follow the price
    raise_target  let a rising delivery position run on when it comes close to its target (twice at most)
    ride          the same, once, but to a much higher target and with a stop that follows the highest price; intraday trades, too
    early_only    buy nothing from 13:00 on, and no intraday trade that could gain less than 1.15 times what it risks

They only change paper trades that the bots choose. A manual order keeps its own levels at the start. The ledger still checks every
limit, and it never moves a stop past the last price. `study` shows what they did to past trades. The ideas and their settings come from
pull request 6 by chethanchintu, whose own tests were too short to show a gain.

Rust (rust/src/experiments.rs) works out the levels; `own_levels` and `python_levels` are the reference."""
from datetime import datetime, timedelta
import json
from pathlib import Path
from statistics import mean, median, stdev

from . import indicators, rustcore, service
from .intraday import TICKS, grid
from .market import CONFIG, IST, charges_inr

FILE = "experiments.json"
RAISED = "raised_targets.json"
STUDY = Path(__file__).with_name("experiments_study.json")
NAMES = ("net_reward","open_risk","own_levels","early_only","trail","raise_target","ride")
EXITS = {"trail","raise_target","ride"}


def on():
    """The names of those that are switched on."""
    return {k for k,v in service.read(FILE,{}).items() if k in NAMES and v is True}


def switch(name, value):
    if name not in NAMES or not isinstance(value,bool):
        raise ValueError("Unknown experiment")
    service.write(FILE,{k:(value if k==name else k in on()) for k in NAMES})


def view():
    study = json.loads(STUDY.read_text(encoding="utf-8")) if STUDY.exists() else None
    chosen = on()
    return {"on":{k:k in chosen for k in NAMES},"rules":CONFIG["experiments"],"study":study}


# ------------------------------------------------------------------------------------------------------------------ entries
def net_reward(product, entry, stop, target, qty):
    """The gain at the target over the loss at the stop, both after charges."""
    sale = "CNC" if product=="CNC" else "MIS"
    bought = charges_inr(sale,"BUY",entry,qty)["total"]
    gain = (target-entry)*qty-bought-charges_inr(sale,"SELL",target,qty)["total"]
    loss = (entry-stop)*qty+bought+charges_inr(sale,"SELL",stop,qty)["total"]
    return gain/loss


def usual_quantity(entry, stop):
    """What the ledger would buy at most for this trade, to judge its charges."""
    risk = CONFIG["risk"]
    return max(1,int(min(risk["initial_nav"]*risk["risk_fraction"]/(entry-stop),risk["initial_nav"]*risk["position_cap"]/entry)))


def room(positions, worth):
    """The part of a usual trade's risk that still fits under the limit for all open positions together: 0 to 1."""
    risk,rules = CONFIG["risk"],CONFIG["experiments"]
    at_stake = sum(max(0.,p["entry"]-p["stop"])*p["qty"] for p in positions)
    usual = worth*risk["risk_fraction"]
    share = max(0.,min(1.,(worth*rules["open_risk"]-at_stake)/usual))
    return share if share>=rules["least_room"] else 0.


def own_levels(entry, bars, spread):
    """(stop, target) from the stock's average range and its last low, on NSE's price steps. None without enough bars."""
    rules = CONFIG["experiments"]
    if len(bars)<rules["atr"]+1:
        return None
    step = _step(entry)
    low = min(b["l"] for b in bars[-rules["swing"]:])-step
    away = max(rules["range"]*indicators.atr(bars,rules["atr"],wilder=True)[-1],entry-low,2*spread,3*step,entry*CONFIG["risk"]["stop_floor"])
    stop = grid(entry-away,False)
    return stop,grid(entry+rules["reward"]*(entry-stop),False)


def _step(price):
    return next(step for below,step in TICKS if price<below)


def too_late(product, plan, entry, now):
    """Why "early only" refuses a purchase, or None."""
    rules = CONFIG["experiments"]
    if now.astimezone(IST).strftime("%H:%M")>=rules["last_entry"]:
        return "LATE_IN_THE_DAY"
    if product=="MIS" and plan["target"]-entry<rules["reward_risk"]*(entry-plan["stop"]):
        return "LOW_REWARD"


def refusal(product, plan, entry, positions, worth, chosen, now):
    """Why the switched-on experiments refuse this trade before the AI is asked, or None."""
    late = "early_only" in chosen and too_late(product,plan,entry,now)
    if late:
        return late
    if "net_reward" in chosen and net_reward(product,entry,plan["stop"],plan["target"],usual_quantity(entry,plan["stop"]))<CONFIG["experiments"]["net_reward"]:
        return "REWARD_AFTER_CHARGES"
    if "open_risk" in chosen and room(positions,worth)==0:
        return "OPEN_RISK"


# ------------------------------------------------------------------------------------------------------------------- exits
def trailed(entry, first_stop, bars, opened):
    """The stop that follows the price: the high of the last five closed bars less 2.5 times the average range, once a bar has closed
    higher than the entry by the trade's first risk. None before that."""
    rules = CONFIG["experiments"]
    since = [b for b in bars if b["t"]>=opened]
    if len(since)<rules["trail_bars"] or entry<=first_stop or max(b["c"] for b in since)<entry+rules["trail_after"]*(entry-first_stop):
        return None
    spread = indicators.atr(bars,rules["atr"],wilder=True)[-1]
    if not spread:
        return None
    level = grid(max(b["h"] for b in since[-rules["trail_bars"]:])-rules["trail"]*spread,False)
    return level if level<since[-1]["c"] else None


def strong(p, bars):
    """The average range, when a position rises strongly towards its target. Otherwise None.

    It needs: a price within a third of the average range of the target; a rising trend and a new 20-bar high; a price above the day's
    average and above that of ten bars ago, on a fairly straight way; and a fifth more volume than usual at this time of day."""
    rules = CONFIG["experiments"]
    if len(bars)<60:
        return None
    last,close = bars[-1],[b["c"] for b in bars]
    if not p["entry"]<last["c"]<p["target"]:
        return None
    spread = indicators.atr(bars,rules["atr"],wilder=True)[-1]
    if not spread or p["target"]-last["c"]>rules["near"]*spread:
        return None
    fast,slow = indicators.ema(close,9)[-1],indicators.ema(close,21)[-1]
    at = [datetime.fromtimestamp(b["t"],IST) for b in bars]
    today = [b for b,t in zip(bars,at) if t.date()==at[-1].date()]
    volume = sum(b["v"] for b in today)
    way = sum(abs(b-a) for a,b in zip(close[-11:],close[-10:]))
    same = [b["v"] for b,t in zip(bars[:-1],at) if t.time()==at[-1].time()][-20:]
    good = (fast>slow and last["c"]>max(b["h"] for b in bars[-21:-1]) and volume and last["c"]>sum((b["h"]+b["l"]+b["c"])/3*b["v"] for b in today)/volume
            and way and (close[-1]-close[-11])/way>=.5 and len(same)>=5 and last["v"]>=1.2*median(same))
    return spread if good else None


def raised(p, first, bars, upper):
    """(stop, target) for a position that rises strongly towards its target, or None. `first`: its first stop and target."""
    rules,spread = CONFIG["experiments"],strong(p,bars)
    if not spread:
        return None
    last = bars[-1]
    target = grid(min(p["target"]+rules["raise"]*spread,first["target"]+2*(p["entry"]-first["stop"]),upper-_step(upper)),False)
    if target-p["target"]<.25*spread:
        return None
    return max(p["stop"],grid(last["c"]-spread,False)),target


def ridden(p, first, bars, upper):
    """(stop, target) with which a position that rises strongly starts to ride, or None: the target moves up by twice the first risk. An
    intraday trade needs an hour left for it."""
    rules,spread = CONFIG["experiments"],strong(p,bars)
    at = datetime.fromtimestamp(bars[-1]["t"],IST)
    hour,minute = map(int,CONFIG["calendar"]["mis_flat"].split(":"))
    if not spread or p["product"]=="MIS" and at.hour*60+at.minute+15*(1+rules["bars_left"])>hour*60+minute:
        return None
    target = grid(min(first["target"]+2*(p["entry"]-first["stop"]),upper-_step(upper)),False)
    return (max(p["stop"],grid(bars[-1]["c"]-spread,False)),target) if target>p["target"] else None


def followed(bars, since):
    """The stop of a riding position: 2.5 times the average range below the highest price since it started to ride."""
    rules = CONFIG["experiments"]
    spread = indicators.atr(bars,rules["atr"],wilder=True)[-1]
    level = spread and grid(max(b["h"] for b in bars if b["t"]>=since)-rules["trail"]*spread,False)
    return level if level and level<bars[-1]["c"] else None


def python_levels(p, first, bars, upper, chosen, opened, overnight):
    """{"stop", "target", "who", "first"} of one open position after the last closed bar, or None when nothing moves."""
    stop,target,who,first = p["stop"],p["target"],None,dict(first)
    if "trail" in chosen:
        level = trailed(p["entry"],first["stop"],bars,opened)
        if level and level>stop:
            stop,who = level,"trail"
    later = p["product"]=="MIS" or overnight               # delivery shares stay for their first day
    if first.get("riding"):
        level = followed(bars,first["riding"]) if "ride" in chosen else None
        if level and level>stop:
            stop,who = level,"ride"
    elif "ride" in chosen and later and (new := ridden(p,first,bars,upper)):
        stop,target,who = max(stop,new[0]),new[1],"ride"
        first["riding"] = bars[-1]["t"]
    elif "raise_target" in chosen and p["product"]=="CNC" and overnight and first["raised"]<2 and (new := raised(p,first,bars,upper)):
        stop,target,who = max(stop,new[0]),new[1],"raise_target"
        first["raised"] += 1
    return {"stop":stop,"target":target,"who":who,"first":first} if who else None


def levels(p, first, bars, upper, chosen, opened, overnight):
    if not bars:
        return None
    return rustcore.run("experiment_levels",lambda: python_levels(p,first,bars,upper,chosen,opened,overnight),
                        position={k:p[k] for k in ("entry","stop","target","product")},first=first,bars=bars,upper=upper,chosen=sorted(chosen),
                        opened=opened,overnight=overnight,rules=CONFIG["experiments"])


def adjust(ledger, p, bars, upper, chosen, now):
    """Moves the levels of one open position as the switched-on experiments ask. The new levels, or None."""
    key,kept = f"{p['symbol']}:{p['opened']}",service.read(RAISED,{})
    first = kept.get(key) or {"stop":p["stop"],"target":p["target"],"raised":0}
    opened = datetime.fromisoformat(p["opened"])
    new = levels(p,first,bars,upper,chosen,opened.timestamp(),opened.date()<now.date())
    if not new:
        return None
    held = {f"{x['symbol']}:{x['opened']}" for x in ledger.positions()}
    ledger.modify(p["symbol"],new["stop"],new["target"],now,"experiment: "+new["who"])
    service.write(RAISED,{**{k:v for k,v in kept.items() if k in held},key:new["first"]})
    return new["stop"],new["target"]


# ------------------------------------------------------------------------------------------------------------------- study
def _walk(bars, i, product, stop, target, last, chosen=()):
    """(exit price, its bar) of a trade opened at the open of bar `i`. The stop counts first within a bar."""
    p = {"entry":bars[i]["o"],"stop":stop,"target":target,"product":product}
    first,times,riding,flat = dict(p),0,None,CONFIG["calendar"]["mis_flat"]
    for j in range(i,len(bars)):
        b = bars[j]
        at = datetime.fromtimestamp(b["t"],IST)
        if product=="MIS" and at.strftime("%H:%M")>=flat or at>=last:
            return b["o"],j
        if b["l"]<=p["stop"]:
            return min(b["o"],p["stop"]),j
        if b["h"]>=p["target"]:
            return max(b["o"],p["target"]),j
        if "trail" in chosen and b["c"]>=p["entry"]:
            level = trailed(p["entry"],first["stop"],bars[max(0,j-150):j+1],bars[i]["t"])
            p["stop"] = max(p["stop"],level or 0)
        if "raise_target" in chosen and times<2 and b["c"]>p["entry"] and at.date()>datetime.fromtimestamp(bars[i]["t"],IST).date():
            new = raised(p,first,bars[max(0,j-540):j+1],p["target"]*2)
            if new:
                p["stop"],p["target"],times = *new,times+1
        if riding:
            p["stop"] = max(p["stop"],followed(bars[max(0,j-540):j+1],riding) or 0)
        elif "ride" in chosen and b["c"]>p["entry"] and (product=="MIS" or at.date()>datetime.fromtimestamp(bars[i]["t"],IST).date()):
            new = ridden(p,first,bars[max(0,j-540):j+1],p["target"]*2)
            if new:
                p["stop"],p["target"],riding = *new,b["t"]
    return None


def _one(args):
    """Every signal of one stock: [(product, day, {experiment: result after charges as a part of the price, None if refused})]."""
    path,symbol = args
    from . import data, fleet
    with data.readonly(path) as db:
        bars = service.records(symbol,"15m",limit=9000,db=db)
    if len(bars)<700:
        return []
    close = [b["c"] for b in bars]
    fast,slow = indicators.ema(close,9),indicators.ema(close,21)
    out,busy = [],{"MIS":0,"CNC":0}
    for i in range(560,len(bars)-1):
        crossed = fast[i]>slow[i] and close[i]>=fast[i] and fast[i-1]<=slow[i-1]
        if not crossed and not (close[i]>max(b["h"] for b in bars[i-20:i]) and fleet.breakout(bars[i-50:i+1],1)):
            continue
        now = datetime.fromtimestamp(bars[i+1]["t"],IST)
        if now.date()!=datetime.fromtimestamp(bars[i]["t"],IST).date() or not "09:30"<=now.strftime("%H:%M")<"14:45":
            continue
        entry,seen = bars[i+1]["o"],bars[i-300:i+1]
        for product in ("MIS","CNC"):
            if i<busy[product]:
                continue
            plan = fleet.bracket_plan(product,entry,seen,None,now)
            last = datetime.fromisoformat(plan["expires"])
            fees = lambda price: (charges_inr(product,"BUY",entry,qty)["total"]+charges_inr(product,"SELL",price,qty)["total"])/(entry*qty)
            results = {}
            for name in ("usual","net_reward","own_levels","early_only","trail","raise_target","ride"):
                stop,target = plan["stop"],plan["target"]
                if name=="own_levels":
                    stop,target = own_levels(entry,seen,entry*.0004) or (stop,target)
                qty = usual_quantity(entry,stop)
                if name=="net_reward" and net_reward(product,entry,stop,target,qty)<CONFIG["experiments"]["net_reward"] or name=="raise_target" and product=="MIS" \
                        or name=="early_only" and too_late(product,plan,entry,now):
                    results[name] = None
                    continue
                done = _walk(bars,i+1,product,stop,target,last,(name,))
                if done is None:
                    results = None
                    break
                results[name] = done[0]/entry-1-.0004-fees(done[0])
                if name=="usual":
                    busy[product] = done[1]
            if results:
                out.append((product,now.date().isoformat(),results))
    return out


def study(workers=4):
    """Replays the two price rules of the main account on the archive, with each experiment and without. Writes the page's result."""
    from concurrent.futures import ProcessPoolExecutor
    from . import data, universe
    path = data.RUNTIME/"candles.db"
    with ProcessPoolExecutor(workers) as pool:
        parts = [x for x in pool.map(_one,[(path,s) for s in universe.members()],chunksize=4) if x]
    done,out = [t for part in parts for t in part],[]
    for product in ("MIS","CNC"):
        trades = [(day,r) for p,day,r in done if p==product]
        usual = [r["usual"] for _,r in trades]
        for name in ("net_reward","own_levels","early_only","trail","raise_target","ride"):
            kept = [(day,r[name],r["usual"]) for day,r in trades if r[name] is not None]
            if len(kept)<30:
                continue
            by = {}
            for day,new,old in kept:                       # a refusal is judged by what it keeps, a new exit by what it changes
                by.setdefault(day,[]).append(new if name in ("net_reward","early_only") else new-old)
            days = [mean(v) for v in by.values()]
            out.append({"product":product,"name":name,"trades":len(kept),"of":len(trades),"usual":mean(usual),"with":mean(n for _,n,_ in kept),
                        "error":stdev(days)/len(days)**.5})
    result = {"from":min(d for _,d,_ in done),"to":max(d for _,d,_ in done),"stocks":len(parts),"rows":out}
    STUDY.write_text(json.dumps(result,indent=1)+"\n",encoding="utf-8",newline="\n")
    return result


if __name__=="__main__":
    print(json.dumps(study()))
