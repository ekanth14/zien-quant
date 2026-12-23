"""Cache annual NSE cash reports separately from the broker archive."""
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import date, datetime
import hashlib
import io
import json
import math
import os
import re
import threading
import time
from urllib.error import HTTPError
from urllib.parse import quote
from urllib.request import Request

from . import corp_actions, service
from .market import IST, RUNTIME, adjusted_bars

ROOT = RUNTIME / "nse_history"
API = "https://www.nseindia.com/api/historicalOR/cm/equity"
local = threading.local()
stopped = threading.Event()


def parse(raw, start, end):
    reader = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not {"date","series","open","high","low","close","volume"} <= {k.strip().lower() for k in reader.fieldnames or []}:
        raise ValueError("unexpected CSV")
    rows = {}
    for rec in reader:
        r = {k.strip().lower():v.strip() for k,v in rec.items() if k and v}
        if r.get("series") != "EQ":
            continue
        d = datetime.strptime(r["date"],"%d-%b-%Y").date()
        if not start <= d <= end or d in rows:
            raise ValueError("duplicate or wrong date")
        o,h,l,c,v = [float(r[k].replace(",","")) for k in ("open","high","low","close","volume")]
        if not (0<l<=min(o,c)<=max(o,c)<=h and v>=0 and math.isfinite(o+h+l+c+v)):
            raise ValueError("invalid price or volume")
        ts = int(datetime(d.year,d.month,d.day,9,15,tzinfo=IST).timestamp())
        rows[d] = dict(t=ts,o=o,h=h,l=l,c=c,v=v,closed=True,source="NSE historical EQ")
    return rows


def save(path,raw):
    tmp = path.with_suffix(path.suffix+f".{os.getpid()}.tmp")
    tmp.write_bytes(raw)
    tmp.replace(path)


def download(sym,end):
    if not re.fullmatch("[A-Z0-9&-]{1,24}",sym):
        raise ValueError("Invalid symbol")
    folder = ROOT/sym
    folder.mkdir(parents=True,exist_ok=True)
    if not hasattr(local,"client"):
        local.client = corp_actions.NSE()
    client = local.client
    total,errors,empty = 0,[],0
    for y in range(end.year,1993,-1):
        if stopped.is_set():
            break
        start,last = date(y,1,1),min(date(y,12,31),end)
        path = folder/f"{last}.csv"
        url = (f"{API}?symbol={quote(sym,safe='')}&series=%5B%22EQ%22%5D"
               f"&from={start:%d-%m-%Y}&to={last:%d-%m-%Y}&csv=true")
        try:
            if path.exists():
                raw = path.read_bytes()
                rows = parse(raw,start,last)
            else:
                time.sleep(.32)
                if client.opener is None or time.time()-client.at>240:
                    client._open()
                with client.opener.open(Request(url,headers=corp_actions.HEADERS),timeout=18) as f:
                    raw = f.read(2_000_000)
                rows = parse(raw,start,last)
                if rows:
                    save(path,raw)
                    save(path.with_suffix(".json"),json.dumps(dict(url=url,sha256=hashlib.sha256(raw).hexdigest(),
                         count=len(rows),fetched=time.time())).encode())
            total += len(rows)
            empty = 0 if rows else empty+1
        except HTTPError as exc:
            errors.append((y,exc.code))
            if exc.code in (401,403,429):
                stopped.set()
        except (OSError,ValueError,KeyError) as exc:
            errors.append((y,str(exc)[:45]))
            if isinstance(exc,ValueError) and total and str(exc)=="unexpected CSV":
                empty += 1
        if empty>=2 or (len(errors)>=3 and not total):
            break
    print(sym,total,errors[:4],flush=True)


def symbols():
    names = {k.rsplit(".",2)[0] for k in service.read("promoted_strategies.json",{})}
    return list(dict.fromkeys(["INFY","HDFCBANK","RELIANCE",*sorted(names)]))


def annual_rows(sym,end):
    data = {}
    for path in sorted((ROOT/sym).glob("????-??-??.csv")):
        last = date.fromisoformat(path.stem)
        if last>end or last!=min(end,date(last.year,12,31)):
            continue
        manifest = json.loads(path.with_suffix(".json").read_bytes())
        raw = path.read_bytes()
        if (manifest["sha256"]!=hashlib.sha256(raw).hexdigest() or
                not manifest["url"].startswith(API+"?symbol="+quote(sym,safe="")+"&")):
            raise ValueError("History manifest mismatch")
        rows = parse(raw,date(last.year,1,1),last)
        if len(rows)!=manifest["count"]:
            raise ValueError("Incomplete annual file")
        data.update(rows)
    return dict(sorted(data.items()))


def actions(sym,end):
    path = ROOT/sym/f"actions-{end}.json"
    if not path.exists():
        start = date(1994,1,1)
        url,rows = corp_actions.NSE().actions(sym,start,end)
        save(path,json.dumps(dict(url=url,rows=rows,fetched=time.time(),start=str(start),end=str(end))).encode())
    doc = json.loads(path.read_bytes())
    if doc["end"]!=str(end) or not doc["url"].startswith("https://www.nseindia.com/api/corporates-corporateActions?"):
        raise ValueError("Action report mismatch")
    return doc["rows"]


def window(sym,raw,events,calendar,end):
    # The public action history begins in 2005 even when a 1994 start is requested.
    floor = date(2006,1,1)
    reasons = []
    adjustments = {}
    for item in events:
        if item.get("symbol")!=sym or item.get("series")!="EQ":
            continue
        if item.get("exDate") in ("-",None,""):
            continue
        d = datetime.strptime(item["exDate"],"%d-%b-%Y").date()
        if d<floor or d>end:
            continue
        subject = item["subject"].strip()
        subject = re.sub(r"(?i)^bonus-(?=\d)","Bonus ",subject)
        subject = re.sub(r"(?i)\bsplit\s+(?=Rs)","split from ",subject)
        subject = re.sub(r"(?i)\bdiv\b(?=\s*[- ]?\s*(?:rs|re|\d))","dividend",subject)
        status,event = corp_actions.parse(subject)
        if status=="block" or corp_actions.BLOCKING.search(subject):
            reasons.append((d,"unsupported corporate action"))
        elif event:
            adjustments[d,event["kind"]] = dict(date=str(d),**event)
    days = sorted(d for d in raw if d>=floor)
    if not days or days[-1]!=end:
        raise ValueError("Missing latest close")
    for d in calendar:
        if days[0]<d<=end and d not in raw:
            reasons.append((d,"missing session"))
    for prev,d in zip(days,days[1:]):
        ratio = math.prod(adjustments.get((d,k),{}).get("ratio",1) for k in ("split","bonus"))
        gap = raw[prev]["c"]/raw[d]["o"]/ratio
        if abs(math.log(gap)) > (.10 if ratio!=1 else .19):
            reasons.append((d,"unexplained overnight change"))
    cutoff = max(reasons,default=(floor,"action history floor"))
    keep = [raw[d] for d in days if d>=cutoff[0]]
    return adjusted_bars(keep,list(adjustments.values()),str(end)),[str(cutoff[0]),cutoff[1]]


def prepare():
    exchange = service.read("exchange.json",{})
    end = date.fromisoformat(exchange["session_date"])
    anchors = [set(annual_rows(sym,end)) for sym in ("INFY","RELIANCE","HDFCBANK")]
    calendar = set.union(*anchors)
    if any(sum(d.year==year for d in calendar)<210 for year in range(2006,end.year)):
        raise ValueError("Incomplete reference sessions")
    report = {}
    for sym in symbols():
        try:
            raw = annual_rows(sym,end)
            anchor = exchange["symbols"][sym]
            if anchor["series"]!="EQ" or abs(raw[end]["c"]-anchor["price"])>.005:
                raise ValueError("Latest NSE close mismatch")
            bars,cutoff = window(sym,raw,actions(sym,end),calendar,end)
            info = {"raw":len(raw),"first":str(min(raw)),"used":len(bars),"cutoff":cutoff,
                    "start":str(datetime.fromtimestamp(bars[0]["t"],IST).date()),"end":str(end)}
            save(ROOT/sym/"daily.json",json.dumps({**info,"bars":bars},allow_nan=False).encode())
            report[sym] = info
        except (ValueError,KeyError,OSError,IndexError) as exc:
            report[sym] = {"error":str(exc)[:90]}
    service.write("nse_history_report.json",report)
    print(len(report),sum(r.get("raw",0) for r in report.values()),sum(r.get("used",0) for r in report.values()),
          {s:r for s,r in report.items() if "error" in r})


def research_bars(sym,limit):
    if not re.fullmatch("[A-Z0-9&-]{1,24}",sym):
        return []
    try:
        path = ROOT/sym/"daily.json"
        doc = json.loads(path.read_bytes())
        if doc["end"]==service.read("exchange.json",{}).get("session_date"):
            return doc["bars"][-limit:]
    except (OSError,KeyError,ValueError):
        pass
    return []


if __name__ == "__main__":
    end = date.fromisoformat(service.read("exchange.json",{})["session_date"])
    with ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda s:download(s,end),symbols()))
    if not stopped.is_set():
        prepare()
