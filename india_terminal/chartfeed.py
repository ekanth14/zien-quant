"""Chart feed worker for the Desk's 1-minute and 30-second intervals: `python -m india_terminal chartfeed`.

The web server never holds broker keys, so it only records which stock a Desk is watching (`chart_watch.json`).
This worker (started by the launcher, like the Telegram bot) reads that file and:
  * 1m:  fetches the last few sessions of 1-minute bars from the active provider every 60 s into the candle archive
         (FYERS keeps about a year of minute history; Yahoo about 7 days);
  * 30s: during the NSE session, polls real-time quotes every ~10 s and builds 30-second OHLC bars from them
         (no provider serves 30-second history; FYERS returns 422). Volume is the change in the day's cumulative
         volume. Bars are kept per stock in `chart30/<SYMBOL>.json` (latest 600) and marked closed once their 30 s end.
At most 3 stocks are followed at once, only while a Desk has asked for them in the last 2 minutes.
FYERS Standard allows 50 data calls a minute and 5,000 a day across every process (fyers_budget.py): this feed is
low priority, so it uses at most half of any minute and stops for the day when 1,500 calls are left for the fleet.
"""
import json
import time
from datetime import datetime
from pathlib import Path

from . import service
from .market import IST, RUNTIME, session

WATCH = "chart_watch.json"
ACTIVE_FOR = 120          # seconds a Desk request keeps a stock followed
MAX_FOLLOW = 3
HISTORY_EVERY = 60       # seconds between 1-minute history reads per stock
QUOTE_EVERY = 10         # seconds between quote polls for 30-second bars
KEEP_30S = 600
DIR_30S = RUNTIME / "india" / "chart30"


def watch(symbol, interval, now=None):
    """Called by the web server when a Desk asks for 1m/30s bars."""
    now = now or time.time()
    doc = {k: v for k, v in service.read(WATCH, {}).items() if now - v.get("at", 0) < ACTIVE_FOR}
    doc[f"{symbol}|{interval}"] = {"symbol": symbol, "interval": interval, "at": now}
    service.write(WATCH, doc)


def active(now=None):
    now = now or time.time()
    rows = [v for v in service.read(WATCH, {}).values() if now - v.get("at", 0) < ACTIVE_FOR]
    return sorted(rows, key=lambda v: -v["at"])[:MAX_FOLLOW]


def path30(symbol) -> Path:
    return DIR_30S / f"{symbol}.json"


def read30(symbol, now=None):
    """Closed 30-second bars for the chart (the open bar is excluded)."""
    now = now or time.time()
    try:
        bars = json.loads(path30(symbol).read_text())
    except (OSError, ValueError):
        return []
    return [{**b, "closed": True, "source": "live quotes (30s)"} for b in bars if b["t"] + 30 <= now]


class Builder:
    """Aggregates real-time quotes into 30-second bars for one stock."""

    def __init__(self, symbol):
        self.symbol = symbol
        try:
            self.bars = json.loads(path30(symbol).read_text())
        except (OSError, ValueError):
            self.bars = []
        self.last_volume = None

    def add(self, price, cum_volume, now):
        bucket = int(now // 30 * 30)
        vol = 0.0
        if cum_volume is not None and self.last_volume is not None and cum_volume >= self.last_volume:
            vol = float(cum_volume - self.last_volume)
        if cum_volume is not None:
            self.last_volume = cum_volume
        if self.bars and self.bars[-1]["t"] == bucket:
            b = self.bars[-1]
            b.update(h=max(b["h"], price), l=min(b["l"], price), c=price, v=b["v"] + vol)
        else:
            self.bars.append({"t": bucket, "o": price, "h": price, "l": price, "c": price, "v": vol})
            self.bars = self.bars[-KEEP_30S:]

    def save(self):
        DIR_30S.mkdir(parents=True, exist_ok=True)
        tmp = path30(self.symbol).with_suffix(".tmp")
        tmp.write_text(json.dumps(self.bars))
        tmp.replace(path30(self.symbol))


def step(broker, builders, fetched, now=None):
    """One pass: refresh 1m history (every HISTORY_EVERY s per stock) and add a quote to each followed 30s stock."""
    now = now or time.time()
    follow = active(now)
    for row in follow:
        sym = row["symbol"]
        if row["interval"] == "1m" and now - fetched.get(sym, 0) >= HISTORY_EVERY:
            fetched[sym] = now
            try:
                broker.history(sym, 1, 3)
            except Exception as exc:
                print("1m history", sym, type(exc).__name__, str(exc)[:120], flush=True)
    want30 = [r["symbol"] for r in follow if r["interval"] == "30s"]
    if want30 and session(datetime.fromtimestamp(now, IST))["status"] == "Open":
        tickers = {f"NSE:{s}-EQ": s for s in want30}
        try:
            quotes = broker.quotes(list(tickers))
        except Exception as exc:
            print("quotes", type(exc).__name__, str(exc)[:120], flush=True)
            quotes = {}
        for t, q in quotes.items():
            s = tickers.get(t)
            if s and q.get("price"):
                b = builders.setdefault(s, Builder(s))
                b.add(float(q["price"]), q.get("volume"), now)
                b.save()
    return follow


def main():
    from . import fyers_budget, providers
    fyers_budget.SHARE = 0.5                                    # low priority: the paper fleet comes first
    fyers_budget.DAY_RESERVE = 1500
    broker, fallback = providers.build()
    print(f"ZILLERS India chart feed: {broker.name}" + (f" (fallback: {fallback})" if fallback else ""), flush=True)
    builders, fetched = {}, {}
    while True:
        try:
            follow = step(broker, builders, fetched)
        except Exception as exc:                          # never die on a bad pass
            print("chart feed:", type(exc).__name__, str(exc)[:200], flush=True)
            follow = []
        try:
            from . import moneyflow                       # 5-minute money-flow snapshots for the Quant page
            moneyflow.maintain(broker)
        except Exception as exc:
            print("money flow:", type(exc).__name__, str(exc)[:200], flush=True)
        time.sleep(QUOTE_EVERY if any(r["interval"] == "30s" for r in follow) else 5)
