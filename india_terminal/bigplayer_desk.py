"""Runs the Big Player Bot (bigplayer.py) inside the paper fleet: hands it the radar's newest strong alerts and watches its positions.

It has its turn after every other book, and none of its problems can hold them up."""
import asyncio

from . import bigplayer, margins, moneyflow, radar, service
from .market import CONFIG, session

BAR = radar.BAR


class Desk:
    BOT = bigplayer.BOT                                    # whose wallets: the fast desk uses the same ones

    def __init__(self, fleet):
        self.fleet,self.ledger = fleet,fleet.ledger
        self.wallet = None
        self.quarter = None                                # the last quarter hour whose alerts it has answered

    async def begin(self):
        self.wallet = await asyncio.to_thread(bigplayer.wallet,self.ledger,self.BOT)

    def held(self):
        """{stock: its positions}, over all rules."""
        out = {}
        for r in (self.wallet or {}).get("rules",{}).values():
            for symbol,lot in r["held"].items():
                out.setdefault(symbol,[]).append(lot)
        return out

    def symbols(self):
        return list(self.held())

    async def trade(self, quotes):
        """Marks the positions and closes those that are due."""
        held = self.held()
        if not held:
            return
        now,prices,books = self.fleet.clock(),{},{}
        for symbol,lots in held.items():
            quote = quotes.get(f"NSE:{symbol}-EQ")
            if not quote:
                continue
            prices[symbol] = quote
            if any(bigplayer.due(self.wallet,lot,quote["price"],now) for lot in lots):
                try:
                    book = await self.fleet.book(f"NSE:{symbol}-EQ",0)
                except ValueError:                         # one-sided at a circuit limit: marked now, tried again at the next poll
                    continue
                books[symbol] = {"bids":book.get("bids"),"asks":book.get("asks")}
        await asyncio.to_thread(bigplayer.trade,self.ledger,prices,books,self.fleet.clock(),self.BOT)
        await self.begin()

    async def look(self, policy):
        """Answers the strong alerts of the quarter hour that the radar has just read. `policy`: scanner reasons that are a matter of
        taste, such as a weak market, and not of whether the stock can be traded."""
        watch = self.fleet.radar
        quarter = watch and watch.quarter
        if not quarter or quarter==self.quarter or not self.wallet or self.wallet["stopped"]:
            return
        self.quarter,now = quarter,self.fleet.clock()
        if session(now)["status"]!="Open" or now.strftime("%H:%M")>=CONFIG["bigplayer"]["last_entry"]:
            return
        live = service.read(radar.LIVE,{}).get("bars",{})
        found = await asyncio.to_thread(radar.scan,live)
        strong = [a for a in found["alerts"] if a["t"]==quarter-BAR and a["tier"]=="big"]
        if not strong:
            return
        rows = {r["symbol"]:r for r in (service.scan_cached() or await asyncio.to_thread(service.scan))["rows"]}
        listed = margins.table(now.timestamp())
        for a in sorted(strong,key=lambda a:-a["unusual"])[:CONFIG["bigplayer"]["alerts"]]:
            symbol = a["symbol"]
            if symbol in rows:
                alert = await asyncio.to_thread(self.facts,a,live.get(symbol,[]))
                market,_ = await self.fleet.market(symbol,rows[symbol],[],1.0)
                market.update(exclusions=[r for r in market["exclusions"] if r not in policy],leverage=listed.get(symbol))
                await asyncio.to_thread(bigplayer.alert,self.ledger,alert,market,self.fleet.clock())
        await self.begin()

    def facts(self, a, bars):
        """What the rules ask about an alert. What can't be found out stays None, and the rules that need it do nothing."""
        symbol,ticker = a["symbol"],f"NSE:{a['symbol']}-EQ"
        midnight = self.fleet.clock().replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
        daily = [b for b in service.records(symbol,"1d",40) if b["t"]<midnight]
        own = next((b for b in bars if b[0]==a["t"]),None)
        out = {k:a[k] for k in ("symbol","t","side","price")}
        out.update(open=own[1] if own else None,range=bigplayer.usual_range(daily),average=None,smooth=None)
        for key,ask in (("average",lambda: moneyflow.quote_rows(self.fleet.broker,[ticker]).get(ticker,[None]*7)[5]),
                        ("smooth",lambda: bigplayer.straight([b for b in self.fleet.broker.history(symbol,1,1) if a["t"]<=b["t"]<a["t"]+BAR]))):
            try:
                out[key] = ask()
            except (ValueError,OSError,RuntimeError):
                pass
        return out
