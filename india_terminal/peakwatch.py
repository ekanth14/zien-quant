"""Has a sharp rise reached its top? It only informs: nothing here places, sizes or blocks a trade.

A spike starts when a minute closes at least 3 % above the lowest price of the hour before. Nobody can know the top while it is being
made, so a call comes after it: the share has given back a third of the rise, three minutes have passed without a new high, and the
volume of the last five minutes is at most 60 % of the spike's busiest five. The strict call drops the volume rule. It asks for a close
below the day's average price and a bounce that failed, before 12:30. A new high proves a call wrong; a fall to half of the rise proves
it right.

The rules and the study behind STUDY come from pull request 6 by chethanchintu. Rust (rust/src/peakwatch.rs) does the work;
`python_cards` is the reference. `Watch` collects the prices while the paper fleet runs, and sums up the order books that come with
them for the radar."""
from contextlib import closing
from datetime import datetime
import json
import sqlite3
import time
from pathlib import Path

from . import data, moneyflow, rustcore, service
from .market import CONFIG, IST, session

EARLY = {"rise": .03, "hour": 60, "back": .33, "late": .75, "wait": 3, "fade": .6, "average": False, "bounce": None, "from": 560, "until": 870}
STRICT = {**EARLY, "fade": None, "average": True, "bounce": .2, "until": 750}
END = 930                                                    # minutes after midnight: 15:30
PAUSE = 60                                                   # minutes without a new high or call after which a card rests
KEEP = 60                                                    # days of samples
KEEP_BOOKS = 400                                             # days of order-book sums: one small row a share and quarter hour
TICKS = "radar_ticks.db"
STUDY = json.loads(Path(__file__).with_name("peakwatch_study.json").read_text(encoding="utf-8"))


def _minute(t):
    at = datetime.fromtimestamp(t,IST)
    return at.hour*60+at.minute


def minutes(samples):
    """One-minute bars [t, open, high, low, close, volume] from (t, price, day's volume, day's high, day's low) in time order. A day's
    high or low that moved between two samples was made in that minute."""
    bars,before = [],(None,None,None)
    for t,price,volume,high,low in samples:
        if not price or price<=0:
            continue
        start = int(t//60)*60
        traded = 0.0 if None in (volume,before[0]) else max(0.0,volume-before[0])
        top = high if high and before[1] and high>before[1] and high>price else price
        bottom = low if low and before[2] and low<before[2] and low<price else price
        if bars and bars[-1][0]==start:
            b = bars[-1]
            b[2],b[3],b[4],b[5] = max(b[2],top),min(b[3],bottom),price,b[5]+traded
        else:
            bars.append([start,price,top,bottom,price,traded])
        before = (before[0] if volume is None else volume,high or before[1],low or before[2])
    return bars


def spikes(bars, rule):
    """Every spike of a day with its calls, judged minute by minute with what was known at each close."""
    five = [sum(b[5] for b in bars[max(0,i-4):i+1]) for i in range(len(bars))]
    found,now,value,volume = [],None,0.0,0.0
    for i,(t,_,high,low,close,traded) in enumerate(bars):
        value,volume,clock = value+(high+low+close)/3*traded,volume+traded,_minute(t)
        average = value/volume if volume>0 else close
        if now is None:
            if not rule["from"]<=clock<rule["until"]:
                continue
            start = min(range(max(0,i-rule["hour"]),i+1),key=lambda j: (bars[j][3],-j))      # the last minute at the low
            base = bars[start][3]
            if close>=base*(1+rule["rise"]):
                top = max(range(start,i+1),key=lambda j: bars[j][2])
                now = {"start":t,"base":base,"base_t":bars[start][0],"top":bars[top][2],"top_t":bars[top][0],"state":"rising","calls":[],
                       "t":t,"price":close,"back":0.0,"since":0,"fade":None}
                first,peak = start,top
                found.append(now)
            continue
        call = now["calls"][-1] if now["calls"] and now["calls"][-1]["outcome"] is None else None
        if high>now["top"]:
            if call:
                call.update(outcome="new high",ended=t)
                call = None
            now.update(top=high,top_t=t,state="rising")
            peak = i
        rise = now["top"]-now["base"]
        back = (now["top"]-close)/rise
        if call and close<=now["base"]+.5*rise:
            call.update(outcome="held",ended=t)
            call = None
            now["state"] = "held"
        busiest = max(five[first:peak+1])
        fade = five[i]/busiest if busiest>0 else None
        since = (t-now["top_t"])//60
        now.update(t=t,price=close,back=back,since=since,fade=fade)
        if close<=now["base"] or clock>=END:
            now["state"] = "back at the start" if close<=now["base"] else "session over"
            now = None
            continue
        after,bounce = bars[peak+1:i+1],0.0
        if len(after)>=3:
            lowest = min(range(len(after)),key=lambda j: after[j][3])
            if lowest<len(after)-1:
                bounce = (max(b[2] for b in after[lowest+1:])-after[lowest][3])/rise
        if (now["state"]=="rising" and clock<rule["until"] and rule["back"]<=back<rule["late"] and since>=rule["wait"]
                and (rule["fade"] is None or fade is not None and fade<=rule["fade"]) and (not rule["average"] or close<average)
                and (rule["bounce"] is None or bounce>=rule["bounce"])):
            now["calls"].append({"t":t,"price":close,"top":now["top"],"half":now["base"]+.5*rise,"back":back,"outcome":None,"ended":None})
            now["state"] = "called"
    return found


def card(bars):
    """The day's latest spike with its last early and strict call, or None when the share had no spike."""
    early,strict = spikes(bars,EARLY),spikes(bars,STRICT)
    if not early:
        return None
    now = early[-1]
    same = next((s for s in strict if s["start"]==now["start"]),None)
    calls = {"early":now["calls"][-1] if now["calls"] else None,"strict":same["calls"][-1] if same and same["calls"] else None}
    state = now["state"]
    if state in ("rising","called","held") and calls["strict"] and calls["strict"]["outcome"] is None:
        state = "confirmed"
    newest = max([now["top_t"],*(c["t"] for c in calls.values() if c)])
    paused = newest+60*PAUSE if state in ("rising","called","confirmed") and now["t"]-newest>=60*PAUSE else None
    last = next((c for c in calls.values() if c and c["outcome"]!="new high"),None)
    dip = {"from":last["price"],"to":now["base"]+.4*(now["top"]-now["base"]),"line":now["base"]*.998} if last else None
    return {**{k:now[k] for k in ("start","base","base_t","top","top_t","t","price","back","since","fade")},"state":state,**calls,
            "paused":paused,"dip":dip,"spikes":len(early),"calls":sum(len(s["calls"]) for s in early),
            "wrong":sum(c["outcome"]=="new high" for s in early for c in s["calls"]),"confirmed":sum(len(s["calls"]) for s in strict)}


def _path():
    return service.STATE / TICKS


def python_cards(symbols, day):
    found = {}
    if _path().exists():
        start = datetime.fromisoformat(day).replace(tzinfo=IST).timestamp()
        with data.readonly(_path()) as db:
            for symbol in symbols:
                rows = db.execute("SELECT t,price,volume,high,low FROM ticks WHERE symbol=? AND t>=? AND t<? ORDER BY t",(symbol,start,start+86400))
                spike = card(minutes(tuple(r) for r in rows))
                if spike:
                    found[symbol] = spike
    return found


def cards(symbols, day):
    """{symbol: card} for the shares that had a spike on that day."""
    return rustcore.run("peaks",lambda: python_cards(symbols,day),symbols=list(symbols),day=day,early=EARLY,strict=STRICT)


def group(card):
    """The kind of spike the study counted: how long it ran, and when its top was made."""
    run,clock = (card["top_t"]-card["base_t"])/60,_minute(card["top_t"])
    return ("fast" if run<=20 else "steady" if run<=60 else "slow")+"/"+("morning" if clock<630 else "midday" if clock<750 else "afternoon")


def past(card):
    """What earlier calls on spikes like this one did in the study: how many, and the share that held."""
    kind,out = group(card),{}
    for name,study in (("early",STUDY),("strict",STUDY["confirmed"])):
        same = study["groups"].get(kind)
        row = same if same and same["n"]>=30 else study
        out[name] = {"kind":kind if row is same else None,"calls":row["n"],"held":row["held_share"]}
    return out


def book_facts(samples, rules):
    """(samples, lean, flow) of the order books of one quarter hour, or None when too few of them were good enough. `samples`: (time,
    best bid, its shares, best ask, its shares, rupees on all five bids, rupees on all five asks).

    lean: how much more money waits on the buyers' side, from -1 to 1, on average.
    flow: how much faster the best bid grew than the best offer, in usual sizes of the best level a minute. This is the order flow
    imbalance of Cont, Kukanov and Stoikov (2014), from two looks a minute where they had every change, so it is much coarser."""
    good = [s for s in samples if 0<s[1]<s[3] and (s[3]-s[1])/((s[3]+s[1])/2)<=rules["spread"] and min(s[1]*s[2],s[3]*s[4])>=rules["depth"]]
    if len(good)<rules["samples"]:
        return None
    lean = sum((s[5]-s[6])/(s[5]+s[6]) for s in good)/len(good)
    grown,seconds = 0,0.0
    for (t,bid,wanted,ask,offered,*_),(t2,bid2,wanted2,ask2,offered2,*_) in zip(good,good[1:]):
        if t2-t<=150:
            seconds += t2-t
            grown += (wanted2 if bid2>=bid else 0)-(wanted if bid2<=bid else 0)-(offered2 if ask2<=ask else 0)+(offered if ask2>=ask else 0)
    usual = sum((s[2]+s[4])/2 for s in good)/len(good)
    return len(good),lean,grown/usual/(seconds/60) if seconds else 0.0


class Watch:
    """Samples the radar's shares every half minute, or every minute when that takes several requests."""

    def __init__(self):
        self.day,self.names,self.at,self.every = None,[],0.0,30
        self.bar,self.books = None,{}                        # the running quarter hour and its order books

    def due(self, now):
        return CONFIG["radar"]["live"] and now.timestamp()-self.at>=self.every and session(now)["status"]=="Open"

    def step(self, broker, now):
        from . import radar
        self.at,day = now.timestamp(),now.date().isoformat()
        if day!=self.day:
            self.day,self.names = day,radar.watched(now)
            store([],drop=now.timestamp()-86400*KEEP)
        batch = 50 if getattr(broker,"name","")=="FYERS" else int(getattr(broker,"quote_batch",50) or 50)
        self.every = 30 if batch>=len(self.names) else 60
        rows,books,tickers = {},{},[f"NSE:{s}-EQ" for s in self.names]
        for i in range(0,len(tickers),batch):
            some,theirs = moneyflow.rows_and_books(broker,tickers[i:i+batch])
            rows.update(some)
            books.update(theirs)
        store([(t[4:-3],now.timestamp(),r[0],r[6],r[2],r[3]) for t,r in rows.items() if r[0]])
        self.note(books,now.timestamp())

    def note(self, books, t):
        """Keeps the order books until their quarter hour is over, and then what they said."""
        bar = int(t//900*900)
        if bar!=self.bar:
            facts = {s:book_facts(rows,CONFIG["radar"]["book"]) for s,rows in self.books.items()}
            if any(facts.values()):
                store_books([(s,self.bar,*f) for s,f in facts.items() if f])
            self.bar,self.books = bar,{}
        for ticker,b in books.items():
            if b["bids"] and b["asks"]:
                worth = [float(sum(p*n for p,n in side)) for side in (b["bids"],b["asks"])]
                self.books.setdefault(ticker[4:-3],[]).append((t,*b["bids"][0],*b["asks"][0],*worth))


def store_books(rows):
    with closing(sqlite3.connect(_path(),timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS books (symbol TEXT, t INTEGER, samples INTEGER, lean REAL, flow REAL, PRIMARY KEY (symbol, t)) "
                   "WITHOUT ROWID")
        db.execute("DELETE FROM books WHERE t<?",(rows[0][1]-86400*KEEP_BOOKS,))
        db.executemany("INSERT OR REPLACE INTO books VALUES (?,?,?,?,?)",rows)


def books():
    """{(symbol, bar): (samples, lean, flow)}, everything that `store_books` kept."""
    if not _path().exists():
        return {}
    with data.readonly(_path()) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='books'").fetchone():
            return {}
        return {(s,t):(n,lean,flow) for s,t,n,lean,flow in db.execute("SELECT symbol,t,samples,lean,flow FROM books")}


def store(rows, drop=None):
    service.STATE.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(_path(),timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS ticks (symbol TEXT, t REAL, price REAL, volume REAL, high REAL, low REAL, "
                   "PRIMARY KEY (symbol, t)) WITHOUT ROWID")
        if drop:
            db.execute("DELETE FROM ticks WHERE t<?",(drop,))
        db.executemany("INSERT OR REPLACE INTO ticks VALUES (?,?,?,?,?,?)",rows)


def extremes(start, end):
    """{symbol: (highest, lowest price)} between two moments, from the samples and from a day's high or low that moved in between."""
    if not _path().exists():
        return {}
    with data.readonly(_path()) as db:
        rows = db.execute("SELECT symbol,max(price),min(price),min(high),max(high),max(low),min(low) FROM ticks WHERE t>=? AND t<=? "
                          "GROUP BY symbol",(start,end)).fetchall()
    return {s:(max(top,risen) if high and risen>high else top,min(bottom,fallen) if fallen and fallen<low else bottom)
            for s,top,bottom,high,risen,low,fallen in rows}
