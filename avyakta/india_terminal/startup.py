"""Run readiness checks in the isolated worker before a paper launch."""
import asyncio
import os
import time
from datetime import datetime
from . import models, service, sidecar
from .fleet import run
from .ledger import Ledger
from .market import IST, session


def real_trading_rows(checks):
    """'Real trading' group: is a broker connected for REAL orders? Problems show as WARN, never FAIL, so they never
    stop the paper fleet. Only FYERS can place real orders; other providers are data-only."""
    from . import live_trading as lt
    from .fleet import real_trading_checks
    start = time.monotonic()
    s = lt.settings()
    try:
        result = real_trading_checks()
        rows = [(c["name"],c["ok"],c["detail"]) for c in result["checks"]]
    except Exception as exc:
        rows = [("FYERS order API",False,f"NOT CONNECTED: {type(exc).__name__}")]
    connected = any(n=="FYERS order API" and ok for n,ok,_ in rows)
    mode = (f"ARMED: real orders with ₹{s['capital_inr']:,.0f} across {s['slots']} companies" if s.get("armed")
            else "Off: paper only (arm it on the Live page)")
    rows.insert(0,("Real orders",connected,("CONNECTED to FYERS" if connected else "NOT CONNECTED to FYERS")+" · "+mode))
    others = [name for key,name in (("ANGEL_API_KEY","Angel One"),("UPSTOX_ANALYTICS_TOKEN","Upstox")) if os.environ.get(key)]
    if others:
        rows.append(("Other brokers",True,", ".join(others)+": connected for market data only; real orders go through FYERS"))
    ms = round(1000*(time.monotonic()-start))
    for name,ok,detail in rows:
        checks.append(dict(group="Real trading",name=name,status="ok" if ok is True else "warn",detail=str(detail)[:200],latency_ms=ms))
    service.write("startup.json",{"running":True,"checks":checks,"time":time.time(),"verdict":"Checking"})


def start_fleet(ledger,mode,generation,failures):
    """Mark the paper fleet started. A fleet that is already running with a fresh heartbeat is left alone (returns the
    heartbeat age in seconds); a stale 'running' flag from a worker that died is cleared first. Problems are appended
    to `failures`. Returns None when this call started (or failed to start) the fleet."""
    if ledger.controls()["running"]:
        beat = service.read("fleet.json",{}).get("stamp") or 0
        if 0 <= time.time()-beat <= 90:
            return int(time.time()-beat)
        ledger.control("stop",datetime.now(IST))
        with ledger.tx() as db:
            generation = db.execute("SELECT coalesce(max(id),0) FROM events WHERE kind IN ('HALT','STOP','RELEASE')").fetchone()[0]
    with ledger.tx() as db:
        latest = db.execute("SELECT coalesce(max(id),0) FROM events WHERE kind IN ('HALT','STOP','RELEASE')").fetchone()[0]
    if generation!=latest:
        failures.append("Operator changed controls during startup")
        return None
    try:
        ledger.control("start",datetime.now(IST),mode=mode,expected_generation=generation)
    except ValueError as exc:
        failures.append(str(exc))
    return None


def verdict_for(checks,failures):
    """Real-trading warnings never limit paper trading, so they never make the paper verdict 'with warnings'."""
    if failures:
        return "NOT on board · "+", ".join(failures)
    paper_warn = any(c["status"]=="warn" and c["group"]!="Real trading" for c in checks)
    real = [c for c in checks if c["group"]=="Real trading"]
    note = "" if not real else (" · real trading connected" if all(c["status"]=="ok" for c in real) else " · real trading not connected (see Real trading)")
    return ("Paper trading ready, with warnings" if paper_warn else "Paper trading ready") + note


def calendar_horizon(now):
    """Warn a month before the configured NSE holiday calendar runs out: on 1 January of an unlisted year every
    session reads 'Calendar unavailable' and nothing trades. NSE publishes the next year's holidays in December."""
    from datetime import date
    from .market import CONFIG
    last = max(int(y) for y in CONFIG["calendar"]["years"])
    end = date(last,12,31)
    days = (end-now.date()).days
    if days<31:
        raise ValueError(f"NSE holidays are configured only to {end:%d %b %Y} ({days} days left): add {last+1}'s trading "
                         f"holidays from NSE's circular to config/india.json (calendar years and holidays) before then")
    return f"configured to {end:%d %b %Y}"


def data_allowance(broker):
    """Today's shared FYERS data-request count (Standard plan: 5,000 a day; this app stops at 4,500)."""
    from . import fyers_limits
    if broker is None:
        return "Checked once the broker is connected"
    if getattr(broker,"name","")!="FYERS":
        return "FYERS data allowance not used ("+str(getattr(broker,"name","provider"))+")"
    snap = fyers_limits.snapshot()
    text = f"{snap['used']:,} of {snap['cap']:,} FYERS data requests used today, {snap['remaining']:,} left"
    if snap["strikes"]:
        text += f"; FYERS rate-limited {snap['strikes']}x today, so the app now sends at most {snap['per_minute']} a minute"
    if snap["strikes"]>=2:
        raise ValueError(text+" until tomorrow; in FYERS pauses, positions use Yahoo prices")
    if snap["remaining"]<1500:
        raise ValueError(text+": new entries stop at 300 left; open positions are still checked")
    return text


BOOK_REASONS = {"spread_unknown","depth_unknown"}   # order books are read only while the market is open


def tradeable_stocks(now=None):
    """How many scanner stocks pass every check. Very few usually means out-of-date price history. Before the open
    no stock has an order book yet (spread and depth are read from 09:15), so then it counts the stocks that pass
    every other check: on 1 Dec 2026 the 09:10 START ALL showed 'only 0 of 1208' although 60 passed at 09:36."""
    from collections import Counter
    now = now or datetime.now(IST)
    rows = service.scan()["rows"]
    ok = sum(1 for r in rows if not r["reasons"])
    if session(now)["status"]!="Open":
        ready = sum(1 for r in rows if not set(r["reasons"])-BOOK_REASONS)
        if ready>=5:
            return (f"{ready} of {len(rows)} stocks pass every check that can be made before the open; "
                    f"their order books (spread, depth) are read once the market opens at 09:15")
        rows = [{**r,"reasons":[x for x in r["reasons"] if x not in BOOK_REASONS]} for r in rows]
        ok = ready
    elif ok>=5:
        pending = sum(1 for r in rows if not r["reasons"] and r.get("book_pending"))
        return f"{ok} of {len(rows)} stocks pass every check" + (
            "; the order book's depth is read when the fleet chooses one, and again before every buy" if pending else "")
    top = Counter(reason for r in rows for reason in r["reasons"]).most_common(2)
    why = ", ".join(f"{name} {n}" for name,n in top)
    hint = " (old price history: click BACKFILL CANDLES on the System page)" if any(name=="stale_daily_history" for name,_ in top) else ""
    raise ValueError(f"only {ok} of {len(rows)} stocks can be traded; most common reasons: {why}{hint}")


def candle_history(now=None):
    """Daily candles of the most-traded stocks, which the stock choice ranks against each other. While too few reach
    the last close the fleet still runs (it keeps checking the stocks it holds) but buys nothing new."""
    cov = service.history_coverage(now)
    text = service.history_text(cov)
    back = service.read("backfill.json",{})
    recent = time.time()-float(back.get("at") or back.get("queued_at") or back.get("started") or 0)<900
    running = (f" · candle backfill running ({int(back.get('done') or 0):,} of {int(back.get('total') or 0):,} stocks)"
               if back.get("running") and recent else "")
    if not cov.get("ok"):
        raise ValueError(text+": no new buys until then; BACKFILL CANDLES brings them up to date"+running)
    gone = cov.get("missing") or []
    none = (f" · {len(gone)} have no FYERS daily history ({', '.join(gone[:3])}{', …' if len(gone)>3 else ''})"
            if gone else "")
    return text+none+running


def check_all(mode="PAPER",launch=False,broker=None,ledger=None,defer_broker=False):
    fallback = None
    if not defer_broker and broker is None:
        from . import providers
        broker, fallback = providers.build()
        providers.write_status(broker, fallback)
    ledger = ledger or Ledger()
    checks = []
    def check(group,name,fn,critical=True):
        start = time.monotonic()
        if defer_broker and name in ("Session","Real-time data","Quote","Historical candles","Depth","Exchange controls"):
            checks.append(dict(group=group,name=name,status="skipped",detail="Broker verification deferred",latency_ms=0))
            return False
        try:
            value = fn()
            if not value:
                raise ValueError("Required evidence unavailable")
            detail,status = str(value),"ok"
        except Exception as exc:
            detail,status = str(exc) if isinstance(exc,ValueError) else type(exc).__name__,"fail" if critical else "warn"
        checks.append(dict(group=group,name=name,status=status,detail=detail[:200],latency_ms=round(1000*(time.monotonic()-start))))
        service.write("startup.json",{"running":True,"checks":checks,"time":time.time(),"verdict":"Checking"})
        return status=="ok"
    now = datetime.now(IST)
    with ledger.tx() as db:
        generation = db.execute("SELECT coalesce(max(id),0) FROM events WHERE kind IN ('HALT','STOP','RELEASE')").fetchone()[0]
    check("Safety","Master halt",lambda:not ledger.controls()["halted"])
    check("Safety","Risk governor",lambda:ledger.controls()["mode"] in ("OBSERVE","PAPER"))
    broker_ok = check("Broker","Session",lambda:broker.status())
    # Paper fills need live prices: a delayed source (Yahoo) can research but never trade.
    def realtime():
        if not getattr(broker,"realtime",False):
            raise ValueError(getattr(broker,"name","Provider")+" may be delayed; add a broker key for paper trading"
                             +(" ("+fallback+")" if fallback else ""))
        return broker.name+" real time"
    check("Broker","Real-time data",realtime)
    check("Broker","Instruments",lambda:len(service.markets()) or None)
    check("Broker","Exchange calendar",lambda:session(now)["status"] if session(now)["status"]!="Calendar unavailable" else None)
    check("Broker","Calendar horizon",lambda:calendar_horizon(now),False)
    ticker = "NSE:RELIANCE-EQ"
    def quote():
        q = broker.quotes([ticker])[ticker]
        if session(now)["status"]=="Open" and not 0<=time.time()-q["stamp"]<=30:
            raise ValueError("Provider quote is stale")
        cached = service.read("quotes.json",{})
        cached["RELIANCE"] = q
        service.write("quotes.json",cached)
        return getattr(broker,"name","Broker")+" · "+datetime.fromtimestamp(q["stamp"],IST).isoformat()
    check("Data","Quote",quote)
    check("Data","Historical candles",lambda:len(broker.history("RELIANCE",15,10)) or None)
    def depth():
        try:
            return broker.depth(ticker)["bid"]
        except ValueError:
            # Outside the session the order book is empty by design; every paper entry re-reads live depth
            # (spread, size, circuits) in fleet.risk before the ledger accepts it, so nothing trades on this.
            if session(now)["status"]!="Open":
                return "Market closed: order book empty; live depth is re-checked before every entry"
            raise
    check("Data","Depth",depth)
    def controls():
        if broker_ok:
            from .controls import refresh
            from .fleet import BOOK_REUSE
            refresh(broker,now,depth_max_age=BOOK_REUSE)
        snapshot = service.read("controls.json",{})
        today = now.date() if session(now)["status"]=="Open" else service.scanner.last_close_date(now)
        if not today or snapshot.get("session_date")!=today.isoformat() or snapshot.get("market_halt") is not False:
            raise ValueError("Current NSE surveillance, circuit and market-halt controls required")
        if not any(row.get("surveillance") is False and row.get("circuit_locked") is not None
                   for row in snapshot.get("symbols",{}).values()) or not snapshot.get("regime"):
            raise ValueError("Scanner reference data incomplete")
        return f"{len(snapshot['symbols'])} instruments"
    check("Data","Exchange controls",controls)
    check("Data","Candle history",lambda:candle_history(now),False)
    check("Data","Data allowance",lambda:data_allowance(broker),False)
    check("Data","Scanner",lambda:len(service.scan()["rows"]) or None)
    check("Data","Tradeable stocks",lambda:tradeable_stocks(now),False)
    def rule_desk():
        try:
            return service.desk("BPCL","1d")["score"] is not None
        except ValueError as exc:
            if "No archived candles" not in str(exc):
                raise
        # A fresh install can have no daily archive yet. Seed this one readiness instrument
        # from the configured provider so the rule desk can be checked without waiting for
        # the full 2,000-stock backfill. The source remains the broker/provider; no bars are
        # synthesized. The full universe backfill is still available on the System page.
        broker.history("BPCL",1440,400)
        return service.desk("BPCL","1d")["score"] is not None
    check("Models","Rule desk",rule_desk,False)
    check("Models","Promoted strategies",lambda:str(sum(len(v["strategies"]) for v in service.read("promoted_strategies.json",{}).values()))+" promoted",False)
    # Native engines (warnings only: the fleet never depends on them).
    def cpp_kernels():
        from marketscope import native
        if native.backend()!="native":
            raise ValueError("C++ kernels not loaded: "+str(native.status())[:120]+" (python scripts/build_native.py)")
        return "C++ quant kernels loaded ("+str(native.status())[:60]+")"
    check("Native","C++ quant kernels",cpp_kernels,False)
    def ocaml_gate():
        from marketscope import risk_gate
        plan = {"capital":1e6,"entry":100,"stop":98,"target":106,"atr":2,"adv_value":5e8}
        out = risk_gate.shadow(plan)
        if out.get("status")!="agree":
            raise ValueError("OCaml risk gate "+str(out.get("status"))+": "+str(out.get("detail") or out.get("fields"))[:120])
        return "OCaml risk gate agrees with Python, rule for rule"
    check("Native","OCaml risk gate",ocaml_gate,False)
    def classifiers():
        sidecar.start()
        result = models.meta({"purpose":"readiness probe","product":"MIS","symbol":"RELIANCE",
                              "entry":100,"stop":99,"target":102,"horizon":"one session"},timeout=240)
        if result["errors"] or result["quality"] is None:
            raise ValueError("Missing classifier decisions: "+", ".join(result["errors"]))
        return f"THX-02 {result['thx02_p']:.3f}, Laya {result['laya_p']:.3f}"
    check("Models","THX-02 and Laya",classifiers,False)
    names = []
    def discover():
        names.extend(n for n in models.chat_models() if n==os.getenv("INDIA_DEBATE_MODEL","qwen3:8b"))
        return ", ".join(names) or None
    check("LLMs","Ollama",discover)
    for name in names:
        def ping(model=name):
            import json
            body = {"model":model,"format":"json","stream":False,"think":False,"keep_alive":"10m",
                    "options":{"num_predict":20,"temperature":0},
                    "messages":[{"role":"user","content":'Return only {"ready":true}'}]}
            # Big models load cold (18 GB on a 24 GB Mac can take 40s+): retry once, the second call hits a warm model.
            for attempt in (1,2):
                try:
                    r = models.local_json(11434,"/api/chat",body,timeout=300)
                    break
                except (TimeoutError, OSError):
                    if attempt==2:
                        raise
            return json.loads(r["message"]["content"]).get("ready") is True
        check("LLMs",name,ping,False)
    def debate_check():
        # A reasoned rejection of this deliberately incomplete proposal is a successful readiness test.
        reply = models.debate({"purpose":"readiness probe","symbol":"RELIANCE","data":"insufficient"})
        return reply.get("model")
    check("LLMs","Full debate",debate_check)
    if not defer_broker:
        real_trading_rows(checks)
    failures = [c["name"] for c in checks if c["status"]=="fail"]
    if defer_broker:
        failures.append("Broker verification pending")
    already = start_fleet(ledger,mode,generation,failures) if launch and not failures else None
    verdict = verdict_for(checks,failures)
    if already is not None:
        launch_row = dict(status="ok",detail=f"Already running (heartbeat {already}s ago). To load new code: STOP FLEET, then START ALL")
    elif launch and not failures:
        launch_row = dict(status="ok",detail="Started")
    elif not launch and ledger.controls()["running"]:
        launch_row = dict(status="ok",detail="Running (started earlier); paper trading is on")
    else:
        launch_row = dict(status="skipped",detail="Not started: press START ALL" if not launch else "Not started: fix the failed checks")
    checks.append(dict(group="Launch",name="Paper fleet",latency_ms=0,**launch_row))
    result = {"running":False,"checks":checks,"verdict":verdict,"time":time.time(),"failed":failures}
    service.write("startup.json",result)
    if launch and not failures and already is None:
        try:
            asyncio.run(run(broker,ledger))
        finally:
            ledger.control("stop",datetime.now(IST))
    return result
