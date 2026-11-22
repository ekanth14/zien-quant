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
from . import indicators, lab, models, paperbots, scanner, service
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
        if not 560<=minute<=870 or self.ledger.report()["positions"]:
            return
        slot = (now.date(),(minute-560)//75)
        if slot == self.last_scan:
            return
        await asyncio.to_thread(observations.refresh,self.broker,now)
        self.selected = (await asyncio.to_thread(service.scan))["picks"]
        self.last_scan = slot
        next_slot = 560+75*(slot[1]+1)
        next_scan = now.replace(hour=next_slot//60,minute=next_slot%60,second=0,microsecond=0) if next_slot<=870 else None
        service.write("rotation.json",{"stamp":now.timestamp(),"picks":len(self.selected),
                                      "next":next_scan.timestamp() if next_scan else None})
        with (service.STATE/"scanner_tiers.jsonl").open("a",encoding="utf8") as out:
            import json
            out.write(json.dumps({"time":now.isoformat(),"picks":[[r["symbol"],r["tier"]] for r in self.selected]})+"\n")

    async def poll(self,e):
        now = self.clock()
        if session(now)["status"]!="Open":
            return
        for bot in paperbots.snapshot(self.ledger):
            ticker = "NSE:"+bot["symbol"]+"-EQ"
            quote = (await asyncio.to_thread(self.broker.quotes,[ticker])).get(ticker)
            if quote:
                paperbots.advance(self.ledger,bot["id"],quote["price"],quote["stamp"],self.clock())
        open_positions = self.ledger.report()["positions"]
        symbols = {r["symbol"]:r for r in self.selected}
        for p in open_positions:
            symbols.setdefault(p["symbol"],p)
        for symbol,row in symbols.items():
            ticker = "NSE:"+symbol+"-EQ"
            quote = (await asyncio.to_thread(self.broker.quotes,[ticker])).get(ticker)
            if not quote or not 0<=self.clock().timestamp()-quote["stamp"]<=30:
                continue
            depth = await asyncio.to_thread(self.broker.depth,ticker)
            if any(p["symbol"]==symbol for p in open_positions):
                # Quotes only: never use a pre-entry candle's high/low for a paper exit.
                await self.bus.send(Event("Bar",symbol,{"bar":dict(t=quote["stamp"],**dict.fromkeys("ohlc",quote["price"])),**depth}))
            if symbol not in {r["symbol"] for r in self.selected} or self.ledger.controls()["halted"]:
                continue
            bars = await asyncio.to_thread(self.broker.history,symbol,15,12)
            if not bars or not 0<=self.clock().timestamp()-bars[-1]["t"]-900<900 or self.processed.get(symbol)==bars[-1]["t"]:
                continue
            self.processed[symbol] = bars[-1]["t"]
            await self.bus.send(Event("MarketUpdate",symbol,{"row":row,"bars":bars,"quote":quote,"depth":depth}))

    async def mark(self,e):
        self.ledger.quote(e.symbol,e.values["bar"],self.clock(),lower=e.values["lower"],upper=e.values["upper"])

    async def signal(self,e,strategy,confidence):
        await self.bus.send(Event("Signal",e.symbol,{**e.values,"strategy":strategy,"confidence":confidence}))

    async def analyst(self,e):
        close = [b["c"] for b in e.values["bars"]]
        if len(close)<22:
            return
        a,b = indicators.ema(close,9),indicators.ema(close,21)
        if a[-1]>b[-1] and close[-1]>=a[-1]:
            await self.signal(e,"EMA 9/21",.75 if a[-2]<=b[-2] else .65)

    async def quant(self,e):
        bars = e.values["bars"]
        if len(bars)<50:
            return
        def gk(b):
            return max(0,.5*math.log(b["h"]/b["l"])**2-(2*math.log(2)-1)*math.log(b["c"]/b["o"])**2)
        previous = [gk(b) for b in bars[-50:-1]]
        if sum(previous)>0 and sum(previous[-10:])/10 < .7**2*sum(previous)/len(previous) and bars[-1]["c"]>max(b["h"] for b in bars[-21:-1]) and (e.values["depth"].get("imbalance") or 0)>0:
            await self.signal(e,"Volatility breakout",.8)

    async def promoted(self,e):
        product = "CNC" if e.values["row"]["tier"]=="TREND" else "MIS"
        key = f"{e.symbol}.15m.{product}"
        promotion = service.read("promoted_strategies.json",{}).get(key,{})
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
            key = f"{e.symbol}:{e.values['bars'][-1]['t']}"
            if db.execute("SELECT 1 FROM seen WHERE key=?",(key,)).fetchone():
                return
        bars,row = e.values["bars"],e.values["row"]
        product = "CNC" if row["tier"]=="TREND" else "MIS"
        price = e.values["depth"]["ask"]
        stop,target = lab.brackets(bars[-1]["c"],indicators.atr(bars)[-1],product)
        risk = scanner.flow(bars)
        now = self.clock()
        expiry = now
        if product=="CNC":
            days = 0
            while days<5 and (expiry-now).days<30:
                expiry += timedelta(days=1)
                days += int(bool(session(expiry)["open"]))
        else:
            hour,minute = map(int,CONFIG["calendar"]["mis_flat"].split(":"))
            expiry = now.replace(hour=hour,minute=minute,second=0,microsecond=0)
        intent = dict(symbol=e.symbol,entry=price,stop=price*(1-stop),target=price*(1+target),
                      product=product,expires=expiry.isoformat(),tier=row["tier"],strategy=e.values["strategy"],
                      confidence=e.values["confidence"],features=risk,bar_time=bars[-1]["t"])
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
        held = [x["symbol"] for x in self.ledger.report()["positions"]]
        market = {**depth,"fresh":fresh,"exclusions":reasons,"halted":await asyncio.to_thread(self.broker.halted),"sector":row["sector"],
                  "max_correlation":observations.max_correlation(e.symbol,held),
                  "multiplier":p["features"]["multiplier"]*vix_multiplier(snap.get("regime",{}).get("vix")),"adv":math.exp(row["log_turnover"])}
        result = self.ledger.entry(p,e.values["decision"],market,now)
        await self.bus.send(Event("DecisionAudit",e.symbol,{"decision":result}))


def vix_multiplier(vix):
    """India VIX regime sizing, risk only: 1.0 up to 20, 0.75 to 25, 0.5 to 30, 0.25 above. The ledger caps the
    combined multiplier at 1, so this can only shrink a position, never add one. Unknown VIX leaves it at 1."""
    if vix is None:
        return 1.0
    for limit,mult in CONFIG["risk"].get("vix_sizing",[[20,1.0],[25,.75],[30,.5]]):
        if vix<=limit:
            return mult
    return .25


async def run(broker,ledger):
    fleet = Fleet(ledger,broker)
    while ledger.controls()["running"]:
        await fleet.bus.send(Event("Heartbeat","",{}))
        if session(fleet.clock())["status"]=="Open":
            try:
                await fleet.bus.send(Event("Rotation","",{}))
                await fleet.bus.send(Event("Poll","",{}))
            except (ValueError,KeyError,OSError,RuntimeError) as exc:
                with ledger.tx() as db:
                    ledger.event(db,fleet.clock(),"SystemAlert",detail={"reason":type(exc).__name__})
        await asyncio.sleep(5)
