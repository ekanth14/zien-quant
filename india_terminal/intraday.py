"""The intraday book: a paper wallet of its own that buys first or sells short first, and is flat before the close.

It uses the intraday margin Zerodha publishes for each stock (margins.py): only the margin is blocked, so the book can hold up to
`max_exposure` times its worth in shares. Leverage makes a position larger, never the loss allowed at its stop. The book has its own
money, limits and pauses; nothing here touches the main account or a broker account. The rules and their settings are those of pull
request 6 by chethanchintu. None of them has proved itself yet: they are experiments.

  EMA 9/21, volatility breakout   the fleet's two signals, and for a short sale their mirror image
  Short ORB 15m                   a falling first bar on at least usual volume, then the first close below its low
  Short failed rally              a close more than 1 % above the day's average price, then one below the previous low
  Short gap fade, failed high     switched off: the author switched them off too

The wallet's "flip" switch, off at first, does the opposite of what the rules say: a purchase becomes a short sale and the other way round,
with stop and target swapped. On past prices that lost more than the rules themselves.

Rust (rust/src/intraday.rs) does the work; the `python_...` functions are the reference and the fallback."""
from datetime import datetime
import json
import math

from . import indicators, lab, orderbook, risk_gate, rustcore
from .market import CONFIG, IST, charges_inr, session

SIDES = {"LONG":(1,"BUY","SELL"),"SHORT":(-1,"SELL","BUY")}
OTHER = {"LONG":"SHORT","SHORT":"LONG"}
TICKS = ((250,.01),(1000,.05),(5000,.1),(10000,.5),(20000,1.0),(math.inf,5.0))
BAR = 900


# -------------------------------------------------------------------------------------------------------------------- orders
def grid(price, up):
    """The next price NSE accepts, upwards or downwards."""
    step = next(step for below,step in TICKS if price<below)
    steps = math.ceil(price/step-1e-6) if up else math.floor(price/step+1e-6)
    return math.floor(steps*step*100+.5)/100


def _clock(t):
    now = datetime.fromtimestamp(t,IST)
    return now.date(),now.hour*60+now.minute


def _minutes(text):
    return int(text[:2])*60+int(text[3:])


def _wilder(daily, n=14):
    ranges = [max(b["h"]-b["l"],abs(b["h"]-a["c"]),abs(b["l"]-a["c"])) for a,b in zip(daily,daily[1:])]
    if len(ranges)<n:
        return None
    value = sum(ranges[:n])/n
    for x in ranges[n:]:
        value = (value*(n-1)+x)/n
    return value


def _morning(bars, daily, ex_date, now, rules):
    """The morning short rules that the last bar completes: (name, stop, target); a stop of (x,) is a distance from the entry."""
    day,limits,hours = now.astimezone(IST).date(),rules["morning"],session(now)
    today = [b for b in bars if _clock(b["t"])[0]==day]
    start = _minutes(CONFIG["calendar"]["regular"][1])
    if (len(today)<2 or day.isoformat() in CONFIG["calendar"]["special"] or not hours["open"]
            or any(_clock(b["t"])[1]!=start+15*i for i,b in enumerate(today)) or start+15*len(today)>_minutes(limits["last_bar_end"])):
        return []
    first,last = today[0],today[-1]
    step = lambda price: next(step for below,step in TICKS if price<below)
    broke = first["c"]<first["o"] and last["c"]<first["l"] and all(b["c"]>=first["l"] for b in today[1:-1])
    earlier = [b for b in bars if _clock(b["t"])[0]<day]
    found = []
    if limits["orb"] and broke:
        volumes = [b["v"] for b in earlier if _clock(b["t"])[1]==start and b["v"]>0][-limits["sessions"]:]
        spread = _wilder(daily)
        if len(volumes)==limits["sessions"] and first["v"]>=sum(volumes)/len(volumes) and spread:
            found.append(("Short ORB 15m",(limits["orb_stop"]*spread,),None))
    if limits["gap_fade"] and broke and earlier and not ex_date:
        close = earlier[-1]["c"]
        if limits["gap"][0]<first["o"]/close-1<limits["gap"][1]:
            found.append(("Short gap fade",first["h"]+step(first["h"]),close))
    if limits["failed_rally"]:
        money = volume = 0.0
        average,armed = [],None
        for b in today:
            money += (b["h"]+b["l"]+b["c"])/3*b["v"]
            volume += b["v"]
            average.append(money/volume if volume else None)
        for i in range(1,len(today)):
            if armed is not None and i-armed<=2 and today[i]["c"]<today[i-1]["l"]:
                if i==len(today)-1 and average[i]:                             # the day's first one only
                    high = max(b["h"] for b in today[armed:])
                    found.append(("Short failed rally",high+step(high),average[i]))
                break
            if armed is not None and i-armed>2:
                armed = None
            if armed is None and average[i] and today[i]["c"]/average[i]-1>limits["rally"]:
                armed = i
    if limits["failed_high"] and len(daily)>=20:
        level = max(b["h"] for b in daily[-20:])
        above = next((i for i,b in enumerate(today) if b["h"]>level),None)
        if above is not None and next((i for i in range(above+1,len(today)) if today[i]["c"]<level),None)==len(today)-1:
            high = max(b["h"] for b in today[above:])
            found.append(("Short failed high",high+step(high),None))
    return found


def python_orders(bars, daily, bid, ask, imbalance, ex_date, now, flip=False):
    rules,floor,found = CONFIG["intraday"],CONFIG["risk"]["stop_floor"],[]

    def add(name, side, confidence, stop, target, cover=None):
        sign = SIDES[side][0]
        entry = ask if sign>0 else bid
        distance = max(entry*floor,stop[0] if isinstance(stop,tuple) else sign*(entry-stop))
        target = entry+sign*2*distance if target is None else target
        stop,target = grid(entry-sign*distance,sign<0),grid(target,sign<0)     # the stop away from the price, the target towards it
        if stop>0 and sign*(target-entry)>0:
            found.append({"strategy":name,"side":side,"confidence":confidence,"entry":entry,"stop":stop,"target":target,"cover":cover})

    for name,stop,target in _morning(bars,daily,ex_date,now,rules):
        add(name,"SHORT",.85,stop,target,rules["morning"]["cover_by"])
    close = [b["c"] for b in bars]
    if len(bars)>=22:
        away,gain = lab.brackets(close[-1],indicators.atr(bars)[-1],"MIS")
        fast,slow = indicators.ema(close,9),indicators.ema(close,21)
        quiet = False
        if len(bars)>=50:
            noise = [max(0,.5*math.log(b["h"]/b["l"])**2-(2*math.log(2)-1)*math.log(b["c"]/b["o"])**2) for b in bars[-50:-1]]
            quiet = sum(noise)>0 and sum(noise[-10:])/10<.7**2*sum(noise)/len(noise)
        for side,(sign,_,_) in SIDES.items():
            entry = ask if sign>0 else bid
            stop,target = entry*(1-sign*away),entry*(1+sign*gain)
            edge = max(b["h"] for b in bars[-21:-1]) if sign>0 else min(b["l"] for b in bars[-21:-1])
            if quiet and sign*(close[-1]-edge)>0 and sign*imbalance>0:
                add("Volatility breakout",side,.8,stop,target)
            if sign*(fast[-1]-slow[-1])>0 and sign*(close[-1]-fast[-1])>=0:
                add("EMA 9/21",side,.75 if sign*(fast[-2]-slow[-2])<=0 else .65,stop,target)
    if flip:
        found = [{**o,"strategy":o["strategy"]+", reversed","side":OTHER[o["side"]],"entry":bid if o["side"]=="LONG" else ask,
                  "stop":o["target"],"target":o["stop"],"flipped":True} for o in found]
    return found


def orders(bars, daily, bid, ask, imbalance, ex_date, now, flip=False):
    """What the last closed 15-minute bar suggests, or with `flip` the opposite. `daily`: closed daily bars before today."""
    return rustcore.run("intraday_orders",lambda: python_orders(bars,daily,bid,ask,imbalance,ex_date,now,flip),bars=bars,daily=daily,bid=bid,
                        ask=ask,imbalance=imbalance,ex_date=ex_date,at=now.isoformat(),flip=bool(flip),rules=CONFIG["intraday"],
                        stop_floor=CONFIG["risk"]["stop_floor"])


# -------------------------------------------------------------------------------------------------------------------- wallet
def _call(ledger, op, python, now=None, **fields):
    return ledger._core("intraday"+op,python,now,rules=CONFIG["intraday"],**fields)


def wallet(ledger):
    return _call(ledger,"",lambda: python_wallet(ledger))


def start(ledger, budget, shorts, now):
    return _call(ledger,"_start",lambda: python_start(ledger,budget,shorts,now),now,budget=float(budget),shorts=bool(shorts))


def switch(ledger, name, on, now):
    """"shorts", "guard" (no new trades after three stops in four hours), "flip" (do the opposite of the rules), "resume" (after a 10 %
    fall) or "stop"."""
    return _call(ledger,"_switch",lambda: python_switch(ledger,name,on,now),now,switch=name,on=bool(on))


def close(ledger, symbol, now):
    """Marks a position to be closed at the next price."""
    return _call(ledger,"_close",lambda: python_close(ledger,symbol,now),now,symbol=symbol)


def enter(ledger, order, market, decision, now):
    """APPROVED, DUPLICATE or the vetoes. Without a decision: what refuses the order already, before the AI is asked."""
    python = lambda: {"result":python_enter(ledger,order,market,decision,now)}
    fields = dict(order=order,market=market,decision=decision)
    if decision is None:
        return _call(ledger,"_check",python,now,**fields)["result"]
    answer = _call(ledger,"_propose",python,now,**fields)
    if "order" in answer:                                  # approved, but not written yet
        limits = {**CONFIG["intraday"],"stop_floor":CONFIG["risk"]["stop_floor"]}
        second = risk_gate.check_orders([answer["order"]],limits)[0]
        answer = _call(ledger,"_enter",python,now,**fields,second=second)
    return answer["result"]


def trade(ledger, quotes, books, now):
    """Marks the positions to `quotes` and closes what is due into `books`: {stock: {"bids": [...], "asks": [...]}}."""
    return _call(ledger,"_trade",lambda: python_trade(ledger,quotes,books,now),now,quotes=quotes,books=books)


def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS intraday(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")
    db.execute("CREATE TABLE IF NOT EXISTS intraday_trades(id INTEGER PRIMARY KEY, run TEXT NOT NULL, data TEXT NOT NULL)")


def _read(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='intraday'").fetchone():
        return None
    row = db.execute("SELECT data FROM intraday").fetchone()
    return json.loads(row[0]) if row else None


def _write(db, w):
    db.execute("INSERT OR REPLACE INTO intraday VALUES(1,?)",(json.dumps(w),))


def _needed(db):
    w = _read(db)
    if w is None:
        raise ValueError("There is no intraday book")
    return w


def _gain(lot):
    return SIDES[lot["side"]][0]*(lot["mark"]-lot["entry"])*lot["qty"]


def worth(w):
    return w["cash"]+sum(_gain(lot) for lot in w["held"].values())


def exposure(w):
    return sum(lot["qty"]*lot["mark"] for lot in w["held"].values())


def free(w):
    """What is left for margins. Gains that are not taken yet do not count, losses do."""
    return w["cash"]+min(0.0,sum(_gain(lot) for lot in w["held"].values()))-sum(lot["margin"] for lot in w["held"].values())


def due(w, lot, price, now):
    """Why this position should be closed at `price`, or ""."""
    sign = SIDES[lot["side"]][0]
    if lot["why"]:
        return lot["why"]
    if sign*(price-lot["stop"])<=0:
        return "stop"
    if sign*(price-lot["target"])>=0:
        return "target"
    if session(now)["square_off"] or lot["opened"][:10]!=now.date().isoformat():
        return "square_off"
    if now>=datetime.fromisoformat(lot["cover"]):
        return "time"
    return "stopped" if w["stopped"] else ""


def _roll(w, now):
    today = now.date().isoformat()
    if w["day"]!=today:
        w.update(day=today,opening=worth(w),entries=0)


def _take(levels, shares, sign, limit=None):
    """Buys from the asks (sign 1) or sells into the bids (sign -1), never beyond `limit`."""
    done,price = orderbook.walk([[sign*p,size] for p,size in levels],shares,None if limit is None else sign*limit)
    return done,sign*price if done else None


def python_wallet(ledger):
    with ledger.tx() as db:
        return _read(db)


def python_start(ledger, budget, shorts, now):
    most = CONFIG["risk"]["initial_nav"]
    if not 50_000<=budget<=most:
        raise ValueError(f"The book needs between Rs 50,000 and Rs {most:.0f}")
    with ledger.tx() as db:
        w = _read(db)
        if w and (not w["stopped"] or w["held"]):
            raise ValueError("The intraday book is already running")
        schema(db)
        _write(db,{"budget":float(budget),"cash":float(budget),"charges":0.0,"started":now.isoformat(),"stopped":False,"shorts":bool(shorts),
                   "guard":True,"peak":float(budget),"day":"","opening":float(budget),"entries":0,"held":{},"days":[]})
        ledger.event(db,now,"IntradayStart",detail={"budget":float(budget),"shorts":bool(shorts)})


def python_switch(ledger, name, on, now):
    with ledger.tx() as db:
        w = _needed(db)
        if name in ("shorts","guard","flip"):
            w[name] = bool(on)
        elif name=="resume":
            w["peak"] = worth(w)
        elif name=="stop":
            w["stopped"] = True
        else:
            raise ValueError("Unknown switch")
        _write(db,w)
        ledger.event(db,now,"IntradaySwitch",detail={"name":name,"on":bool(on)})


def python_close(ledger, symbol, now):
    with ledger.tx() as db:
        w = _needed(db)
        if symbol not in w["held"]:
            raise ValueError(f"{symbol} is not in the intraday book")
        w["held"][symbol]["why"] = "manual"
        _write(db,w)
        ledger.event(db,now,"IntradayClose",symbol)


def python_enter(ledger, order, market, decision, now):
    rules,floor = CONFIG["intraday"],CONFIG["risk"]["stop_floor"]
    symbol,side = order["symbol"],order["side"]
    sign,opens,closes = SIDES[side]
    with ledger.tx() as db:
        w = _needed(db)
        key = f"intraday:{symbol}:{order['bar']}"
        if db.execute("SELECT 1 FROM seen WHERE key=?",(key,)).fetchone():
            return "DUPLICATE"
        _roll(w,now)
        price,stop,target = (float(order[k]) for k in ("entry","stop","target"))
        held,value,state = w["held"],worth(w),session(now)
        past = [json.loads(r[0]) for r in db.execute("SELECT data FROM intraday_trades ORDER BY id DESC LIMIT 200")]
        last = next((t for t in past if t["symbol"]==symbol),None)
        age = lambda t: (now-datetime.fromisoformat(t["closed"])).total_seconds()
        control = db.execute("SELECT * FROM controls").fetchone()
        manual,sector = bool(order.get("inr")),market.get("sector")
        buys,gain,risk = sign>0,target-price,price-stop
        if order.get("flipped"):                           # the rules for purchases judge what the signal asked for
            buys,gain,risk = sign<0,stop-price,price-target
        veto = []

        def check(ok, reason):
            if not ok:
                veto.append(reason)
        check(control["running"] and not control["halted"] and control["mode"]=="PAPER" and not w["stopped"],"INACTIVE")
        check(state["mis_entry"],"SESSION")
        check(value>w["opening"]*(1-rules["loss_limit"]),"DAY_LOSS")
        check(value>w["peak"]*(1-rules["drawdown_limit"]),"DRAWDOWN")
        check(sign>0 or w["shorts"],"SHORTS_OFF")
        check(sign>0 or market.get("leverage"),"SHORT_NOT_ALLOWED")
        check(symbol not in held,"ALREADY_HELD")
        check(len(held)<rules["open_cap"],"OPEN_CAP")
        check(sector not in (None,"","General") and sum(lot["sector"]==sector for lot in held.values())<rules["sector_cap"],"SECTOR_CAP")
        check(w["entries"]<rules["daily_cap"],"DAILY_CAP")
        check(not last or last["net"]>=0 or age(last)>3600,"LOSS_COOLDOWN")
        check(not w["guard"] or sum(t["why"]=="stop" and age(t)<4*3600 for t in past)<3,"STOP_GUARD")
        check(not buys or manual or now.astimezone(IST).strftime("%H:%M")<rules["last_long"],"LATE_LONG")
        check(not buys or manual or gain>=rules["long_reward_risk"]*risk,"REWARD_RISK")
        if decision is None:
            return ",".join(veto)
        db.execute("INSERT INTO seen VALUES(?)",(key,))
        ledger.event(db,now,"IntradayDebate",symbol,decision)
        check(market.get("fresh") and not market.get("exclusions") and market.get("halted") is False,"MARKET_CONTROLS")
        check(0<market.get("lower",0)<=min(stop,target) and max(stop,target)<=market.get("upper",0)
              and sign*(price-stop)>0 and sign*(target-price)>0,"BAND_OR_BRACKET")
        check(sign*(price-stop)>=price*floor-1e-9,"STOP_FLOOR")
        check(decision.get("verdict")=="APPROVE" and decision.get("conviction",0)>=6,"DEBATE")
        check(not decision.get("meta_veto"),"META_LABEL_SKIP")
        check(not held or market.get("max_correlation") is not None and market["max_correlation"]<.85,"CORRELATION")
        qty = 0
        if not veto:
            lever = min(5.0,max(1.0,float(market.get("leverage") or 1)))
            money,room = free(w),value*rules["max_exposure"]-exposure(w)

            def sized(price):
                cap = min(value*rules["risk_fraction"]/(sign*(price-stop)),value*rules["position_cap"]/price,room/price,
                          market["adv"]*rules["participation"]/price,money*lever/price)
                if manual:
                    cap = min(cap,order["inr"]/price)
                return math.floor(max(0,cap)*min(1,max(0,market["multiplier"])))
            levels,limit = market["asks" if sign>0 else "bids"],price*(1+sign*orderbook.SLIP)
            wanted = sized(price)
            shown,average = _take(levels,wanted,sign,limit) if wanted else (0,None)
            check(shown or not wanted,"ORDER_BOOK")
            qty = min(shown,sized(average)) if shown else 0
            if qty:
                price = _take(levels,qty,sign)[1]
                fee = charges_inr("MIS",opens,price,qty)["total"]
                while qty and qty*price/lever+fee>money:
                    qty -= 1
                    fee = charges_inr("MIS",opens,price,qty)["total"] if qty else 0.0
            check(qty or veto,"MARGIN")
            if qty:
                check(sign*(target-price)*qty>=3*(fee+charges_inr("MIS",closes,target,qty)["total"]),"TARGET_BELOW_COSTS")
        ledger.event(db,now,"IntradayDecision",symbol,{"strategy":order["strategy"],"side":side,"vetoes":veto,"qty":qty if not veto else 0})
        if veto:
            _write(db,w)
            return ",".join(veto)
        w["cash"] -= fee
        w["charges"] += fee
        w["entries"] += 1
        held[symbol] = {"side":side,"qty":qty,"entry":price,"stop":stop,"target":target,"leverage":lever,"margin":qty*price/lever,"fee":fee,
                        "mark":price,"stamp":now.timestamp(),"sector":sector,"strategy":order["strategy"],"opened":now.isoformat(),
                        "cover":order["cover"],"why":""}
        _write(db,w)
        ledger.event(db,now,"IntradayFill",symbol,{"side":opens,"price":price,"qty":qty,"strategy":order["strategy"]})
        return "APPROVED"


def python_trade(ledger, quotes, books, now):
    moment,filled = now.timestamp(),0
    with ledger.tx() as db:
        w = _needed(db)
        control = db.execute("SELECT * FROM controls").fetchone()
        if not control["running"] or control["halted"] or control["mode"]!="PAPER" or session(now)["status"]!="Open":
            return 0
        _roll(w,now)
        for symbol,lot in list(w["held"].items()):
            q = quotes.get(symbol)
            if not q or not 0<=moment-q["stamp"]<=30 or q["stamp"]<lot["stamp"]:
                continue
            lot.update(mark=float(q["price"]),stamp=q["stamp"])
            why = due(w,lot,lot["mark"],now)
            if why!="target":                              # it stays due when the price comes back; a target is only a limit
                lot["why"] = why
            sign,_,closes = SIDES[lot["side"]]
            levels = books.get(symbol,{}).get("bids" if sign>0 else "asks")
            if not why or not levels:
                continue
            qty,price = _take(levels,lot["qty"],-sign,lot["target"] if why=="target" else None)
            if not qty:
                continue
            fee = charges_inr("MIS",closes,price,qty)["total"]
            paid,blocked = (lot[k]*qty/lot["qty"] for k in ("fee","margin"))
            gross = sign*(price-lot["entry"])*qty
            w["cash"] += gross-fee
            w["charges"] += fee
            done = {"symbol":symbol,"side":lot["side"],"strategy":lot["strategy"],"sector":lot["sector"],"qty":qty,"entry":lot["entry"],
                    "exit":price,"stop":lot["stop"],"target":lot["target"],"gross":gross,"charges":paid+fee,"net":gross-fee-paid,"why":why,
                    "opened":lot["opened"],
                    "closed":now.isoformat()}
            db.execute("INSERT INTO intraday_trades(run,data) VALUES(?,?)",(w["started"],json.dumps(done)))
            lot.update(qty=lot["qty"]-qty,fee=lot["fee"]-paid,margin=lot["margin"]-blocked)
            if not lot["qty"]:
                del w["held"][symbol]
            filled += 1
            ledger.event(db,now,"IntradayFill",symbol,{"side":closes,"price":price,"qty":qty,"why":why})
        value = worth(w)
        w["peak"] = max(w["peak"],value)
        if w["days"] and w["days"][-1][0]==w["day"]:
            w["days"][-1][1] = value
        else:
            w["days"].append([w["day"],value])
        _write(db,w)
        return filled


# ---------------------------------------------------------------------------------------------------------------------- page
def trades(ledger, run=None):
    with ledger.tx() as db:
        if _read(db) is None:
            return []
        return [json.loads(r[0]) for r in db.execute("SELECT data FROM intraday_trades WHERE ? IS NULL OR run=? ORDER BY id",(run,run))]


def view(ledger):
    from . import margins
    w,listed = wallet(ledger),margins.table()
    out = {"rules":CONFIG["intraday"],"margins":len(listed),"wallet":None}
    if w:
        value,done = worth(w),trades(ledger,w["started"])
        rules,groups = CONFIG["intraday"],{}
        for t in done:
            g = groups.setdefault((t["strategy"],t["side"]),{"strategy":t["strategy"],"side":t["side"],"trades":0,"won":0,"gross":0.0,"net":0.0})
            g["trades"] += 1
            g["won"] += t["net"]>0
            g["gross"] += t["gross"]
            g["net"] += t["net"]
        paused = ("day" if value<=w["opening"]*(1-rules["loss_limit"]) else "drawdown" if value<=w["peak"]*(1-rules["drawdown_limit"]) else None)
        out["wallet"] = {**{k:w[k] for k in ("budget","started","stopped","shorts","guard","entries","charges","days","opening")},"flip":bool(w.get("flip")),"worth":value,
                         "net":value-w["budget"],
                         "gross":sum(t["gross"] for t in done)+sum(_gain(lot) for lot in w["held"].values()),"free":free(w),"exposure":exposure(w),"paused":paused,"closed":done[-50:],
                         "by":sorted(groups.values(),key=lambda g:-g["trades"]),
                         "held":[{"symbol":s,**lot,"gross":_gain(lot),"net":_gain(lot)-lot["fee"]} for s,lot in w["held"].items()]}
    return out
