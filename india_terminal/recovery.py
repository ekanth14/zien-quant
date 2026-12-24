"""Settles intraday positions that nobody could close, because there were no prices when they were due.

A PC that sleeps from 14:40 misses the square-off at 15:00. Without this, the position would be sold at the next morning's first price,
the night's jump included, while a broker would have closed it the same afternoon. So once the session has ended, and again at the next
open before anything else happens, the missing minutes are read from one-minute bars, and the position is closed at the first moment
its own rules ask for it. The usual engine does the closing, at that moment's time and price, so charges and records are as always.

- When one minute reaches both the stop and the target, the stop counts. A minute that opens beyond the stop closes at its open.
- A stop or a square-off gets a slightly worse price; a target is a resting order and gets its own.
- With prices up to the square-off but no buyers, a broker could not have closed it either: it waits for the next open, as before.
- Bars with a hole, or not published yet, settle nothing.

The idea and its rules come from pull request 6 by chethanchintu."""
import asyncio
from datetime import datetime, timedelta

from . import bigplayer, fastdesk, intraday
from .market import CONFIG, IST, session

HOLE = 180                                                   # seconds: the longest pause allowed between the bars
WORSE = .0002                                                # a stop or square-off, as in the study of the intraday rules
EVERY = timedelta(minutes=10)


def square_off(opened):
    """When a position opened at `opened` (ISO text) had to be closed."""
    hour,minute = map(int,CONFIG["calendar"]["mis_flat"].split(":"))
    return datetime.fromisoformat(opened).astimezone(IST).replace(hour=hour,minute=minute,second=0,microsecond=0)


def missed(opened, last_price, now):
    """Whether the session ended without a price at the square-off. `last_price`: the time of the last one."""
    end = square_off(opened)
    over = now.date()>end.date() or session(now)["status"] not in ("Open","Pre-open") and now>end
    return over and last_price<end.timestamp()


def moment(bars, since, lot, due):
    """(time, price, why) for the moment the position was first due, from one-minute bars after `since`. None when they cannot tell.

    `due(price, time)`: the reason to close at that price, or "". `lot`: its side, stop and target."""
    sign = -1 if lot.get("side")=="SHORT" else 1
    end,last = square_off(lot["opened"]).timestamp(),since
    for b in sorted(bars,key=lambda b: b["t"]):
        if b["t"]<since:                                   # the minute of the last price has partly been watched
            continue
        if b["t"]-last>HOLE or b["t"]>end+HOLE:
            return None
        at = datetime.fromtimestamp(b["t"],IST)
        why = due(b["o"],at)
        if why:
            return at,b["o"],why
        worst,best = (b["l"],b["h"]) if sign>0 else (b["h"],b["l"])
        middle = at+timedelta(seconds=30)
        if sign*(worst-lot["stop"])<=0:
            return middle,lot["stop"],"stop"
        if lot["target"] is not None and sign*(best-lot["target"])>=0:
            return middle,lot["target"],"target"
        last = b["t"]+60
    return None


class Recovery:
    def __init__(self, fleet):
        self.fleet,self.ledger = fleet,fleet.ledger
        self.asked = None                                  # when it last looked, and on which day of prices

    def open_lots(self, now):
        """Every position that missed its square-off: (stock, the time of its last price, lot, due, close). None of a book that has
        gone on to a later day: its records are not written backwards."""
        out,ledger = [],self.ledger

        def level(price, why, sign):
            """An order book with one price: the position's own for a target, else a little worse."""
            return [[price if why=="target" else intraday.grid(price*(1-sign*WORSE),sign<0),10**9]]

        def settle(book):
            def close(symbol, price, why, at, sign):
                side = level(price,"target" if book is not intraday else why,sign)       # those bots take off their own slippage
                book.trade(ledger,{symbol:{"price":price,"stamp":at.timestamp()}},{symbol:{"bids":side,"asks":side}},at)
            return close

        def main(symbol, price, why, at, sign):
            bar = {"t":at.timestamp(),**dict.fromkeys("ohlc",price)}
            ledger.quote(symbol,bar,at,lower=0.,upper=price*10,bids=level(price,why,sign))

        def due(p, price, at):
            return "target" if price>=p["target"] else "stop" if price<=p["stop"] or p.get("due") else "square_off" if session(at)["square_off"] else ""

        with ledger.tx() as db:
            latest = db.execute("SELECT max(day) FROM equity").fetchone()[0]
        for p in ledger.positions():
            if p["product"]=="MIS" and p["opened"][:10]>=(latest or "") and missed(p["opened"],p["last_bar"],now):
                out.append((p["symbol"],p["last_bar"],p,lambda price,at,p=p: due(p,price,at),main))
        for book,wallets in ((intraday,lambda w: [w]),*((b,lambda w: w["rules"].values()) for b in (bigplayer,fastdesk.Wallets))):
            try:
                w = book.wallet(ledger)
            except (ValueError,OSError,RuntimeError) as exc:      # one unreadable book does not keep the others waiting
                self.fleet.failed("missed square-off",exc)
                continue
            for own in wallets(w) if w else ():
                for symbol,lot in own["held"].items():
                    if lot["opened"][:10]==w["day"] and missed(lot["opened"],lot["stamp"],now):
                        out.append((symbol,lot["stamp"],lot,lambda price,at,w=w,lot=lot,book=book: book.due(w,lot,price,at),settle(book)))
        return out

    async def step(self):
        """Settles what the bars allow. The number of positions settled."""
        now = self.fleet.clock()
        if self.asked and self.asked.date()==now.date() and now-self.asked<EVERY or session(now)["status"]=="Pre-open":
            return 0
        self.asked,done,history = now,0,{}
        for symbol,since,lot,due,close in await asyncio.to_thread(self.open_lots,now):
            day = square_off(lot["opened"]).date()
            if symbol not in history:
                try:
                    bars = await asyncio.to_thread(self.fleet.broker.history,symbol,1,(now.date()-day).days+1)
                except (ValueError,OSError,RuntimeError) as exc:
                    self.fleet.failed(f"missed square-off of {symbol}",exc)
                    bars = []
                history[symbol] = [b for b in bars if datetime.fromtimestamp(b["t"],IST).date()==day]
            found = moment(history[symbol],since,lot,due)
            if found:
                at,price,why = found
                await asyncio.to_thread(close,symbol,price,why,at,-1 if lot.get("side")=="SHORT" else 1)
                with self.ledger.tx() as db:
                    self.ledger.event(db,now,"Recovered",symbol,{"at":at.isoformat(),"price":price,"why":why})
                done += 1
        return done
