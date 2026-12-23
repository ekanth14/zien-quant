"""The Markets page's index board, from NSE's two public MCP servers (https://www.nseindia.com/nse-mcp). They need no login.

It only informs. NSE offers this data for information, not for trading, and the live values are 1 to 3 minutes late, so no bot may
use it (test_nse_mcp.py checks that). NSE is asked only while someone has the page open, and learns nothing but index names and dates."""
import json
import math
import threading
import urllib.request
from calendar import monthrange
from datetime import date, datetime, timedelta

from . import service
from .market import IST, session
from .scanner import last_close_date

DAILY = "https://mcp.nseindia.in/bhavcopy/cm/mcp"
LIVE = "https://mcp.nseindia.in/cmmkt/mcp"
STATE = "nse_indices.json"
RETRY = 900                                                  # seconds until the next try once the market has closed
EVERY = 60                                                   # NSE renews the live values once a minute
LIMIT = 2_000_000                                            # bytes in one answer
# (group, name in the daily file, name in the live feed)
BOARD = [("Market",a,b or a.upper()) for a,b in (
    ("Nifty 50",""),("Nifty Next 50",""),("Nifty Midcap 150",""),("Nifty Smallcap 250","NIFTY SMLCAP 250"),("Nifty 500",""))]
BOARD += [("Sector",a,b or a.upper()) for a,b in (
    ("Nifty Auto",""),("Nifty Bank",""),("Nifty Capital Markets","NIFTY CAPITAL MKT"),("Nifty Cement",""),("Nifty Chemicals",""),
    ("Nifty Consumer Durables","NIFTY CONSR DURBL"),("Nifty Energy",""),("Nifty Financial Services","NIFTY FIN SERVICE"),("Nifty FMCG",""),
    ("Nifty Healthcare Index","NIFTY HEALTHCARE"),("Nifty India Defence","NIFTY IND DEFENCE"),("Nifty Infrastructure","NIFTY INFRA"),
    ("Nifty IT",""),("Nifty Media",""),("Nifty Metal",""),("Nifty Oil & Gas","NIFTY OIL AND GAS"),("Nifty Pharma",""),
    ("Nifty Private Bank","NIFTY PVT BANK"),("Nifty PSU Bank",""),("Nifty Realty",""))]
VIX = "India VIX"
LOCK = threading.Lock()
WORKER = None


class Server:
    """One conversation with an MCP server over HTTP."""

    def __init__(self, url):
        self.url,self.session,self.count = url,None,0
        self._post("initialize",{"protocolVersion":"2025-06-18","capabilities":{},"clientInfo":{"name":"mcp-client","version":"1.0"}})
        self._post("notifications/initialized",notify=True)

    def _post(self, method, params=None, notify=False):
        self.count += 1
        body = {"jsonrpc":"2.0","method":method}
        if params is not None:
            body["params"] = params
        if not notify:
            body["id"] = self.count
        headers = {"Content-Type":"application/json","Accept":"application/json, text/event-stream","User-Agent":"mcp-client/1.0",
                   "MCP-Protocol-Version":"2025-06-18"}
        if self.session:
            headers["Mcp-Session-Id"] = self.session
        with urllib.request.urlopen(urllib.request.Request(self.url,json.dumps(body).encode(),headers),timeout=12) as response:
            raw = response.read(LIMIT+1)
            self.session = response.headers.get("Mcp-Session-Id") or self.session
        if len(raw)>LIMIT:
            raise ValueError("NSE's answer is too large")
        if notify:
            return None
        text = raw.decode("utf-8")
        if not text.lstrip().startswith("{"):                # an event stream: the last event is the answer
            text = next((line[5:] for line in reversed(text.splitlines()) if line.startswith("data:")),"")
        reply = json.loads(text)
        if "result" not in reply:
            raise ValueError("NSE refused the request")
        return reply["result"]

    def ask(self, tool, **arguments):
        """The tool's answer. NSE reports some of its errors as plain text or inside a normal answer."""
        result = self._post("tools/call",{"name":tool,"arguments":arguments})
        try:
            answer = json.loads(result["content"][0]["text"])
        except (KeyError,IndexError,TypeError,ValueError) as exc:
            raise ValueError("Unexpected answer from NSE") from exc
        if result.get("isError") or not isinstance(answer,dict) or "error" in answer:
            raise ValueError("NSE could not answer")
        return answer


def _number(value, scale=1):
    try:
        value = float(value)
    except (TypeError,ValueError):
        return None
    return round(value/scale,6) if math.isfinite(value) else None


def _positive(value):
    value = _number(value)
    return value if value and value>0 else None


def _earlier(day, months):
    year,month = divmod(day.year*12+day.month-1-months,12)
    return date(year,month+1,min(day.day,monthrange(year,month+1)[1]))


def _optional(work):
    """A part of the board that may be missing."""
    try:
        return work()
    except (OSError,ValueError,KeyError,TypeError,AttributeError):
        return None


def read_day():
    """The latest closing values, those of a week, a month and a year before, and how unusual the VIX and the P/E are."""
    nse = Server(DAILY)
    def closes(day):
        return {r["indexName"]:r for r in nse.ask("get_index_snapshot",date=day,filter="")["indices"]}
    snapshot = nse.ask("get_index_snapshot",date="",filter="")
    day = date.fromisoformat(snapshot["date"])
    rows = {r["indexName"]:{"last":_positive(r.get("close")),"change":_number(r.get("pctChange"),100),"pe":_positive(r.get("pe")),
                            "pb":_positive(r.get("pb")),"yield":_number(r.get("divYield"),100)} for r in snapshot["indices"]}
    if not rows.get("Nifty 50",{}).get("last"):
        raise ValueError("NSE's index list has no Nifty 50")
    names = [name for _,name,_ in BOARD]
    before = {}
    for key,then in (("w1",day-timedelta(days=7)),("m1",_earlier(day,1)),("y1",_earlier(day,12))):
        found = _optional(lambda: closes(then.isoformat())) or {}
        before[key] = {n:_positive(found[n].get("close")) for n in names if n in found}
    mood = _optional(lambda: _number(nse.ask("get_market_mood",date="")["india_vix"]["range"]["percentile"],100))
    def valuation():
        found = nse.ask("get_index_valuation",indexName="Nifty 50",months=24,date="")
        return {"above":_number(found["pe"]["percentile"],100),"since":date.fromisoformat(found["window_from"]).isoformat()}
    return {"day":day.isoformat(),"rows":{n:rows[n] for n in [*names,VIX] if n in rows},"before":before,"vix_above":mood,
            "valuation":_optional(valuation)}


def read_live():
    found = Server(LIVE).ask("cm_get_live_indices",group="",nameFilter="")
    when = datetime.strptime(found["nseTimestamp"],"%d-%b-%Y %H:%M:%S").replace(tzinfo=IST)
    names = {live:name for _,name,live in BOARD} | {VIX.upper():VIX}
    return {"day":when.date().isoformat(),"at":when.timestamp(),
            "rows":{names[r["indexName"]]:{"last":_positive(r.get("last")),"change":_number(r.get("percChange"),100)}
                    for group in found["indices"].values() for r in group if r.get("indexName") in names}}


def _wanted(kept, now):
    """Which parts to read now."""
    today,last = now.date().isoformat(),last_close_date(now)
    parts = []
    if last and kept.get("day","")<last.isoformat() and now.timestamp()-kept.get("tried_day",0)>=RETRY:
        parts.append("day")
    clock = now.strftime("%H:%M")
    if (session(now)["open"] and clock>="09:00" and kept.get("day","")<today
            and now.timestamp()-kept.get("tried_live",0)>=(EVERY if clock<"15:45" else RETRY)):
        parts.append("live")
    return parts


def due(now):
    return bool(_wanted(service.read(STATE,{}),now))


def refresh(now):
    """Reads what is due. True when all of it arrived; otherwise the earlier values stay."""
    kept,problem = service.read(STATE,{}),None
    for part in _wanted(kept,now):
        kept["tried_"+part] = now.timestamp()
        try:
            kept |= read_day() if part=="day" else {"live":read_live()}
        except (OSError,ValueError,KeyError,TypeError,AttributeError) as exc:
            problem = type(exc).__name__
    service.write(STATE,{**kept,"problem":problem})
    return problem is None


def board(now):
    kept = service.read(STATE,{})
    day,rows,live = kept.get("day"),kept.get("rows",{}),kept.get("live") or {}
    if live.get("day")!=now.date().isoformat() or (day or "")>=live["day"]:
        live = {}                                            # another day's, or the closing values are out
    def now_of(name):
        fresh = live.get("rows",{}).get(name) or {}
        return {**rows[name],**fresh} if fresh.get("last") else rows[name]
    out = []
    for group,name,_ in BOARD:
        if rows.get(name,{}).get("last"):
            row = now_of(name)
            then = {key:closes.get(name) for key,closes in kept["before"].items()}
            out.append({"group":group,"name":name,**row,**{key:row["last"]/close-1 if close else None for key,close in then.items()}})
    vix = now_of(VIX) if rows.get(VIX,{}).get("last") else None
    return {"day":day,"live":live.get("at"),"rows":out,"valuation":kept.get("valuation"),"problem":kept.get("problem"),
            "vix":vix and {"last":vix["last"],"change":vix["change"],"above":kept.get("vix_above")}}


def view(now=None):
    """The board as saved. When something newer is due, it is fetched behind the page's back."""
    global WORKER
    now = now or datetime.now(IST)
    with LOCK:
        if not (WORKER and WORKER.is_alive()) and due(now):
            WORKER = threading.Thread(target=refresh,args=(now,),name="nse-indices",daemon=True)
            WORKER.start()
            reading = True
        else:
            reading = bool(WORKER and WORKER.is_alive())
    return {**board(now),"reading":reading}
