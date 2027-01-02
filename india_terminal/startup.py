"""Run readiness checks in the isolated worker before a paper launch."""
import asyncio
import os
import sys
import time
from collections import Counter
from datetime import date, datetime
from . import models, service, sidecar
from .fleet import run
from .ledger import Ledger
from .market import CONFIG, IST, session


def controls_evidence(snapshot,today):
    """What the exchange controls of the session `today` prove; ValueError when they don't cover it."""
    rows = snapshot.get("symbols",{}).values()
    if not today or snapshot.get("session_date")!=today.isoformat() or snapshot.get("market_halt") is not False:
        raise ValueError("Current NSE surveillance, circuit and market-halt controls required")
    if all(row.get("surveillance") is None for row in rows):
        raise ValueError("NSE's surveillance list is not available. Run the checks again in a few minutes.")
    if not any(row.get("surveillance") is False and row.get("circuit_locked") is not None for row in rows) or not snapshot.get("regime"):
        raise ValueError("Scanner reference data incomplete")
    listed = datetime.fromisoformat(snapshot.get("surveillance_date") or snapshot["session_date"]).date()
    return f"{len(rows)} instruments"+(f" · surveillance list of {listed.day} {listed:%b}, the newest from NSE" if listed!=today else "")


def claim(ledger,now):
    """The right to run the paper fleet: an open file to keep, or None while another fleet has it. The system frees the lock when a
    process ends, however it ends, so a "running" mark in the ledger without a lock is a leftover and is cleared."""
    service.STATE.mkdir(parents=True,exist_ok=True)
    lock = (service.STATE/"fleet.lock").open("a+b")
    try:
        if os.name=="nt":
            import msvcrt
            lock.seek(0)
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        else:
            import fcntl
            fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except OSError:
        lock.close()
        return None
    if ledger.controls()["running"]:
        ledger.control("stop",now)
    return lock


def daily_evidence(state,now):
    """What the daily prices prove; ValueError when most stocks lack the last close, because the scanner rejects those."""
    day,missing,of = state["day"],state["missing"],state["of"]
    if not of:
        raise ValueError("The stock list is empty. Rebuild it on the System page.")
    if missing<=of*.1:
        return f"{of-missing} of {of} stocks up to {day.day} {day:%b}"
    if day==now.date():
        return f"NSE has not published the prices of {day.day} {day:%b} yet; ZILLERS keeps asking"
    raise ValueError(f"{missing} of {of} stocks lack the prices of {day.day} {day:%b}, so the bots can't choose them. Run the checks again.")


def calendar_horizon(now):
    """A warning a month before NSE's holiday list ends: without the next year's list every day counts as closed."""
    end = date(max(CONFIG["calendar"]["years"]),12,31)
    left = (end-now.date()).days
    if left<31:
        raise ValueError(f"NSE's holidays are known until {end.day} {end:%b %Y}, {left} days from now. ZILLERS asks NSE for the next year "
                         "every day; without it nothing trades after that day.")
    return f"NSE's holidays are known until {end.day} {end:%b %Y}"


ORDER_BOOK = {"spread_unknown","depth_unknown"}              # nobody can know these while the market is closed


def tradeable_stocks(rows, is_open):
    """How many stocks the scanner lets through, and what holds most of the others back. ValueError when almost none is left."""
    later = {"risk_off"} if is_open else ORDER_BOOK|{"risk_off"}
    ready = sum(not set(r["reasons"])-later for r in rows)
    if ready<5:
        why = Counter(x for r in rows for x in r["reasons"] if x not in later).most_common(2)
        raise ValueError(f"Only {ready} of {len(rows)} stocks can be traded. Most often: "
                         +", ".join(f"{name.replace('_',' ')} ({n})" for name,n in why))
    weak = any("risk_off" in r["reasons"] for r in rows)
    return (f"{ready} of {len(rows)} stocks pass every check"+("" if is_open else " that can be made before the open")
            +(". The market is weak now, so the bots buy none of them until it recovers" if weak else ""))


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
        service.write("startup.json",{"running":True,"checks":checks,"now":{"group":group,"name":name},"time":time.time(),"verdict":"Checking"})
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
    mine = claim(ledger,now) if launch else None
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
    check("Broker","Holiday list",lambda:calendar_horizon(now),False)
    ticker = "NSE:RELIANCE-EQ"
    def quote():
        q = broker.quotes([ticker])[ticker]
        if session(now)["status"]=="Open" and not 0<=time.time()-q["stamp"]<=30:
            raise ValueError("Provider quote is stale")
        cached = service.read("quotes.json",{})
        cached["RELIANCE"] = dict(q,provider=getattr(broker,"name","Provider"))
        service.write("quotes.json",cached)
        return getattr(broker,"name","Broker")+" · "+datetime.fromtimestamp(q["stamp"],IST).isoformat()
    check("Data","Quote",quote)
    second = getattr(broker,"second",None)
    if second is not None:                                   # asked directly, so that the first provider can't answer for it
        def backup():
            if not second.quotes([ticker]).get(ticker):
                raise ValueError(second.name+" has no price for RELIANCE")
            return f"{second.name} answers when {broker.name} can't"
        check("Data","Backup provider",backup,False)
    elif getattr(broker,"backup_problem",None):
        def missing():
            raise ValueError(broker.backup_problem)
        check("Data","Backup provider",missing,False)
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
        # A snapshot of this session under 10 minutes old (an earlier check or the fleet's rotation) is reused: the
        # sweep takes minutes under the shared FYERS budget and would only repeat the same observations.
        recent = service.read("controls.json",{})
        reuse = (session(now)["status"]=="Open" and recent.get("session_date")==now.date().isoformat()
                 and 0<=time.time()-recent.get("stamp",0)<=600)
        if broker_ok and not reuse:
            from .controls import refresh
            refresh(broker,now)
        snapshot = service.read("controls.json",{})
        today = now.date() if session(now)["status"]=="Open" else service.scanner.last_close_date(now)
        return controls_evidence(snapshot,today)
    check("Data","Exchange controls",controls)
    def daily():
        from . import bhav_history,moneyflow
        return daily_evidence(bhav_history.catch_up(moneyflow.top_symbols(2000),now),now)
    check("Data","Daily prices",daily,False)
    check("Data","Scanner",lambda:len(service.scan()["rows"]) or None)
    check("Data","Tradeable stocks",lambda:tradeable_stocks(service.scan()["rows"],session(now)["status"]=="Open"),False)
    check("Models","Rule desk",lambda:service.desk("BPCL","1d")["score"] is not None,False)
    check("Models","Promoted strategies",lambda:str(sum(len(v["strategies"]) for v in service.read("promoted_strategies.json",{}).values()))+" promoted",False)
    # Native engines (warnings only: the fleet never depends on them).
    def cpp_kernels():
        from . import native
        if native.backend()!="native":
            raise ValueError("C++ kernels not loaded: "+str(native.status())[:120]+" (python scripts/build_native.py)")
        return "C++ quant kernels loaded ("+str(native.status())[:60]+")"
    check("Native","C++ quant kernels",cpp_kernels,False)
    def rust_core():
        from . import rustcore
        service.scan()
        if rustcore.status()!="loaded":
            raise ValueError("Rust core: "+rustcore.status()[:160])
        more = ", the broker calls, the Telegram bot and the web pages" if rustcore.direct() and sys.platform=="win32" else ""
        return "Rust core answers Markets, the scan, the ranking, the labs, the paper ledger"+more
    check("Native","Rust core",rust_core,False)
    def ocaml_gate():
        from . import risk_gate
        risk = CONFIG["risk"]
        order = {"entry":100,"stop":98,"target":106,"qty":100,"nav":1e6,"cash":1e6,"adv":1e9,"open":0}
        sound,full = risk_gate.check_orders([order,{**order,"open":risk["open_cap"]}],risk,timeout=15)
        if (sound["status"],full["status"])!=("agree","blocked"):
            raise ValueError("OCaml risk gate: "+sound["detail"])
        return "OCaml risk gate checks every order Rust approves"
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
        names.extend(models.chat_models())
        return ", ".join(names) or None
    check("LLMs","Ollama",discover)
    for name in names:
        def ping(model=name):
            import json
            r = models.local_json(11434,"/api/chat",{"model":model,"format":"json","stream":False,"think":False,
                "messages":[{"role":"user","content":'Return only {"ready":true}'}]},timeout=45)
            return json.loads(r["message"]["content"]).get("ready") is True
        check("LLMs",name,ping,False)
    def debate_check():
        # A reasoned rejection of this deliberately incomplete proposal is a successful readiness test.
        reply = models.debate({"purpose":"readiness probe","symbol":"RELIANCE","data":"insufficient"})
        return reply.get("model")
    check("LLMs","Full debate",debate_check)
    failures = [c["name"] for c in checks if c["status"]=="fail"]
    if defer_broker:
        failures.append("Broker verification pending")
    if launch and mine is None:
        failures.append("Fleet already active")
    if launch and not failures:
        with ledger.tx() as db:
            latest = db.execute("SELECT coalesce(max(id),0) FROM events WHERE kind IN ('HALT','STOP','RELEASE')").fetchone()[0]
        if generation!=latest:
            failures.append("Operator changed controls during startup")
        else:
            try:
                ledger.control("start",datetime.now(IST),mode=mode,expected_generation=generation)
            except ValueError as exc:
                failures.append(str(exc))
    verdict = "NOT on board · "+", ".join(failures) if failures else "Partly on board" if any(c["status"]=="warn" for c in checks) else f"All {len(checks)} checks passed"
    checks.append(dict(group="Launch",name="Paper fleet",status="ok" if launch and not failures else "skipped",
                       detail="Started" if launch and not failures else "No launch",latency_ms=0))
    result = {"running":False,"checks":checks,"verdict":verdict,"time":time.time(),"failed":failures}
    service.write("startup.json",result)
    if launch and not failures:
        try:
            asyncio.run(run(broker,ledger))
        finally:
            ledger.control("stop",datetime.now(IST))
    if mine:
        mine.close()
    return result
