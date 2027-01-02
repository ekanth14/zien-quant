"""Values the delivery shares at NSE's closing price, also while the bots are stopped.

A position keeps the last price that the paper fleet saw. When the fleet stops at 14:40, or the PC is off for some days, the account would
show that old price until the next quote. So the website takes the official closes from the price archive and asks NSE for those that are
missing. It values the account once for each session it missed, in order, which also gives every day its row in the equity history.

Nothing is sold here: the next session's first quote checks stop and target, as always. Intraday positions are left alone, because
recovery.py settles them at the moment they were due. The idea comes from Avyakta by chethanchintu."""
from datetime import datetime, timedelta

from . import bhav_history, scanner, service
from .market import IST

CLOSE = timedelta(hours=15,minutes=35)                       # NSE's closing price is the average of the last half hour


def end_of(day):
    return datetime.combine(day,datetime.min.time(),IST)+CLOSE


def step(ledger, now, fetch=None):
    """{day: the shares valued at its close}. Does nothing while a position already has prices of a newer session."""
    held = {p["symbol"]:p["last_bar"] for p in ledger.positions() if p["product"]=="CNC"}
    last = scanner.last_close_date(now)
    if not held or not last or max(held.values())>end_of(last).timestamp():
        return {}
    behind = [s for s,seen in held.items() if seen<end_of(last).timestamp()]
    if not behind:
        return {}
    bhav_history.catch_up(behind,now,fetch)
    closes = {}
    for symbol in behind:
        for bar in service.records(symbol,"1d",limit=30,now=now):
            day = datetime.fromtimestamp(bar["t"],IST).date()
            if end_of(day).timestamp()>held[symbol]:
                closes.setdefault(day,{})[symbol] = bar["c"]
    return {day.isoformat():ledger.revalue(closes[day],end_of(day)) for day in sorted(closes)}
