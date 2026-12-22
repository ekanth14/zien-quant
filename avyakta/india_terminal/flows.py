"""FII/FPI and DII provisional cash-market flows from NSE (public; a homepage visit sets the cookies).

Analytics only: the Markets page shows the latest day and the history collected so far. NSE publishes
one provisional figure per session (Rs crore); this keeps every day it has seen in nse_daily.db. Never
used to place or size trades unless a strategy built on it passes the Lab gate.
"""
from __future__ import annotations

import http.cookiejar
import json
import sqlite3
import time
import urllib.request
from contextlib import closing
from datetime import datetime
from typing import Dict, List

from .universe import DB

HOME = "https://www.nseindia.com/"
API = "https://www.nseindia.com/api/fiidiiTradeReact"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json,text/html",
           "Accept-Language": "en-US,en;q=0.9"}
_CACHE = {"at": 0.0}


def _db():
    conn = sqlite3.connect(DB, timeout=10)
    conn.execute("CREATE TABLE IF NOT EXISTS flows(day TEXT, category TEXT, buy REAL, sell REAL, net REAL,"
                 " PRIMARY KEY(day, category))")
    return conn


def fetch() -> List[Dict]:
    jar = http.cookiejar.CookieJar()
    opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
    opener.open(urllib.request.Request(HOME, headers=HEADERS), timeout=15).read(4000)
    raw = opener.open(urllib.request.Request(API, headers={**HEADERS, "Referer": HOME + "reports/fii-dii"}), timeout=15).read(200_000)
    rows = []
    for r in json.loads(raw):
        day = datetime.strptime(r["date"], "%d-%b-%Y").date().isoformat()
        cat = "FII" if "FII" in r["category"].upper() else "DII"
        rows.append({"day": day, "category": cat, "buy": float(r["buyValue"]), "sell": float(r["sellValue"]),
                     "net": float(r["netValue"])})
    return rows


def refresh(max_age: float = 3600.0) -> None:
    if time.time() - _CACHE["at"] < max_age:
        return
    _CACHE["at"] = time.time()
    try:
        rows = fetch()
    except Exception:
        return
    with closing(_db()) as db, db:
        db.executemany("INSERT OR REPLACE INTO flows VALUES(:day,:category,:buy,:sell,:net)", rows)


def history(limit: int = 60) -> Dict:
    refresh()
    with closing(_db()) as db:
        rows = db.execute("SELECT day, category, buy, sell, net FROM flows ORDER BY day DESC LIMIT ?", (limit * 2,)).fetchall()
    days: Dict[str, Dict] = {}
    for d, c, b, s, n in rows:
        days.setdefault(d, {"day": d})[c] = {"buy": b, "sell": s, "net": n}
    out = sorted(days.values(), key=lambda r: r["day"])
    return {"rows": out, "latest": out[-1] if out else None, "source": "NSE provisional FII/DII cash-market data (Rs crore)",
            "note": "Analytics only; history grows by one session per day from when collection started."}
