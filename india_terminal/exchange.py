"""Import date-stamped NSE cash-market reports without a broker session."""
import argparse
import csv
from datetime import date, datetime
from io import StringIO
import math
from pathlib import Path
from urllib.request import Request, urlopen
from .market import IST
from . import service

BASE = "https://nsearchives.nseindia.com/"


def download(url):
    req = Request(url,headers={"User-Agent":"ZienIndia/1.0","Accept":"text/csv"})
    with urlopen(req,timeout=15) as response:
        raw = response.read(8_000_001)
    if len(raw)>8_000_000:
        raise ValueError("Exchange report exceeded 8 MB")
    return raw.decode("utf-8-sig")


def parse_bhav(text,day):
    result = {}
    for raw in csv.DictReader(StringIO(text),skipinitialspace=True):
        r = {k.strip():v.strip() for k,v in raw.items() if k and v is not None}
        if r.get("SERIES") not in ("EQ","BE","BZ"):
            continue
        if datetime.strptime(r["DATE1"],"%d-%b-%Y").date()!=day:
            raise ValueError("Bhavcopy session date mismatch")
        price,prev = float(r["CLOSE_PRICE"]),float(r["PREV_CLOSE"])
        if min(price,prev)<=0 or not math.isfinite(price+prev):
            continue
        if r["SYMBOL"] in result and result[r["SYMBOL"]]["series"]=="EQ":
            continue
        result[r["SYMBOL"]] = {"price":price,"change":price/prev-1,"turnover":float(r["TURNOVER_LACS"])*100000,
            "delivery_pct":float(r["DELIV_PER"]) if r["DELIV_PER"] not in ("","-") else None,
            "series":r["SERIES"],"source":"NSE full bhavcopy · closing price",
            "as_of":datetime.combine(day,datetime.min.time(),IST).replace(hour=15,minute=35).timestamp()}
    if not result:
        raise ValueError("No recognised NSE bhavcopy records")
    return result


def parse_surveillance(text):
    records = {}
    for r in csv.reader(StringIO(text)):
        if len(r)<19 or r[4].strip() not in ("EQ","BE","BZ"):
            continue
        values = [r[i].strip() for i in (5,6,9,18)]
        if not all(v.isdigit() for v in values):
            continue
        records[r[1].strip()] = {"surveillance":r[3].strip()!="A" or any(v!="100" for v in values)}
    if not records:
        raise ValueError("Unrecognised REG_IND schema")
    return records


def refresh(day,folder=None,fetch=download):
    names = [("sec_bhavdata_full_"+day.strftime("%d%m%Y")+".csv","products/content/"),
             ("REG_IND"+day.strftime("%d%m%y")+".csv","archives/equities/mkt/")]
    def report(name,prefix):
        return (folder/name).read_text(encoding="utf-8-sig") if folder else fetch(BASE+prefix+name)
    rows = parse_bhav(report(*names[0]),day)
    try:
        flags = parse_surveillance(report(*names[1]))
    except (OSError,ValueError):
        flags = {}
    for symbol,row in rows.items():
        row.update(flags.get(symbol,{}))
    payload = {"session_date":day.isoformat(),"symbols":rows,"surveillance_available":bool(flags),
               "sources":[BASE+p+n for n,p in (names if flags else names[:1])]}
    service.write("exchange.json",payload)
    return len(rows)


def membership(folder=None,fetch=download):
    today = datetime.now(IST).date()
    specs = {"nifty_member":"content/indices/ind_nifty50list.csv","fo":"content/fo/fo_mktlots.csv"}
    members = {}
    for key,path in specs.items():
        content = (folder/Path(path).name).read_text(encoding="utf-8-sig") if folder else fetch(BASE+path)
        reader = csv.DictReader(StringIO(content))
        rows = [{k.strip().upper():v.strip() for k,v in row.items() if k and v is not None} for row in reader]
        if key=="nifty_member":
            symbols = {r["SYMBOL"] for r in rows if r.get("SERIES")=="EQ" and r.get("ISIN CODE")}
            if len(symbols)!=50:
                raise ValueError("Incomplete Nifty 50 constituent file")
        else:
            month = today.strftime("%b-%y").upper()
            symbols = {r["SYMBOL"] for r in rows if r.get(month,"").isdigit() and int(r[month])>0}
            if not symbols:
                raise ValueError("Missing current F&O contract month")
        members[key] = sorted(symbols)
    service.write("membership.json",{"date":today.isoformat(),"members":members,"sources":specs})
    return {key:len(value) for key,value in members.items()}


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("date",nargs="?",type=date.fromisoformat)
    parser.add_argument("--membership",action="store_true",help="Import the current Nifty 50 and F&O lists")
    parser.add_argument("--folder",type=Path,help="Folder containing the two original date-stamped CSVs")
    args=parser.parse_args()
    if args.membership:
        print(membership(args.folder))
    elif args.date:
        print(refresh(args.date,args.folder),"NSE records")
    else:
        parser.error("Supply a session date or --membership")
