"""One FYERS data-API budget shared by every ZILLERS process: the terminal, fleet worker, chart feed and bot.

FYERS Standard plan, from 16 Oct 2026: data APIs (quotes, depth, history, market status) allow 5 requests a second,
50 a minute and 5,000 a day, and "if the per-minute rate limit is exceeded more than 3 times in a day, the user is
blocked for the rest of the day". Each process used to pace only itself, so together they could go over. The budget
is one small SQLite file in the runtime folder: SQLite's write lock serialises the processes (Windows and macOS
alike), and every data call takes a slot first, so all of them together stay under the limits with headroom.
"""
import sqlite3
import time
from contextlib import closing
from datetime import datetime

from .market import IST, RUNTIME

# FYERS Standard documents 5 / 50 / 5,000, but on 1 Dec 2026 it answered 429 after 49 calls in 54 s, 34 in 34 s,
# 17 in 15 s and finally 20 in 30 s (evenly 1.55 s apart, after two idle minutes), while 12 a minute ran clean
# afterwards: its real limit is a steady rate well below 50 a minute, and it seems to tighten after each breach. So
# calls are spread evenly, 60/cap seconds apart (3 s at the default 20 a minute; never closer than SPACING), across
# every process, and each 429 lowers the cap, and with it the pace, for the rest of the day (see cooldown()).
PER_SECOND, PER_MINUTE, PER_DAY = 4, 20, 4800
SPACING = 1.5
MIN_CAP = 10
COOLDOWN = 65                                       # after a 429 every process pauses past FYERS' minute window
PATH = RUNTIME / "fyers_budget.db"
# A low-priority process (the chart feed) lowers these, so it never crowds out the paper fleet: SHARE is its part of
# each minute's cap, DAY_RESERVE the daily calls it leaves for others.
SHARE = 1.0
DAY_RESERVE = 0


class BudgetExhausted(ValueError):
    """No FYERS data call may be made now: today's budget is used, or the wait for a slot would be too long."""


def _connect():
    PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(PATH, timeout=30, isolation_level=None)
    con.execute("CREATE TABLE IF NOT EXISTS calls(t REAL NOT NULL)")
    con.execute("CREATE TABLE IF NOT EXISTS state(k TEXT PRIMARY KEY, v REAL)")
    return con


def _day_start(now):
    return datetime.fromtimestamp(now, IST).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


def _get(con, key):
    row = con.execute("SELECT v FROM state WHERE k=?", (key,)).fetchone()
    return row[0] if row else 0.0


def acquire(clock=time.time, sleep=None, max_wait=180.0):
    """Wait for a free slot, then record the call. Returns the number of data calls made today, this one included."""
    sleep = sleep or time.sleep
    waited = 0.0
    while True:
        now = clock()
        with closing(_connect()) as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                day0 = _day_start(now)
                con.execute("DELETE FROM calls WHERE t<?", (day0,))
                today = con.execute("SELECT COUNT(*) FROM calls").fetchone()[0]
                if today >= PER_DAY - DAY_RESERVE:
                    raise BudgetExhausted(f"FYERS daily data budget used ({today:,} calls today); "
                                          "it resets at midnight IST")
                minute = [r[0] for r in con.execute("SELECT t FROM calls WHERE t>? ORDER BY t", (now - 60,))]
                wait = _get(con, "cooldown_until") - now
                cap = max(1, int(_cap(con, day0) * SHARE))
                if len(minute) >= cap:
                    wait = max(wait, minute[-cap] + 60 - now)
                if minute:                                   # evenly spread: never a burst within the minute
                    wait = max(wait, minute[-1] + max(SPACING, 60 / cap) - now)
                second = [t for t in minute if t > now - 1]
                if len(second) >= PER_SECOND:
                    wait = max(wait, second[-PER_SECOND] + 1 - now)
                if wait <= 0:
                    con.execute("INSERT INTO calls VALUES(?)", (now,))
                    con.execute("COMMIT")
                    return today + 1
                con.execute("ROLLBACK")
            except BaseException:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise
        if waited + wait > max_wait:
            raise BudgetExhausted(f"FYERS data budget busy: the next slot is {wait:.0f} s away")
        sleep(wait + 0.05)
        waited += wait + 0.05


def _cap(con, day0):
    """Today's minute cap: PER_MINUTE, or lower once FYERS has answered 429 today."""
    return int(_get(con, "cap")) if _get(con, "cap_day") == day0 else PER_MINUTE


def cooldown(clock=time.time):
    """FYERS answered 429: every process pauses COOLDOWN seconds, and for the rest of the day the minute cap drops to
    60 % of the calls made in the minute before (at least MIN_CAP). Returns the number of 429s recorded today."""
    now = clock()
    with closing(_connect()) as con:
        con.execute("BEGIN IMMEDIATE")
        day0 = _day_start(now)
        hits = (_get(con, "hits") if _get(con, "hits_day") == day0 else 0) + 1
        recent = con.execute("SELECT COUNT(*) FROM calls WHERE t>?", (now - 60,)).fetchone()[0]
        cap = max(MIN_CAP, min(_cap(con, day0), int(recent * 0.6)))
        for key, value in (("cooldown_until", now + COOLDOWN), ("hits_day", day0), ("hits", hits),
                           ("cap_day", day0), ("cap", cap)):
            con.execute("INSERT OR REPLACE INTO state VALUES(?,?)", (key, value))
        con.execute("COMMIT")
    return int(hits)


def usage(clock=time.time):
    """Today's data calls, the last minute's, and today's 429s, for the System page and the morning check."""
    now = clock()
    with closing(_connect()) as con:
        day0 = _day_start(now)
        today = con.execute("SELECT COUNT(*) FROM calls WHERE t>=?", (day0,)).fetchone()[0]
        minute = con.execute("SELECT COUNT(*) FROM calls WHERE t>?", (now - 60,)).fetchone()[0]
        hits = int(_get(con, "hits")) if _get(con, "hits_day") == day0 else 0
        cap = _cap(con, day0)
    return {"today": today, "minute": minute, "day_limit": PER_DAY, "minute_limit": cap, "rate_limited": hits}
