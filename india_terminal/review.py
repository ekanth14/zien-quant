"""What worked: every closed paper trade of the main account and the intraday book, sorted into groups.

The idea comes from chethanchintu's pull request (paper_report.py). It only reads the ledger. A group with few trades or few days says
so, because its average is mostly luck. The cost test takes the same trades and lets every purchase and sale fill a little worse."""
import json
from collections import defaultdict
from datetime import datetime

from . import intraday
from .market import CONFIG, charges_inr

ENOUGH = (20, 5)                                   # trades and days a group needs before its average says anything
WORSE = (0.0, .0005, .001, .0015, .002)
GROUPS = ("book", "strategy", "side", "product", "held", "ended", "reward", "day")
BOOKS = ("Main account", "Intraday book")


def _reward(t, sign):
    """The planned gain at the target for each rupee of planned loss at the stop, both after charges."""
    if not t.get("stop") or not t.get("target"):
        return "unknown"
    gain, loss = (sign*(t["target"]-t["entry"])*t["qty"]-t["charges"],sign*(t["entry"]-t["stop"])*t["qty"]+t["charges"])
    ratio = gain/loss if loss>0 else 0
    return "under 1" if ratio<1 else "1 to 1.5" if ratio<1.5 else "1.5 to 2" if ratio<2 else "2 or more"


def _row(t, book):
    side = t.get("side") or "LONG"
    sign = 1 if side=="LONG" else -1
    opened,closed = datetime.fromisoformat(t["opened"]),datetime.fromisoformat(t["closed"])
    return {"book":book,"symbol":t["symbol"],"side":side,"strategy":t.get("strategy") or "unknown","product":t.get("product") or "MIS",
            "opened":t["opened"],"closed":t["closed"],"day":t["closed"][:10],"minutes":round((closed-opened).total_seconds()/60),
            "held":"same day" if opened.date()==closed.date() else "overnight","qty":t["qty"],"entry":t["entry"],"exit":t["exit"],
            "stop":t.get("stop"),"target":t.get("target"),"ended":t.get("why") or t.get("reason") or "unknown","reward":_reward(t,sign),
            "gross":sign*(t["exit"]-t["entry"])*t["qty"],"charges":t["charges"],"net":t["net"]}


def rows(ledger):
    with ledger.tx() as db:
        main = [json.loads(r[0]) for r in db.execute("SELECT data FROM closed ORDER BY id")]
    found = [_row(t,BOOKS[0]) for t in main]+[_row(t,BOOKS[1]) for t in intraday.trades(ledger)]
    return sorted(found,key=lambda r:r["closed"])


def total(found):
    days = {r["day"] for r in found}
    n = len(found)
    out = {"trades":n,"days":len(days),"won":sum(r["net"]>0 for r in found),"enough":n>=ENOUGH[0] and len(days)>=ENOUGH[1]}
    out.update({k:sum(r[k] for r in found) for k in ("gross","charges","net")})
    out["average"] = out["net"]/n if n else None
    out["minutes"] = sorted(r["minutes"] for r in found)[n//2] if n else None
    return out


def costs(found):
    """The result if every purchase and sale had filled worse by a share of the price, and the share at which nothing is left."""
    traded = sum((r["entry"]+r["exit"])*r["qty"] for r in found)
    net = sum(r["net"] for r in found)
    return {"worse":[[x,net-traded*x] for x in WORSE],"nothing_left":net/traded if traded and net>0 else None}


def fall(values):
    """The largest fall from a peak, in rupees and as a share of that peak."""
    peak,worst,share = values[0],0.0,0.0
    for v in values:
        peak = max(peak,v)
        worst,share = max(worst,peak-v),max(share,(peak-v)/peak)
    return {"amount":worst,"share":share}


def review(ledger, chosen=None):
    chosen = {k:v for k,v in (chosen or {}).items() if v}
    unknown = set(chosen)-{*GROUPS,"from","to"}
    if unknown:
        raise ValueError(f"Unknown filter: {sorted(unknown)[0]}")
    every = rows(ledger)
    first,last = chosen.get("from",""),chosen.get("to","9999")
    found = [r for r in every if first<=r["day"]<=last and all(r[k]==v for k,v in chosen.items() if k in GROUPS)]
    by = {}
    for name in GROUPS:
        groups = defaultdict(list)
        for r in found:
            groups[r[name]].append(r)
        by[name] = [{"value":k,**total(v)} for k,v in sorted(groups.items())]
    with ledger.tx() as db:
        nav = [r[0] for r in db.execute("SELECT last FROM equity ORDER BY day")]
    start = CONFIG["risk"]["initial_nav"]
    path = [start]
    for r in every:
        if r["book"]==BOOKS[0]:
            path.append(path[-1]+r["net"])
    return {"total":total(found),"of":len(every),"by":by,"options":{k:sorted({r[k] for r in every}) for k in GROUPS},"costs":costs(found),
            "falls":{"day_to_day":fall([start,*nav]),"closed_trades":fall(path)},"enough":ENOUGH,"trades":found}


STEPS = {"Signal":"main","TradeIntent":"main","EntryPaused":"main","DebateResult":"main","RiskDecision":"main",
         "IntradaySkipped":"intraday","IntradayDebate":"intraday","IntradayDecision":"intraday"}


def signals(ledger, limit=5000):
    """What became of each signal: one row each, newest last. The steps of a signal follow each other in the journal."""
    with ledger.tx() as db:
        events = db.execute(f"SELECT stamp,kind,symbol,detail FROM events WHERE kind IN ({','.join('?'*len(STEPS))}) ORDER BY id DESC LIMIT ?",
                            (*STEPS,limit)).fetchall()
    out,waiting = [],{}
    for stamp,kind,symbol,detail in reversed(events):
        d,book = json.loads(detail) if detail else {},STEPS[kind]
        if kind=="IntradaySkipped":                         # {"EMA 9/21 short": "SECTOR_CAP,DAILY_CAP"}: refused before the AI was asked
            for rule,vetoes in d.items():
                strategy,side = rule.rsplit(" ",1)
                out.append({"time":stamp,"book":BOOKS[1],"symbol":symbol,"strategy":strategy,"side":side.upper(),"outcome":"refused",
                            "why":vetoes.replace(",",", "),"ai":None})
            continue
        row = waiting.get((book,symbol))
        if row is None or kind in ("Signal","IntradayDebate"):
            row = {"time":stamp,"book":BOOKS[book=="intraday"],"symbol":symbol,"strategy":d.get("strategy") or "","side":d.get("side") or "LONG",
                   "outcome":"not finished","why":"","ai":None}
            waiting[(book,symbol)] = row
            out.append(row)
        if kind in ("DebateResult","IntradayDebate"):
            row["ai"] = d.get("conviction")
            row["approved"] = d.get("verdict")=="APPROVE" and (row["ai"] or 0)>=6 and not d.get("meta_veto") if "verdict" in d else None
        plan = d if kind=="TradeIntent" else d.get("plan")      # an experiment refuses before there is an intent
        if plan:
            row["plan"] = {k:plan.get(k) for k in ("entry","stop","target","product","expires")}
        if kind=="EntryPaused":
            row["outcome"] = "paused"
        elif kind in ("RiskDecision","IntradayDecision"):
            vetoes = d.get("vetoes") or []
            row.update(outcome="refused" if vetoes else "traded",why=", ".join(vetoes),side=d.get("side") or row["side"],
                       strategy=d.get("strategy") or row["strategy"])
        if kind in ("EntryPaused","RiskDecision","IntradayDecision"):
            waiting.pop((book,symbol),None)
    return out


def outcome(plan, bars, start, now):
    """(how it ended, its result after charges as a part of the price) had the signal been bought as planned, from the bars that began at
    or after `start`. The stop counts first within a bar. ("open", so far) while neither level nor the end is reached; None without bars."""
    entry,stop,target = plan["entry"],plan["stop"],plan["target"]
    end = datetime.fromisoformat(plan["expires"]).timestamp()
    for b in bars:
        if b["t"]<start:
            continue
        if b["t"]>=end:
            ended = "time",b["o"]
        elif b["l"]<=stop:
            ended = "stop",min(b["o"],stop)
        elif b["h"]>=target:
            ended = "target",max(b["o"],target)
        else:
            last = b["c"]
            continue
        break
    else:
        if not any(b["t"]>=start for b in bars):
            return None
        ended = ("time" if now>=end else "open"),last
    qty = max(1,int(CONFIG["risk"]["initial_nav"]*CONFIG["risk"]["position_cap"]/entry))
    fees = charges_inr(plan["product"],"BUY",entry,qty)["total"]+charges_inr(plan["product"],"SELL",ended[1],qty)["total"]
    return ended[0],ended[1]/entry-1-fees/(entry*qty)


def refused(ledger, now):
    """What the main account's refused signals would have made: a summary for each reason, and in all. A signal with two reasons counts
    for both. Only signals that got as far as a planned stop and target can be judged.

    "ai" puts the AI to the test: the signals it was asked about, bought as planned, apart by its answer. Without a clear difference
    between the two, its debates only cost time."""
    from . import service
    groups,every,asked = defaultdict(list),[],{True:[],False:[]}
    for s in signals(ledger):
        answer = s.get("approved")
        if not s.get("plan") or s["outcome"]!="refused" and answer is None:
            continue
        start = datetime.fromisoformat(s["time"]).timestamp()
        found = outcome(s["plan"],service.records(s["symbol"],"15m",limit=400),start,now.timestamp())
        if not found:
            continue
        if answer is not None:
            asked[answer].append(found)
        if s["outcome"]=="refused":
            every.append(found)
            for why in s["why"].split(", "):
                groups[why].append(found)

    def sum_up(rows):
        ended = [r for how,r in rows if how!="open"]
        return {"signals":len(rows),"ended":len(ended),"won":sum(r>0 for r in ended),"average":sum(ended)/len(ended) if ended else None}
    ai = {"approved":sum_up(asked[True]),"rejected":sum_up(asked[False]),"all":sum_up(asked[True]+asked[False])}
    ai["enough"] = min(ai["approved"]["ended"],ai["rejected"]["ended"])>=ENOUGH[0]
    return {"ai":ai,"all":sum_up(every),"by":[{"why":k,**sum_up(v)} for k,v in sorted(groups.items(),key=lambda kv:-len(kv[1]))]}
