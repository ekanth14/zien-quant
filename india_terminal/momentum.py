"""A momentum portfolio in its own paper wallet: the 12 steadiest risers among the 200 most traded NSE stocks.

The ranking is Andreas Clenow's ("Stocks on the Move", 2015): the yearly slope of a straight line through the logs of the last 90
closes, times its R squared. Rules and parameters are those of pull request 6 by chethanchintu, taken over without tuning. What they
did on NSE prices, and how weak the evidence is, stands in docs/MOMENTUM.md.

  once a month   sell what left the top 24, buy the best ranked for the free places, at most 3 of one sector
  once a week    sell what closed below its 100-day average
  every day      sell what closed 25% below its purchase price

The careful version, the author's later rules, ranks by a blend (half the score above, a quarter each the rise over 6 and 12 months
without the last one, for their volatility), buys half as much of each stock and four a day at most, and pauses purchases after a loss.

Decisions use closed daily bars only; orders fill from the live order book during the next session. Nothing here touches the main
book, its risk limits or a broker account. Rust (rust/src/momentum.rs) does the work; the `python_...` functions are the reference
and the fallback.

An opening price below 0.70 or above 1.45 of the last close counts as a split or bonus: NSE's price bands allow no such move, except
in stocks with futures, where a crash of that size would be misread."""
from collections import Counter
from contextlib import closing
from datetime import date, datetime
import json
import math
from statistics import median
import time

from . import data, orderbook, rustcore, service, universe
from .market import CONFIG, IST, charges_inr, session

NIFTY = "NSE:NIFTY50-INDEX"
LOAD = 420                       # daily bars read for a ranking
YEAR = 250                       # sessions the slope is extended to
RESTORED = (.70,1.45)            # a price change outside these is a split, not a move
_CACHE = {"key":None,"at":0.0,"value":None}


# ------------------------------------------------------------------------------------------------------------------- ranking
def _day(t):
    return datetime.fromtimestamp(t,IST).date().isoformat()


def history(bars):
    """Closes on today's price basis, and turnover, by day."""
    closes,worth,factor = {},{},1.0
    for i in range(len(bars)-1,-1,-1):
        b = bars[i]
        closes[_day(b["t"])],worth[_day(b["t"])] = b["c"]*factor,b["c"]*b["v"]
        if i and not RESTORED[0]<=b["o"]/bars[i-1]["c"]<=RESTORED[1]:
            factor *= b["o"]/bars[i-1]["c"]
    return closes,worth


def steadiness(closes):
    """Clenow's score of a run of closes."""
    n = len(closes)
    x = [i-(n-1)/2 for i in range(n)]
    y = [math.log(c) for c in closes]
    level,wide = sum(y)/n,sum(a*a for a in x)
    y = [b-level for b in y]
    slope,rough = sum(a*b for a,b in zip(x,y))/wide,sum(b*b for b in y)
    return math.expm1(slope*YEAR)*(slope*slope*wide/rough) if rough>0 else 0.0


def rules_for(careful):
    rules = CONFIG["momentum"]
    return {**rules,**rules["careful"]} if careful else rules


BLEND = (274,21,(126,252))       # closes it needs, the latest sessions it leaves out, the two spans


def blend(ranked):
    """Ranks [(score, stock, its closes)] by 50 % the score, 25 % the 6-month and 25 % the 12-month rise for its volatility."""
    _,skip,spans = BLEND
    factors = [[r[0] for r in ranked]]+[[] for _ in spans]
    for _,_,closes in ranked:
        logs = [math.log(c) for c in closes[:-skip]]
        moves = [b-a for a,b in zip(logs,logs[1:])]
        mean = sum(moves)/len(moves)
        rough = max(.08,math.sqrt(sum((x-mean)*(x-mean) for x in moves)/(len(moves)-1))*math.sqrt(252))
        for factor,span in zip(factors[1:],spans):
            factor.append((logs[-1]-logs[-1-span])/rough)
    share = lambda x,all_: (sum(y<x for y in all_)+sum(y<=x for y in all_)+1)/(2*len(all_))
    scores = [.5*share(a,factors[0])+.25*share(b,factors[1])+.25*share(c,factors[2]) for a,b,c in zip(*factors)]
    return sorted(((score,r[1]) for score,r in zip(scores,ranked)),key=lambda x:(-x[0],x[1]))


def python_rank(held, now=None, careful=False):
    rules = rules_for(careful)
    members = universe.members()
    out = {"as_of":None,"nifty":None,"members":len(members),"liquid":0,"ranked":0,"coverage":0.0,"rows":[],"held":{}}
    path = data.RUNTIME / "candles.db"
    if not path.exists():
        return out
    with data.readonly(path) as db:
        index = {_day(b["t"]):b["c"] for b in data.candles(NIFTY,"1d",limit=LOAD,now=now,db=db)}
        known = {s:history(service.records(s,"1d",limit=LOAD,db=db,now=now)) for s in dict.fromkeys([*members,*held])}
    count = Counter(day for s in members for day in known[s][0])
    if not index or not count:
        return out
    # Some sessions reached the archive for a few stocks only. They would leave every other stock with a gap.
    usual = median(count[day] for day in index)
    days = [day for day in index if count[day]>=usual/2]
    coverage = min(1.0,*(count[day]/usual for day in list(index)[-5:])) if usual else 0.0
    last,sectors = days[-1],{r["symbol"]:r.get("sector") for r in data.instruments(data.RUNTIME) if r.get("series")=="EQ"}

    def window(symbol, n):
        closes = [known[symbol][0].get(day) for day in days[-n:]]
        return closes if len(closes)==n and None not in closes else None

    def below(symbol):
        closes = window(symbol,rules["trend"])
        return None if closes is None else not closes[-1]>sum(closes)/len(closes)

    liquid = []
    for symbol in members:
        closes,worth = known[symbol]
        month,half = ([worth[day] for day in days[-n:] if day in worth] for n in (20,126))
        if (sectors.get(symbol) not in (None,"","General") and closes.get(last,0)>=rules["min_price"]
                and sum(day in closes for day in days)>=rules["min_history"] and len(month)>=15 and len(half)>=60
                and median(month)>=rules["min_turnover"]):
            liquid.append((median(half),symbol))
    liquid = [s for _,s in sorted(liquid,key=lambda x:-x[0])[:rules["universe"]]]
    ranked = []
    for symbol in liquid:
        closes = window(symbol,rules["lookback"])
        if closes is None or below(symbol) is not False:
            continue
        if math.expm1(max(abs(math.log(b/a)) for a,b in zip(closes,closes[1:])))<rules["max_move"]:
            ranked.append((steadiness(closes),symbol))
    span = BLEND[0] if rules["ranking"]=="blend" else rules["lookback"]
    if rules["ranking"]=="blend":
        ranked = blend([(score,s,window(s,span)) for score,s in ranked if window(s,span)])
    ranked.sort(key=lambda x:-x[0])
    place = {s:i+1 for i,(_,s) in enumerate(ranked)}
    rows = [{"symbol":s,"rank":place[s],"score":score,"sector":sectors[s],"close":known[s][0][last]} for score,s in ranked[:rules["keep"]]]
    kept = {s:{"was":known[s][0].get(day),"close":known[s][0].get(last),"rank":place.get(s),"below":below(s),
               "gap":window(s,span) is None} for s,day in held.items()}
    return {**out,"as_of":last,"nifty":index[last],"liquid":len(liquid),"ranked":len(ranked),"coverage":coverage,"rows":rows,"held":kept}


def rank(held=None, now=None, careful=False):
    """Today's best ranked stocks. `held` maps stocks to the day of the close they were last valued at."""
    return rustcore.run("momentum",lambda: python_rank(held or {},now,careful),held=held or {},rules=rules_for(careful),
                        **({"now":now.timestamp()} if now else {}))


# -------------------------------------------------------------------------------------------------------------------- wallet
def schema(db):
    db.execute("CREATE TABLE IF NOT EXISTS momentum(id INTEGER PRIMARY KEY CHECK(id=1), data TEXT NOT NULL)")


def wallet(ledger):
    return ledger._core("momentum",lambda: python_wallet(ledger))


def start(ledger, budget, now, careful=False):
    return ledger._core("momentum_start",lambda: python_start(ledger,budget,now,careful),now,budget=budget,careful=careful)


def stop(ledger, now):
    """Sells everything during the next open session and ends the portfolio."""
    return ledger._core("momentum_stop",lambda: python_stop(ledger,now),now)


def plan(ledger, ranking, now):
    """Queues the orders that follow from the closes in `ranking`."""
    return ledger._core("momentum_plan",lambda: python_plan(ledger,ranking,now),now,ranking=ranking,rules=CONFIG["momentum"])


def trade(ledger, quotes, books, now):
    """Marks the holdings to `quotes` and fills queued orders from `books`: {stock: {"bids": [...], "asks": [...]}}."""
    return ledger._core("momentum_trade",lambda: python_trade(ledger,quotes,books,now),now,quotes=quotes,books=books,
                        rules=CONFIG["momentum"])


def _read(db):
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='momentum'").fetchone():
        return None
    row = db.execute("SELECT data FROM momentum").fetchone()
    return {"careful":False,**json.loads(row[0])} if row else None


def _write(db, w):
    db.execute("INSERT OR REPLACE INTO momentum VALUES(1,?)",(json.dumps(w),))


def _needed(db):
    w = _read(db)
    if w is None:
        raise ValueError("There is no momentum portfolio")
    return w


def _worth(w, price):
    return w["cash"]+sum(lot["qty"]*lot[price] for lot in w["lots"].values())


def _place(w):
    """What one holding may cost."""
    rules = rules_for(w["careful"])
    return _worth(w,"mark")*rules["invest"]/rules["holdings"]*rules["size"]


def paused(w):
    """Whether it lost too much today, or since its best close, to buy more."""
    rules,worth = rules_for(w["careful"]),_worth(w,"mark")
    closes = [w["budget"],*(d[1] for d in w["days"])]
    return worth<closes[-1]*(1-rules["day_loss"]) or worth<max(closes)*(1-rules["drawdown"])


def waiting(w):
    """The shares whose order book is needed now: sales first, and purchases once there is money for a whole place."""
    buys = [b["symbol"] for b in w["buys"]]
    return [*w["sells"],*(buys if not w["sells"] or w["cash"]>=_place(w) else [])]


def python_wallet(ledger):
    with ledger.tx() as db:
        return _read(db)


def python_start(ledger, budget, now, careful=False):
    if not 100_000<=budget<=CONFIG["risk"]["initial_nav"]:
        raise ValueError(f"The wallet needs between Rs 1,00,000 and Rs {CONFIG['risk']['initial_nav']:.0f}")
    with ledger.tx() as db:
        w = _read(db)
        if w and (not w["stopped"] or w["lots"]):
            raise ValueError("The momentum portfolio is already running")
        schema(db)
        _write(db,{"careful":careful,"budget":float(budget),"cash":float(budget),"started":now.isoformat(),"stopped":False,"planned":"","month":"",
                   "week":"","as_of":None,"lots":{},"sells":{},"buys":[],"fills":[],"closed":[],"days":[]})
        ledger.event(db,now,"MomentumStart",detail={"budget":float(budget),"careful":careful})


def python_stop(ledger, now):
    with ledger.tx() as db:
        w = _needed(db)
        w.update(stopped=True,buys=[],sells={**{s:"stopped" for s in w["lots"]},**w["sells"]})
        _write(db,w)
        ledger.event(db,now,"MomentumStop")


def python_plan(ledger, ranking, now):
    rules,today,week = CONFIG["momentum"],now.date().isoformat(),now.strftime("%G-W%V")
    as_of = ranking["as_of"]
    if as_of is None or not 0<(now.date()-date.fromisoformat(as_of)).days<=rules["stale_days"]:
        raise ValueError(f"Daily prices end on {as_of}: refresh them first")
    with ledger.tx() as db:
        w = _needed(db)
        if w["planned"]==today:
            return False
        if ranking.get("coverage",1.0)<rules_for(w["careful"])["min_coverage"]:
            raise ValueError("The daily prices of the last sessions are incomplete: refresh them first")
        review,checked = w["month"]!=today[:7],w["week"]!=week
        for symbol,lot in list(w["lots"].items()):
            h = ranking["held"].get(symbol) or {}
            was,close = h.get("was"),h.get("close")
            if was:
                change = was/lot["close"]
                if not RESTORED[0]<=change<=RESTORED[1]:                        # a split or bonus: more shares, each worth less
                    exact = lot["qty"]/change
                    whole = math.floor(exact+1e-6)
                    w["cash"] += (exact-whole)*was
                    lot.update(qty=whole,entry=lot["entry"]*change,mark=lot["mark"]*change,close=was)
                    if not whole:
                        del w["lots"][symbol]
                        w["sells"].pop(symbol,None)
                        continue
            if close is None:                                                  # no price that day: missing data never sells
                continue
            lot.update(close=close,day=as_of,mark=close)                        # so a long pause never looks like a split
            if close<=lot["entry"]*(1-rules["stop"]):
                why = "stop"
            elif checked and h["below"]:
                why = "trend"
            elif review and not h["gap"] and (h["rank"] is None or h["rank"]>rules["keep"]):
                why = "rank"
            else:
                continue
            w["sells"].setdefault(symbol,why)
        rows = {r["symbol"]:r for r in ranking["rows"]}
        if w["stopped"]:
            wanted = []
        elif review:
            staying = [lot["sector"] for s,lot in w["lots"].items() if s not in w["sells"]]
            wanted,count = [],Counter(staying)
            for r in ranking["rows"]:
                if len(staying)+len(wanted)>=rules["holdings"]:
                    break
                if r["symbol"] not in w["lots"] and count[r["sector"]]<rules["sector_cap"]:
                    wanted.append(r["symbol"])
                    count[r["sector"]] += 1
        else:
            wanted = [b["symbol"] for b in w["buys"] if b["symbol"] in rows]
        w["buys"] = [{"symbol":s,"sector":rows[s]["sector"],"close":rows[s]["close"],"day":as_of} for s in wanted]
        w.update(planned=today,month=today[:7],week=week,as_of=as_of)
        if not w["days"] or w["days"][-1][0]<as_of:
            w["days"].append([as_of,_worth(w,"close"),ranking["nifty"]])
        _write(db,w)
        ledger.event(db,now,"MomentumPlan",detail={"as_of":as_of,"review":review,"sells":w["sells"],"buys":wanted})
        return True


def python_trade(ledger, quotes, books, now):
    today,moment = now.date().isoformat(),now.timestamp()
    with ledger.tx() as db:
        w = _needed(db)
        control = db.execute("SELECT * FROM controls").fetchone()
        if not control["running"] or control["halted"] or control["mode"]!="PAPER" or session(now)["status"]!="Open":
            return 0
        filled,rules = 0,rules_for(w["careful"])
        usual = lambda price,before: RESTORED[0]<=price/before<=RESTORED[1]    # else a split the next plan accounts for
        for symbol,lot in w["lots"].items():
            q = quotes.get(symbol)
            if q and 0<=moment-q["stamp"]<=30 and usual(q["price"],lot["mark"]):
                lot["mark"] = float(q["price"])
        for symbol,why in list(w["sells"].items()):
            lot,bids = w["lots"][symbol],books.get(symbol,{}).get("bids")
            if not bids or not usual(bids[0][0],lot["mark"]):
                continue
            qty,price = orderbook.walk(bids,lot["qty"])
            if not qty:
                continue
            fee = charges_inr("CNC","SELL",price,qty,dp_due=lot["sold"]!=today)["total"]
            cost = lot["cost"]*qty/lot["qty"]
            net = price*qty-fee-cost
            w["cash"] += price*qty-fee
            w["fills"].append([moment,"SELL",symbol,price,qty,fee])
            w["closed"].append({"symbol":symbol,"qty":qty,"entry":lot["entry"],"exit":price,"net":net,"why":why,
                                "opened":lot["opened"],"closed":today})
            lot.update(qty=lot["qty"]-qty,cost=lot["cost"]-cost,sold=today)
            if not lot["qty"]:
                del w["lots"][symbol],w["sells"][symbol]
            filled += 1
            ledger.event(db,now,"MomentumFill",symbol,{"side":"SELL","price":price,"qty":qty,"why":why})
        midnight = datetime(now.year,now.month,now.day,tzinfo=IST).timestamp()
        for order in list(w["buys"]):
            if paused(w) or sum(f[1]=="BUY" and f[0]>=midnight for f in w["fills"])>=rules["buys_a_day"]:
                break
            if w["sells"] and w["cash"]<_place(w):                             # the sales pay for the purchases
                break
            symbol,book = order["symbol"],books.get(order["symbol"],{})
            asks,bids = book.get("asks"),book.get("bids")
            if not asks or not usual(asks[0][0],order["close"]):
                continue
            if rules["max_spread"]<1 and (not bids or (asks[0][0]-bids[0][0])/((asks[0][0]+bids[0][0])/2)>rules["max_spread"]):
                continue
            best = asks[0][0]
            amount = min(w["cash"],_place(w))
            wanted = math.floor(amount/best)
            if wanted<1:
                w["buys"].remove(order)                                        # one share costs more than a place
                continue
            qty,price = orderbook.walk(asks,wanted,best*(1+orderbook.SLIP))
            if qty*2<wanted:                                                   # too little on offer: try again later
                continue
            fee = charges_inr("CNC","BUY",price,qty)["total"]
            while qty and qty*price+fee>w["cash"]:
                qty -= 1
                fee = charges_inr("CNC","BUY",price,qty)["total"] if qty else 0.0
            w["buys"].remove(order)
            if not qty:
                continue
            w["cash"] -= qty*price+fee
            w["fills"].append([moment,"BUY",symbol,price,qty,fee])
            w["lots"][symbol] = {"qty":qty,"entry":price,"cost":qty*price+fee,"mark":price,"sector":order["sector"],
                                 "close":order["close"],"day":order["day"],"opened":today,"sold":""}
            filled += 1
            ledger.event(db,now,"MomentumFill",symbol,{"side":"BUY","price":price,"qty":qty})
        _write(db,w)
        return filled


# ---------------------------------------------------------------------------------------------------------------------- page
def view(ledger):
    """The portfolio and today's ranking for the Bots page. The ranking is kept for 30 minutes."""
    w = wallet(ledger)
    careful = bool(w and w["careful"])
    key = (str(data.RUNTIME),careful)
    if _CACHE["key"]!=key or time.time()-_CACHE["at"]>1800:
        _CACHE.update(key=key,at=time.time(),value=rank(careful=careful))
    found = _CACHE["value"]
    out = {"ranking":{k:found[k] for k in ("as_of","members","liquid","ranked","rows")},"rules":rules_for(careful),"careful":CONFIG["momentum"]["careful"],"wallet":None}
    if w:
        equity = _worth(w,"mark")
        first = w["days"][0] if w["days"] else None
        out["wallet"] = {**{k:w[k] for k in ("careful","budget","cash","started","stopped","as_of","sells","buys","days")},"equity":equity,"paused":paused(w),
                         "net":equity-w["budget"],"charges":sum(f[5] for f in w["fills"]),"closed":w["closed"][-50:],
                         "nifty":w["days"][-1][2]/first[2]-1 if first else None,
                         "lots":[{"symbol":s,**lot,"worth":lot["qty"]*lot["mark"],"net":lot["qty"]*lot["mark"]-lot["cost"]}
                                 for s,lot in w["lots"].items()]}
    return out
