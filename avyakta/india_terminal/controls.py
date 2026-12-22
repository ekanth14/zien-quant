"""Collect dated exchange and broker observations before a fleet rotation."""
from datetime import datetime
import math
from statistics import correlation
import time
from . import data, exchange, scanner, service
from .market import CONFIG, IST, session


def max_correlation(symbol,held):
    def returns(sym):
        bars = data.candles(sym,"1d")[-100:]
        return {datetime.fromtimestamp(b["t"],IST).date() : math.log(b["c"]/a["c"]) for a,b in zip(bars,bars[1:])}
    base = returns(symbol)
    scores = []
    for name in held:
        other = returns(name)
        days = sorted(base.keys() & other.keys())[-63:]
        if len(days)<40:
            return None
        try:
            scores.append(correlation([base[d] for d in days],[other[d] for d in days]))
        except ValueError:
            return None
    return max(scores) if scores else 0.


BOOK_KEYS = ("lower","upper","bid","ask","spread","depth","imbalance")


def quote_book(quote):
    """Best bid and ask of a broker quote (FYERS quotes carry them) as {"bid","ask","spread"}; None when the quote has
    no two-sided prices (a stock locked at its band, or a provider whose quotes carry no bid and ask)."""
    try:
        bid,ask = float(quote["bid"]),float(quote["ask"])
    except (KeyError,TypeError,ValueError):
        return None
    if not (math.isfinite(bid) and math.isfinite(ask) and 0<bid<ask):
        return None
    return {"bid":bid,"ask":ask,"spread":(ask-bid)/((ask+bid)/2)}


def book_ok(row):
    """An order book read for this stock passes the scanner's book checks: spread, depth within 0.2 % of the price,
    and not at a broker circuit limit."""
    cfg = CONFIG["scanner"]
    spread,depth = row.get("spread"),row.get("depth")
    if row.get("book_pending") or not all(isinstance(x,(int,float)) and math.isfinite(x) for x in (spread,depth)):
        return False
    return 0<=spread<=cfg["max_spread"] and depth>=cfg["min_depth"] and row.get("circuit_locked") is False


def refresh(broker,now=None,clock=lambda:datetime.now(IST),depth_max_age=0):
    """The market sweep (below, _refresh). Its requests are tagged 'scanner' for the multi-provider router: with
    a Dhan scanner route active, 1,000 stocks cost one request instead of 20 FYERS requests."""
    from . import marketdata as md
    with md.using("scanner"):
        return _refresh(broker,now,clock,depth_max_age)


def _refresh(broker,now=None,clock=lambda:datetime.now(IST),depth_max_age=0):
    """Exchange controls, regime and live quotes for every stock; spreads and order books for the most liquid
    candidates. With FYERS the spread comes from each quote's best bid and ask, and the book (depth) is read only for
    the stocks the fleet is about to choose (check_books) and again before every entry: reading 150 books every other
    scan was most of the FYERS data rate limit on 1 Dec 2026. A provider whose quotes carry no bid and ask still has
    the books read here. depth_max_age (seconds): a book read less than this long ago in the same session is reused."""
    now = now or clock()
    trading = session(now)["status"]=="Open"
    latest = scanner.last_close_date(now)
    if latest is None:
        raise ValueError("Missing exchange calendar")
    reports = service.read("exchange.json",{})
    if reports.get("session_date") != latest.isoformat() or not reports.get("surveillance_available"):
        exchange.refresh(latest)
        reports = service.read("exchange.json",{})
    try:
        band_pct = exchange.bands(latest)
    except ValueError:
        band_pct = {}
    day = now.date() if trading else latest
    # NSE publishes its daily regulatory-indicator file after the session, for use on the next
    # trading day. During live hours, use the latest completed report (already refreshed above);
    # requesting today's not-yet-published file makes this readiness check fail every morning.
    flags = reports["symbols"]
    # Restrict the market-status observation to the NSE equity normal segment.
    halted = broker.halted()          # FYERS / Upstox market status; Angel One / Yahoo: NIFTY activity proxy
    if trading and halted is None:
        raise ValueError("NSE cash-market halt status unavailable")
    # Outside the session FYERS reports the cash segment as CLOSED, which is not a halt.
    # No paper entry can happen then, and live depth is re-checked before every entry.
    if not trading and halted is not None:
        halted = False
    # The Lab's framework back-test needs over a year of NIFTY 50 daily bars: fetch the whole FYERS history (from
    # 7 May 2023) once while the archive is short, then only the last 130 days.
    have = len(data.candles("NSE:NIFTY50-INDEX","1d"))
    days = 130 if have>=400 else max(130,(now.date()-datetime(2023,5,7).date()).days)
    benchmark = broker.history("NSE:NIFTY50-INDEX",1440,days)
    if len(benchmark)<64:
        raise ValueError("Insufficient Nifty history")
    closes = [b["c"] for b in benchmark]
    quote_rows = {}
    instruments = [r for r in data.instruments() if r["series"]=="EQ"]
    for i in range(0,len(instruments),50):         # FYERS allows 50 symbols per quote call
        requested = ["NSE:"+r["symbol"]+"-EQ" for r in instruments[i:i+50]]
        reply = broker.quotes(requested)
        quote_rows.update({key[4:-3]:v for key,v in reply.items()})   # the provider paces its own calls
    if not quote_rows:
        raise ValueError("No confirmed broker quotes")
    idx = broker.quotes(["NSE:NIFTY50-INDEX","NSE:INDIAVIX-INDEX"])
    def current(q):
        # Closed market: the last price is the last session's close. FYERS stamps closed-day quotes with the current
        # date (00:00 UTC), not the trade time, so any stamp from the last session onwards counts.
        return q and (0<=clock().timestamp()-q["stamp"]<=30 if trading else
                      latest<=datetime.fromtimestamp(q["stamp"],IST).date()<=clock().date())
    changes = [q["change"] for q in quote_rows.values() if current(q) and q["change"] is not None]
    adv,dec = sum(c>0 for c in changes),sum(c<0 for c in changes)
    n,v = idx.get("NSE:NIFTY50-INDEX"),idx.get("NSE:INDIAVIX-INDEX")
    regime = {"nifty":n["price"] if current(n) else None,"vix":v["price"] if current(v) else None,
              "sma50":sum(closes[-50:])/50,"nifty_return_63":closes[-1]/closes[-64]-1,
              "breadth":adv/max(1,dec) if changes else None}
    rows,candidates = {},[]
    for item in instruments:
        sym = item["symbol"]
        ref = reports["symbols"].get(sym,{})
        info = {k:val for k,val in ref.items() if k in ("delivery_pct","turnover")}
        info["surveillance"] = flags.get(sym,{}).get("surveillance")
        rows[sym] = info
        quote = quote_rows.get(sym)
        if not current(quote):
            continue
        # Circuit status for every stock from NSE's price band and the reference close (no broker calls):
        # during the session the band applies to the last close; after it, to the close before that.
        prev = ref.get("price") if trading else (ref["price"]/(1+ref["change"]) if ref.get("price") and
                                                 ref.get("change") is not None and ref["change"]>-1 else None)
        if prev and sym in band_pct:
            pct = band_pct[sym] if band_pct[sym] is not None else 10.0      # 'No Band' F&O stocks: 10 % dynamic band
            lower,upper = prev*(1-pct/100),prev*(1+pct/100)
            info.update(lower=round(lower,2),upper=round(upper,2),band_pct=band_pct[sym],
                        circuit_locked=not lower*1.001<quote["price"]<upper*.999)
        if info["surveillance"] is False and info.get("turnover",0)>=CONFIG["scanner"]["min_turnover"] and quote["price"]>=CONFIG["scanner"]["min_price"]:
            candidates.append(sym)
    # Spread and order book only while the market is open, and only for the most liquid candidates plus pinned stocks:
    # the broker rate-limits, and closed-market books are empty.
    depth_at = None
    if trading:
        pinned = set(service.read("watchlist.json",{}).get("pinned",[]))
        sweep = sorted(candidates,key=lambda s:-rows[s].get("turnover",0))[:int(CONFIG["scanner"].get("depth_sweep",150))]
        previous = service.read("controls.json",{}) if depth_max_age>0 else {}
        kept = previous.get("symbols",{}) if previous.get("session_date")==day.isoformat() else {}
        for sym in list(dict.fromkeys(sweep+[s for s in candidates if s in pinned])):
            quote,old = quote_rows[sym],kept.get(sym) or {}
            try:
                age = time.time()-float(old.get("book_at") or 0)
            except (TypeError,ValueError):
                age = float("inf")
            if all(isinstance(old.get(k),(int,float)) for k in ("lower","upper","spread","depth")) and 0<=age<depth_max_age:
                book,at = {k:old[k] for k in BOOK_KEYS if k in old},float(old["book_at"])     # read earlier: reused
            elif (top := quote_book(quote)) is not None:
                rows[sym].update(**top,book_pending=True)     # depth: read when the fleet chooses it (check_books)
                continue
            else:
                try:
                    book,at = broker.depth("NSE:"+sym+"-EQ"),time.time()
                except (ValueError,KeyError):
                    continue
            depth_at = max(depth_at or 0,at)
            rows[sym].update(**book,book_at=at,circuit_locked=not book["lower"]<quote["price"]<book["upper"])
    finished = clock()
    if finished.date()!=now.date() or (session(finished)["status"]=="Open")!=trading:
        raise ValueError("Market session changed during scan")
    service.write("quotes.json",quote_rows)
    service.write("controls.json",{"session_date":day.isoformat(),"surveillance_as_of":latest.isoformat(),
                                  "regime":regime,"market_halt":halted,
                                  "stamp":time.time(),"depth_at":depth_at,"symbols":rows})
    service._directory.cache_clear()
    service._scan.cache_clear()
    return len(quote_rows)


def check_books(broker,rows,want,max_reads=None,clock=time.time):
    from . import marketdata as md
    with md.using("scanner"):
        return _check_books(broker,rows,want,max_reads,clock)


def _check_books(broker,rows,want,max_reads=None,clock=time.time):
    """The fleet's stock choice: walk the eligible stocks best-ranked first and keep the first `want` whose order book
    passes (book_ok). A book is read (one FYERS request) only for a stock whose spread came from its quote
    (book_pending), at most `max_reads` (default 2 x want + 5) per call; a stock with a book read earlier is judged on
    it. Every book read is saved to controls.json, so the Scanner shows a thin or wide one at once. Returns the rows
    that pass, in their order; a row without exchange controls (no controls.json entry) is kept as it is."""
    if want<=0 or not rows:
        return []
    snap = service.read("controls.json",{}) or {}
    symbols = snap.get("symbols") or {}
    quotes = service.read("quotes.json",{}) or {}
    limit = 2*want+5 if max_reads is None else max_reads
    out,reads = [],0
    for r in rows:
        if len(out)>=want:
            break
        c = symbols.get(r["symbol"])
        if c is None:
            out.append(r)
            continue
        if c.get("book_pending"):
            if reads>=limit:
                continue
            reads += 1
            try:
                book = broker.depth("NSE:"+r["symbol"]+"-EQ")
            except (ValueError,KeyError):
                book = None                               # one-sided book: at a band edge, nothing to buy or sell
            c.pop("book_pending",None)
            if book is None:
                c.update(depth=None,book_at=clock())
                continue
            price = (quotes.get(r["symbol"]) or {}).get("price") or (book["bid"]+book["ask"])/2
            c.update(**book,book_at=clock(),circuit_locked=not book["lower"]<price<book["upper"])
            r.update({k:c[k] for k in BOOK_KEYS+("circuit_locked",) if k in c})
        if book_ok(c):
            out.append(r)
    if reads:
        snap["symbols"] = symbols
        snap["depth_at"] = max(float(snap.get("depth_at") or 0),clock())
        service.write("controls.json",snap)
        service._directory.cache_clear()
        service._scan.cache_clear()
    return out
