"""Practice trading: any past session of the archive, replayed with pretend money.

The page asks for what was known at one moment of that day and gets nothing later: bars that had closed by then, and the radar's alerts
whose bar had closed. Orders, fills and results stay in the browser (static/practice-engine.js); they never reach the ledger.

The idea comes from pull request 6 by chethanchintu. Its version picked four companies a day knowing how the day went; this one shows
every alert the radar gave, so a day is no busier than it was."""
import re
from datetime import datetime, timedelta

from . import data, rustcore, service
from .market import CONFIG, IST

CASH = 250_000
SLIP = .0003                      # lost on every fill: the archive has no order books
LEAST = 30                        # stocks with 15-minute bars a session needs, as for the radar
WARM_UP = 16                      # sessions the radar needs before it can judge a bar
CONTEXT = 5                       # calendar days of bars before the day, for the chart
_DAYS = {"key":None,"value":[],"names":[]}
_ALERTS = {}


def _at(day, hour=0, minute=0):
    return datetime.fromisoformat(day).replace(hour=hour,minute=minute,tzinfo=IST)


def days(now=None):
    """Finished sessions with prices, newest first: [day, stocks]."""
    today = (now or datetime.now(IST)).date().isoformat()
    path = data.RUNTIME / "candles.db"
    if not path.exists():
        return []
    if _DAYS["key"]!=(str(path),today):
        with data.readonly(path) as db:
            found = db.execute("SELECT date(ts+19800,'unixepoch') d,count(DISTINCT symbol) FROM candles WHERE timeframe=15 GROUP BY d ORDER BY d").fetchall()
            names = [s for s, in db.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=15 ORDER BY symbol")]
        whole = [[d,n] for d,n in found if n>=LEAST and d<today and _at(d).weekday()<5]
        _DAYS.update(key=(str(path),today),value=whole[WARM_UP:][::-1],names=names)
    return _DAYS["value"]


def alerts(day):
    """Every alert of the session, without what followed it. Each was judged by its own bar and earlier sessions only."""
    from . import radar
    key = (str(data.RUNTIME),day)
    if key not in _ALERTS:
        end = _at(day,16)
        found = rustcore.run("radar",lambda: radar.python_scan(now=end),now=end.timestamp(),live={},rules=CONFIG["radar"])
        rows = found["alerts"] if found["day"]==day else []
        _ALERTS[key] = sorted(({"known":a["t"]+radar.BAR,**{k:a[k] for k in ("symbol","t","side","tier","price","volume")}} for a in rows),
                              key=lambda a:(a["known"],a["symbol"]))
        while len(_ALERTS)>8:
            del _ALERTS[next(iter(_ALERTS))]
    return _ALERTS[key]


def overview(now=None):
    fees = CONFIG["fees"]
    return {"days":days(now),"names":_DAYS["names"],"cash":CASH,"slip":SLIP,"flat":CONFIG["calendar"]["mis_flat"],
            "fees":{**fees["MIS"],**{k:fees[k] for k in ("brokerage_cap","exchange","sebi","ipft","gst")}}}


def replay(day, until, symbols, now=None):
    """What was known on `day` at `until` (seconds): alerts so far, and the closed bars of up to 8 stocks, by the minute where saved."""
    if day not in {d for d,_ in days(now)}:
        raise ValueError("Choose one of the listed sessions")
    start,moment = _at(day,9,15).timestamp(),float(until)
    if not start<=moment<=_at(day,15,30).timestamp():
        raise ValueError("Choose a time between 09:15 and 15:30")
    names = [s for s in dict.fromkeys(symbols) if s][:8]
    if not all(re.fullmatch(r"[A-Z0-9&-]{1,24}",s) for s in names):
        raise ValueError("Invalid symbol")
    known,bars = datetime.fromtimestamp(moment,IST),{}
    since = (_at(day)-timedelta(days=CONTEXT)).timestamp()
    with data.readonly(data.RUNTIME/"candles.db") as db:
        for symbol in names:
            end = _at(day,15,30)
            minutes = [b for b in service.records(symbol,"1m",limit=400,db=db,now=end) if b["t"]>=start]
            quarters = [b for b in service.records(symbol,"15m",limit=200,db=db,now=known) if b["t"]>=since]
            step = 60 if len(minutes)>=300 else 900
            today = [b for b in minutes if b["t"]+60<=moment] if step==60 else [b for b in quarters if b["t"]>=start]
            rows = [b for b in quarters if b["t"]<start]+today
            bars[symbol] = {"step":step,"bars":[[b[k] for k in ("t","o","h","l","c","v")] for b in rows]}
    return {"day":day,"until":moment,"alerts":[a for a in alerts(day) if a["known"]<=moment],"stocks":bars}
