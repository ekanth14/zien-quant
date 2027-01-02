"""Runs the intraday book (intraday.py) inside the paper fleet: what it watches, when it asks the AI, and its orders.

It has its turn after the main account in every poll, and none of its problems can hold the main account up. The choice of stocks to
sell short comes from pull request 6 by chethanchintu: while the market is weak, stocks that only the weak market keeps from being
bought, and at any time the stocks that did worst against their own sector this week."""
import asyncio
from datetime import datetime, timedelta
from statistics import median_high

from . import intraday, margins, moneyflow, scanner, service
from .market import CONFIG, IST, session

BAR = intraday.BAR


def watch_list(rows, chosen, shorts, listed, rules):
    """{stock: (its scanner row, the sides it may trade)}: the fleet's own choice, and stocks to sell short only."""
    out = {r["symbol"]:(r,("LONG","SHORT") if shorts and r["symbol"] in listed else ("LONG",)) for r in chosen}
    if not shorts:
        return out
    weeks = {}
    fit = []
    for r in rows:
        sector = moneyflow.risk_sector(r["symbol"],r.get("sector"))
        if sector and r.get("week") is not None:
            weeks.setdefault(sector,[]).append(r["week"])
            if not set(r["reasons"])-{"risk_off"} and r["symbol"] in listed and r["symbol"] not in out:
                fit.append((r,sector))
    held_back = [r for r,_ in fit if r["reasons"]]          # in the scanner's order, its best first
    against = [(r["week"]-median_high(weeks[s]),r["symbol"],r) for r,s in fit if len(weeks[s])>=3]
    weakest = [r for lag,_,r in sorted(against,key=lambda x:x[:2]) if lag<0 and r["week"]<0]
    for r in held_back[:rules["short_watch"]]:
        out[r["symbol"]] = (r,("SHORT",))
    for r in [r for r in weakest if r["symbol"] not in out][:rules["sector_watch"]]:
        out[r["symbol"]] = (r,("SHORT",))
    return out


def reprice(order, price):
    """(The order at the current price, whether that is still close to the debated one). Stop and target move with the price."""
    ratio,short = price/order["entry"],order["side"]=="SHORT"
    moved = {**order,"entry":price,"stop":intraday.grid(order["stop"]*ratio,short),"target":intraday.grid(order["target"]*ratio,short)}
    return moved,abs(ratio-1)<=CONFIG["scanner"]["max_move"]


class Desk:
    def __init__(self, fleet):
        self.fleet,self.ledger = fleet,fleet.ledger
        self.wallet = None
        self.watched,self.slot = {},None
        self.seen = {}                                     # stock -> the last bar it was judged by
        self.offers = {}                                   # stock -> an order that waits for the AI
        self.asked = (None,0)                              # quarter-hour, AI debates in it

    async def begin(self, now):
        """Reads the wallet and, every 75 minutes, chooses what to watch."""
        self.wallet = w = await asyncio.to_thread(intraday.wallet,self.ledger)
        if not w or w["stopped"] and not w["held"]:
            self.watched,self.offers = {},{}
            return
        slot = (now.date(),(now.hour*60+now.minute-560)//75,w["started"],w["shorts"],tuple(r["symbol"] for r in self.fleet.selected))
        if not w["stopped"] and slot!=self.slot and session(now)["mis_entry"] and now.strftime("%H:%M")>="09:30":
            scan = await asyncio.to_thread(service.scan)
            self.watched = watch_list(scan["rows"],self.fleet.selected,w["shorts"],margins.table(now.timestamp()),CONFIG["intraday"])
            self.slot = slot

    def symbols(self):
        """The stocks whose prices it needs."""
        return [*(self.wallet or {}).get("held",{}),*self.watched]

    async def trade(self, quotes):
        """Marks the positions and closes those that are due."""
        if not self.wallet or not self.wallet["held"]:
            return
        now,prices,books = self.fleet.clock(),{},{}
        for symbol,lot in self.wallet["held"].items():
            quote = quotes.get(f"NSE:{symbol}-EQ")
            if not quote:
                continue
            prices[symbol] = quote
            if intraday.due(self.wallet,lot,quote["price"],now):
                try:
                    books[symbol] = await self.fleet.book(f"NSE:{symbol}-EQ",0)
                except ValueError:                         # one-sided at a circuit limit: marked now, tried again at the next poll
                    continue
        books = {s:{"bids":b.get("bids"),"asks":b.get("asks")} for s,b in books.items()}
        await asyncio.to_thread(intraday.trade,self.ledger,prices,books,self.fleet.clock())
        self.wallet = await asyncio.to_thread(intraday.wallet,self.ledger)

    async def look(self):
        """Judges every watched stock once its 15-minute bar has closed. What a rule suggests and no limit refuses waits for the AI."""
        now = self.fleet.clock()
        if not self.wallet or self.wallet["stopped"] or not session(now)["mis_entry"] or service.read("entries.json",{}).get("paused"):
            self.offers = {}
            return
        listed = margins.table(now.timestamp())
        for symbol,(row,sides) in self.watched.items():
            bars = await self.fleet.closed_bars(symbol,self.seen.get(symbol))
            if not bars:
                continue
            self.seen[symbol] = bars[-1]["t"]
            self.offers.pop(symbol,None)
            depth = await self.fleet.book(f"NSE:{symbol}-EQ",0)
            midnight = now.astimezone(IST).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
            daily = [b for b in await asyncio.to_thread(service.records,symbol,"1d",80) if b["t"]<midnight]
            events = service.read("corporate_actions.json",{}).get(symbol,{}).get("events",[])
            ex_date = any(e["date"]==now.date().isoformat() for e in events)
            flip = bool(self.wallet.get("flip"))
            found = intraday.orders(bars,daily,depth["bid"],depth["ask"],depth.get("imbalance") or 0,ex_date,now,flip)
            if flip:                                       # the watch list chose the side that the signal has to have
                sides = tuple(intraday.OTHER[s] for s in sides)
            facts = {"sector":moneyflow.risk_sector(symbol,row.get("sector")),"leverage":listed.get(symbol)}
            refused = {}
            for order in sorted((o for o in found if o["side"] in sides),key=lambda o:-o["confidence"]):
                order = {**order,"symbol":symbol,"bar":bars[-1]["t"],"cover":until(order["cover"],now)}
                vetoes = await asyncio.to_thread(intraday.enter,self.ledger,order,facts,None,now)
                if not vetoes:
                    self.offers[symbol] = (order,row,bars)
                    break
                refused[order["strategy"]+" "+order["side"].lower()] = vetoes
            if refused and symbol not in self.offers:
                with self.ledger.tx() as db:
                    self.ledger.event(db,now,"IntradaySkipped",symbol,refused)

    async def decide(self):
        """Puts the best waiting order to the AI, one in a poll and a few in a quarter-hour, and then to the book."""
        now = self.fleet.clock()
        quarter = int(now.timestamp()//BAR)
        if self.asked[0]!=quarter:
            self.asked = (quarter,0)
        self.offers = {s:o for s,o in self.offers.items() if o[0]["bar"]//BAR==quarter-1}
        if not self.offers or self.asked[1]>=CONFIG["intraday"]["debates"]:
            return
        symbol = max(self.offers,key=lambda s:self.offers[s][0]["confidence"])
        order,row,bars = self.offers.pop(symbol)
        facts = {"sector":moneyflow.risk_sector(symbol,row.get("sector")),"leverage":margins.table(now.timestamp()).get(symbol)}
        if await asyncio.to_thread(intraday.enter,self.ledger,order,facts,None,now):
            return                                         # another purchase has used the room up meanwhile
        self.asked = (quarter,self.asked[1]+1)
        flow = await asyncio.to_thread(scanner.flow,bars)
        case = {**{k:order[k] for k in ("symbol","side","entry","stop","target","strategy","confidence")},"product":"MIS",
                "expires":order["cover"],"tier":row.get("tier"),"features":flow}
        decision = await self.fleet.deliberate(case)
        await self.enter(order,row,decision,flow["multiplier"])

    async def enter(self, order, row, decision, multiplier):
        symbol,short = order["symbol"],order["side"]=="SHORT"
        self.wallet = await asyncio.to_thread(intraday.wallet,self.ledger)
        market,now = await self.fleet.market(symbol,row,[*self.wallet["held"]],multiplier)
        order,near = reprice(order,market["bid" if short else "ask"])
        reasons = [r for r in market["exclusions"] if not (short and r=="risk_off")]
        market.update(exclusions=reasons if near or order.get("inr") else [*reasons,"RECHECK_MARKET"],
                      leverage=margins.table(now.timestamp()).get(symbol))
        result = await asyncio.to_thread(intraday.enter,self.ledger,order,market,decision,now)
        self.wallet = await asyncio.to_thread(intraday.wallet,self.ledger)
        return result

    async def manual(self, cmd, row, policy):
        """An order from the Live page. It skips the AI, but no limit. `policy`: reasons that are the operator's call."""
        p,now = cmd["payload"],self.fleet.clock()
        self.wallet = await asyncio.to_thread(intraday.wallet,self.ledger)
        if not self.wallet or self.wallet["stopped"]:
            return "Start the intraday book on the Bots page first"
        sign = -1 if p["side"]=="SHORT" else 1
        depth = await self.fleet.book(f"NSE:{p['symbol']}-EQ",0)
        price = depth["bid" if sign<0 else "ask"]
        order = {"symbol":p["symbol"],"side":p["side"],"entry":price,"stop":intraday.grid(price*(1-sign*p["stop_pct"]),sign<0),
                 "target":intraday.grid(price*(1+sign*p["target_pct"]),sign<0),"strategy":"manual","bar":f"manual-{cmd['id']}",
                 "cover":until(None,now),"inr":float(p["inr"])}
        decision = {"verdict":"APPROVE","conviction":10,"manual":True,"actor":cmd["actor"]}
        row = {**row,"reasons":[r for r in row["reasons"] if r not in policy]}
        result = await self.enter(order,row,decision,1.0)
        if result!="APPROVED":
            return "The book's limits refused the order: "+result
        lot = self.wallet["held"][p["symbol"]]
        return f"{'Sold short' if sign<0 else 'Bought'} {lot['qty']} {p['symbol']} @ {lot['entry']:.2f} (intraday book, paper)"


def until(clock, now):
    """Today at `clock`; without one, when intraday positions have to be flat."""
    hour,minute = map(int,(clock or CONFIG["calendar"]["mis_flat"]).split(":"))
    return now.replace(hour=hour,minute=minute,second=0,microsecond=0).isoformat()
