"""NSE's bulk and block deals, with the client's name. It only informs: nothing here places, sizes or blocks a trade.

A bulk deal is more than 0.5 % of a company's shares bought or sold by one client in a day; a block deal goes through NSE's window for
large trades. NSE publishes both in the evening. This is the only place where it says who traded, and only for trades of that size.
The idea comes from pull request 6 by chethanchintu."""
import csv
from datetime import datetime, timedelta
from io import StringIO
import math

from . import service
from .exchange import BASE, download
from .market import IST

FILES = {"bulk":"content/equities/bulk.csv","block":"content/equities/block.csv"}
STATE = "deals.json"
KEEP = 30                                                    # days of deals


def parse(text, kind):
    rows = []
    for raw in csv.DictReader(StringIO(text)):
        r = {(k or "").strip():(v or "").strip() for k,v in raw.items() if isinstance(v,str)}
        try:
            day = datetime.strptime(r["Date"],"%d-%b-%Y").date().isoformat()
            shares,price = (float(r[k].replace(",","")) for k in ("Quantity Traded","Trade Price / Wght. Avg. Price"))
        except (KeyError,ValueError):                        # "NO RECORDS", or a line that isn't a deal
            continue
        side = {"BUY":"bought","SELL":"sold"}.get(r.get("Buy/Sell","").upper())
        if side and r.get("Symbol") and r.get("Client Name") and math.isfinite(shares+price) and min(shares,price)>0:
            rows.append({"day":day,"kind":kind,"symbol":r["Symbol"].upper(),"name":r.get("Security Name",""),"client":r["Client Name"],
                         "side":side,"shares":int(shares),"price":price})
    return rows


def refresh(now=None, fetch=download):
    """Reads both files if it is time: every half hour while NSE publishes them (15:45 to 22:00), otherwise every six hours."""
    now,kept = now or datetime.now(IST),service.read(STATE,{})
    wait = 1800 if "15:45"<=now.strftime("%H:%M")<="22:00" else 6*3600
    if 0<=now.timestamp()-kept.get("tried",0)<wait:
        return None
    rows,problem = [],None
    for kind,path in FILES.items():
        try:
            rows += parse(fetch(BASE+path),kind)
        except (OSError,ValueError) as exc:
            problem = type(exc).__name__
    key = lambda r: (r["day"],r["kind"],r["symbol"],r["client"],r["side"])
    since = (now.date()-timedelta(days=KEEP)).isoformat()
    deals = {key(r):r for r in [*kept.get("rows",[]),*rows] if r["day"]>=since}
    service.write(STATE,{"tried":now.timestamp(),"read":kept.get("read") if problem else now.timestamp(),"problem":problem,
                         "rows":list(deals.values())})
    return len(rows)


def view():
    """The latest day's deals, the largest first. A client on both sides of a share was mostly trading, not building a stake."""
    kept = service.read(STATE,{})
    rows = kept.get("rows",[])
    day = max((r["day"] for r in rows),default=None)
    rows = [r for r in rows if r["day"]==day]
    sides = {}
    for r in rows:
        sides.setdefault((r["symbol"],r["client"]),set()).add(r["side"])
    rows = [{**r,"value":r["shares"]*r["price"],"both":len(sides[r["symbol"],r["client"]])>1} for r in rows]
    return {"day":day,"rows":sorted(rows,key=lambda r:-r["value"]),"read":kept.get("read"),"problem":kept.get("problem")}
