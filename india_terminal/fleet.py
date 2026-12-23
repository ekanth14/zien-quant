"""Local event-driven paper fleet. No component implements live order submission."""
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
import os
import time
from uuid import uuid4
from . import controls as observations
from . import india_rules, indicators, lab, models, momentum, paperbots, radar, rustcore, scanner, service
from .ledger import Ledger
from .market import CONFIG, IST, session

@dataclass(frozen=True)
class Event:
    kind: str
    symbol: str
    values: dict
    timestamp: datetime = field(default_factory=lambda:datetime.now(IST))
    event_id: str = field(default_factory=lambda:uuid4().hex)


class Bus:
    def __init__(self):
        self.handlers = defaultdict(list)
        self.health = {}

    def on(self,kind,bot,handler):
        self.handlers[kind].append((bot,handler))
        self.health.setdefault(bot,{"state":"waiting","last":None})

    async def send(self,event):
        for name,fn in self.handlers[event.kind]:
            await fn(event)
            self.health[name] = {"state":"ok","last":time.time()}


class Fleet:
    def __init__(self, ledger, broker, judge=models.assess, clock=lambda:datetime.now(IST)):
        self.ledger,self.broker,self.judge,self.clock = ledger,broker,judge,clock
        self.bus = Bus()
        self.processed = {}
        self.selected = []
        self.last_scan = None
        self.daily_checked = {}                         # symbol -> session date its daily promotions were checked
        self.last_poll = 0.                             # FYERS data budget: see poll()
        self.history_asked = {}                         # symbol -> (bar asked for, tries, when) for 15-minute history
        self.depths = {}                                # ticker -> (read at, order book)
        self.unsold = set()                             # positions that are due to be sold but have no buyers
        self.ranked_at = 0.                             # the momentum portfolio's last ranking
        self.offered = {}                               # momentum order -> when its order book was last read
        self.noted = set()                              # what went wrong with the momentum portfolio today
        self.radar = None                               # run() switches it on: it saves what it sees
        for kind,name,fn in (
            ("MarketUpdate","AnalystBot",self.analyst),("MarketUpdate","QuantBot",self.quant),
            ("MarketUpdate","LabSignalBot",self.promoted),("Signal","StrategyBot",self.intent),
            ("TradeIntent","DebateBot",self.debate),("DebateResult","RiskBot",self.risk),
            ("DecisionAudit","JournalBot",self.journal),("Bar","ExecutionBot",self.mark),
            ("Poll","DataBot",self.poll),("Rotation","ScannerBot",self.rotate),
            ("Heartbeat","SupervisorBot",self.heartbeat)):
            self.bus.on(kind,name,fn)

    async def journal(self,e):
        with self.ledger.tx() as db:
            self.ledger.event(db,self.clock(),e.kind,e.symbol,e.values)

    async def heartbeat(self,e):
        service.write("fleet.json",{"pid":os.getpid(),"stamp":time.time(),"agents":self.bus.health,
                                   "symbols":[r["symbol"] for r in self.selected]})

    async def rotate(self,e):
        now = self.clock()
        minute = now.hour*60+now.minute
        if not 560<=minute<=870 or self.ledger.positions():
            return
        slot = (now.date(),(minute-560)//75)
        if slot == self.last_scan:
            return
        # The startup check refreshes exchange controls minutes before launch; under the shared FYERS budget a sweep
        # takes minutes, so the first rotation reuses a snapshot of this session that is under 15 minutes old.
        if not controls_fresh(now,900):
            await asyncio.to_thread(observations.refresh,self.broker,now)
        scan = await asyncio.to_thread(service.scan)
        watch = service.read("watchlist.json",{})
        eligible = [r for r in scan["rows"] if not r["reasons"]]
        pinned = [r for r in scan["rows"] if r["symbol"] in watch.get("pinned",[])]   # risk still vetoes ineligible ones
        picks = max(0,min(20,int(watch.get("picks",5))))
        self.selected = list({r["symbol"]:r for r in eligible[:picks]+pinned}.values())
        self.last_scan = slot
        next_slot = 560+75*(slot[1]+1)
        next_scan = now.replace(hour=next_slot//60,minute=next_slot%60,second=0,microsecond=0) if next_slot<=870 else None
        service.write("rotation.json",{"stamp":now.timestamp(),"picks":len(self.selected),
                                      "next":next_scan.timestamp() if next_scan else None})
        with (service.STATE/"scanner_tiers.jsonl").open("a",encoding="utf8") as out:
            import json
            out.write(json.dumps({"time":now.isoformat(),"picks":[[r["symbol"],r["tier"]] for r in self.selected]})+"\n")

    # FYERS Standard allows 50 data calls a minute and 5,000 a day, shared by every process (fyers_budget.py). A poll
    # therefore makes one batched quote call; depth and 15-minute history are read only when a decision needs them.
    POLL_EVERY = 10          # seconds between polls
    DEPTH_EVERY = 300        # an open position's circuit limits rarely move: re-read its book every 5 minutes
    HISTORY_RETRY = 30       # a 15-minute bar not yet published by FYERS is asked for again after 30 s

    async def poll(self,e):
        now = self.clock()
        if session(now)["status"]!="Open" or now.timestamp()-self.last_poll<self.POLL_EVERY:
            return
        self.last_poll = now.timestamp()
        bots = paperbots.snapshot(self.ledger)
        open_positions = self.ledger.positions()
        symbols = {r["symbol"]:r for r in self.selected}
        for p in open_positions:
            symbols.setdefault(p["symbol"],p)
        portfolio = await asyncio.to_thread(self.momentum_plan,now)
        listed = [b["symbol"] for b in bots]+list(symbols)
        if portfolio:
            listed += [*portfolio["lots"],*(b["symbol"] for b in portfolio["buys"])]
        tickers = list(dict.fromkeys("NSE:"+s+"-EQ" for s in listed))
        quotes = {}
        batch = int(getattr(self.broker,"quote_batch",50) or 50)   # FYERS: 50 symbols a quote call; Dhan: 1,000
        for i in range(0,len(tickers),batch):
            quotes.update(await asyncio.to_thread(self.broker.quotes,tickers[i:i+batch]))
        for bot in bots:
            quote = quotes.get("NSE:"+bot["symbol"]+"-EQ")
            if quote:
                paperbots.advance(self.ledger,bot["id"],quote["price"],quote["stamp"],self.clock())
        if portfolio and (portfolio["lots"] or portfolio["buys"]):
            await self.momentum_trade(portfolio,quotes)
        held = {p["symbol"]:p for p in open_positions}
        chosen = {r["symbol"] for r in self.selected}
        for symbol,row in symbols.items():
            ticker = "NSE:"+symbol+"-EQ"
            quote = quotes.get(ticker)
            if not quote or not 0<=self.clock().timestamp()-quote["stamp"]<=30:
                continue
            if symbol in held:
                due = exit_due(held[symbol],quote["price"],self.clock())
                depth = await (self.buyers(symbol,ticker) if due else self.book(ticker,self.DEPTH_EVERY))
                # Quotes only: never use a pre-entry candle's high/low for a paper exit.
                await self.bus.send(Event("Bar",symbol,{"bar":dict(t=quote["stamp"],**dict.fromkeys("ohlc",quote["price"])),
                                                        "lower":depth["lower"],"upper":depth["upper"],
                                                        "bids":depth.get("bids") if due else None}))
            if symbol not in chosen or self.ledger.controls()["halted"]:
                continue
            # A new closed 15-minute bar exists only once its quarter hour has passed: ask FYERS for history then.
            # At most three tries per bar, 30 s apart, if FYERS has not published it yet.
            latest = int(self.clock().timestamp()//900*900)-900
            asked_for,tries,asked_at = self.history_asked.get(symbol,(None,0,0.))
            if self.processed.get(symbol)==latest or (asked_for==latest and
                    (tries>=3 or self.clock().timestamp()-asked_at<self.HISTORY_RETRY)):
                continue
            self.history_asked[symbol] = (latest,tries+1 if asked_for==latest else 1,self.clock().timestamp())
            bars = await asyncio.to_thread(self.broker.history,symbol,15,12)
            if not bars or not 0<=self.clock().timestamp()-bars[-1]["t"]-900<900 or self.processed.get(symbol)==bars[-1]["t"]:
                continue
            self.processed[symbol] = bars[-1]["t"]
            depth = await self.book(ticker,0)
            await self.bus.send(Event("MarketUpdate",symbol,{"row":row,"bars":bars,"quote":quote,"depth":depth}))
        if portfolio and (portfolio["lots"] or portfolio["buys"]):          # after the main book, which must not wait for it
            await self.momentum_trade(portfolio,quotes)
        if self.radar and self.radar.due(self.clock()):
            await asyncio.to_thread(self.radar.step,self.broker,self.clock())

    async def book(self,ticker,max_age):
        """The order book for `ticker`, re-read from the broker when the cached one is older than `max_age` seconds."""
        stamp,depth = self.depths.get(ticker,(None,None))
        if depth is None or self.clock().timestamp()-stamp>max_age:
            depth = await asyncio.to_thread(self.broker.depth,ticker)
            self.depths[ticker] = (self.clock().timestamp(),depth)
        return depth

    async def buyers(self,symbol,ticker):
        """The current order book for a sale. Without one (at the lower circuit limit nobody is buying) the position is still
        marked to its price, so the loss breaker sees it, and the next poll tries again."""
        try:
            depth = await self.book(ticker,0)
        except Exception as exc:                           # as in run(): whatever a broker raises, the other positions go on
            if symbol not in self.unsold:
                self.unsold.add(symbol)
                with self.ledger.tx() as db:
                    self.ledger.event(db,self.clock(),"SystemAlert",symbol,{"reason":"no buyers for a sale","detail":str(exc)[:160]})
            limits = self.depths.get(ticker,(0,{"lower":0.,"upper":1e12}))[1]
            return {"lower":limits["lower"],"upper":limits["upper"],"bids":[]}
        self.unsold.discard(symbol)
        return depth

    async def mark(self,e):
        self.ledger.quote(e.symbol,e.values["bar"],self.clock(),lower=e.values["lower"],upper=e.values["upper"],
                          bids=e.values.get("bids"))

    RANK_AGAIN = 1800        # seconds until a ranking is tried again when the daily prices were too old
    BOOKS_A_POLL = 3         # momentum orders whose book is read in one poll; each at most every DEPTH_EVERY

    def momentum_failed(self,step,exc):
        """Whatever goes wrong with the momentum portfolio, the main book goes on. Each problem is written down once a day."""
        now = self.clock()
        problem = (now.date(),step,str(exc)[:160])
        if problem not in self.noted:
            self.noted.add(problem)
            with self.ledger.tx() as db:
                self.ledger.event(db,now,"SystemAlert",detail={"reason":"momentum "+step,"detail":problem[2] or type(exc).__name__})

    def momentum_plan(self,now):
        """The momentum wallet, with today's orders planned. None without a portfolio."""
        try:
            wallet = momentum.wallet(self.ledger)
            if not wallet or wallet["stopped"] and not wallet["lots"]:
                return None
            if wallet["planned"]!=now.date().isoformat() and now.timestamp()-self.ranked_at>=self.RANK_AGAIN:
                self.ranked_at = now.timestamp()
                try:
                    momentum.plan(self.ledger,momentum.rank({s:lot["day"] for s,lot in wallet["lots"].items()}),now)
                except Exception as exc:
                    self.momentum_failed("plan",exc)
                wallet = momentum.wallet(self.ledger)
            return wallet
        except Exception as exc:
            self.momentum_failed("wallet",exc)
            return None

    async def momentum_trade(self,wallet,quotes):
        try:
            await self.momentum_orders(wallet,quotes)
        except Exception as exc:
            self.momentum_failed("orders",exc)

    async def momentum_orders(self,wallet,quotes):
        now = self.clock().timestamp()
        books = {}
        for symbol in [s for s in momentum.waiting(wallet) if now-self.offered.get(s,0)>=self.DEPTH_EVERY][:self.BOOKS_A_POLL]:
            self.offered[symbol] = now
            try:
                books[symbol] = await self.book("NSE:"+symbol+"-EQ",0)
            except ValueError:                             # one-sided at a circuit limit: try again later
                continue
        prices = {s:quotes["NSE:"+s+"-EQ"] for s in wallet["lots"] if "NSE:"+s+"-EQ" in quotes}
        books = {s:{"bids":b.get("bids"),"asks":b.get("asks")} for s,b in books.items()}
        await asyncio.to_thread(momentum.trade,self.ledger,prices,books,self.clock())

    async def signal(self,e,strategy,confidence):
        await self.bus.send(Event("Signal",e.symbol,{**e.values,"strategy":strategy,"confidence":confidence}))

    async def price_signal(self,e,rule,python):
        bars,imbalance = e.values["bars"],e.values["depth"].get("imbalance") or 0
        confidence = rustcore.run("fleet_signal",lambda: python(bars,imbalance),rule=rule,bars=bars,imbalance=imbalance)
        if confidence:
            await self.signal(e,rule,confidence)

    async def analyst(self,e):
        await self.price_signal(e,"EMA 9/21",trend)

    async def quant(self,e):
        await self.price_signal(e,"Volatility breakout",breakout)

    async def promoted(self,e):
        promotions = service.read("promoted_strategies.json",{})
        # Daily promotions (CNC): judged once per session on the last closed daily bar and entered today, the Lab's
        # next-open convention; brackets come from daily volatility, as in the Lab.
        today = self.clock().date().isoformat()
        daily_promo = promotions.get(f"{e.symbol}.1d.CNC",{})
        if (daily_promo.get("version")==lab.PROMOTION_VERSION and daily_promo.get("strategies")
                and self.daily_checked.get(e.symbol)!=today):
            self.daily_checked[e.symbol] = today
            daily = await asyncio.to_thread(service.records,e.symbol,"1d")
            if daily:
                ctx = await asyncio.to_thread(india_rules.context,e.symbol)
                positions,_ = await asyncio.to_thread(lab.signals,daily,"1d",ctx)
                for name in daily_promo["strategies"]:
                    if name in positions and list(positions[name][1][-2:])==[0,1]:
                        await self.bus.send(Event("Signal",e.symbol,{**e.values,"strategy":name,"confidence":.7,
                                                                     "product":"CNC","bracket_bars":daily}))
                        return
        product = "CNC" if e.values["row"]["tier"]=="TREND" else "MIS"
        key = f"{e.symbol}.15m.{product}"
        promotion = promotions.get(key,{})
        if promotion.get("version")!=lab.PROMOTION_VERSION:
            return
        enabled = promotion.get("strategies",[])
        if not enabled:
            return
        positions,_ = lab.signals(e.values["bars"],"15m")
        for name in enabled:
            if name in positions and list(positions[name][1][-2:])==[0,1]:
                await self.signal(e,name,.7)
                return

    async def intent(self,e):
        with self.ledger.tx() as db:
            self.ledger.event(db,self.clock(),"Signal",e.symbol,{"strategy":e.values["strategy"]})
            if service.read("entries.json",{}).get("paused"):
                self.ledger.event(db,self.clock(),"EntryPaused",e.symbol,{"strategy":e.values["strategy"]})
                return
            key = f"{e.symbol}:{e.values['bars'][-1]['t']}"
            if db.execute("SELECT 1 FROM seen WHERE key=?",(key,)).fetchone():
                return
        bars,row = e.values["bars"],e.values["row"]
        product = e.values.get("product") or ("CNC" if row["tier"]=="TREND" else "MIS")
        price = e.values["depth"]["ask"]
        plan = bracket_plan(product,price,bars,e.values.get("bracket_bars"),self.clock())
        intent = dict(symbol=e.symbol,entry=price,stop=plan["stop"],target=plan["target"],
                      product=product,expires=plan["expires"],tier=row["tier"],strategy=e.values["strategy"],
                      confidence=e.values["confidence"],features=plan["features"],bar_time=bars[-1]["t"])
        await self.bus.send(Event("TradeIntent",e.symbol,{**e.values,"proposal":intent}))

    async def debate(self,e):
        with self.ledger.tx() as db:
            self.ledger.event(db,self.clock(),e.kind,e.symbol,e.values["proposal"])
        decision = await asyncio.to_thread(self.judge,e.values["proposal"])
        await self.bus.send(Event("DebateResult",e.symbol,{**e.values,"decision":decision}))

    async def risk(self,e):
        p,row = e.values["proposal"],e.values["row"]
        ticker = "NSE:"+e.symbol+"-EQ"
        depth = await asyncio.to_thread(self.broker.depth,ticker)
        quote = (await asyncio.to_thread(self.broker.quotes,[ticker])).get(ticker,{})
        now = self.clock()
        snap = service.read("controls.json",{})
        controls = snap.get("symbols",{}).get(e.symbol,{})
        fresh = 0<=now.timestamp()-quote.get("stamp",0)<=30 and snap.get("session_date")==now.date().isoformat()
        valid_price = depth["ask"]==p["entry"] and depth["spread"]<=CONFIG["scanner"]["max_spread"] and depth["depth"]>=CONFIG["scanner"]["min_depth"]
        reasons = list(row["reasons"])
        if not valid_price or controls.get("surveillance") is not False or controls.get("circuit_locked") is not False:
            reasons.append("RECHECK_MARKET")
        held = [x["symbol"] for x in self.ledger.positions()]
        market = {**depth,"fresh":fresh,"exclusions":reasons,"halted":await asyncio.to_thread(self.broker.halted),"sector":row["sector"],
                  "max_correlation":observations.max_correlation(e.symbol,held),
                  "multiplier":p["features"]["multiplier"]*vix_multiplier(snap.get("regime",{}).get("vix")),"adv":math.exp(row["log_turnover"])}
        result = await asyncio.to_thread(self.ledger.entry,p,e.values["decision"],market,now)
        await self.bus.send(Event("DecisionAudit",e.symbol,{"decision":result}))


def exit_due(p,price,now):
    """Whether the ledger may sell at this price, so that a current order book is worth a data call."""
    return (not p["stop"]<price<p["target"] or p["product"]=="MIS" and session(now)["square_off"]
            or now>=datetime.fromisoformat(p["expires"]))


def trend(bars,_imbalance):
    """Confidence that the EMA 9 leads the EMA 21 with the price above it, or None."""
    close = [b["c"] for b in bars]
    if len(close)<22:
        return None
    a,b = indicators.ema(close,9),indicators.ema(close,21)
    if a[-1]>b[-1] and close[-1]>=a[-1]:
        return .75 if a[-2]<=b[-2] else .65


def breakout(bars,imbalance):
    """Confidence in a close above the last 20 highs after ten quiet bars, with more buyers than sellers; or None."""
    if len(bars)<50:
        return None
    def gk(b):
        return max(0,.5*math.log(b["h"]/b["l"])**2-(2*math.log(2)-1)*math.log(b["c"]/b["o"])**2)
    previous = [gk(b) for b in bars[-50:-1]]
    if sum(previous)>0 and sum(previous[-10:])/10 < .7**2*sum(previous)/len(previous) and bars[-1]["c"]>max(b["h"] for b in bars[-21:-1]) and imbalance>0:
        return .8


def bracket_plan(product,price,bars,sized,now):
    """Stop, target, expiry and flow risk of a proposal. Daily strategies bring daily bars (`sized`) for the bracket, as in
    the Lab."""
    return rustcore.run("proposal",lambda: python_bracket_plan(product,price,bars,sized,now),product=product,price=price,
                        bars=bars,sized=sized or None,at=now.isoformat(),stop_floor=CONFIG["risk"]["stop_floor"])


def python_bracket_plan(product,price,bars,sized,now):
    sized = sized or bars
    stop,target = lab.brackets(sized[-1]["c"],indicators.atr(sized)[-1],product)
    expiry = now
    if product=="CNC":
        days = 0
        while days<5 and (expiry-now).days<30:
            expiry += timedelta(days=1)
            days += int(bool(session(expiry)["open"]))
    else:
        hour,minute = map(int,CONFIG["calendar"]["mis_flat"].split(":"))
        expiry = now.replace(hour=hour,minute=minute,second=0,microsecond=0)
    return {"stop":price*(1-stop),"target":price*(1+target),"expires":expiry.isoformat(),"features":scanner.flow(bars)}


def vix_multiplier(vix):
    """India VIX regime sizing, risk only: 1.0 up to 20, 0.75 to 25, 0.5 to 30, 0.25 above. The ledger caps the
    combined multiplier at 1, so this can only shrink a position, never add one. Unknown VIX leaves it at 1."""
    if vix is None:
        return 1.0
    for limit,mult in CONFIG["risk"].get("vix_sizing",[[20,1.0],[25,.75],[30,.5]]):
        if vix<=limit:
            return mult
    return .25


# Exchange controls a manual order must still pass; scanner policy reasons (regime, history) are the operator's call.
MANUAL_POLICY_REASONS = {"risk_off","regime_unavailable","insufficient_history"}


async def operator_commands(fleet):
    """Run dashboard commands (manual buy / close) through the paper ledger's own checks."""
    from .commands import CommandQueue
    queue = CommandQueue()
    for cmd in await asyncio.to_thread(queue.pending):
        if not queue.claim(cmd["id"]):
            continue                                       # already taken: never execute twice
        try:
            result = await (manual_buy if cmd["kind"]=="MANUAL_BUY" else manual_close)(fleet,cmd)
            queue.mark(cmd["id"],"DONE" if result.startswith(("Bought","Closed")) else "FAILED",result)
        except (ValueError,KeyError,TypeError,OSError) as exc:
            queue.mark(cmd["id"],"FAILED",str(exc)[:200])
        with fleet.ledger.tx() as db:
            fleet.ledger.event(db,fleet.clock(),"OperatorCommand",cmd["payload"].get("symbol",""),
                               {"id":cmd["id"],"kind":cmd["kind"],"actor":cmd["actor"],"status":queue.get(cmd["id"])["status"]})


async def manual_buy(fleet,cmd):
    p, now = cmd["payload"], fleet.clock()
    symbol = p["symbol"]
    ticker = "NSE:"+symbol+"-EQ"
    quote = (await asyncio.to_thread(fleet.broker.quotes,[ticker])).get(ticker)
    if not quote or not 0<=now.timestamp()-quote["stamp"]<=30:
        return "No fresh broker quote (needs the session open and a real-time provider)"
    depth = await asyncio.to_thread(fleet.broker.depth,ticker)
    scan = service.scan_cached() or await asyncio.to_thread(service.scan)
    row = next((r for r in scan["rows"] if r["symbol"]==symbol),None)
    if row is None:
        return f"{symbol} is not in the scanner universe"
    price = depth["ask"]
    product = p.get("product","CNC")
    if product=="MIS":
        hour,minute = map(int,CONFIG["calendar"]["mis_flat"].split(":"))
        expiry = now.replace(hour=hour,minute=minute,second=0,microsecond=0)
    else:
        expiry = now+timedelta(days=365)                   # manual delivery trades have no time stop
    proposal = dict(symbol=symbol,entry=price,stop=price*(1-p["stop_pct"]),target=price*(1+p["target_pct"]),product=product,
                    expires=expiry.isoformat(),tier=row.get("tier") or "MANUAL",strategy="manual",confidence=1.0,
                    features={"multiplier":1.0},bar_time=f"manual-{cmd['id']}",manual_inr=float(p["inr"]))
    snap = service.read("controls.json",{})
    controls = snap.get("symbols",{}).get(symbol,{})
    reasons = [r for r in row["reasons"] if r not in MANUAL_POLICY_REASONS]
    if controls.get("surveillance") is not False or controls.get("circuit_locked") is not False:
        reasons.append("RECHECK_MARKET")
    held = [x["symbol"] for x in fleet.ledger.positions()]
    market = {**depth,"fresh":snap.get("session_date")==now.date().isoformat(),"exclusions":reasons,
              "halted":await asyncio.to_thread(fleet.broker.halted),"sector":row.get("sector"),
              "max_correlation":observations.max_correlation(symbol,held),
              "multiplier":vix_multiplier(snap.get("regime",{}).get("vix")),"adv":math.exp(row.get("log_turnover") or 0)}
    decision = {"verdict":"APPROVE","conviction":10,"manual":True,"actor":cmd["actor"],
                "bull":"Manual operator order","bear":"","risk":"Manual: LLM debate skipped by the operator"}
    result = await asyncio.to_thread(fleet.ledger.entry,proposal,decision,market,now)
    if result!="APPROVED":
        return "Risk limits refused the order: "+result
    pos = next(x for x in fleet.ledger.positions() if x["symbol"]==symbol)
    return f"Bought {pos['qty']} {symbol} @ {pos['entry']:.2f} ({product}, paper)"


async def manual_close(fleet,cmd):
    symbol = cmd["payload"]["symbol"]
    ticker = "NSE:"+symbol+"-EQ"
    depth = await asyncio.to_thread(fleet.broker.depth,ticker)
    price = await asyncio.to_thread(fleet.ledger.close_now,symbol,depth["bid"],fleet.clock(),"manual_close",cmd["actor"],
                                    depth.get("bids"))
    return f"Closed {symbol} @ {price:.2f} (paper)"


def controls_fresh(now,max_age):
    snap = service.read("controls.json",{})
    return (snap.get("session_date")==now.date().isoformat() and session(now)["status"]=="Open"
            and 0<=time.time()-snap.get("stamp",0)<=max_age)


async def run(broker,ledger):
    fleet = Fleet(ledger,broker)
    fleet.radar = radar.Watch()
    while ledger.controls()["running"]:
        await fleet.bus.send(Event("Heartbeat","",{}))
        try:
            await operator_commands(fleet)
        except Exception as exc:                          # a bad command never stops the fleet
            with ledger.tx() as db:
                ledger.event(db,fleet.clock(),"SystemAlert",detail={"reason":"command "+type(exc).__name__})
        if session(fleet.clock())["status"]=="Open":
            try:
                await fleet.bus.send(Event("Rotation","",{}))
                await fleet.bus.send(Event("Poll","",{}))
            except Exception as exc:                      # one failed cycle (a FYERS 429, a data gap) never stops the fleet
                with ledger.tx() as db:
                    ledger.event(db,fleet.clock(),"SystemAlert",detail={"reason":type(exc).__name__,"detail":str(exc)[:160]})
        await asyncio.sleep(5)
