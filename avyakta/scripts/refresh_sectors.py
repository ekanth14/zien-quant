#!/usr/bin/env python3
"""Fill Avyakta's stock master with each company's sector from NSE's official index lists.

The paper risk check caps open positions per sector and refuses a trade whose sector is unknown, so without
this list no trade can pass. Downloads NSE's Nifty Total Market list (750 stocks, with NSE's Industry for each;
Nifty 500 as a fallback) and writes work/runtime/stock_master.db. Stocks not in the list keep any sector they
already had. Read-only HTTPS GET of a public file; no login, no orders. Exit code 0 when the master is usable.

    python scripts/refresh_sectors.py
"""
import csv
import io
import sqlite3
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen

APP = Path(__file__).resolve().parent.parent
MASTER = APP / "work" / "runtime" / "stock_master.db"
SOURCES = [
    "https://nsearchives.nseindia.com/content/indices/ind_niftytotalmarket_list.csv",
    "https://www.niftyindices.com/IndexConstituent/ind_niftytotalmarket_list.csv",
    "https://nsearchives.nseindia.com/content/indices/ind_nifty500list.csv",
    "https://www.niftyindices.com/IndexConstituent/ind_nifty500list.csv",
]


def parse(text):
    """Rows of (symbol, name, industry, series, isin) from an NSE index list; header names matched loosely."""
    reader = csv.DictReader(io.StringIO(text.lstrip("﻿")))
    keys = {k.strip().lower(): k for k in (reader.fieldnames or [])}
    need = {"symbol", "industry"}
    if not need <= set(keys):
        return []
    out = []
    for row in reader:
        sym = (row.get(keys["symbol"]) or "").strip().upper()
        ind = (row.get(keys["industry"]) or "").strip()
        if sym and ind:
            out.append((sym, (row.get(keys.get("company name", ""), "") or sym).strip(), ind,
                        (row.get(keys.get("series", ""), "") or "EQ").strip() or "EQ",
                        (row.get(keys.get("isin code", ""), "") or "").strip() or None))
    return out


def download():
    for url in SOURCES:
        try:
            req = Request(url, headers={"User-Agent": "Mozilla/5.0 (Macintosh) Avyakta/1.0", "Accept": "text/csv,*/*"})
            with urlopen(req, timeout=20) as reply:
                rows = parse(reply.read(5_000_000).decode("utf-8", "replace"))
            if len(rows) >= 400:
                return url, rows
        except Exception as exc:                                  # try the next source
            print(f"sectors: {url.split('/')[2]} failed ({type(exc).__name__})", flush=True)
    return None, []


def write(rows, master=MASTER):
    master.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(master) as db:
        db.execute("""CREATE TABLE IF NOT EXISTS stocks(symbol TEXT, name TEXT, exchange TEXT, series TEXT, isin TEXT,
                      listing_date TEXT, sector TEXT, face_value REAL, bse_code TEXT, updated_at TEXT)""")
        now = time.strftime("%Y-%m-%dT%H:%M:%S")
        for sym, name, ind, series, isin in rows:
            if db.execute("SELECT 1 FROM stocks WHERE symbol=?", (sym,)).fetchone():
                db.execute("UPDATE stocks SET sector=?, series=?, updated_at=? WHERE symbol=?", (ind, series, now, sym))
            else:
                db.execute("INSERT INTO stocks(symbol,name,exchange,series,isin,sector,updated_at) VALUES(?,?,?,?,?,?,?)",
                           (sym, name, "NSE", series, isin, ind, now))
        known = db.execute("SELECT count(*) FROM stocks WHERE sector NOT IN ('','General') AND sector IS NOT NULL").fetchone()[0]
    return known


def main():
    url, rows = download()
    if rows:
        known = write(rows)
        print(f"sectors: {len(rows)} from {url.split('/')[2]} · {known} stocks with a known sector", flush=True)
        return 0
    if MASTER.exists():
        print("sectors: NSE list not reachable; keeping the existing stock master", flush=True)
        return 0
    print("sectors: no stock master and NSE list not reachable: the risk check will refuse every trade", flush=True)
    return 1


if __name__ == "__main__":
    sys.exit(main())
