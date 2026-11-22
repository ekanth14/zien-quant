"""Import documented corporate actions and export an auditable raw/adjusted price series."""
import argparse
import csv
from datetime import date
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit

from . import data, service
from .market import INTERVALS, adjusted_bars


def validate(symbol, report):
    if not re.fullmatch(r"[A-Z0-9&-]{1,24}",symbol):
        raise ValueError("Invalid NSE symbol")
    if report.get("symbol")!=symbol or not isinstance(report.get("events"),list):
        raise ValueError("Supply matching symbol and an events list")
    start,end = (date.fromisoformat(report[key]) for key in ("verified_from","verified_to"))
    if start>end or not urlsplit(report.get("source","")).hostname:
        raise ValueError("Supply a coverage interval and the source URL")
    seen = set()
    events = []
    for raw in report["events"]:
        when = date.fromisoformat(raw["date"])
        kind = raw["kind"]
        if not start<=when<=end or kind not in ("split","bonus","dividend") or (when,kind) in seen:
            raise ValueError("Duplicate or invalid corporate action")
        event = {"date":when.isoformat(),"kind":kind}
        if kind!="dividend":
            ratio = float(raw["ratio"])
            if not math.isfinite(ratio) or ratio<=0:
                raise ValueError("Ratio must be finite and positive (shares after / shares before)")
            event["ratio"] = ratio
        events.append(event)
        seen.add((when,kind))
    return {"source":report["source"],"verified_from":start.isoformat(),"verified_to":end.isoformat(),
            "events":sorted(events,key=lambda e:e["date"])}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("symbol")
    parser.add_argument("--import-json",type=Path,help="Coverage dates, source URL and dated split/bonus/dividend events")
    parser.add_argument("--export-csv",type=Path,help="New file for raw and adjusted bars side by side")
    parser.add_argument("--as-of",type=date.fromisoformat,default=date.today())
    parser.add_argument("--interval",choices=tuple(k for k in INTERVALS if k!="1wk"),default="1d")
    args = parser.parse_args()
    if not args.import_json and not args.export_csv:
        parser.error("Choose --import-json or --export-csv")
    reports = service.read("corporate_actions.json",{})
    if args.import_json:
        report = validate(args.symbol,json.loads(args.import_json.read_text(encoding="utf-8-sig")))
        reports[args.symbol] = report
        service.write("corporate_actions.json",reports)
        print("Recorded coverage",report["verified_from"],"through",report["verified_to"])
    if args.export_csv:
        report = reports.get(args.symbol)
        if report is None:
            raise ValueError("Import documented corporate-action coverage first")
        cutoff = args.as_of.isoformat()
        if not report["verified_from"]<=cutoff<=report["verified_to"]:
            raise ValueError("Export date is outside documented coverage")
        from datetime import datetime
        from .market import IST
        raw = [b for b in data.candles(args.symbol,args.interval) if report["verified_from"]<=datetime.fromtimestamp(b["t"],IST).date().isoformat()<=cutoff]
        if not raw:
            raise ValueError("No archived bars in the coverage period")
        adj = adjusted_bars(raw, report["events"], cutoff)
        with args.export_csv.open("x",newline="",encoding="utf8") as stream:
            writer = csv.writer(stream)
            fields = ("o","h","l","c","v")
            writer.writerow(["timestamp","source",*fields,*("adjusted_"+k for k in fields),"dividend_ex"])
            for before,after in zip(raw,adj,strict=True):
                writer.writerow([before["t"],before["source"],*(before[k] for k in fields),*(after[k] for k in fields),after["dividend_ex"]])
        print("Exported",len(adj),"bars")


if __name__=="__main__":
    main()
