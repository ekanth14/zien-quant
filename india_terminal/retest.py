"""Replay saved Lab configurations without starting workers or routing orders."""
import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, as_completed
from datetime import datetime
import os

from . import service
from .market import IST


def summarize():
    """Count overlapping failure reasons separately from actual promotions."""
    totals = {}
    provenance = {"Unverified corporate-action coverage","Broker history required for promotion"}
    for name in ("1d","15m","broker_1d","broker_15m"):
        report = service.read(f"retest_{name}.json",{})
        if not report:
            raise ValueError("Missing replay "+name)
        rejected = Counter()
        verified = passed = tested = 0
        for key,entry in report.items():
            prefix = "broker_" if name.startswith("broker_") else ""
            result = service.read("replay_"+prefix+key+".json",{})
            if len(result["rows"])!=entry["tested"] or result.get("as_of")!=entry.get("as_of"):
                raise ValueError("Replay mismatch "+key)
            for row in result["rows"]:
                rejected.update(row["reasons"])
                tested += 1
                verified += int(not entry["coverage"])
                passed += int(not (set(row["reasons"])-provenance))
        totals[name] = dict(configurations=len(report),tested=tested,verified=verified,
            skipped=[key for key,r in report.items() if not r["tested"]],
            statistical_passes=passed,promotions=sum(len(r["strategies"]) for r in report.values()),
            rejections=dict(rejected),through=sorted({r["to"] for r in report.values() if "to" in r}))
    totals["discovery"] = service.read("retest_discovery.json",{}).get("summary",{})
    service.write("retest_summary.json",totals)
    return totals


def discovery_replay():
    from . import discovery
    state = discovery.load_state()
    specs = {key:c["spec"] for key,c in state["candidates"].items() if c.get("status")!="REMOVED"}
    markets = {s:discovery._archive_bars(s,"1d",discovery.TEST_BARS) for s in discovery.DEFAULT_MARKETS}
    results = discovery.test_specs(specs,markets,state["total_trials"])
    rows = [m for v in results.values() for m in v["markets"].values()]
    summary = dict(tests=len(rows),passed=sum(v["status"]=="PASSED" for v in results.values()),
        max_trades=max((m.get("oos_trades",0) for m in rows),default=0),
        rejections=dict(Counter(reason for row in rows for reason in row.get("reasons",[]))),
        errors=sum("error" in row for row in rows))
    service.write("retest_discovery.json",dict(summary=summary,results=results))
    return summary


def evaluate(key,broker_snapshot=False):
    from . import lab
    sym,interval,product = key.rsplit(".",2)
    bars,issue = service.research_history(sym,interval,broker_snapshot=broker_snapshot)
    if len(bars)<400:
        return {"strategies":[],"tested":0,"bars":len(bars),"coverage":"Insufficient archived bars","rows":[]}
    result = lab.run(bars,interval,product,verified=not issue,symbol=sym)
    rows = result["rows"]
    return {"strategies":result["promoted"],"as_of":result["as_of"],"version":lab.PROMOTION_VERSION,
            "source":result["source"],"coverage":issue,"bars":len(bars),"timing":result["timing"],
            "from":datetime.fromtimestamp(bars[0]["t"],IST).date().isoformat(),
            "to":datetime.fromtimestamp(bars[-1]["t"],IST).date().isoformat(),
            "pbo":result["pbo"],"missing":result["missing"],"tested":len(rows),
            "max_oos_trades":max(r["oos_trades"] for r in rows),
            "rejections":dict(Counter(reason for r in rows for reason in r["reasons"])),
            "rows":rows}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("interval",choices=["15m","1d","discovery","summary"])
    parser.add_argument("--broker-snapshot",action="store_true")
    parser.add_argument("--workers",type=int,default=5)
    args = parser.parse_args()
    if args.interval=="summary":
        print(summarize())
        return
    if args.interval=="discovery":
        print(discovery_replay())
        return
    for name in ("OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","OMP_NUM_THREADS"):
        os.environ[name]="1"
    prefix = "broker_" if args.broker_snapshot else ""
    filename = f"retest_{prefix}{args.interval}.json"
    saved = service.read("promoted_strategies.json",{})
    keys = [k for k in saved if k.rsplit(".",2)[1]==args.interval]
    report = {}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        jobs = {pool.submit(evaluate,k,args.broker_snapshot):k for k in keys}
        for job in as_completed(jobs):
            key = jobs[job]
            try:
                result = job.result()
                service.write("replay_"+prefix+key+".json",result)
                report[key] = {k:v for k,v in result.items() if k!="rows"}
                service.write(filename,report)
                if len(report)%10==0 or result["strategies"]:
                    print(len(report),key,result["strategies"],flush=True)
            except Exception as exc:
                print(key,type(exc).__name__,str(exc)[:140],flush=True)
    if set(report)!=set(keys):
        raise SystemExit("Incomplete batch; previous promotions preserved")
    print("Completed",len(report),sum(v["tested"] for v in report.values()),"promotions",
          sum(len(v["strategies"]) for v in report.values()))


if __name__=="__main__":
    main()
