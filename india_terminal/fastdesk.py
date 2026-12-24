"""The fast desk: runs the rules of fast.py on Kite's live ticks, inside the paper fleet. Paper money only, and off until it is started.

A tick is a stock's last price with the five best buyers and sellers, about once a second. The desk builds one-minute bars from them, asks
`fast.Day` which rules each closed minute completes, and looks at every open position each second. That is as fast as a private account
gets: the exchange's own computers trade thousands of times faster, so nothing here tries to win by speed. Trades last minutes to hours,
because a price moves too little in less time to pay the charges (docs/FAST_DESK.md).

An order is filled from the first order book that arrives after the decision, never from the one that led to it. The ticks are kept in
`runtime/ticks`, because no archive sells them and the rules about the order book can only be tested on them."""
import asyncio
from collections import deque, namedtuple
from datetime import datetime, timedelta
import gzip
import threading
import time
import zlib

from . import bigplayer, bigplayer_desk, fast, margins, service
from .market import CONFIG, IST, RUNTIME, session

INDEX = "NIFTY50"
STATE = "fast.json"


class Feed(threading.Thread):
    """Reads the broker's live ticks in a thread of its own."""

    def __init__(self, broker, symbols, record=None):
        super().__init__(name="fast-feed",daemon=True)
        self.broker,self.symbols,self.record = broker,frozenset(symbols),record
        self.queue,self.problem,self.ticks,self.closing = deque(maxlen=50_000),None,None,False
        self.heard = time.time()

    def run(self):
        try:
            self.ticks = self.broker.ticks(sorted(self.symbols))
            for symbol,tick in () if self.closing else self.ticks:
                self.heard = time.time()
                self.queue.append((symbol,tick))
                if self.record:
                    self.record.add(symbol,tick)
        except Exception as exc:                           # shown on the page; the desk starts a new feed
            self.problem = str(exc)[:160] or type(exc).__name__
        finally:
            self.close()
            if self.record:
                self.record.close()

    def close(self):
        self.closing = True
        if self.ticks:
            self.ticks.close()

    def drain(self):
        while self.queue:
            yield self.queue.popleft()


class Record:
    """The day's ticks as compressed text: time, stock, price, volume so far, best buyer and seller, shares wanted and offered in the five
    best prices, and at the best one."""
    KEEP = 60                                              # days; a day of 20 stocks takes about 8 MB

    def __init__(self, folder=None, now=None):
        folder = folder or RUNTIME/"ticks"
        folder.mkdir(parents=True,exist_ok=True)
        now = now or datetime.now(IST)
        for old in folder.glob("20*.csv.gz"):
            if old.name[:10]<(now-timedelta(days=self.KEEP)).date().isoformat():
                old.unlink(missing_ok=True)
        # A file for each start of the feed: text can't be added to a compressed file that was cut off.
        self.file = gzip.open(folder/f"{now:%Y-%m-%d-%H%M%S}.csv.gz","at",encoding="ascii",newline="\n")
        self.saved = time.time()

    def add(self, symbol, t):
        bid,ask = t["bids"][0][0] if t["bids"] else 0,t["asks"][0][0] if t["asks"] else 0
        wanted,offered = (sum(n for _,n in side) for side in (t["bids"],t["asks"]))
        self.file.write(f"{t['stamp']:.0f},{symbol},{t['price']:g},{t['volume']:.0f},{bid:g},{ask:g},{wanted},{offered},"
                        f"{t['bids'][0][1] if bid else 0},{t['asks'][0][1] if ask else 0}\n")
        if time.time()-self.saved>30:                      # what is written stays readable if the program is ended
            self.saved = time.time()
            self.file.flush()
            self.file.buffer.flush(zlib.Z_SYNC_FLUSH)

    def close(self):
        self.file.close()


# One tick compared with the one before it. `hurry`: shares bought at the seller's price less shares sold at the buyer's; `flow`: how much
# the best buyers' side grew more than the best sellers'; `shown`: the shares at the two best prices.
Step = namedtuple("Step","stamp price traded hurry flow shown")


def step(a, b):
    """What happened between the ticks `a` and `b`, or None without both sides of the order book."""
    if not (a["bids"] and a["asks"] and b["bids"] and b["asks"]):
        return None
    (bid,wanted),(ask,offered) = a["bids"][0],a["asks"][0]
    (bid2,wanted2),(ask2,offered2) = b["bids"][0],b["asks"][0]
    traded,middle = max(0.0,b["volume"]-a["volume"]),(bid+ask)/2
    flow = (wanted2 if bid2>=bid else 0)-(wanted if bid2<=bid else 0)-(offered2 if ask2<=ask else 0)+(offered if ask2>=ask else 0)
    return Step(b["stamp"],b["price"],traded,traded*((b["price"]>middle)-(b["price"]<middle)),flow,wanted2+offered2)


class Stock:
    """What the desk knows about one stock today."""

    def __init__(self):
        self.day = self.tick = self.bar = None             # fast.Day, the last tick, the minute being built
        self.first = self.counted = None                   # the first whole minute seen; the volume at the last minute's end
        self.waiting = []                                  # closed minutes that the day has not been told
        self.asked = 0.0
        self.asked_at = 0                                  # the tick at which the order-flow rules were last asked
        self.book = deque(maxlen=90)                       # (time, how much more is wanted than offered, -1 to 1)
        self.steps = deque(maxlen=400)                     # the last minutes, tick by tick
        self.heard = 0                                     # ticks so far

    def hear(self, tick):
        """Adds a tick and closes the minute before it."""
        minute = int(tick["stamp"]//60)
        if self.tick and tick["stamp"]<self.tick["stamp"]:
            return
        self.heard += 1
        moved = step(self.tick,tick) if self.tick else None
        if moved:
            self.steps.append(moved)
        if self.bar and minute>self.bar[0]:
            self.close()
        if not self.bar:
            if self.first is None:                         # the minute in which the feed began is not whole
                self.first = minute+1
            p = tick["price"]
            self.bar = [minute,p,p,p,p]
        p,self.tick = tick["price"],tick
        self.bar[2],self.bar[3],self.bar[4] = max(self.bar[2],p),min(self.bar[3],p),p
        wanted,offered = (sum(n for _,n in tick[side]) for side in ("bids","asks"))
        if wanted+offered:
            self.book.append((tick["stamp"],(wanted-offered)/(wanted+offered)))

    def close(self):
        """The minute is over: its bar waits for the day."""
        minute,o,h,l,c = self.bar
        volume = self.tick["volume"]
        if minute>=self.first and self.counted is not None:
            self.waiting.append((minute,o,h,l,c,max(0.0,volume-self.counted)))
        self.counted,self.bar = volume,None

    def lean(self, now, seconds):
        """The average of the last `seconds`: above 0 when buyers want more shares than sellers offer."""
        values = [x for t,x in self.book if t>=now-seconds]
        return sum(values)/len(values) if values else 0.0


    def flows(self, now, usual):
        """{rule: side} of what the order book and the trades did in the last minutes. `usual`: the shares of a usual minute."""
        steps = [x for x in self.steps if x.stamp>=now-180]
        if not usual or not steps or steps[0].stamp>now-170 or now-steps[-1].stamp>5:
            return {}
        last,out = [x for x in steps if x.stamp>=now-60],{}
        if len(last)>=20:
            before = next(x for x in reversed(steps) if x.stamp<now-60).price if steps[0].stamp<now-60 else last[0].price
            shown,traded = sum(x.shown for x in last)/len(last),sum(x.traded for x in last)
            pressure = sum(x.flow for x in last)/shown if shown else 0.0
            way = last[-1].price-before
            if abs(pressure)>=FLOW["pressure"] and pressure*way>0:
                out["book_flow"] = 1 if pressure>0 else -1
            hurry = sum(x.hurry for x in last)/traded if traded else 0.0
            if traded>=FLOW["busy"]*usual and abs(hurry)>=FLOW["hurry"] and hurry*way>0:
                out["hurry"] = 1 if hurry>0 else -1
        traded = sum(x.traded for x in steps)
        hurry = sum(x.hurry for x in steps)/traded if traded else 0.0
        if traded>=3*FLOW["heavy"]*usual and abs(hurry)>=FLOW["one_sided"]:
            prices = [x.price for x in steps]
            if (steps[-1].price/steps[0].price-1)*(1 if hurry>0 else -1)<=0 and max(prices)/min(prices)-1<=FLOW["still"]:
                out["absorbed"] = -1 if hurry>0 else 1         # someone large takes the other side
        return out


# Chosen on 40 minutes of ticks from 24 December 2026 so that each rule speaks up about 20 times a day over 20 stocks. What the price did next
# played no part in it.
FLOW = {"pressure":25.0,                                   # the best prices' net growth in a minute, in times of what they usually show
        "busy":6.0,"hurry":.8,                             # a minute's volume in usual minutes; how one-sided its trades are, 0 to 1
        "heavy":3.0,"one_sided":.5,"still":.001}           # the same over three minutes, in which the price stays within this


def clock(minute):
    now = datetime.fromtimestamp(minute*60,IST)
    return now.hour*60+now.minute


def sessions(bars):
    """{day: [(minute, o, h, l, c, v)]}"""
    out = {}
    for b in bars:
        out.setdefault(datetime.fromtimestamp(b["t"],IST).date(),[]).append((clock(b["t"]//60),b["o"],b["h"],b["l"],b["c"],b["v"]))
    return out


class Desk(bigplayer_desk.Desk):
    BOT = "fast"
    SILENT = 20                                            # seconds without any tick: the feed is started again
    AGAIN = 10                                             # seconds between two starts of the feed
    MARK = 5                                               # seconds between two valuations of the open positions
    STALE = 60                                             # seconds: older ticks say nothing about now
    INDEX_LATE = 6                                         # seconds that a minute waits for the index
    STEP = .25                                             # seconds between two looks at the ticks
    NEXT = 2                                               # seconds that an order waits for the next tick before it asks Kite

    def __init__(self, fleet, policy=()):
        """`policy`: scanner reasons that are a matter of taste, such as a weak market, and not of whether the stock can be traded."""
        super().__init__(fleet)
        self.policy = frozenset(policy)
        self.stocks,self.feed = {},None
        self.date = None
        self.started = self.marked = self.checked = self.told = 0.0
        self.count = 0
        self.why = None

    # ------------------------------------------------------------------------------------------------------ the main loop
    async def run(self):
        """Beside the fleet's own rounds, until it is cancelled. New trades take a few seconds of price calls, and the stops and targets
        are checked meanwhile."""
        work = None
        try:
            while True:
                await self.fleet.aside("fast desk",self.watch())
                if work is None or work.done():
                    work = asyncio.create_task(self.fleet.aside("fast desk signals",self.think()))
                await asyncio.sleep(self.STEP)
        finally:
            if work:
                work.cancel()
            self.hang_up()

    async def watch(self):
        """Hears the ticks and closes what is due."""
        now = self.fleet.clock()
        moment = now.timestamp()
        if moment-self.checked>=10:                        # started or stopped on the page
            self.checked = moment
            await self.begin()
        w = self.wallet
        if not w or w["stopped"] and not self.symbols() or session(now)["status"]!="Open":
            self.hang_up()
            return
        if not getattr(self.fleet.broker,"ticks",None):
            return self.tell(moment,"needs_kite")
        if self.date!=now.date():
            self.date,self.stocks = now.date(),{}
        self.connect(moment)
        self.listen(moment)
        await self.exits(moment)
        self.tell(moment,"live" if any(s.tick for s in self.stocks.values()) else "connecting")

    async def think(self):
        """Prepares the stocks and answers the signals of the minutes that just closed."""
        if self.feed and self.wallet and not self.wallet["stopped"]:
            await self.learn(self.fleet.clock())
            await self.look(self.fleet.clock())

    def tell(self, moment, state):
        """For the page: whether the ticks arrive."""
        if moment-self.told>=5:
            span,self.told = moment-self.told,moment
            service.write(STATE,{"stamp":moment,"state":state,"problem":self.why,"rate":round(self.count/span,1),
                                 "ready":sum(bool(s in self.stocks and self.stocks[s].day) for s in self.wanted()),"stocks":len(self.wanted())})
            self.count = 0

    # ------------------------------------------------------------------------------------------------------------- ticks
    def wanted(self):
        return {r["symbol"] for r in self.fleet.selected}|set(self.symbols())

    def connect(self, moment):
        want = self.wanted()|{INDEX}
        feed = self.feed
        if feed and feed.is_alive() and want<=feed.symbols and time.time()-feed.heard<=self.SILENT or len(want)==1:
            return
        if moment-self.started<self.AGAIN:
            return
        if feed and feed.problem:
            self.why = feed.problem
            self.fleet.failed("fast desk ticks",ValueError(feed.problem))
        self.hang_up()
        self.started = moment
        for s in self.stocks.values():                     # what was missed meanwhile is read from Kite's candles
            s.first = s.bar = s.counted = None
        self.feed = Feed(self.fleet.broker,want,Record() if CONFIG["fast"]["record"] else None)
        self.feed.start()

    def hang_up(self):
        if self.feed:
            self.feed.close()
            self.feed = None

    def listen(self, moment):
        for symbol,tick in self.feed.drain() if self.feed else ():
            self.count += 1
            self.why = None
            if abs(moment-tick["stamp"])<=self.STALE:      # else its time is missing, or from before the open
                self.stocks.setdefault(symbol,Stock()).hear(tick)
        for s in self.stocks.values():                     # a minute without a further tick ends too
            if s.bar and moment>=(s.bar[0]+1)*60+3:
                s.close()

    # --------------------------------------------------------------------------------------------------------- the stocks
    async def learn(self, now):
        """Prepares one stock in each step: its last 15 sessions, and today's minutes so far."""
        moment = now.timestamp()
        for symbol in sorted(self.wanted()):
            s = self.stocks.setdefault(symbol,Stock())
            if s.day and not self.gap(s) or moment-s.asked<60 or s.first is None or moment<(s.first+1)*60+5:
                continue
            s.asked = moment
            history = sessions(await asyncio.to_thread(self.fleet.broker.history,symbol,15,30))
            past = fast.before([history[d] for d in sorted(history) if d<now.date()])
            if not past or not past["range"]:
                continue
            today = sessions([b for b in await asyncio.to_thread(self.fleet.broker.history,symbol,1,1) if b["t"]+60<=moment]).get(now.date(),[])
            day,market = fast.Day(past),self.market_moves()
            for bar in today:                              # what these minutes said is too old to act on
                day.add(*bar,market.get(bar[0]))
            s.day = day
            last = today[-1][0] if today else fast.OPEN-1
            s.waiting = [b for b in s.waiting if clock(b[0])>last]
            return

    @staticmethod
    def gap(s):
        """Minutes are missing between what the day knows and what waits."""
        return bool(s.waiting) and clock(s.waiting[0][0])>(s.day.bars[-1][0] if s.day.bars else fast.OPEN-1)+1

    def market_moves(self):
        """{minute of the day: the index' change since its open}"""
        s = self.stocks.get(INDEX)
        if not s or not s.day or not s.day.bars:
            return {}
        return {b[0]:b[4]/s.day.open-1 for b in s.day.bars}

    async def index(self, now):
        """The index has no volume and no rules; only its way since the open is needed."""
        s = self.stocks.get(INDEX)
        if not s or s.first is None:
            return
        if not s.day:
            if now.timestamp()-s.asked<60:
                return
            s.asked = now.timestamp()
            bars = await asyncio.to_thread(self.fleet.broker.history,INDEX,1,1)
            s.day = fast.Day({"high":0,"low":0,"close":0,"range":None})
            for bar in sessions([b for b in bars if b["t"]+60<=now.timestamp()]).get(now.date(),[]):
                s.day.add(*bar)
        while s.waiting:
            minute,*bar = s.waiting.pop(0)
            if not s.day.bars or clock(minute)>s.day.bars[-1][0]:
                s.day.add(clock(minute),*bar)

    async def look(self, now):
        """Hands every signal of the minutes that just closed to the rules' wallets."""
        await self.index(now)
        found,rules = [],CONFIG["fast"]
        market = self.market_moves()
        for symbol,s in self.stocks.items():
            if symbol==INDEX or not s.day or self.gap(s):
                continue
            while s.waiting:
                minute = s.waiting[0][0]
                at = clock(minute)
                if at not in market and now.timestamp()<(minute+1)*60+self.INDEX_LATE:
                    break                                  # the index' minute is on its way: a rule compares the two
                bar = s.waiting.pop(0)[1:]
                if s.day.bars and at<=s.day.bars[-1][0]:
                    continue
                signals = dict(s.day.add(at,*bar,market.get(at)))
                lean = s.lean((minute+1)*60,60)
                if abs(lean)>=rules["book_lean"] and lean*(bar[3]-bar[0])>0 and ("book_lean",lean>0) not in s.day.done:
                    s.day.done.add(("book_lean",lean>0))
                    signals["book_lean"] = 1 if lean>0 else -1
                if signals and now.timestamp()-(minute+1)*60<=rules["window"]:
                    found.append({"symbol":symbol,"t":minute*60,"side":"signal","price":bar[3],"range":s.day.range,
                                  "signals":signals,"lean":s.lean((minute+1)*60,30)})
            found += self.at_once(symbol,s,now.timestamp())
        if not found or now.strftime("%H:%M")>=rules["last_entry"]:
            return
        rows,listed = {r["symbol"]:r for r in self.fleet.selected},margins.table(now.timestamp())
        for a in found:
            row = rows.get(a["symbol"])
            if row and self.answers(a):
                facts = await self.market(a["symbol"],{**row,"reasons":[r for r in row["reasons"] if r not in self.policy]})
                facts["leverage"] = listed.get(a["symbol"])
                await asyncio.to_thread(bigplayer.alert,self.ledger,a,facts,self.fleet.clock(),self.BOT)
                await self.begin()

    def at_once(self, symbol, s, moment):
        """The rules about the order flow don't wait for the end of a minute: each is asked at every step, and answers once a day per side."""
        if not s.tick or s.heard==s.asked_at:
            return []
        s.asked_at = s.heard
        signals = {rule:side for rule,side in s.flows(moment,s.day.before.get("volume")).items() if (rule,side) not in s.day.done}
        s.day.done.update(signals.items())
        return [{"symbol":symbol,"t":int(moment)-CONFIG["fast"]["bar"],"side":"signal","price":s.tick["price"],"range":s.day.range,"signals":signals,
                 "lean":s.lean(moment,30)}] if signals else []

    async def market(self, symbol, row):
        """What an order has to know, from the first tick after the decision. Kite's quote calls would take three seconds or more; they are
        only made when no tick comes, or when today's price limits are not known yet."""
        s,index = self.stocks[symbol],self.stocks.get(INDEX)
        read,known = self.fleet.depths.get("NSE:"+symbol+"-EQ",(0,None))
        heard,waited = s.heard,0.0
        while known and waited<self.NEXT and s.heard==heard:
            await asyncio.sleep(.1)
            waited += .1
        now = self.fleet.clock()
        if (s.heard==heard or not (s.tick["bids"] and s.tick["asks"]) or not index or not index.tick
                or datetime.fromtimestamp(read,IST).date()!=now.date()):
            return (await self.fleet.market(symbol,row,[],1.0))[0]
        bids,asks = s.tick["bids"],s.tick["asks"]
        bid,ask = bids[0][0],asks[0][0]
        worth = [sum(p*n for p,n in side) for side in (bids,asks)]
        depth = {**known,"bids":bids,"asks":asks,"bid":bid,"ask":ask,"spread":(ask-bid)/((ask+bid)/2),"depth":min(worth),
                 "imbalance":(worth[0]-worth[1])/sum(worth) if sum(worth) else None}
        facts,snap = self.fleet.facts(symbol,row,[],1.0,depth)
        facts["exclusions"] += await self.fleet.compare(symbol,depth)
        return {**facts,"fresh":0<=now.timestamp()-s.tick["stamp"]<=30 and snap.get("session_date")==now.date().isoformat(),
                "halted":not 0<=now.timestamp()-index.tick["stamp"]<=120}      # as Kite's provider tells it: the index has stopped

    @staticmethod
    def answers(a):
        """Whether any rule trades this signal at all, so that a price call is worth it."""
        return any(bigplayer.sign_of(rule,a)!="NO_SIGNAL" for rule in CONFIG["fast"]["rules"])

    # -------------------------------------------------------------------------------------------------------- positions
    async def exits(self, moment):
        """Closes what is due. A stop is seen on one tick and filled on a later one, as an order would be on its way meanwhile."""
        quotes,books,due = {},{},False
        now = self.fleet.clock()
        for symbol,lots in self.held().items():
            tick = self.stocks[symbol].tick if symbol in self.stocks else None
            if not tick or not 0<=moment-tick["stamp"]<=10:
                continue                                   # the fleet's own rounds watch it (trade)
            quotes[symbol] = {"price":tick["price"],"stamp":tick["stamp"]}
            reasons = [bigplayer.due(self.wallet,lot,tick["price"],now) for lot in lots]
            due = due or any(reasons)
            if "target" in reasons or any(lot["why"] and tick["stamp"]>lot["stamp"] for lot in lots):
                books[symbol] = {"bids":tick["bids"],"asks":tick["asks"]}
        if quotes and (due or moment-self.marked>=self.MARK):
            self.marked = moment
            await asyncio.to_thread(bigplayer.trade,self.ledger,quotes,books,now,self.BOT)
            await self.begin()

    async def trade(self, quotes):
        """From the fleet's rounds: positions whose ticks have stopped are watched by its quotes."""
        moment = self.fleet.clock().timestamp()
        fresh = {s for s,x in self.stocks.items() if x.tick and moment-x.tick["stamp"]<=10}
        await super().trade({k:q for k,q in quotes.items() if k[4:-3] not in fresh})


class Wallets:
    """The fast desk's wallets, for whatever handles every book the same way (recovery.py)."""
    due = staticmethod(bigplayer.due)

    @staticmethod
    def wallet(ledger):
        return bigplayer.wallet(ledger,"fast")

    @staticmethod
    def trade(ledger, quotes, books, now):
        return bigplayer.trade(ledger,quotes,books,now,"fast")


def view(ledger):
    """For the Bots page."""
    out = bigplayer.view(ledger,"fast",fast.STUDY)
    return {**out,"feed":service.read(STATE,{}),"limits":{k:v for k,v in CONFIG["fast"].items() if k not in ("rules","note")}}
