"""Local market records. Reading an archive never turns its last close into a live quote."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timedelta
import math
import sqlite3
from .consolidation import consolidate
from .market import INTERVALS, IST, RUNTIME, adjusted_bars, effective_actions


def readonly(path):
    conn = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
    conn.row_factory = sqlite3.Row
    return closing(conn)


def instruments(runtime=RUNTIME):
    master = runtime / "stock_master.db"
    rows = []
    if master.exists():
        with readonly(master) as db:
            rows = [dict(r) for r in db.execute("SELECT symbol,name,series,sector,isin FROM stocks WHERE exchange IN ('NSE','NSE/BSE') ORDER BY symbol")]
    path = runtime / "fyers_nse_cm.csv"
    if path.exists():
        from .fyers_history import FyersHistoryProvider
        known = {(r["symbol"],r["series"]) for r in rows}
        has_equity_master = bool(rows)
        for r in FyersHistoryProvider()._read_master(path.read_text(encoding="utf8")):
            symbol = r["short_symbol"]
            if has_equity_master and r["kind"]!="fund":
                continue
            if not r["symbol"].endswith("-EQ") or (symbol,"EQ") in known:
                continue
            known.add((symbol,"EQ"))
            rows.append({"symbol":symbol,"name":r["name"],"series":"EQ","sector":None,"isin":None,"kind":r["kind"]})
    # The top-N universe (universe.py) may list stocks the older masters lack: add them as NSE EQ.
    try:
        import json
        listed = json.loads((runtime/"india"/"universe.json").read_text(encoding="utf8")).get("symbols",[])
    except (OSError,ValueError):
        listed = []
    known = {r["symbol"]:r for r in rows}
    for u in listed:
        if u["symbol"] in known:
            known[u["symbol"]]["series"] = "EQ"      # the latest NSE report outranks an older master's series
        else:
            rows.append({"symbol":u["symbol"],"name":u["symbol"],"series":"EQ","sector":None,"isin":None})
    return sorted(rows,key=lambda row:row["symbol"])


def closed_records(db, symbol, tf, now, limit):
    records = db.execute("SELECT ts AS t,o,h,l,c,v,source FROM candles WHERE symbol=? AND timeframe=? AND ts<? ORDER BY ts DESC LIMIT ?",
                         (symbol, tf, now.timestamp(), limit)).fetchall()
    valid = []
    for r in reversed(records):
        bar = dict(r)
        stamp = datetime.fromtimestamp(bar["t"], IST)
        if tf >= 1440:
            end = stamp.replace(hour=15, minute=45, second=0, microsecond=0)
        else:
            end = stamp + timedelta(minutes=tf)
        if end > now or not all(math.isfinite(bar[k]) for k in ("o","h","l","c","v")):
            continue
        if not 0 < r["l"] <= min(r["o"],r["c"]) <= max(r["o"],r["c"]) <= r["h"] or r["v"] < 0:
            continue
        valid.append({**bar,"closed":True})
    return valid


def candles(symbol, interval, runtime=RUNTIME, *, now=None, actions=(), limit=4000, db=None):
    """Closed, validated bars (newest `limit`). Pass an open read-only `db` to reuse one connection
    across many symbols (the scanner reads 2,000 stocks)."""
    now = now or datetime.now(IST)
    tf = INTERVALS[interval]
    if db is None:
        path = runtime / "candles.db"
        if not path.exists():
            return []
        with readonly(path) as conn:
            return candles(symbol, interval, runtime, now=now, actions=actions, limit=limit, db=conn)
    valid = closed_records(db,symbol,min(1440,tf),now,limit)
    if 5<=tf<1440:
        # Fill only gaps in native history, using complete smaller bars of one source.
        base = 1 if tf==5 else 5
        derived = consolidate(closed_records(db,symbol,base,now,limit*(tf//base)),base,tf,now)
        merged = {bar["t"]:bar for bar in derived}
        merged.update({bar["t"]:bar for bar in valid})
        valid = [merged[t] for t in sorted(merged)[-limit:]]
    if actions:
        # Only the splits/bonuses this series still needs (provider history is usually adjusted already).
        valid = adjusted_bars(valid, effective_actions(valid, actions)[0], now.date().isoformat())
    if tf == 10080:
        weeks = defaultdict(list)
        for bar in valid:
            day = datetime.fromtimestamp(bar["t"], IST).date()
            weeks[day-timedelta(days=day.weekday())].append(bar)
        return [{"t":g[0]["t"], "o":g[0]["o"], "h":max(b["h"] for b in g), "l":min(b["l"] for b in g),
                 "c":g[-1]["c"], "v":sum(b["v"] for b in g), "source":g[-1]["source"],"closed":True}
                for week,g in weeks.items() if now >= datetime.combine(week+timedelta(days=4), datetime.min.time(), IST).replace(hour=15,minute=45)]
    return valid


def directory(runtime=RUNTIME, now=None):
    rows = instruments(runtime)
    path = runtime / "candles.db"
    if not path.exists():
        return rows
    today = (now or datetime.now(IST)).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()
    with readonly(path) as db:
        # One indexed read per symbol of the 252 bars used below. Instruments with missing history stay in the result.
        stats = {symbol:db.execute("SELECT ts,h,l,c,v,source FROM candles WHERE symbol=? AND timeframe=1440 AND ts<? "
                                   "ORDER BY ts DESC LIMIT 252",(symbol,today)).fetchall()
                 for symbol in {item["symbol"] for item in rows}}
    for item in rows:
        history = stats[item["symbol"]]
        if history:
            last = history[0]
            item.update(price=last["c"], change=last["c"]/history[1]["c"]-1 if len(history)>1 else None,
                        turnover=last["c"]*last["v"], high52=max(r["h"] for r in history) if len(history)>=248 else None,
                        low52=min(r["l"] for r in history) if len(history)>=248 else None,
                        as_of=last["ts"], source=last["source"])
    return rows
