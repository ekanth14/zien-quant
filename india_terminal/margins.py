"""Zerodha's public list of intraday margins: how many times its margin a share may be traded for, and so what may be sold short.

A share that is not on the list, or a list older than four days, means no leverage and no short selling."""
import json
import math
import time
from urllib.request import Request, urlopen

from . import service

URL = "https://api.kite.trade/margins/equity"
STATE = "margins.json"
EVERY,OLD = 20*3600,4*86400


def _fetch(url):
    with urlopen(Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=20) as reply:
        return reply.read(5_000_000)


def parse(text):
    """{stock: leverage}. The two published figures, margin and multiple, must agree; SEBI allows five times at most."""
    out = {}
    for row in json.loads(text):
        try:
            symbol,margin,times = str(row["tradingsymbol"]).upper(),float(row["mis_margin"]),float(row["mis_multiplier"])
        except (KeyError,TypeError,ValueError):
            continue
        if math.isfinite(margin+times) and margin>0 and 1<times<=5 and abs(100/margin-times)<=.02*times:
            out[symbol] = times
    return out


def refresh(now=None, fetch=_fetch):
    """Reads the list once a day. A short or unreadable one never replaces a good one."""
    now,kept = now or time.time(),service.read(STATE,{})
    if 0<=now-kept.get("tried",0)<3600 or 0<=now-kept.get("read",0)<EVERY:
        return None
    found,problem = {},None
    try:
        found = parse(fetch(URL))
        if len(found)<500:
            problem = f"only {len(found)} shares on the list"
    except (OSError,ValueError,TypeError) as exc:
        problem = type(exc).__name__
    good = {"read":now,"leverage":found} if not problem else {k:kept[k] for k in ("read","leverage") if k in kept}
    service.write(STATE,{**good,"tried":now,"problem":problem})
    return problem or len(found)


def table(now=None):
    kept = service.read(STATE,{})
    return kept.get("leverage",{}) if 0<=(now or time.time())-kept.get("read",0)<OLD else {}
