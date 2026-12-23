"""Import date-stamped NSE cash-market reports without a broker session."""
import argparse
import csv
import json
from datetime import date, datetime, timedelta
from io import BytesIO, StringIO
from urllib.error import HTTPError
from zipfile import ZipFile, BadZipFile
import math
from pathlib import Path
from urllib.request import Request, urlopen
from .market import IST
from . import service

BASE = "https://nsearchives.nseindia.com/"
HOLIDAYS = "https://www.nseindia.com/api/holiday-master?type=trading"


def refresh_calendar(year,fetch=None):
    from .market import apply_calendar, holiday_dates
    url = HOLIDAYS if year == datetime.now(IST).year else HOLIDAYS+f"&year={year}"
    payload = json.loads((fetch or _bytes)(url))
    holiday_dates(payload,year)
    service.write(f"nse_calendar_{year}.json",{"CM":payload["CM"],"source":url})
    return apply_calendar(payload,year)


def _bytes(url):
    req = Request(url,headers={"User-Agent":"ZienIndia/1.0","Accept":"text/csv"})
    with urlopen(req,timeout=15) as response:
        raw = response.read(8_000_001)
    if len(raw)>8_000_000:
        raise ValueError("Exchange report exceeded 8 MB")
    return raw


def udiff_url(day):
    return BASE + f"content/cm/BhavCopy_NSE_CM_0_0_0_{day:%Y%m%d}_F_0000.csv.zip"


def udiff(raw, day):
    """NSE final cash report. Delivery volume is published separately."""
    try:
        with ZipFile(BytesIO(raw)) as z:
            entry = z.getinfo(udiff_url(day).split("/")[-1][:-4])
            if entry.file_size > 8_000_000:
                raise ValueError("Oversized NSE report")
            text = z.read(entry).decode("utf-8-sig")
    except (BadZipFile, KeyError) as exc:
        raise ValueError("Unexpected NSE archive") from exc
    out = StringIO()
    writer = csv.writer(out)
    writer.writerow("SYMBOL SERIES DATE1 PREV_CLOSE OPEN_PRICE HIGH_PRICE LOW_PRICE CLOSE_PRICE TTL_TRD_QNTY TURNOVER_LACS DELIV_PER FORMAT".split())
    for r in csv.DictReader(StringIO(text)):
        if r.get("SctySrs") not in ("EQ","BE","BZ"):
            continue
        if r.get("TradDt") != day.isoformat() or r.get("Sgmt") != "CM" or r.get("Src") != "NSE":
            raise ValueError("Unexpected UDiFF session")
        try:
            prev,o,h,l,c,v,value = (float(r[k]) for k in
                ("PrvsClsgPric","OpnPric","HghPric","LwPric","ClsPric","TtlTradgVol","TtlTrfVal"))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid UDiFF row") from exc
        if not (math.isfinite(prev+o+h+l+c+v+value) and min(prev,l)>0 and
                l<=min(o,c)<=max(o,c)<=h and min(v,value)>=0 and r.get("TckrSymb")):
            continue
        writer.writerow([r["TckrSymb"],r["SctySrs"],day.strftime("%d-%b-%Y"),prev,o,h,l,c,v,value/100000,"-","UDIFF"])
    return out.getvalue()


def download(url):
    try:
        return _bytes(url).decode("utf-8-sig")
    except HTTPError as exc:
        if exc.code != 404 or not url.startswith(BASE+"products/content/sec_bhavdata_full_"):
            raise
        day = datetime.strptime(url.split("_")[-1],"%d%m%Y.csv").date()
        return udiff(_bytes(udiff_url(day)),day)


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
            "series":r["SERIES"],"source":"NSE UDiFF · closing price" if r.get("FORMAT")=="UDIFF" else "NSE full bhavcopy · closing price",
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


# NSE moved the daily surveillance indicator (REG_IND) from archives/equities/mkt/ to content/cm/ (2026).
SURVEILLANCE_PATHS = ("content/cm/","archives/equities/mkt/")


def surveillance(day,fetch=download):
    """Parsed REG_IND surveillance flags for one session and the URL they came from (current path first)."""
    name,error = "REG_IND"+day.strftime("%d%m%y")+".csv",None
    for prefix in SURVEILLANCE_PATHS:
        try:
            return parse_surveillance(fetch(BASE+prefix+name)),prefix
        except (OSError,ValueError) as exc:
            error = exc
    raise ValueError("NSE surveillance indicator unavailable") from error


def bands(day,fetch=download,lookback=6):
    """NSE price bands (circuit %) per EQ/BE/BZ symbol from the daily 'CM - Price Band complete list'.
    None means 'No Band' (F&O stocks: dynamic bands, initially 10 %). Tries `day`, then earlier days."""
    for back in range(lookback):
        d = day-timedelta(days=back)
        try:
            text = fetch(BASE+"content/equities/sec_list_"+d.strftime("%d%m%Y")+".csv")
        except (OSError,ValueError):
            continue
        out = {}
        for r in csv.reader(StringIO(text)):
            if len(r)<4 or r[1].strip() not in ("EQ","BE","BZ"):
                continue
            band = r[3].strip()
            try:
                out[r[0].strip()] = None if band.lower()=="no band" else float(band)
            except ValueError:
                continue
        if out:
            return out
    raise ValueError("NSE price band list unavailable")


def refresh(day,folder=None,fetch=download):
    names = [("sec_bhavdata_full_"+day.strftime("%d%m%Y")+".csv","products/content/"),
             ("REG_IND"+day.strftime("%d%m%y")+".csv",SURVEILLANCE_PATHS[0])]
    def report(name,prefix):
        return (folder/name).read_text(encoding="utf-8-sig") if folder else fetch(BASE+prefix+name)
    rows = parse_bhav(report(*names[0]),day)
    try:
        if folder:
            flags = parse_surveillance(report(*names[1]))
        else:
            flags,prefix = surveillance(day,fetch)
            names[1] = (names[1][0],prefix)
    except (OSError,ValueError):
        flags = {}
    for symbol,row in rows.items():
        row.update(flags.get(symbol,{}))
    payload = {"session_date":day.isoformat(),"symbols":rows,"surveillance_available":bool(flags),
               "sources":[BASE+p+n for n,p in (names if flags else names[:1])]}
    if next(iter(rows.values()))["source"].startswith("NSE UDiFF"):
        payload["sources"][0] = udiff_url(day)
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
