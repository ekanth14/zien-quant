"""Build completed bars on the NSE continuous-session grid."""
from collections import defaultdict
from datetime import datetime, timedelta

from .market import IST, session


def consolidate(bars, source_minutes, target_minutes, now):
    groups = defaultdict(list)
    for bar in bars:
        stamp = datetime.fromtimestamp(bar["t"],IST)
        hours = session(stamp)
        if hours["status"]!="Open":
            continue
        hour,minute = map(int,hours["open"].split(":"))
        opening = stamp.replace(hour=hour,minute=minute,second=0,microsecond=0)
        elapsed = (stamp-opening).total_seconds()/60
        if elapsed % source_minutes:
            continue
        start = opening+timedelta(minutes=int(elapsed//target_minutes)*target_minutes)
        end = start+timedelta(minutes=target_minutes)
        if end<=now and session(end-timedelta(seconds=1))["status"]=="Open":
            groups[start].append(bar)

    complete = []
    for start,chunk in sorted(groups.items()):
        expected = [start.timestamp()+i*60 for i in range(0,target_minutes,source_minutes)]
        if [b["t"] for b in chunk]!=expected or len({b["source"] for b in chunk})!=1:
            continue
        complete.append({"t":expected[0],"o":chunk[0]["o"],"h":max(b["h"] for b in chunk),
                         "l":min(b["l"] for b in chunk),"c":chunk[-1]["c"],"v":sum(b["v"] for b in chunk),
                         "source":chunk[0]["source"],"closed":True})
    return complete
