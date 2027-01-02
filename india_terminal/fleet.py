"""Local event-driven paper fleet. No component implements live order submission."""
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
import os
import time
from uuid import uuid4
from . import bigplayer_desk, controls as observations, experiments, fastdesk
from . import india_rules, indicators, intraday_desk, lab, models, momentum, moneyflow, paperbots, peakwatch, radar, recovery, rustcore, scanner, service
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
        self.scan_again = 0.                            # after a failed refresh: not before this time
        self.daily_checked = {}                         # symbol -> session date its daily promotions were checked
        self.last_poll = 0.                             # FYERS data budget: see poll()
        self.history_asked = {}                         # symbol -> (bar asked for, tries, when) for 15-minute history
        self.bars = {}                                  # symbol -> its 15-minute history up to the last closed bar
        self.depths = {}                                # ticker -> (read at, order book)
        self.unsold = set()                             # positions that are due to be sold but have no buyers
        self.ranked_at = {}                             # portfolio -> when it was last ranked
        self.offered = {}                               # (portfolio, stock) of an order -> when its order book was last read
        self.noted = set()                              # what went wrong with the other books today
        self.desk = intraday_desk.Desk(self)            # the intraday book
        self.follower = bigplayer_desk.Desk(self)       # the Big Player Bot
        self.fast = fastdesk.Desk(self,MANUAL_POLICY_REASONS)          # the fast desk; it also has a loop of its own: see run()
        self.recovery = recovery.Recovery(self)
        self.ahead = {}                                 # stock -> (when, proposal, the AI's answer) from just before a candle ended
        self.thought = None                             # the quarter hour in which the AI was asked ahead
        self.tasks = set()                              # what runs beside the rounds
        self.moved = {}                                 # stock -> the last bar its stop and target were judged by
        self.radar = self.peaks = None                  # run() switches them on: they save what they see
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
                                   "symbols":[r["symbol"] for r in self.selected],
                                   "backup":self.broker.report() if hasattr(self.broker,"report") else None})

    async def rotate(self,e):
        now = self.clock()
        minute = now.hour*60+now.minute
        if not 560<=minute<=870:
            return
        slot = (now.date(),(minute-560)//75)
        if slot == self.last_scan or now.timestamp()<self.scan_again:
            return
        # The startup check refreshes exchange controls minutes before launch; under the shared FYERS budget a sweep
        # takes minutes, so the first rotation reuses a snapshot of this session that is under 15 minutes old.
        try:
            if not controls_fresh(now,900):
                await self.meanwhile("watch during a stock scan",observations.refresh,self.broker,now)
            scan = await self.meanwhile("watch during a stock scan",service.scan)
        except Exception as exc:                           # the old list stays, and the poll that follows watches the positions
            self.scan_again = now.timestamp()+self.SCAN_RETRY
            self.failed("choosing stocks",exc)
            return
        watch = service.read("watchlist.json",{})
        eligible = [r for r in scan["rows"] if not r["reasons"]]
        pinned = [r for r in scan["rows"] if r["symbol"] in watch.get("pinned",[])]   # risk still vetoes ineligible ones
        picks = max(0,min(20,int(watch.get("picks",service.WATCHED))))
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
    SCAN_RETRY = 180         # a failed choice of stocks is tried again after 3 minutes
    HISTORY_RETRY = 30       # a 15-minute bar not yet published by FYERS is asked for again after 30 s

    async def poll(self,e):
        now = self.clock()
        if session(now)["status"]!="Open" or now.timestamp()-self.last_poll<self.POLL_EVERY and not self.candle_ended(now.timestamp()):
            return
        self.last_poll = now.timestamp()
        await self.aside("missed square-off",self.recovery.step())          # before a live price closes yesterday's positions
        bots = paperbots.snapshot(self.ledger)
        open_positions = self.ledger.positions()
        symbols = {r["symbol"]:r for r in self.selected}
        for p in open_positions:
            symbols.setdefault(p["symbol"],p)
        portfolios = await asyncio.to_thread(self.portfolio_plans,now)
        listed = [b["symbol"] for b in bots]+list(symbols)
        await self.aside("intraday watch",self.desk.begin(now))
        listed += self.desk.symbols()
        await self.aside("Big Player Bot",self.follower.begin())
        listed += self.follower.symbols()+self.fast.symbols()
        for wallet in portfolios.values():
            listed += [*wallet["lots"],*(b["symbol"] for b in wallet["buys"])]
        quotes = await self.quotes(listed)
        for bot in bots:
            quote = quotes.get("NSE:"+bot["symbol"]+"-EQ")
            if quote:
                paperbots.advance(self.ledger,bot["id"],quote["price"],quote["stamp"],self.clock())
        await self.exits(open_positions,quotes)
        await self.portfolio_trades(portfolios,quotes)
        await self.aside("intraday exits",self.desk.trade(quotes))
        await self.aside("Big Player Bot exits",self.follower.trade(quotes))
        await self.aside("fast desk exits",self.fast.trade(quotes))
        await self.aside("experiments",self.move_levels(quotes))
        chosen = {r["symbol"] for r in self.selected}
        last = now.timestamp()//900*900-900
        await self.books(["NSE:"+s+"-EQ" for s in chosen if self.processed.get(s)!=last])
        for symbol,row in sorted(symbols.items(),key=lambda x: x[0] not in self.ahead):      # first those whose answer is there
            ticker = "NSE:"+symbol+"-EQ"
            quote = quotes.get(ticker)
            if symbol not in chosen or not self.current(quote) or self.ledger.controls()["halted"]:
                continue
            if self.clock().timestamp()-self.last_poll>self.POLL_EVERY:      # reading many stocks takes a while
                await self.aside("watch between stocks",self.guard())
            bars = await self.closed_bars(symbol,self.processed.get(symbol))
            if not bars:
                continue
            self.processed[symbol] = bars[-1]["t"]
            bars = [b for b in bars if b["t"]>=bars[-1]["t"]-self.SIGNAL_DAYS*86400]
            depth = await self.book(ticker,self.BOOK_AGE)
            await self.bus.send(Event("MarketUpdate",symbol,{"row":row,"bars":bars,"quote":quote,"depth":depth}))
        await self.aside("asking the AI ahead",self.think_ahead())
        await self.portfolio_trades(portfolios,quotes)
        await self.aside("intraday signals",self.desk.look())
        await self.aside("intraday order",self.desk.decide())
        if self.radar and self.radar.due(self.clock()):
            await asyncio.to_thread(self.radar.step,self.broker,self.clock())
        await self.aside("Big Player Bot alerts",self.follower.look(MANUAL_POLICY_REASONS))
        if self.peaks and self.peaks.due(self.clock()):
            await asyncio.to_thread(self.peaks.step,self.broker,self.clock())

    def candle_ended(self,now):
        """Whether a quarter hour ended since the last round, for a provider that has its candle at once."""
        return getattr(self.broker,"prompt_bars",False) and now//900!=self.last_poll//900

    def pause(self):
        """Seconds until the next round: five, or fewer when a candle ends before that."""
        left = 900-self.clock().timestamp()%900+1
        return min(5,left) if getattr(self.broker,"prompt_bars",False) else 5

    def current(self,quote):
        return bool(quote) and 0<=self.clock().timestamp()-quote["stamp"]<=30

    async def quotes(self,symbols):
        tickers,quotes = list(dict.fromkeys("NSE:"+s+"-EQ" for s in symbols)),{}
        batch = int(getattr(self.broker,"quote_batch",50) or 50)   # FYERS: 50 symbols a quote call; Dhan: 1,000
        for i in range(0,len(tickers),batch):
            quotes.update(await asyncio.to_thread(self.broker.quotes,tickers[i:i+batch]))
        return quotes

    async def exits(self,positions,quotes):
        """Marks the main account's positions and sells those that are due."""
        for position in positions:
            symbol = position["symbol"]
            ticker = "NSE:"+symbol+"-EQ"
            quote = quotes.get(ticker)
            if not self.current(quote):
                continue
            due = exit_due(position,quote["price"],self.clock())
            depth = await (self.buyers(symbol,ticker) if due else self.book(ticker,self.DEPTH_EVERY))
            # Quotes only: never use a pre-entry candle's high/low for a paper exit.
            await self.bus.send(Event("Bar",symbol,{"bar":dict(t=quote["stamp"],**dict.fromkeys("ohlc",quote["price"])),
                                                    "lower":depth["lower"],"upper":depth["upper"],
                                                    "bids":depth.get("bids") if due else None}))

    async def move_levels(self,quotes):
        """Lets the switched-on experiments move stops and targets, once for every closed quarter hour."""
        chosen = experiments.on()&experiments.EXITS
        for p in self.ledger.positions() if chosen else ():
            symbol,ticker = p["symbol"],"NSE:"+p["symbol"]+"-EQ"
            bars = self.current(quotes.get(ticker)) and await self.closed_bars(symbol,self.moved.get(symbol))
            if bars:
                self.moved[symbol] = bars[-1]["t"]
                depth = await self.book(ticker,self.DEPTH_EVERY)
                try:
                    await asyncio.to_thread(experiments.adjust,self.ledger,p,bars,depth["upper"],chosen,self.clock())
                except ValueError:                         # the price has passed a level meanwhile, or the position is closed
                    continue

    async def guard(self):
        """Watches every open position's stop and target while a poll is waiting for the AI."""
        positions,desk = self.ledger.positions(),self.desk
        held = [p["symbol"] for p in positions]+[*(desk.wallet or {}).get("held",{})]+self.follower.symbols()+self.fast.symbols()
        if held and session(self.clock())["status"]=="Open":
            self.last_poll = self.clock().timestamp()
            quotes = await self.quotes(held)
            await self.exits(positions,quotes)
            await self.aside("intraday exits",desk.trade(quotes))
            await self.aside("Big Player Bot exits",self.follower.trade(quotes))
            await self.aside("fast desk exits",self.fast.trade(quotes))

    async def deliberate(self,proposal):
        """The AI debate. It takes about half a minute."""
        return await self.meanwhile("watch during a debate",self.judge,proposal)

    async def meanwhile(self,step,work,*args):
        """The result of slow `work`. The open positions are watched until it is there."""
        task = asyncio.create_task(asyncio.to_thread(work,*args))
        while not (await asyncio.wait({task},timeout=self.POLL_EVERY))[0]:
            try:
                await self.guard()
            except Exception as exc:                       # as in run(): the next round tries again
                self.failed(step,exc)
        return task.result()

    HISTORY_DAYS = 30        # the intraday book compares a morning's volume with 14 sessions; it is one data call either way
    SIGNAL_DAYS = 12         # what the main account's signals and its flow check look at

    async def closed_bars(self,symbol,seen):
        """The 15-minute bars once there is a newer closed one than `seen`, else None. A new one exists only once its quarter hour
        has passed: the broker is asked then, at most three times a bar, 30 s apart, in case it is not published yet."""
        now = self.clock().timestamp()
        latest = int(now//900*900)-900
        bars = self.bars.get(symbol)
        if seen!=latest and not (bars and bars[-1]["t"]==latest):
            asked_for,tries,asked_at = self.history_asked.get(symbol,(None,0,0.))
            if asked_for==latest and (tries>=3 or now-asked_at<self.HISTORY_RETRY):
                return None
            self.history_asked[symbol] = (latest,tries+1 if asked_for==latest else 1,now)
            bars = self.bars[symbol] = await asyncio.to_thread(self.broker.history,symbol,15,self.HISTORY_DAYS)
        if not bars or bars[-1]["t"]==seen or not 0<=self.clock().timestamp()-bars[-1]["t"]-900<900:
            return None
        return bars

    async def book(self,ticker,max_age):
        """The order book for `ticker`, re-read from the broker when the cached one is older than `max_age` seconds."""
        stamp,depth = self.depths.get(ticker,(None,None))
        if depth is None or self.clock().timestamp()-stamp>max_age:
            depth = await asyncio.to_thread(self.broker.depth,ticker)
            self.depths[ticker] = (self.clock().timestamp(),depth)
        return depth

    BOOK_AGE = 15            # seconds: an order book this fresh is good enough to look for a signal; an order always reads a new one

    async def books(self,tickers):
        """Reads many order books in one call, where the broker can."""
        many = getattr(self.broker,"depths",None)
        if many and len(tickers)>1:
            found = await self.aside("order books",asyncio.to_thread(many,tickers))      # without it, each is read alone
            stamp = self.clock().timestamp()
            self.depths.update({t:(stamp,depth) for t,depth in (found or {}).items()})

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
    BOOKS_A_POLL = 3         # portfolio orders whose book is read in one go; each at most every DEPTH_EVERY

    def failed(self,step,exc):
        """Whatever goes wrong with another book, the main one goes on. Each problem is written down once a day."""
        now = self.clock()
        problem = (now.date(),step,str(exc)[:160])
        if problem not in self.noted:
            self.noted.add(problem)
            with self.ledger.tx() as db:
                self.ledger.event(db,now,"SystemAlert",detail={"reason":step,"detail":problem[2] or type(exc).__name__})

    async def aside(self,step,work):
        try:
            return await work
        except Exception as exc:
            self.failed(step,exc)

    def portfolio_plans(self,now):
        """The wallets of the running portfolios, with today's orders planned."""
        found = {}
        for name in momentum.BOOKS:
            try:
                wallet = momentum.wallet(self.ledger,name)
                if not wallet or wallet["stopped"] and not wallet["lots"]:
                    continue
                if wallet["planned"]!=now.date().isoformat() and now.timestamp()-self.ranked_at.get(name,0)>=self.RANK_AGAIN:
                    self.ranked_at[name] = now.timestamp()
                    try:
                        momentum.plan(self.ledger,momentum.rank_for(wallet,name),now,name)
                    except Exception as exc:
                        self.failed(f"{name} portfolio's plan",exc)
                    wallet = momentum.wallet(self.ledger,name)
                found[name] = wallet
            except Exception as exc:
                self.failed("portfolio wallet",exc)
        return found

    async def portfolio_trades(self,portfolios,quotes):
        """All portfolios share one limit, so that more of them don't slow the rounds down."""
        now,left = self.clock().timestamp(),self.BOOKS_A_POLL
        for name,wallet in portfolios.items():
            if wallet["lots"] or wallet["buys"]:
                due = [s for s in momentum.waiting(wallet,name) if now-self.offered.get((name,s),0)>=self.DEPTH_EVERY][:left]
                left -= len(due)
                self.offered.update({(name,s):now for s in due})
                await self.aside(f"{name} portfolio's orders",self.portfolio_orders(name,wallet,quotes,due))

    async def portfolio_orders(self,name,wallet,quotes,due):
        books = {}
        for symbol in due:
            try:
                books[symbol] = await self.book("NSE:"+symbol+"-EQ",0)
            except ValueError:                             # one-sided at a circuit limit: try again later
                continue
        prices = {s:quotes["NSE:"+s+"-EQ"] for s in wallet["lots"] if "NSE:"+s+"-EQ" in quotes}
        books = {s:{"bids":b.get("bids"),"asks":b.get("asks")} for s,b in books.items()}
        await asyncio.to_thread(momentum.trade,self.ledger,prices,books,self.clock(),name)

    async def signal(self,e,strategy,confidence):
        await self.bus.send(Event("Signal",e.symbol,{**e.values,"strategy":strategy,"confidence":confidence}))

    async def price_signal(self,e,rule,python):
        confidence = self.confidence(rule,python,e.values["bars"],e.values["depth"])
        if confidence:
            await self.signal(e,rule,confidence)

    @staticmethod
    def confidence(rule,python,bars,depth):
        imbalance = depth.get("imbalance") or 0
        return rustcore.run("fleet_signal",lambda: python(bars,imbalance),rule=rule,bars=bars,imbalance=imbalance)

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
            if db.execute("SELECT 1 FROM positions WHERE symbol=?",(e.symbol,)).fetchone():     # spares the AI half a minute
                self.ledger.event(db,self.clock(),"RiskDecision",e.symbol,{"vetoes":["ALREADY_LONG"],"qty":0})
                return
        intent,why = await self.proposal(e.symbol,e.values)
        if why:                                                      # whatever the AI would say
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"RiskDecision",e.symbol,
                                  {"vetoes":why.split(","),"qty":0,"plan":{k:intent[k] for k in ("entry","product","stop","target","expires")}})
            return
        await self.bus.send(Event("TradeIntent",e.symbol,{**e.values,"proposal":intent}))

    async def proposal(self,symbol,v):
        """(The order that a signal asks for, what refuses it already). The AI takes ten seconds or more, so it is only asked about an
        order that the limits allow."""
        bars,row = v["bars"],v["row"]
        product = v.get("product") or ("CNC" if row["tier"]=="TREND" else "MIS")
        price = v["depth"]["ask"]
        plan = bracket_plan(product,price,bars,v.get("bracket_bars"),self.clock())
        chosen,why = experiments.on(),None
        if chosen:
            levels = "own_levels" in chosen and experiments.own_levels(price,v.get("bracket_bars") or bars,price*v["depth"]["spread"])
            if levels:
                plan.update(stop=levels[0],target=levels[1])
            why = experiments.refusal(product,plan,price,self.ledger.positions(),self.ledger.report()["nav"],chosen,self.clock())
        order = dict(symbol=symbol,entry=price,stop=plan["stop"],target=plan["target"],
                     product=product,expires=plan["expires"],tier=row["tier"],strategy=v["strategy"],
                     confidence=v["confidence"],features=plan["features"],bar_time=bars[-1]["t"])
        return order,why or await asyncio.to_thread(self.refusal,order,row,v["depth"])

    def refusal(self,order,row,depth):
        """What refuses the order, by what is known without another price call. The rest is checked when it is placed."""
        held = [p["symbol"] for p in self.ledger.positions()]
        facts,_ = self.facts(order["symbol"],row,held,order["features"]["multiplier"],depth)
        return self.ledger.refusal(order,{**facts,"fresh":True,"halted":False},self.clock())

    THINK = 25,110           # seconds before the end of a quarter hour in which the AI is asked ahead
    AHEAD_FOR = 180          # seconds that such an answer is good for

    async def think_ahead(self):
        """Asks the AI just before a quarter hour ends about the stocks that would give a signal if it ended now. Its answer is then there
        when the candle is. The finished candle still decides whether there is a signal, and every limit is checked again."""
        now,form = self.clock().timestamp(),getattr(self.broker,"forming",None)
        quarter,left = now//900,lambda: (now//900+1)*900-self.clock().timestamp()
        if not (form and getattr(self.broker,"prompt_bars",False)) or quarter==self.thought or not self.THINK[0]<=left()<=self.THINK[1]:
            return
        self.thought,self.ahead = quarter,{}
        if self.ledger.controls()["halted"] or service.read("entries.json",{}).get("paused"):
            return
        held = {p["symbol"] for p in self.ledger.positions()}
        rows = [r for r in self.selected if r["symbol"] not in held and (self.bars.get(r["symbol"]) or [{"t":0}])[-1]["t"]==quarter*900-900]
        await self.books(["NSE:"+r["symbol"]+"-EQ" for r in rows])
        for row in rows:
            symbol = row["symbol"]
            if left()<self.THINK[0]:
                return
            if self.clock().timestamp()-self.last_poll>self.POLL_EVERY:
                await self.aside("watch between stocks",self.guard())
            bar = await asyncio.to_thread(form,symbol,15)
            if not bar or bar["t"]!=quarter*900:
                continue
            bars = [b for b in [*self.bars[symbol],bar] if b["t"]>=bar["t"]-self.SIGNAL_DAYS*86400]
            depth = await self.book("NSE:"+symbol+"-EQ",self.BOOK_AGE)
            for rule,python in (("EMA 9/21",trend),("Volatility breakout",breakout)):
                confidence = self.confidence(rule,python,bars,depth)
                if confidence:
                    order,why = await self.proposal(symbol,{"bars":bars,"row":row,"depth":depth,"strategy":rule,"confidence":confidence})
                    if not why and left()>=self.THINK[0]:
                        answer = await self.deliberate(order)
                        self.ahead[symbol] = self.clock().timestamp(),order,answer
                    break

    def answered(self,order):
        """The AI's answer from just before the candle ended, if it was about this order: the same rule, at hardly another price."""
        at,asked,answer = self.ahead.pop(order["symbol"],(0,None,None))
        age = self.clock().timestamp()-at
        if (asked and not answer.get("reason") and 0<=age<=self.AHEAD_FOR and all(order[k]==asked[k] for k in ("strategy","product"))
                and abs(order["entry"]/asked["entry"]-1)<=CONFIG["scanner"]["max_move"]):
            return {**answer,"ahead":round(age)}

    async def debate(self,e):
        with self.ledger.tx() as db:
            self.ledger.event(db,self.clock(),e.kind,e.symbol,e.values["proposal"])
        decision = self.answered(e.values["proposal"]) or await self.deliberate(e.values["proposal"])
        await self.bus.send(Event("DebateResult",e.symbol,{**e.values,"decision":decision}))

    async def market(self,symbol,row,held,multiplier):
        """(What a book has to know about a stock right before an order, when that was)."""
        ticker = "NSE:"+symbol+"-EQ"
        once = getattr(self.broker,"order_facts",None)
        if once:
            depth,quote,halted = await asyncio.to_thread(once,ticker)
        else:
            depth = await asyncio.to_thread(self.broker.depth,ticker)
            quote = (await asyncio.to_thread(self.broker.quotes,[ticker])).get(ticker,{})
            halted = await asyncio.to_thread(self.broker.halted)
        now = self.clock()
        facts,snap = self.facts(symbol,row,held,multiplier,depth)
        facts["exclusions"] += await self.compare(symbol,depth)
        return {**facts,"fresh":0<=now.timestamp()-quote.get("stamp",0)<=30 and snap.get("session_date")==now.date().isoformat(),
                "halted":halted},now

    @staticmethod
    def facts(symbol,row,held,multiplier,depth):
        """(What the limits need to know about a stock and can know without another price call, the exchange's controls)."""
        snap = service.read("controls.json",{})
        controls = snap.get("symbols",{}).get(symbol,{})
        reasons = list(row["reasons"])
        if (depth["spread"]>CONFIG["scanner"]["max_spread"] or depth["depth"]<CONFIG["scanner"]["min_depth"]
                or controls.get("surveillance") is not False or controls.get("circuit_locked") is not False):
            reasons.append("RECHECK_MARKET")
        return {**depth,"exclusions":reasons,
                "sector":moneyflow.risk_sector(symbol,row.get("sector")),"max_correlation":observations.max_correlation(symbol,held),
                "multiplier":multiplier*vix_multiplier(snap.get("regime",{}).get("vix")),"adv":math.exp(row.get("log_turnover") or 0)},snap

    async def compare(self,symbol,depth):
        """With a backup provider, a stock whose two prices differ is not bought: one of them is wrong."""
        agree = getattr(self.broker,"agree",None)
        why = await asyncio.to_thread(agree,"NSE:"+symbol+"-EQ",(depth["bid"]+depth["ask"])/2) if agree else None
        if why:
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"SystemAlert",symbol,{"reason":"prices disagree","detail":why})
        return ["PRICES_DISAGREE"] if why else []

    async def risk(self,e):
        held = [x["symbol"] for x in self.ledger.positions()]
        market,now = await self.market(e.symbol,e.values["row"],held,e.values["proposal"]["features"]["multiplier"])
        if "open_risk" in experiments.on():
            market["multiplier"] = min(1.,market["multiplier"])*experiments.room(self.ledger.positions(),self.ledger.report()["nav"])
        p,near = reprice(e.values["proposal"],market["ask"])
        if not near and "RECHECK_MARKET" not in market["exclusions"]:
            market["exclusions"].append("RECHECK_MARKET")
        result = await asyncio.to_thread(self.ledger.entry,p,e.values["decision"],market,now)
        after = self.clock().timestamp()-p["bar_time"]-900           # since the candle that gave the signal
        await self.bus.send(Event("DecisionAudit",e.symbol,{"decision":result,"seconds":round(after,1)}))
        if result=="APPROVED" and self.judge is models.assess and not models.enforced():
            task = asyncio.create_task(self.aside("second opinion",self.second_opinion(e.symbol,p)))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)

    async def second_opinion(self,symbol,order):
        """What two small models say about a purchase, for the record. They can't refuse it, so it doesn't wait for them."""
        view = await asyncio.to_thread(models.meta,order)
        with self.ledger.tx() as db:
            self.ledger.event(db,self.clock(),"SecondOpinion",symbol,view)


def reprice(proposal,ask):
    """(The proposal at the current selling price, whether that is still close to the debated one). The debate takes
    about half a minute, so the price has nearly always moved a little. Stop and target move with it, which keeps the
    risk per rupee the same, and the ledger then checks every limit at the new price."""
    ratio = ask/proposal["entry"]
    moved = {**proposal,"entry":ask,"stop":proposal["stop"]*ratio,"target":proposal["target"]*ratio}
    return moved,abs(ratio-1)<=CONFIG["scanner"]["max_move"]


def exit_due(p,price,now):
    """Whether the ledger may sell at this price, so that a current order book is worth a data call."""
    return (bool(p.get("due")) or not p["stop"]<price<p["target"] or p["product"]=="MIS" and session(now)["square_off"]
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
            result = await {"MANUAL_BUY":manual_buy,"CLOSE":manual_close,"INTRADAY":manual_intraday}[cmd["kind"]](fleet,cmd)
            queue.mark(cmd["id"],"DONE" if result.startswith(("Bought","Closed","Sold short")) else "FAILED",result)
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
    reasons += await fleet.compare(symbol,depth)
    held = [x["symbol"] for x in fleet.ledger.positions()]
    market = {**depth,"fresh":snap.get("session_date")==now.date().isoformat(),"exclusions":reasons,
              "halted":await asyncio.to_thread(fleet.broker.halted),"sector":moneyflow.risk_sector(symbol,row.get("sector")),
              "max_correlation":observations.max_correlation(symbol,held),
              "multiplier":vix_multiplier(snap.get("regime",{}).get("vix")),"adv":math.exp(row.get("log_turnover") or 0)}
    decision = {"verdict":"APPROVE","conviction":10,"manual":True,"actor":cmd["actor"],
                "bull":"Manual operator order","bear":"","risk":"Manual: LLM debate skipped by the operator"}
    result = await asyncio.to_thread(fleet.ledger.entry,proposal,decision,market,now)
    if result!="APPROVED":
        return "Risk limits refused the order: "+result
    pos = next(x for x in fleet.ledger.positions() if x["symbol"]==symbol)
    return f"Bought {pos['qty']} {symbol} @ {pos['entry']:.2f} ({product}, paper)"


async def manual_intraday(fleet,cmd):
    scan = service.scan_cached() or await asyncio.to_thread(service.scan)
    row = next((r for r in scan["rows"] if r["symbol"]==cmd["payload"]["symbol"]),None)
    if row is None:
        return f"{cmd['payload']['symbol']} is not in the scanner universe"
    return await fleet.desk.manual(cmd,row,MANUAL_POLICY_REASONS)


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
    fleet.radar,fleet.peaks = radar.Watch(),peakwatch.Watch()
    fast = asyncio.create_task(fleet.fast.run())
    try:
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
            else:
                await fleet.aside("missed square-off",fleet.recovery.step())
            await asyncio.sleep(fleet.pause())
    finally:
        fast.cancel()
        await asyncio.gather(fast,return_exceptions=True)
