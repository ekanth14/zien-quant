"""Launch locally with python -m india_terminal. Broker operations run in a child."""
import argparse
from collections import deque
from datetime import date, datetime
from functools import lru_cache
from getpass import getpass
from http.cookies import SimpleCookie
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import mimetypes
import os
import platform
from pathlib import Path
import re
import secrets
import subprocess
import sys
import threading
import time
from urllib.parse import parse_qs,urlsplit
from .passwords import hash_password, verify_password
from . import keep_awake, paperbots, portfolio_replay, service
from .access import HOUR, Access, lasts_until
from .ledger import Ledger
from .market import CHART_ONLY, CONFIG, INTERVALS, IST, ROOT, next_session_event, session

# ZILLERS India pages (same layout and theme as ZILLERS crypto); each page is its own HTML file.
PAGES = {"/":"desk.html","/practice":"practice.html","/live":"live.html","/markets":"markets.html","/scanner":"scanner.html","/lab":"lab.html",
         "/bots":"bots.html","/system":"system.html","/pnl":"pnl.html","/flow":"flow.html",
         "/quant":"quant.html","/sectors":"sectors.html","/swing":"swing.html"}
STATIC_TYPES = {".css":"text/css",".js":"text/javascript",".png":"image/png",".txt":"text/plain",".svg":"image/svg+xml"}
ASSETS = Path(__file__).with_name("static")
HEADERS = [("Server","ZienIndia/1"),("Cache-Control","no-store"),("X-Content-Type-Options","nosniff"),("Referrer-Policy","no-referrer"),
           ("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; "
                                      "frame-ancestors 'none'; base-uri 'none'; form-action 'self'")]
MUTEX = threading.RLock()
LAB_LOCK = threading.Lock()
SESSIONS = {}
ATTEMPTS = deque()
WORKER = None
def setup():
    ledger = Ledger()
    with ledger.tx() as db:
        if db.execute("SELECT id FROM admins").fetchone():
            raise ValueError("The India terminal already has an administrator")
    password = getpass("Choose your India terminal administrator password (at least 12 characters): ")
    if len(password)<12 or password!=getpass("Repeat password: "):
        raise ValueError("Password too short or entries differ")
    with ledger.tx() as db:
        db.execute("INSERT INTO admins VALUES(1,?)",(hash_password(password),))
    print("India terminal administrator created.")


def reset_admin(ledger=None, ask=input, secret=getpass):
    """Forgotten password: replace the administrator password from this computer's terminal only (no web route).
    Requires typing RESET, then a new password twice. The old hash is overwritten in place, so the terminal never
    has a window without an administrator. Sign-ins kept for the day end now; others in a running terminal stay valid
    until they expire (at most an hour) or the terminal is restarted."""
    ledger = ledger or Ledger()
    with ledger.tx() as db:
        if not db.execute("SELECT id FROM admins WHERE id=1").fetchone():
            raise ValueError("No administrator exists yet. Run: python -m india_terminal setup")
    print("This replaces the ZILLERS India administrator password. The old password stops working immediately.")
    if ask("Type RESET to continue: ").strip()!="RESET":
        raise ValueError("Cancelled: the administrator password was not changed")
    password = secret("New administrator password (at least 12 characters): ")
    if len(password)<12 or password!=secret("Repeat password: "):
        raise ValueError("Password too short or entries differ; nothing was changed")
    with ledger.tx() as db:
        db.execute("UPDATE admins SET hash=? WHERE id=1",(hash_password(password),))
        ledger.event(db,datetime.now(IST),"AdminPasswordReset","",{"via":"local command"})
    access().forget()
    with MUTEX:
        ATTEMPTS.clear()
    print("Administrator password replaced. Restart the terminal to end sign-ins that are already open.")


def access():
    return Access(service.RUNTIME/"access.db")


UNIVERSE_WORKER = None
DISCOVERY = {"d": None}


def discovery():
    """Strategy discovery (india_terminal/discovery.py), refused while the halt latch is engaged."""
    if DISCOVERY["d"] is None:
        from .discovery import Discovery
        DISCOVERY["d"] = Discovery(halted=lambda: bool(Ledger().controls()["halted"]))
    return DISCOVERY["d"]


def universe_job():
    """Start the universe worker (build + backfill) unless one is already running."""
    global UNIVERSE_WORKER
    with MUTEX:
        if UNIVERSE_WORKER is not None and UNIVERSE_WORKER.poll() is None:
            raise ValueError("The universe refresh is already running")
        service.write("backfill.json",{**service.read("backfill.json",{}),"running":True,"queued_at":time.time()})
        UNIVERSE_WORKER = subprocess.Popen([sys.executable,"-m","india_terminal","universe"],cwd=ROOT,stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def universe_scheduler(every=900):
    """After 18:00 IST on a session day, refresh the universe once if it is older than the last close. Shares held overnight get NSE's
    closing price here, so that the account is right while the bots are stopped."""
    def loop():
        checked = None
        while True:
            try:
                now = datetime.now(IST)
                if checked != now.date():
                    from .exchange import refresh_calendar
                    for year in range(now.year,now.year+1+int(now.month>=10)):
                        try:
                            refresh_calendar(year)
                        except (OSError,ValueError):
                            pass  # Preserve the last validated schedule if publication is pending.
                    checked = now.date()
                from . import deals, margins
                deals.refresh(now)
                margins.refresh()
                last = service.scanner.last_close_date(now)
                built = service.read("universe.json",{}).get("as_of")
                if last and now.hour>=18 and (not built or built<last.isoformat()):
                    universe_job()
            except Exception:
                pass
            try:
                from . import overnight
                overnight.step(Ledger(),datetime.now(IST))
            except Exception:
                pass                                       # asked again in 15 minutes
            time.sleep(every)
    threading.Thread(target=loop,name="universe-scheduler",daemon=True).start()


def jobs(mode,launch):
    global WORKER
    with MUTEX:
        if WORKER is not None and WORKER.poll() is None:
            raise ValueError("The worker is already running")
        service.write("startup.json",{"running":True,"checks":[],"time":time.time(),"verdict":"Starting checks"})
        cmd = [sys.executable,"-m","india_terminal","check","--mode",mode]
        if launch:
            cmd.append("--launch")
        WORKER = subprocess.Popen(cmd,cwd=ROOT,stdin=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


@lru_cache(maxsize=8)
def lab_result(symbol,interval,product,bucket):
    return service.research(symbol,interval,product)


@lru_cache(maxsize=8)
def flow_market(interval,bars,by,top,minute):
    from . import orderflow
    return orderflow.market_river(interval,max(10,min(bars,200)),by,top)


@lru_cache(maxsize=16)
def framework_result(symbols,alpha,pcm,risks,rebalance,years,bucket,pit=None):
    from . import framework
    return framework.run(list(symbols),alpha,pcm,risks,rebalance,years,pit_top=pit)


class Handler(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def send(self,status,body,mime="application/json",cookie=None,location=None):
        self.reply(status,body if isinstance(body,bytes) else json.dumps(body,allow_nan=False).encode(),mime,cookie,location)

    def reply(self,status,raw,mime,cookie=None,location=None):
        self.send_response_only(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(raw)))
        for name,value in HEADERS:
            self.send_header(name,value)
        if cookie:
            self.send_header("Set-Cookie",cookie)
        if location:
            self.send_header("Location",location)
        self.end_headers()
        self.wfile.write(raw)

    def host_ok(self):
        port = self.server.server_port
        return self.headers.get("Host") in (f"127.0.0.1:{port}",f"localhost:{port}")

    def cookie(self,name):
        jar = SimpleCookie()
        try:
            jar.load(self.headers.get("Cookie",""))
        except Exception:
            return None
        return jar[name].value if name in jar else None

    def cookie_flags(self):
        return "HttpOnly; SameSite=Strict; Path=/"

    def signed(self):
        token = self.cookie("india_session")
        if not token:
            return False
        with MUTEX:
            if SESSIONS.get(token,0)>time.monotonic():
                return True
        left = access().kept(token)          # a sign-in kept for the day; looked up every hour, so a new password ends it
        if left:
            with MUTEX:
                SESSIONS[token] = time.monotonic()+min(left,HOUR)
        return left>0

    def viewer(self):
        """The name on this browser's viewing link, or None."""
        token = self.cookie("india_viewer")
        return access().viewer(token) if token else None

    def may_see(self):
        """The administrator and invited viewers may read the paper account. Only the administrator may change anything."""
        return self.signed() or self.viewer() is not None

    def open_link(self,token):
        if self.viewer() is None:
            found = access().accept(token) if re.fullmatch(r"[A-Za-z0-9_-]{43}",token) else None
            if not found:
                page = ("<!doctype html><meta charset=utf-8><title>ZILLERS India</title><p>This link has ended, was removed, or is already open "
                        "in as many browsers as it allows. Ask the administrator for a new one.</p>")
                return self.send(403,page.encode(),"text/html; charset=utf-8")
            return self.send(303,b"",cookie=f"india_viewer={found[0]}; {self.cookie_flags()}; Max-Age={found[1]}",location="/live")
        return self.send(303,b"",location="/live")

    @staticmethod
    def password_locked():
        """Five wrong passwords within a minute lock every password check for the rest of that minute."""
        with MUTEX:
            now = time.monotonic()
            while ATTEMPTS and ATTEMPTS[0]<now-60:
                ATTEMPTS.popleft()
            return len(ATTEMPTS)>=5

    def password_ok(self,password):
        if self.password_locked():
            return False
        with self.server.ledger.tx() as db:
            row = db.execute("SELECT hash FROM admins WHERE id=1").fetchone()
        ok = bool(row and isinstance(password,str) and verify_password(password,row[0]))
        if not ok:                                  # only failures count towards the lockout
            with MUTEX:
                ATTEMPTS.append(time.monotonic())
        return ok

    def do_GET(self):
        if not self.host_ok():
            return self.send(403,{"error":"Loopback host required"})
        url = urlsplit(self.path)
        path = url.path.rstrip("/") or "/"
        if path in PAGES:
            return self.send(200,(ASSETS/PAGES[path]).read_bytes(),"text/html; charset=utf-8")
        if path.startswith("/invite/"):
            return self.open_link(path[len("/invite/"):])
        if not path.startswith("/api/"):
            target = (ASSETS/path.lstrip("/")).resolve()
            # Only real files inside static/, with a known type: no traversal, no directory listing.
            if ASSETS.resolve() in target.parents and target.is_file() and target.suffix in STATIC_TYPES:
                return self.send(200,target.read_bytes(),STATIC_TYPES[target.suffix])
            return self.send(404,{"error":"Not found"})
        args = {k:v[-1] for k,v in parse_qs(url.query).items()}
        symbol = args.get("symbol","BPCL").upper()
        interval = args.get("interval","1d")
        if not re.fullmatch(r"[A-Z0-9&-]{1,24}",symbol) or (interval not in INTERVALS and interval not in CHART_ONLY):
            return self.send(400,{"error":"Invalid symbol or interval"})
        if interval in ("1m","30s") and path in ("/api/candles","/api/desk"):
            from . import chartfeed
            chartfeed.watch(symbol,interval)              # the chart feed worker fetches / builds these bars
        ledger = self.server.ledger
        try:
            if path=="/api/status":
                ctrl = ledger.controls()
                now = datetime.now(IST)
                response = {"mode":ctrl["mode"],"running":bool(ctrl["running"]),"halted":bool(ctrl["halted"]),
                            "reason":ctrl["reason"],"beat":service.read("fleet.json",{}).get("stamp"),"session":session(now),"next_event":next_session_event(now),"authenticated":self.signed()}
                response["viewer"] = None if response["authenticated"] else self.viewer()
            elif path=="/api/desk":
                response = {**service.desk(symbol,interval),"fleet":service.read("fleet.json",{})}
            elif path=="/api/daily-history":
                from .nse_history import research_bars
                series = research_bars(symbol,8000)
                response = {"symbol":symbol,"exchange":bool(series),"bars":series or service.records(symbol,"1d",limit=8000)}
            elif path=="/api/markets":
                response = {"rows":[r for r in service.markets() if r["series"]=="EQ"]}
            elif path=="/api/scanner":
                ctrl = ledger.controls()
                response = {**service.scan(),"mode":ctrl["mode"],"running":bool(ctrl["running"]),
                            "rotation":service.read("rotation.json",{})}
            elif path=="/api/lab":
                if not LAB_LOCK.acquire(blocking=False):
                    return self.send(409,{"error":"Strategy Lab is already running"})
                try:
                    response = lab_result(symbol,interval,args.get("product","CNC"),int(time.time()//900))
                finally:
                    LAB_LOCK.release()
            elif path=="/api/portfolio-replay":
                defaults = portfolio_replay.defaults()
                if not args:
                    return self.send(200,defaults)
                symbols = tuple(dict.fromkeys(s.strip().upper() for s in args.get("symbols","").split(",")))
                if not 2<=len(symbols)<=12 or any(not re.fullmatch(r"[A-Z0-9&-]{1,24}",s) for s in symbols):
                    raise ValueError("Enter 2 to 12 NSE symbols separated by commas")
                response = service.replay_portfolio(
                    symbols,args.get("model","momentum"),date.fromisoformat(args.get("start",defaults["start"])),
                    date.fromisoformat(args.get("end") or datetime.now(IST).date().isoformat()),
                    float(args.get("capital",defaults["capital"])),int(args.get("stress",1)))
            elif path=="/api/system":
                startup = service.read("startup.json",{"verdict":"Checks have not run","checks":[]})
                if startup.get("running") and (WORKER is None or WORKER.poll() is not None):
                    startup = {**startup,"running":False,"verdict":"Worker interrupted. Run checks again."}
                response = {"startup":startup,"fleet":service.read("fleet.json",{}),"calendar":CONFIG["calendar"],
                            "sources":CONFIG["sources"],"live":"Locked","model_mode":"Shadow unless worker enforcement is enabled",
                            "device":{"system":platform.system(),"python":platform.python_version(),"cpus":os.cpu_count(),
                                      "awake":keep_awake.STATE["awake"],"keeps_awake":bool(CONFIG.get("keep_awake",True))},
                            "risk":CONFIG["risk"],"last_quote":max((q["stamp"] for q in service.read("quotes.json",{}).values()),default=None)}
            elif path=="/api/live/controls":
                ctrl = ledger.controls()
                watch = service.read("watchlist.json",{})
                response = {"paused":bool(service.read("entries.json",{}).get("paused")),"pinned":watch.get("pinned",[]),
                            "picks":watch.get("picks",service.WATCHED),"running":bool(ctrl["running"]),"halted":bool(ctrl["halted"])}
            elif path.startswith("/api/live/commands/"):
                from .commands import CommandQueue
                cmd = CommandQueue().get(int(path.rsplit("/",1)[1]))
                if not cmd:
                    return self.send(404,{"error":"Unknown command"})
                response = {k:cmd[k] for k in ("id","kind","status","result","created_at","done_at")}
            elif path=="/api/lab/discovery":
                response = discovery().status()
            elif path=="/api/lab/lean":
                from . import lean_bridge
                response = lean_bridge.status()
            elif path=="/api/lab/engines":
                from . import engines_bridge
                response = engines_bridge.status()
            elif path=="/api/pit/screen":
                # Qanat-style as-of screen over point-in-time quarterly results (fundamentals.py)
                from . import fundamentals
                clauses = fundamentals.parse_clauses(args.get("q",""))
                day = date.fromisoformat(args.get("as_of") or datetime.now(IST).date().isoformat())
                when = datetime(day.year,day.month,day.day,23,59,tzinfo=IST).timestamp()
                pool = [s["symbol"] for s in service.read("universe.json",{}).get("symbols",[])[:min(300,int(args.get("top","100")))]]

                def price_of(sym,at):
                    bars = [b for b in service.records(sym,"1d",limit=600) if b["t"]<=at]
                    return bars[-1]["c"] if bars else None
                actions = service.read("corporate_actions.json",{})
                response = {**fundamentals.screen(pool,when,clauses,price_of,lambda s: actions.get(s,{}).get("events",[])),
                            "as_of_date":day.isoformat()}
            elif path=="/api/flow/river":
                from . import orderflow
                response = orderflow.stock_river(symbol,interval,int(args.get("limit","300")))
            elif path=="/api/practice":
                from . import practice
                response = practice.overview()
            elif path=="/api/practice/replay":
                from . import practice
                response = practice.replay(args["day"],args["until"],args.get("symbols","").upper().split(","))
            elif path=="/api/flow/radar":
                from . import radar
                response = radar.view()
            elif path=="/api/flow/deals":
                from . import deals
                response = deals.view()
            elif path=="/api/flow/market":
                from . import orderflow
                if args.get("by","sector") not in ("sector","stock"):
                    raise ValueError("by must be sector or stock")
                response = flow_market(interval,int(args.get("bars","30")),args.get("by","sector"),int(args.get("top","60")),
                                       int(time.time()//60))
            elif path=="/api/framework":
                from . import framework
                if "alpha" not in args:
                    return self.send(200,framework.options())
                top = args.get("symbols","").strip()
                pit = int(args["pit"]) if args.get("pit") else None
                if pit:                                      # point-in-time: pool = universe by liquidity rank
                    symbols = tuple(s["symbol"] for s in service.read("universe.json",{}).get("symbols",[])[:300])
                elif top:
                    symbols = tuple(dict.fromkeys(s.strip().upper() for s in top.split(",") if s.strip()))
                    if any(not re.fullmatch(r"[A-Z0-9&-]{1,24}",s) for s in symbols):
                        raise ValueError("Invalid NSE symbol")
                else:
                    symbols = tuple(framework.universe(min(40,max(2,int(args.get("top","20"))))))
                risks = tuple(r for r in args.get("risk","").split(",") if r)
                response = framework_result(symbols,args["alpha"],args.get("pcm","equal"),risks,int(args.get("rebalance","5")),
                                            float(args.get("years","3")),int(time.time()//900),pit)
            elif path=="/api/flows":
                from . import flows
                response = flows.history()
            elif path=="/api/indices":
                from . import nse_mcp
                response = nse_mcp.view()
            elif path=="/api/analytics":
                response = service.analytics(symbol)
            elif path=="/api/potential":
                doc = service.potential()
                limit = min(2000,max(1,int(args.get("limit","200"))))
                response = {**{k:v for k,v in doc.items() if k!="rows"},"rows":doc.get("rows",[])[:limit]}
            elif path=="/api/candles":
                response = service.candles(symbol,interval,int(args.get("limit","600")))
            elif path=="/api/live":
                seen = self.may_see()
                positions = ledger.positions() if seen else []
                response = {**service.live(positions),"signed_in":seen,"session":session(datetime.now(IST))}
            elif path=="/api/universe":
                doc = service.read("universe.json",{})
                limit = min(2000,max(0,int(args.get("limit","100"))))
                response = {**{k:doc.get(k) for k in ("as_of","size","target","sessions","missing_sessions","min_turnover_included",
                                                      "excluded_count","source","built_at")},
                            "symbols":doc.get("symbols",[])[:limit],"backfill":service.read("backfill.json",{}),
                            "intraday":service.read("backfill_intraday.json",{}),
                            "running":UNIVERSE_WORKER is not None and UNIVERSE_WORKER.poll() is None}
            elif path=="/api/providers":
                from . import providers
                response = {"choice":providers.choice(),"choices":[{"key":k,"label":providers.LABELS.get(k,"Automatic")} for k in providers.CHOICES],
                            "backup":providers.backup_choice(),
                            "backups":[{"key":k,"label":providers.LABELS.get(k,"No backup")} for k in providers.BACKUPS],
                            "status":service.read("provider_status.json",{})}
            elif path.startswith("/api/quant/"):
                from . import quant_api                  # money flow, research-note strategies, formula tools
                response = quant_api.get(path[len("/api/quant/"):],args,ledger if self.may_see() else None)
            elif path.split("/")[2] in ("sectors","swing","structure","note"):
                from . import ported_api                 # features ported from market-lab (docs/MARKET_LAB_PORT.md)
                response = ported_api.get(path[len("/api/"):],args,symbol,interval)
            elif path=="/api/momentum":
                if not self.may_see():
                    return self.send(401,{"error":"Sign in to view your paper account"})
                from . import momentum
                response = momentum.view(ledger,args.get("book","momentum"))
            elif path=="/api/intraday":
                if not self.may_see():
                    return self.send(401,{"error":"Sign in to view your paper account"})
                from . import intraday
                response = intraday.view(ledger)
            elif path=="/api/bigplayer":
                if not self.may_see():
                    return self.send(401,{"error":"Sign in to view your paper account"})
                from . import bigplayer
                response = bigplayer.view(ledger)
            elif path=="/api/fast":
                if not self.may_see():
                    return self.send(401,{"error":"Sign in to view your paper account"})
                from . import fastdesk
                response = fastdesk.view(ledger)
            elif path=="/api/experiments":
                from . import experiments
                response = experiments.view()
            elif path=="/api/access":
                if not self.signed():
                    return self.send(401,{"error":"Administrator sign-in required"})
                response = {"links":access().links()}
            elif path in ("/api/pnl/review","/api/pnl/signals"):
                if not self.may_see():
                    return self.send(401,{"error":"Sign in to view your paper account"})
                from . import review
                if path=="/api/pnl/review":
                    response = review.review(ledger,args)
                else:
                    rows = [{**{k:v for k,v in s.items() if k!="plan"},**{k:(s.get("plan") or {}).get(k) for k in ("entry","stop","target")}}
                            for s in review.signals(ledger)]
                    response = {"rows":rows,"refused":review.refused(ledger,datetime.now(IST))}
            elif path in ("/api/pnl","/api/bots"):
                if not self.may_see():
                    return self.send(401,{"error":"Sign in to view your paper account"})
                response = ledger.report() if path=="/api/pnl" else {"rows":paperbots.snapshot(ledger)}
            else:
                return self.send(404,{"error":"Unknown route"})
            self.send(200,response)
        except (ValueError,KeyError) as exc:
            self.send(422,{"error":str(exc)[:200]})
        except (BrokenPipeError,ConnectionResetError):
            return
        except Exception:
            self.send(500,{"error":"Local data could not be processed"})

    def do_POST(self):
        scheme = "http://"
        if not self.host_ok() or self.headers.get("Origin")!=scheme+self.headers.get("Host","") or self.headers.get_content_type()!="application/json":
            return self.send(403,{"error":"Use the local terminal"})
        try:
            size = int(self.headers.get("Content-Length","0"))
            if not 1<=size<=8192:
                return self.send(400,{"error":"Invalid payload size"})
            body = json.loads(self.rfile.read(size))
            if not isinstance(body,dict):
                raise ValueError("JSON object required")
            path,now = urlsplit(self.path).path,datetime.now(IST)
            ledger = self.server.ledger
            if path=="/api/login":
                if self.password_locked():
                    return self.send(429,{"error":"Too many wrong passwords; wait a minute"})
                if not self.password_ok(body.get("password")):
                    return self.send(401,{"error":"Sign-in failed. New installation? Run python -m india_terminal setup locally."})
                token = secrets.token_urlsafe(32)
                with MUTEX:
                    for k in [k for k,v in SESSIONS.items() if v<=time.monotonic()]:
                        del SESSIONS[k]
                    today = body.get("today") is True
                    ends = lasts_until(now,today)
                    left = round(ends-now.timestamp())
                    SESSIONS[token] = time.monotonic()+min(left,HOUR)
                if today:
                    access().keep(token,ends)
                return self.send(200,{"ok":True},cookie=f"india_session={token}; {self.cookie_flags()}; Max-Age={left}")
            if not self.signed():
                if path=="/api/logout" and self.viewer():
                    access().leave(self.cookie("india_viewer"))
                    return self.send(200,{"ok":True},cookie=f"india_viewer=; {self.cookie_flags()}; Max-Age=0")
                return self.send(401,{"error":"Administrator sign-in required"})
            if path=="/api/logout":
                token = self.cookie("india_session")
                with MUTEX:
                    SESSIONS.pop(token,None)
                access().forget(token)
                return self.send(200,{"ok":True},cookie=f"india_session=; {self.cookie_flags()}; Max-Age=0")
            if path=="/api/access":
                if body.get("action")=="invite":
                    link = access().invite(body.get("name"),body.get("days",30),body.get("browsers",2))
                    return self.send(200,{"ok":True,"link":"/invite/"+link})
                if body.get("action")!="remove":
                    raise ValueError("Unknown action")
                access().remove(body.get("id"))
                return self.send(200,{"ok":True})
            if path=="/api/control":
                action = body.get("action")
                if action=="release" and not self.password_ok(body.get("password")):
                    return self.send(403,{"error":"Administrator password required to release the halt"})
                if action in ("check","start"):
                    mode = body.get("mode","PAPER")
                    if mode not in ("PAPER","OBSERVE"):
                        raise ValueError("Live order routing is locked")
                    jobs(mode,action=="start")
                elif action in ("halt","release","stop"):
                    ledger.control(action,now)
                else:
                    raise ValueError("Unknown action")
            elif path in ("/api/live/manual","/api/live/position","/api/live/bot","/api/live/stocks"):
                # Live controls: administrator session AND the password typed again for every action (paper only).
                if self.password_locked():
                    return self.send(429,{"error":"Too many wrong passwords; wait a minute"})
                if not self.password_ok(body.get("password")):
                    return self.send(401,{"error":"Wrong administrator password"})
                ctrl = ledger.controls()
                listed = {r["symbol"] for r in service.markets() if r["series"]=="EQ"}
                if path=="/api/live/manual":
                    sym = str(body.get("symbol","")).strip().upper()
                    inr,stop,target = float(body["inr"]),float(body["stop_pct"])/100,float(body["target_pct"])/100
                    product = body.get("product","CNC")
                    if sym not in listed:
                        raise ValueError(f"{sym or 'symbol'} is not a listed NSE EQ stock")
                    if not (1000<=inr<=1e7 and .005<=stop<=.2 and .002<=target<=1 and product in ("CNC","MIS","LONG","SHORT")):
                        raise ValueError("Amount Rs 1,000 - 1 crore, stop 0.5-20 %, target 0.2-100 %, product CNC, MIS or the intraday book")
                    if ctrl["halted"] or not ctrl["running"]:
                        return self.send(409,{"error":"Start the paper fleet first (and release any halt): it places the order"})
                    from .commands import CommandQueue
                    if product in ("LONG","SHORT"):
                        cid = CommandQueue().submit("INTRADAY",{"symbol":sym,"side":product,"inr":inr,"stop_pct":stop,"target_pct":target},"admin")
                        return self.send(202,{"ok":True,"command_id":cid})
                    cid = CommandQueue().submit("MANUAL_BUY",{"symbol":sym,"inr":inr,"stop_pct":stop,"target_pct":target,"product":product},"admin")
                    return self.send(202,{"ok":True,"command_id":cid})
                if path=="/api/live/position":
                    sym = str(body.get("symbol","")).strip().upper()
                    if body.get("action")=="modify":
                        pos = ledger.modify(sym,float(body["stop"]),float(body["target"]),now,"admin")
                        return self.send(200,{"ok":True,"stop":pos["stop"],"target":pos["target"]})
                    if body.get("action")!="close":
                        raise ValueError("Unknown position action")
                    if not ctrl["running"]:
                        return self.send(409,{"error":"The paper fleet is not running, so it cannot price the close"})
                    from .commands import CommandQueue
                    return self.send(202,{"ok":True,"command_id":CommandQueue().submit("CLOSE",{"symbol":sym},"admin")})
                if path=="/api/live/bot":
                    paused = body.get("action")=="pause"
                    if body.get("action") not in ("pause","resume"):
                        raise ValueError("Unknown bot action")
                    service.write("entries.json",{"paused":paused,"at":time.time(),"by":"admin"})
                    return self.send(200,{"ok":True,"paused":paused})
                pinned = list(dict.fromkeys(str(x).strip().upper() for x in body.get("pinned",[]) if str(x).strip()))
                bad = [x for x in pinned if x not in listed]
                if bad or len(pinned)>25:
                    raise ValueError("Not listed NSE EQ: "+", ".join(bad[:5]) if bad else "At most 25 pinned stocks")
                picks = int(body.get("picks",service.WATCHED))
                if not 0<=picks<=20:
                    raise ValueError("Scanner picks must be 0-20")
                service.write("watchlist.json",{"pinned":pinned,"picks":picks,"at":time.time()})
                return self.send(200,{"ok":True,"pinned":pinned,"picks":picks,"note":"Used from the next fleet rotation"})
            elif path in ("/api/lab/discovery/run","/api/lab/discovery/schedule","/api/lab/discovery/remove"):
                if path.endswith("/run"):
                    res = discovery().start("manual","admin")
                    return self.send(202 if res["started"] else 409,res)
                if path.endswith("/schedule"):
                    return self.send(200,{"schedule":discovery().set_schedule(bool(body.get("enabled")))})
                sid = str(body.get("id",""))
                if not (len(sid)==10 and sid.isalnum()):
                    raise ValueError("Invalid rule id")
                return self.send(200,{"removed":sid}) if discovery().remove(sid) else self.send(404,{"error":"Rule not found"})
            elif path=="/api/lab/engines":
                from . import engines_bridge
                sym,eng = str(body.get("symbol","")).strip().upper(),str(body.get("engine",""))
                if eng not in engines_bridge.ENGINES or not re.fullmatch(r"[A-Z0-9&-]{1,24}",sym):
                    raise ValueError("Choose an engine and an NSE stock")
                raw = body.get("params") or {}
                if not isinstance(raw,dict) or len(raw)>12:
                    raise ValueError("Invalid engine parameters")
                params = {}
                for k,v in raw.items():
                    if not re.fullmatch(r"[a-z_]{1,24}",str(k)) or isinstance(v,bool) or not isinstance(v,(int,float)) or not (-1e9<v<1e9):
                        raise ValueError("Engine parameters must be numbers")
                    params[str(k)] = v
                engines_bridge.start(eng,sym,params)
                return self.send(202,{"ok":True})
            elif path=="/api/lab/lean":
                sym,key = str(body.get("symbol","")).strip().upper(),str(body.get("strategy",""))
                if not re.fullmatch(r"[A-Z0-9&-]{1,24}",sym) or not re.fullmatch(r"[a-z0-9_]{1,48}",key):
                    raise ValueError("Choose an NSE stock and a Lab strategy")
                from . import lean_bridge
                lean_bridge.start(sym,key)
                return self.send(202,{"ok":True})
            elif path=="/api/universe":
                universe_job()
                return self.send(202,{"ok":True,"note":"Universe refresh started (NSE reports, then bar backfill)"})
            elif path=="/api/providers":
                from . import providers
                doc = providers.set_choice(body.get("choice",""),"admin",body.get("backup"))
                return self.send(200,{"ok":True,**doc,"note":"Used from the next check, sync or fleet start"})
            elif path=="/api/momentum":
                from . import momentum
                if body.get("action")=="start":
                    momentum.start(ledger,float(body["budget"]),now,body.get("careful") is True,body.get("book","momentum"),
                                   body.get("by_risk") is True)
                elif body.get("action")=="stop":
                    momentum.stop(ledger,now,body.get("book","momentum"))
                else:
                    raise ValueError("Unknown action")
            elif path=="/api/intraday":
                from . import intraday
                action = body.get("action")
                if action=="start":
                    intraday.start(ledger,float(body["budget"]),body.get("shorts") is True,now)
                elif action=="close":
                    intraday.close(ledger,str(body.get("symbol","")),now)
                elif action in ("shorts","guard","flip","resume","stop"):
                    intraday.switch(ledger,action,body.get("on") is True,now)
                else:
                    raise ValueError("Unknown action")
            elif path=="/api/experiments":
                from . import experiments
                experiments.switch(body.get("name"),body.get("on"))
                with ledger.tx() as db:
                    ledger.event(db,now,"Experiment",detail={"name":body["name"],"on":body["on"]})
            elif path in ("/api/bigplayer","/api/fast"):
                from . import bigplayer
                bot = path[5:]
                if body.get("action")=="start":
                    bigplayer.start(ledger,float(body["budget"]),now,bot)
                elif body.get("action")=="stop":
                    bigplayer.stop(ledger,now,bot)
                else:
                    raise ValueError("Unknown action")
            elif path=="/api/bots":
                symbol = str(body.get("symbol","")).upper()
                row = next((r for r in service.markets() if r["symbol"]==symbol and r["series"]=="EQ"),None)
                if not row:
                    raise ValueError("Choose a listed NSE EQ instrument")
                eligible = any(r["symbol"]==symbol and not r["reasons"] for r in service.scan()["rows"]) if body["kind"]=="GRID" else False
                paperbots.create(ledger,symbol,body["kind"],float(body["budget"]),float(body["step"]),now,eligible)
            else:
                return self.send(404,{"error":"Unknown route"})
            self.send(200,{"ok":True})
        except (ValueError,KeyError,TypeError) as exc:
            self.send(400,{"error":str(exc)[:160]})


class Server(ThreadingHTTPServer):
    # The default listen backlog (5) refuses connections on Windows when a page loads its scripts and APIs at once.
    request_queue_size = 128
    daemon_threads = True
    # On Windows this option would let a second program share the port, and each would get some of the requests.
    allow_reuse_address = sys.platform!="win32"


def make_server(port, ledger):
    """The terminal binds to loopback only (127.0.0.1); nothing is exposed to other machines."""
    # Load native numeric libraries on the main thread before accepting concurrent requests on Windows.
    from . import core_server, lab, rustcore
    if core_server.ready():
        def sessions():
            with MUTEX:
                return {token:end-time.monotonic() for token,end in SESSIONS.items()}
        try:
            return core_server.CoreServer(port,ledger,Handler,pages=PAGES,types=STATIC_TYPES,assets=ASSETS,headers=HEADERS,sessions=sessions)
        except rustcore.CoreError:
            pass                                    # Python serves the pages
    server = Server(("127.0.0.1",port),Handler)
    server.ledger = ledger
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command",nargs="?",default="serve",choices=["serve","setup","reset-admin","check","sync","universe","telegram","token","chartfeed","kite-mcp"])
    parser.add_argument("--setup",action="store_true",help="telegram: link the bot to your group (send /setup there)")
    parser.add_argument("--test",action="store_true",help="telegram: send one test message to the group")
    parser.add_argument("--forget",action="store_true",help="kite-mcp: sign out of Kite's MCP server")
    parser.add_argument("--port",type=int,default=8900)
    parser.add_argument("--symbol",default="BPCL")
    parser.add_argument("--mode",choices=["PAPER","OBSERVE"],default="PAPER")
    parser.add_argument("--launch",action="store_true",help=argparse.SUPPRESS)
    parser.add_argument("--defer-broker",action="store_true",help="Check the local systems without contacting FYERS")
    args = parser.parse_args()
    if args.command=="setup":
        setup()
    elif args.command=="reset-admin":
        try:
            reset_admin()
        except ValueError as exc:
            raise SystemExit(str(exc))
    elif args.command=="chartfeed":
        # Its own worker (reads broker keys): 1-minute history and live 30-second bars for the Desk chart.
        from . import chartfeed
        chartfeed.main()
    elif args.command=="token":
        # Exit 0: FYERS token valid for at least 30 more minutes. Exit 2: missing, expired or about to expire.
        from .broker import Fyers
        exp = Fyers.token_expiry()
        if exp is None:
            print("FYERS token: missing")
            sys.exit(2)
        left = exp-time.time()
        print(f"FYERS token: {'valid' if left>1800 else 'EXPIRED' if left<=0 else 'expires soon'} "
              f"(until {datetime.fromtimestamp(exp,IST):%d %b %H:%M} IST)")
        sys.exit(0 if left>1800 else 2)
    elif args.command=="kite-mcp":
        from .providers import kite_mcp
        sys.exit(kite_mcp.main(args.forget))
    elif args.command=="telegram":
        # Its own process: the only one that reads the Telegram bot token from .env.
        from . import telegram_bot
        telegram_bot.main([f for f,on in (("--setup",args.setup),("--test",args.test)) if on])
    elif args.command=="check":
        from .startup import check_all
        print(check_all(args.mode,args.launch,defer_broker=args.defer_broker)["verdict"])
    elif args.command=="universe":
        # Worker: rebuild the top-N universe from NSE reports, then backfill bars through the active provider.
        from . import providers, universe
        print(universe.build())
        broker, fallback = providers.build()
        providers.write_status(broker, fallback)
        print(universe.backfill(broker))
        if getattr(broker,"realtime",False):             # broker history: keep a year of 15m bars for the top 100
            print(universe.backfill_intraday(broker, top=100))
            # point-in-time quarterly results (new filings only), for the as-of screen and the PEAD candidate
            from . import fundamentals
            print(fundamentals.run([s["symbol"] for s in service.read("universe.json",{}).get("symbols",[])[:100]]))
            # NSE corporate actions, re-verified through today so the Lab may promote on the newest bars too
            from datetime import date as _date
            from . import corp_actions
            print(corp_actions.run([s["symbol"] for s in service.read("universe.json",{}).get("symbols",[])[:100]],_date(2023,1,1)))
    elif args.command=="sync":
        from . import providers
        broker, fallback = providers.build()
        providers.write_status(broker, fallback)
        print("Provider:", broker.name, "(fallback: " + fallback + ")" if fallback else "")
        broker.status()
        for tf,days in ((5,30),(15,90),(60,180),(1440,1000)):
            print(tf,len(broker.history(args.symbol,tf,days)))
    else:
        if os.environ.get("INDIA_UNIVERSE_SCHEDULER","1")!="0":
            universe_scheduler()
        if os.environ.get("INDIA_DISCOVERY_SCHEDULER","1")!="0":
            discovery().scheduler()    # a discovery run every 3 days (when enabled); first check 5 min after start
        ledger = Ledger()
        try:
            server = make_server(args.port,ledger)
        except OSError as exc:
            raise SystemExit(f"Port {args.port} is used by another program or not allowed. Close that program, or choose another "
                             f"port: python -m india_terminal --port {args.port+1}") from exc
        keep_awake.start(lambda:ledger.controls()["running"])
        with server:
            print(f"India stock terminal http://127.0.0.1:{server.server_port}",flush=True)
            server.serve_forever()


if __name__=="__main__":
    main()
