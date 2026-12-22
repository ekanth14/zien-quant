"""Chart feed worker for the Desk's 1-minute and 30-second intervals: `python -m india_terminal chartfeed`.

The web server never holds broker keys, so it only records which stock a Desk is watching (`chart_watch.json`).
This worker (started by the launcher, like the Telegram bot) reads that file and:
  * 1m:  fetches the last few sessions of 1-minute bars from the active provider every 30 s into the candle archive
         (FYERS keeps about a year of minute history; Yahoo about 7 days);
  * 30s: during the NSE session, polls real-time quotes every ~12 s and builds 30-second OHLC bars from them
         (no provider serves 30-second history; FYERS returns 422). Volume is the change in the day's cumulative
         volume. Bars are kept per stock in `chart30/<SYMBOL>.json` (latest 600) and marked closed once their 30 s end.
         Since 1 Dec 2026 the quotes come from Yahoo Finance when its last trade is under a minute old (no FYERS data
         request), and from FYERS only for a stock Yahoo has no fresh price for.
At most 3 stocks are followed at once, only while a Desk has asked for them in the last 2 minutes.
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
    # Sampled bars say how they were made (quote sampling every ~12 s, not exchange candles) and from whose quotes;
    # they are display only: never archived, never Lab or paper-fill evidence.
    return [{**b, "closed": True, "method": "quote_sampling",
             "source": "30 s bars sampled from " + ("Yahoo" if b.get("via") == "YAHOO" else (b.get("via") or "broker")) + " quotes"}
            for b in bars if b["t"] + 30 <= now]


class Builder:
    """Aggregates real-time quotes into 30-second bars for one stock."""

    def __init__(self, symbol):
        self.symbol = symbol
        try:
            self.bars = json.loads(path30(symbol).read_text())
        except (OSError, ValueError):
            self.bars = []
        self.last_volume = None
        self.via = None

    def add(self, price, cum_volume, now, via=None):
        if via != self.via:
            self.last_volume, self.via = None, via        # another source's day volume is not comparable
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
        if via:
            self.bars[-1]["via"] = via

    def save(self):
        DIR_30S.mkdir(parents=True, exist_ok=True)
        tmp = path30(self.symbol).with_suffix(".tmp")
        tmp.write_text(json.dumps(self.bars))
        tmp.replace(path30(self.symbol))


# interval -> (minutes, refresh every N seconds in session, days on the first fetch, days on later fetches).
# In session each refresh asks FYERS directly (not its 10-minute cache), so a closed bar shows within one refresh.
HISTORY = {"1m": (1, 60, 3, 3), "5m": (5, 150, 60, 2), "15m": (15, 300, 90, 2), "1h": (60, 600, 90, 3)}
QUOTA_PAUSE = 120         # seconds to wait after the data allowance refused a request (the fleet comes first)
YAHOO_FRESH = 60          # a Yahoo price builds a 30-second bar only if its last trade is under a minute old
_paused = {"until": 0.0}


def _quota(exc, now):
    from .fyers_limits import FyersDataQuotaError
    if isinstance(exc, FyersDataQuotaError):
        _paused["until"] = now + QUOTA_PAUSE


def fresh_quotes(source, tickers, now, fresh=YAHOO_FRESH):
    """Quotes from a provider that stamps them with the last trade's time (Yahoo), only those under `fresh` seconds
    old; {} when it cannot be reached."""
    if source is None or not tickers:
        return {}
    try:
        got = source.quotes(list(tickers))
    except Exception as exc:
        print("yahoo quotes", type(exc).__name__, str(exc)[:120], flush=True)
        return {}
    return {t: q for t, q in got.items()
            if q.get("price") and isinstance(q.get("stamp"), (int, float)) and -5 <= now - q["stamp"] <= fresh}


def step(broker, builders, fetched, now=None, backup=None):
    """One pass: refresh the intraday history a Desk is showing (1m/5m/15m/1h) and add a quote to each followed 30s
    stock. The first request for a stock fetches a deeper history; afterwards only the last days, and outside the
    session nothing more (the bars cannot change). `backup`: Yahoo, asked first for the 30s quotes."""
    now = now or time.time()
    from . import marketdata as md, mdconfig
    if backup is not None and not mdconfig.yahoo_allowed():
        backup = None                                   # the owner switched Yahoo's automated use off
    follow = active(now)
    want30 = [r["symbol"] for r in follow if r["interval"] == "30s"]
    token = md.USE.set("chart")                         # multi-provider router: chart route and quota priority
    try:
        return _step(broker, builders, fetched, now, backup, follow, want30)
    finally:
        md.USE.reset(token)


def _step(broker, builders, fetched, now, backup, follow, want30):
    if now < _paused["until"]:
        if want30 and backup is not None and session(datetime.fromtimestamp(now, IST))["status"] == "Open":
            add30(builders, {f"NSE:{s}-EQ": s for s in want30}, fresh_quotes(backup, [f"NSE:{s}-EQ" for s in want30], now),
                  now, "YAHOO")                       # the FYERS allowance is paused, Yahoo is not
        return follow
    in_session = session(datetime.fromtimestamp(now, IST))["status"] == "Open"
    for row in follow:
        sym, iv = row["symbol"], row["interval"]
        if iv not in HISTORY:
            continue
        minutes, every, first_days, later_days = HISTORY[iv]
        key = f"{sym}|{iv}"
        if key in fetched and (not in_session or now - fetched[key] < every):
            continue
        later = key in fetched
        days = later_days if later else first_days
        fetched[key] = now
        try:
            if in_session and later:
                broker.history(sym, minutes, days, fresh=True)
            else:
                broker.history(sym, minutes, days)
        except Exception as exc:
            print(f"{iv} history", sym, type(exc).__name__, str(exc)[:120], flush=True)
            _quota(exc, now)
    if want30 and session(datetime.fromtimestamp(now, IST))["status"] == "Open":
        tickers = {f"NSE:{s}-EQ": s for s in want30}
        yahoo = fresh_quotes(backup, list(tickers), now)
        add30(builders, tickers, yahoo, now, "YAHOO")
        missing = [t for t in tickers if t not in yahoo]
        if missing:
            try:
                quotes = broker.quotes(missing)
            except Exception as exc:
                print("quotes", type(exc).__name__, str(exc)[:120], flush=True)
                _quota(exc, now)
                quotes = {}
            add30(builders, tickers, quotes, now, getattr(broker, "name", None))
    return follow


def add30(builders, tickers, quotes, now, via):
    for t, q in quotes.items():
        s = tickers.get(t)
        if s and q.get("price"):
            b = builders.setdefault(s, Builder(s))
            b.add(float(q["price"]), q.get("volume"), now, via)
            b.save()


def main():
    from . import providers
    from .fyers_limits import set_process_priority
    set_process_priority("low")       # during market hours the trading fleet's data requests come first
    broker, fallback = providers.build()
    print(f"Avyakta chart feed: {broker.name}" + (f" (fallback: {fallback})" if fallback else ""), flush=True)
    backup = None
    from . import mdconfig
    if broker.name != "YAHOO" and mdconfig.yahoo_allowed():
        from .providers.yahoo import Yahoo
        backup = Yahoo()                  # 30-second quotes: Yahoo first, so the Desk's 30s chart spends no FYERS data
    builders, fetched = {}, {}
    while True:
        try:
            follow = step(broker, builders, fetched, backup=backup)
        except Exception as exc:                          # never die on a bad pass
            print("chart feed:", type(exc).__name__, str(exc)[:200], flush=True)
            follow = []
        # Keep the polling feed within FYERS Standard's 50/minute and 5,000/day
        # Data API limits, leaving headroom for depth, checks and history requests.
        time.sleep(12 if any(r["interval"] == "30s" for r in follow) else 5)
