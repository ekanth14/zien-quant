"""The Big Player Bot: what happens to somebody who trades the radar's strongest alerts? Paper money only.

Seven rules answer the same alerts at the same prices, each with money of its own, so that they can be compared. Four are plain: with
the alert or against it, with a stop 0.3 % or 0.6 % away, a target 1 % away and at most an hour. Three wait for a further sign. There is
no leverage, the AI is not asked, and nothing here touches the main account, the intraday book or a broker account.

The rules, their settings and the way a trade is simulated come from pull request 6 by chethanchintu. `study` shows what they would
have done on this archive: they lost money after charges, so the bot is an experiment and stays off until somebody starts it.

Rust (rust/src/bigplayer.rs) does the work; the `python_...` functions are the reference and the fallback. The fast desk (fast.py) keeps
its rules' wallets with the same code: `bot` says whose they are, and names the settings in config/india.json and the tables."""
from datetime import datetime, timedelta
import json
import math
from pathlib import Path

from .intraday import SIDES, _clock, _minutes, _take, grid
from .market import CONFIG, IST, charges_inr, session

STUDY = Path(__file__).with_name("bigplayer_study.json")


BOT = "bigplayer"
NAMES = {"bigplayer":("BigPlayer","The Big Player Bot"),"fast":("Fast","The fast desk")}      # in the journal, on the page


def _call(ledger, op, python, bot, now=None, **fields):
    return ledger._core("bigplayer"+op,python,now,rules={"bot":bot,**CONFIG[bot]},**fields)


def wallet(ledger, bot=BOT):
    return _call(ledger,"",lambda: python_wallet(ledger,bot),bot)


def start(ledger, budget, now, bot=BOT):
    return _call(ledger,"_start",lambda: python_start(ledger,budget,now,bot),bot,now,budget=float(budget))


def stop(ledger, now, bot=BOT):
    """No new trades; what is held is sold at the next price."""
    return _call(ledger,"_stop",lambda: python_stop(ledger,now,bot),bot,now)


def alert(ledger, found, market, now, bot=BOT):
    """{rule: what it did}: "LONG 34", "SHORT 12" or why it did nothing. {} when this alert has had its answer already."""
    return _call(ledger,"_alert",lambda: python_alert(ledger,found,market,now,bot),bot,now,alert=found,market=market)


def trade(ledger, quotes, books, now, bot=BOT):
    """Marks every position to `quotes` and closes what is due into `books`: {stock: {"bids": [...], "asks": [...]}}."""
    return _call(ledger,"_trade",lambda: python_trade(ledger,quotes,books,now,bot),bot,now,quotes=quotes,books=books)


# ------------------------------------------------------------------------------------------------------------------- signs
def usual_range(daily, n=14):
    """The stock's usual daily range as a part of its price: the mean of its last 14 true ranges. A day of 25 % or more is a split that
    the archive has not adjusted. None without enough days."""
    days = daily[-n-1:]
    if len(days)<n+1:
        return None
    ranges = [max(b["h"]-b["l"],abs(b["h"]-a["c"]),abs(b["l"]-a["c"]))/a["c"] for a,b in zip(days,days[1:])]
    ranges = [x for x in ranges if x<.25]
    return sum(ranges)/len(ranges) if len(ranges)>=10 else None


def straight(minutes):
    """How straight the way was inside a quarter hour: 1 straight up, -1 straight down, near 0 back and forth. `minutes`: its one-minute
    bars. None with fewer than 13 of the 15."""
    if len(minutes)<13:
        return None
    prices = [minutes[0]["o"],*(b["c"] for b in minutes)]
    way = sum(abs(b-a) for a,b in zip(prices,prices[1:]))
    return (prices[-1]-prices[0])/way if way else 0.0


def sign_of(rule, found):
    """(1 to buy first or -1 to sell first, the stop as a part of the price), or why the rule leaves this alert alone."""
    if "signal" in rule:                                   # the fast desk: `found` says which of its signals fired, and to which side
        up = (found.get("signals") or {}).get(rule["signal"])
        if not up or up!=rule.get("side",up):
            return "NO_SIGNAL"
        if up*found.get("lean",0.0)<rule.get("lean",-math.inf):
            return "BOOK_AGAINST"
        return (up,rule["stop_ranges"]*found["range"]) if found.get("range") else "NO_DATA"
    up = 1 if found["side"]=="buying" else -1
    if rule.get("only") not in (None,found["side"]):
        return "OTHER_DIRECTION"
    if "stop_ranges" in rule and not found.get("range"):
        return "NO_DATA"
    clue = rule.get("clue")
    if clue:
        if clue=="smooth":
            value = found.get("smooth")
        else:
            base = found.get("average" if clue=="beyond_average" else "open")
            value = (found["price"]/base-1)/found["range"] if base else None
        if value is None:
            return "NO_DATA"
        if not rule.get("at_least",-math.inf)<=up*value<rule.get("below",math.inf):
            return "CONDITION"
    return (up if rule["follow"] else -up),rule["stop"] if "stop" in rule else rule["stop_ranges"]*found["range"]


# ----------------------------------------------------------------------------------------------------------------- wallets
def schema(db, bot=BOT):
    db.execute(f"CREATE TABLE IF NOT EXISTS {bot}(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")
    db.execute(f"CREATE TABLE IF NOT EXISTS {bot}_trades(id INTEGER PRIMARY KEY, run TEXT NOT NULL, data TEXT NOT NULL)")


def _read(db, bot):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(bot,)).fetchone():
        return None
    row = db.execute(f"SELECT data FROM {bot}").fetchone()
    return json.loads(row[0]) if row else None


def _write(db, w, bot):
    db.execute(f"INSERT OR REPLACE INTO {bot} VALUES(1,?)",(json.dumps(w),))


def _needed(db, bot):
    w = _read(db,bot)
    if w is None:
        raise ValueError(NAMES[bot][1]+" has not been started")
    return w


def _gain(lot):
    return SIDES[lot["side"]][0]*(lot["mark"]-lot["entry"])*lot["qty"]


def worth(r):
    return r["cash"]+sum(_gain(lot) for lot in r["held"].values())


def _roll(w, now):
    today = now.date().isoformat()
    if w["day"]!=today:
        w["day"] = today
        for r in w["rules"].values():
            r["opening"] = worth(r)


def _active(db, w):
    control = db.execute("SELECT * FROM controls").fetchone()
    return bool(control["running"]) and not control["halted"] and control["mode"]=="PAPER"


def python_wallet(ledger, bot=BOT):
    with ledger.tx() as db:
        return _read(db,bot)


def python_start(ledger, budget, now, bot=BOT):
    most = CONFIG["risk"]["initial_nav"]
    if not 50_000<=budget<=most:
        raise ValueError(f"Each rule needs between Rs 50,000 and Rs {most:.0f}")
    with ledger.tx() as db:
        w = _read(db,bot)
        if w and (not w["stopped"] or any(r["held"] for r in w["rules"].values())):
            raise ValueError(NAMES[bot][1]+" is already running")
        schema(db,bot)
        fresh = lambda: {"cash":float(budget),"charges":0.0,"opening":float(budget),"held":{},"days":[]}
        _write(db,{"budget":float(budget),"started":now.isoformat(),"stopped":False,"day":"","rules":{r["key"]:fresh() for r in CONFIG[bot]["rules"]}},bot)
        ledger.event(db,now,NAMES[bot][0]+"Start",detail={"budget":float(budget)})


def python_stop(ledger, now, bot=BOT):
    with ledger.tx() as db:
        w = _needed(db,bot)
        w["stopped"] = True
        _write(db,w,bot)
        ledger.event(db,now,NAMES[bot][0]+"Stop")


def python_alert(ledger, found, market, now, bot=BOT):
    limits,symbol,moment = CONFIG[bot],found["symbol"],now.timestamp()
    with ledger.tx() as db:
        w = _needed(db,bot)
        key = f"{bot}:{symbol}:{found['t']}"
        if db.execute("SELECT 1 FROM seen WHERE key=?",(key,)).fetchone():
            return {}
        db.execute("INSERT INTO seen VALUES(?)",(key,))
        _roll(w,now)
        bids,asks = market.get("bids") or [],market.get("asks") or []
        bid,ask = (bids[0][0],asks[0][0]) if bids and asks else (0.0,0.0)
        flat = _minutes(CONFIG["calendar"]["mis_flat"])
        general = ("INACTIVE" if not _active(db,w) or w["stopped"] else
                   "TOO_LATE" if session(now)["status"]!="Open" or _clock(moment)[1]>=_minutes(limits["last_entry"]) else
                   "TOO_SLOW" if not 0<=moment-found["t"]-limits.get("bar",900)<=limits["window"] else
                   "MARKET_CONTROLS" if not market.get("fresh") or market.get("exclusions") or market.get("halted") is not False else
                   "NOT_INTRADAY" if not market.get("leverage") else
                   "ORDER_BOOK" if not 0<bid<ask else
                   "SPREAD" if ask/bid-1>limits["max_spread"] else None)
        answers = {}
        for rule in limits["rules"]:
            r = w["rules"].get(rule["key"])
            if r is None:                                  # a rule added after the start: it begins with the next one
                continue
            value,wish = worth(r),sign_of(rule,found)
            if wish=="NO_SIGNAL":
                continue
            why = (general or (wish if isinstance(wish,str) else None) or ("ALREADY_HELD" if symbol in r["held"] else None)
                   or ("OPEN_CAP" if len(r["held"])>=limits["open_cap"] else None)
                   or ("DAY_LOSS" if value<=r["opening"]*(1-limits["loss_limit"]) else None))
            if why:
                answers[rule["key"]] = why
                continue
            sign,away = wish
            side = "LONG" if sign>0 else "SHORT"
            _,opens,closes = SIDES[side]
            best = ask if sign>0 else bid
            free = r["cash"]+min(0.0,sum(_gain(lot) for lot in r["held"].values()))-sum(lot["qty"]*lot["entry"] for lot in r["held"].values())
            risk,loss = value*limits["risk_fraction"],best*(away+limits["slippage"])+(ask-bid)/2      # allowed, and a share's at the stop
            seen = min(sum(size for _,size in bids),sum(size for _,size in asks))
            fees = lambda qty: sum(charges_inr("MIS",s,best,qty)["total"] for s in (opens,closes))
            qty = math.floor(max(0.0,min(risk/loss,value*limits["position_cap"]/best,free/best,seen*limits["book_share"])))
            if qty:
                qty = math.floor(max(0.0,min(qty,(risk-fees(qty))/loss,(free-fees(qty))/best)))
            if not qty:
                answers[rule["key"]] = "NO_ROOM"
                continue
            entry = grid(_take(asks if sign>0 else bids,qty,sign)[1]*(1+sign*limits["slippage"]),sign>0)
            limit = grid(entry*(1-sign*away),sign<0)
            aim = rule["target_stops"]*away if "target_stops" in rule else rule.get("target")
            target = grid(entry*(1+sign*aim),sign>0) if aim is not None else None
            if not (0<market.get("lower",0)<=min(limit,target or limit) and max(limit,target or limit)<=market.get("upper",0)):
                answers[rule["key"]] = "BAND"
                continue
            until = now.astimezone(IST).replace(hour=flat//60,minute=flat%60,second=0,microsecond=0)
            if "minutes" in rule:
                until = min(until,now+timedelta(minutes=rule["minutes"]))
            fee = charges_inr("MIS",opens,entry,qty)["total"]
            r["cash"] -= fee
            r["charges"] += fee
            r["held"][symbol] = {"side":side,"qty":qty,"entry":entry,"stop":limit,"target":target,"until":until.isoformat(),"fee":fee,"mark":entry,
                                 "stamp":moment,"opened":now.isoformat(),"alert":found["t"],"why":""}
            answers[rule["key"]] = f"{side} {qty}"
        ledger.event(db,now,NAMES[bot][0]+"Alert",symbol,{"t":found["t"],"side":found["side"],"price":found["price"],"answers":answers})
        _write(db,w,bot)
        return answers


def due(w, lot, price, now):
    """Why this position should be closed at `price`, or ""."""
    sign = SIDES[lot["side"]][0]
    if lot["why"]:
        return lot["why"]
    if sign*(price-lot["stop"])<=0:
        return "stop"
    if lot["target"] is not None and sign*(price-lot["target"])>=0:
        return "target"
    if session(now)["square_off"] or lot["opened"][:10]!=now.date().isoformat():
        return "square_off"
    if now>=datetime.fromisoformat(lot["until"]):
        return "time"
    return "stopped" if w["stopped"] else ""


def python_trade(ledger, quotes, books, now, bot=BOT):
    moment,filled,slip = now.timestamp(),0,CONFIG[bot]["slippage"]
    with ledger.tx() as db:
        w = _needed(db,bot)
        if not _active(db,w) or session(now)["status"]!="Open":
            return 0
        _roll(w,now)
        for key,r in w["rules"].items():
            for symbol,lot in list(r["held"].items()):
                q = quotes.get(symbol)
                if not q or not 0<=moment-q["stamp"]<=30 or q["stamp"]<lot["stamp"]:
                    continue
                lot.update(mark=float(q["price"]),stamp=q["stamp"])
                why = due(w,lot,lot["mark"],now)
                if why!="target":                          # it stays due when the price comes back; a target is only a limit
                    lot["why"] = why
                sign,_,closes = SIDES[lot["side"]]
                levels = books.get(symbol,{}).get("bids" if sign>0 else "asks")
                if not why or not levels:
                    continue
                qty,price = _take(levels,lot["qty"],-sign,lot["target"] if why=="target" else None)
                if not qty:
                    continue
                price = lot["target"] if why=="target" else grid(price*(1-sign*slip),sign<0)
                fee,paid = charges_inr("MIS",closes,price,qty)["total"],lot["fee"]*qty/lot["qty"]
                gross = sign*(price-lot["entry"])*qty
                r["cash"] += gross-fee
                r["charges"] += fee
                done = {"rule":key,"symbol":symbol,"side":lot["side"],"qty":qty,"entry":lot["entry"],"exit":price,"stop":lot["stop"],
                        "target":lot["target"],"gross":gross,"charges":paid+fee,"net":gross-fee-paid,"why":why,"alert":lot["alert"],
                        "opened":lot["opened"],"closed":now.isoformat()}
                db.execute(f"INSERT INTO {bot}_trades(run,data) VALUES(?,?)",(w["started"],json.dumps(done)))
                lot.update(qty=lot["qty"]-qty,fee=lot["fee"]-paid)
                if not lot["qty"]:
                    del r["held"][symbol]
                filled += 1
            if r["days"] and r["days"][-1][0]==w["day"]:
                r["days"].pop()
            r["days"].append([w["day"],worth(r)])
        _write(db,w,bot)
        return filled


# -------------------------------------------------------------------------------------------------------------------- page
def trades(ledger, run=None, bot=BOT):
    with ledger.tx() as db:
        if _read(db,bot) is None:
            return []
        return [json.loads(r[0]) for r in db.execute(f"SELECT data FROM {bot}_trades WHERE ? IS NULL OR run=? ORDER BY id",(run,run))]


def summary(done):
    """What a rule's closed trades came to, in trade order."""
    nets = [t["net"] for t in done]
    total = peak = fall = 0.0
    for x in nets:
        total += x
        peak = max(peak,total)
        fall = max(fall,peak-total)
    lost = -sum(x for x in nets if x<0)
    return {"trades":len(nets),"won":sum(x>0 for x in nets),"gross":sum(t["gross"] for t in done),"net":sum(nets),"fall":fall,
            "days":len({t["opened"][:10] for t in done}),"factor":sum(x for x in nets if x>0)/lost if lost else None}


def view(ledger, bot=BOT, path=STUDY):
    w = wallet(ledger,bot)
    study = json.loads(path.read_text(encoding="utf-8")) if path.exists() else None
    out = {"rules":CONFIG[bot]["rules"],"study":study,"wallet":None}
    if w:
        done = trades(ledger,w["started"],bot)
        with ledger.tx() as db:
            rows = db.execute("SELECT stamp,symbol,detail FROM events WHERE kind=? AND stamp>=? ORDER BY id DESC LIMIT 30",(NAMES[bot][0]+"Alert",w["started"]))
            alerts = [{"at":at,"symbol":symbol,**json.loads(detail)} for at,symbol,detail in rows]
        out["wallet"] = {**{k:w[k] for k in ("budget","started","stopped")},"alerts":alerts,"closed":done[-50:],
                         "by":{key:{"worth":worth(r),"open":len(r["held"]),"charges":r["charges"],**summary([t for t in done if t["rule"]==key])}
                               for key,r in w["rules"].items()},
                         "held":[{"rule":key,"symbol":s,**lot,"gross":_gain(lot),"net":_gain(lot)-lot["fee"]}
                                 for key,r in w["rules"].items() for s,lot in r["held"].items()]}
    return out


# ------------------------------------------------------------------------------------------------------------------- study
def replay(rows, daily, found, rule):
    """What `rule` would have made of a past alert: (day, before charges, after charges) as parts of the price, None if it did nothing.
    `rows`: the stock's 15-minute bars (t, o, h, l, c, v). It starts at the next bar's open. A bar that reaches both the stop and the
    target counts as the stop, and a bar that opens beyond the stop closes there."""
    i = next((k for k,b in enumerate(rows) if b[0]==found["t"]),None)
    if i is None or i+1>=len(rows) or rows[i+1][0]!=found["t"]+900:
        return None
    day,clock = _clock(found["t"])
    first = next(k for k in range(i,-1,-1) if k==0 or _clock(rows[k-1][0])[0]!=day)
    so_far = rows[first:i+1]
    volume = sum(b[5] for b in so_far)
    average = sum((b[2]+b[3]+b[4])/3*b[5] for b in so_far)/volume if volume else None
    wish = sign_of(rule,{**found,"open":rows[i][1],"average":average,"range":usual_range([b for b in daily if b["t"]<rows[first][0]]),"smooth":None})
    if isinstance(wish,str) or clock+15>=_minutes(CONFIG["bigplayer"]["last_entry"]):
        return None
    sign,away = wish
    slip,entry = CONFIG["bigplayer"]["slippage"],rows[i+1][1]
    limit,target = entry*(1-sign*away),entry*(1+sign*rule["target"]) if "target" in rule else None
    end = min(_minutes(CONFIG["calendar"]["mis_flat"]),clock+15+rule.get("minutes",9999))
    price = None
    for t,o,h,l,c,_ in rows[i+1:]:
        on,at = _clock(t)
        if on!=day:
            break
        if at>=end:
            price = o
            break
        worst,best = (l,h) if sign>0 else (h,l)
        if sign*(worst-limit)<=0:
            price = min(o,limit) if sign>0 else max(o,limit)
            break
        if target is not None and sign*(best-target)>=0:
            price = target
            break
        price = c
    fill = target is None or price!=target                 # a target is a resting order: no slippage
    gross = sign*(price/entry-1)-slip*(1+fill)
    qty = max(1,int(CONFIG["risk"]["initial_nav"]*CONFIG["bigplayer"]["position_cap"]/2/entry))
    _,opens,closes = SIDES["LONG" if sign>0 else "SHORT"]
    fees = charges_inr("MIS",opens,entry,qty)["total"]+charges_inr("MIS",closes,price,qty)["total"]
    return day,gross,gross-fees/(entry*qty)


def study():
    """Replays the rules on every strong alert in the archive and writes the result that the Bots page shows."""
    from statistics import mean, stdev
    from . import data, radar, service, universe
    bars,full = {},{}
    with data.readonly(data.RUNTIME/"candles.db") as db:
        for symbol in universe.members():
            rows = [(b["t"],b["o"],b["h"],b["l"],b["c"],b["v"]) for b in service.records(symbol,"15m",limit=9000,db=db) if b["v"]>0]
            if rows:
                full[symbol] = rows
                bars[symbol] = [(t,o,c,v,h) for t,o,h,l,c,v in rows if radar.FIRST<=_clock(t)[1]<=radar.LAST]
        found = [a for a in radar.alerts(bars,CONFIG["radar"])[0] if a["tier"]=="big"]
        daily = {s:[b for b in service.records(s,"1d",limit=2000,db=db)] for s in {a["symbol"] for a in found}}
    out = []
    for rule in CONFIG["bigplayer"]["rules"]:
        done = [x for a in found if (x := replay(full[a["symbol"]],daily[a["symbol"]],a,rule))]
        by = {}
        for day,_,net in done:
            by.setdefault(day,[]).append(net)
        means = [mean(v) for v in by.values()]
        out.append({"key":rule["key"],"trades":len(done),"days":len(by),"won":mean(n>0 for _,_,n in done) if done else None,
                    "gross":mean(g for _,g,_ in done) if done else None,"net":mean(n for _,_,n in done) if done else None,
                    "error":stdev(means)/len(means)**.5 if len(means)>2 else None})
    days = sorted({a["day"] for a in found})
    result = {"from":days[0],"to":days[-1],"alerts":len(found),"stocks":len(bars),"rules":out}
    STUDY.write_text(json.dumps(result,indent=1)+"\n",encoding="utf-8",newline="\n")
    return result


if __name__=="__main__":
    print(json.dumps(study(),indent=1))
