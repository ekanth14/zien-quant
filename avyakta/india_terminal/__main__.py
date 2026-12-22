"""Launch locally with python -m india_terminal. Broker operations run in a child."""
import argparse
import html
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
from .ledger import Ledger
from .market import CHART_ONLY, CONFIG, INTERVALS, IST, ROOT, next_session_event, session

# Avyakta pages (same layout and theme as ZILLERS crypto); each page is its own HTML file.
PAGES = {"/":"desk.html","/live":"live.html","/markets":"markets.html","/scanner":"scanner.html","/lab":"lab.html",
         "/bots":"bots.html","/system":"system.html","/pnl":"pnl.html","/flow":"flow.html"}
STATIC_TYPES = {".css":"text/css",".js":"text/javascript",".png":"image/png",".txt":"text/plain",".svg":"image/svg+xml"}
ASSETS = Path(__file__).with_name("static")
MUTEX = threading.RLock()
LAB_LOCK = threading.Lock()
ATTEMPTS = deque()
INVITE_FAILS = deque()
WORKER = None
# Public listener (behind the Cloudflare tunnel): everything needs an invite (viewer) or administrator session,
# except the locked page and the stylesheets/images it uses.
LOCKED_STATIC = {"/desk.css","/india.css","/assets/z-emblem-large.png","/assets/z-app-icon.png"}
ACCESS = {"a": None}


def access():
    if ACCESS["a"] is None:
        from .access import Access
        ACCESS["a"] = Access()
    return ACCESS["a"]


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


UNIVERSE_WORKER = None
DISCOVERY = {"d": None}


def discovery():
    """Strategy discovery (india_terminal/discovery.py), refused while the halt latch is engaged."""
    if DISCOVERY["d"] is None:
        from .discovery import Discovery
        DISCOVERY["d"] = Discovery(halted=lambda: bool(Ledger().controls()["halted"]))
    return DISCOVERY["d"]


def universe_job(catch_up=False):
    """Start the universe worker (build + backfill) unless one is already running. catch_up: the short pre-market
    run that only brings existing daily history up to the last close."""
    global UNIVERSE_WORKER
    with MUTEX:
        if universe_running():
            raise ValueError("The universe refresh is already running")
        service.write("backfill.json",{**service.read("backfill.json",{}),"running":True,"queued_at":time.time()})
        env = {**os.environ,"AVYAKTA_CATCH_UP":"1"} if catch_up else None
        UNIVERSE_WORKER = subprocess.Popen([sys.executable,"-m","india_terminal","universe"],cwd=ROOT,stdin=subprocess.DEVNULL,
                                           stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,env=env,
                                           creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def universe_running():
    """Is a universe refresh / candle backfill running? Also one started by this server before a restart (it keeps
    running on its own): its progress file then says running and moved in the last 10 minutes."""
    if UNIVERSE_WORKER is not None:
        return UNIVERSE_WORKER.poll() is None
    b = service.read("backfill.json",{})
    try:
        last = max(float(b.get(k) or 0) for k in ("at","queued_at","started"))
    except (TypeError,ValueError):
        return False
    return bool(b.get("running")) and time.time()-last<600


def daily_history_behind(now):
    """True when too few of the most-traded universe stocks have daily candles up to the last close for the bot to buy
    (service.history_coverage): the evening backfill failed, for example while the internet was down."""
    cov = service.history_coverage(now)
    return bool(cov.get("top")) and not cov.get("ok")


def backfill_if_behind(now):
    """START ALL: when the daily candles are too far behind for the bot to buy, start the candle catch-up (once today's
    FYERS login is done, and unless a refresh is already running). The fleet starts anyway, keeps checking what it
    holds, and buys nothing new until enough stocks are up to date. Never stops START ALL."""
    try:
        from .live_trading import token_expiry_from_env
        expiry = token_expiry_from_env()
        if not expiry or expiry<time.time()+600 or not daily_history_behind(now):
            return False
        universe_job(catch_up=True)
        return True
    except Exception:                                     # already running, or the archive is unreadable
        return False


def history_now():
    try:
        return service.history_coverage_cached()
    except Exception as exc:
        return {"ok":False,"reason":type(exc).__name__}


def without_private(startup):
    """The start-up checks for someone who is not signed in: the 'Real trading' rows keep their status, but the broker
    account's name and funds, the money limits and this Mac's internet address are the administrator's only."""
    return {**startup,"checks":[{**c,"detail":"Sign in as administrator to see this"} if c.get("group")=="Real trading" else c
                                for c in startup.get("checks") or []]}


def morning_catch_up(now,done,start=universe_job):
    """07:30-14:30 IST on a session day, at most once: when the daily history is behind and today's FYERS login is
    done, run the short catch-up backfill (about one request per stock). Before 09:00 it is ready for the open; after a
    late login it runs at the low data priority (the trading fleet's requests come first) and the fleet picks up the
    newly current stocks as soon as it finishes."""
    from .live_trading import token_expiry_from_env
    if done.get("day")==now.date() or not session(now)["open"] or not "07:30"<=now.strftime("%H:%M")<"14:30":
        return False
    expiry = token_expiry_from_env()
    if not expiry or expiry<time.time()+600:
        return False                                      # not logged in yet: look again in 15 minutes
    done["day"] = now.date()
    if not daily_history_behind(now):
        return False
    start(catch_up=True)
    return True


def close_marks(now):
    """Value the positions still held at NSE's close from the candle archive (no FYERS data), also when the fleet was
    stopped before 15:45: the evening candle refresh brings each session's daily close."""
    from . import data
    from .ledger import Ledger, revalue_at_close
    return revalue_at_close(Ledger(),now,lambda symbol: data.candles(symbol,"1d",limit=5))


def universe_scheduler(every=900):
    """After 18:00 IST on a session day, refresh the universe once if it is older than the last close."""
    done = {}
    def loop():
        while True:
            try:
                now = datetime.now(IST)
                last = service.scanner.last_close_date(now)
                built = service.universe().get("as_of")
                if last and now.hour>=18 and (not built or built<last.isoformat()):
                    universe_job()
                else:
                    morning_catch_up(now,done)
            except Exception:
                pass
            try:
                close_marks(datetime.now(IST))            # held positions at NSE's close (every 15 minutes, local data)
            except Exception:
                pass
            try:
                # Big-player radar: NSE's evening bulk/block deal files, and in session a scan so every alert's
                # "first seen" time is recorded even when nobody has the Flow page open (notification only)
                from . import bigplayer
                bigplayer.collect_deals()
                if session(datetime.now(IST))["status"]=="Open":
                    bigplayer.radar()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop,name="universe-scheduler",daemon=True).start()


_SHADOW = {"at":0.0,"value":None}


def shadow_report(refresh=False):
    """The shadow evaluation (shadow.py) reads the whole event log and candle archive: computed at most every 10 minutes."""
    from . import shadow
    if refresh or _SHADOW["value"] is None or time.time()-_SHADOW["at"]>600:
        _SHADOW["value"],_SHADOW["at"] = shadow.evaluate(),time.time()
    return _SHADOW["value"]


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


SMOKE_WORKER = None
DATAFEED = {"proc": None, "started": 0.0}


def smoke_job(name,stream=False):
    """A provider's read-only smoke test in its own worker process (only workers read broker keys)."""
    global SMOKE_WORKER
    with MUTEX:
        if smoke_running():
            raise ValueError("A smoke test is already running")
        cmd = [sys.executable,"-m","india_terminal","marketdata","--smoke",name]+(["--stream"] if stream else [])
        SMOKE_WORKER = subprocess.Popen(cmd,cwd=ROOT,stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def smoke_running():
    return SMOKE_WORKER is not None and SMOKE_WORKER.poll() is None


CNC_WORKER = None


def cnc_research_job():
    global CNC_WORKER
    with MUTEX:
        if cnc_research_running():
            raise ValueError("The CNC research is already running")
        CNC_WORKER = subprocess.Popen([sys.executable,"-m","india_terminal","cncresearch"],cwd=ROOT,stdin=subprocess.DEVNULL,
                                      stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                      creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def cnc_research_running():
    return CNC_WORKER is not None and CNC_WORKER.poll() is None


LT_PREVIEW = {}


def longterm_panel(ledger):
    """What the P&L page shows about the long-term rules of the delivery book (longterm.py): their settings, the
    fleet's latest plan (orders for the next session, the ranking, the log) and the research behind them. Until the
    fleet has made a plan (it needs START ALL), a preview from the candle archive: never saved, never traded."""
    from . import longterm
    import sqlite3
    cfg = longterm.settings()
    plan = service.read(longterm.STATE,{}) or {}
    preview = None
    if cfg["mode"]!="off" and not plan.get("for"):
        day = longterm.archive_day()
        if day and LT_PREVIEW.get("day")!=day:
            try:
                LT_PREVIEW.update(day=day,plan=longterm.preview(ledger,datetime.now(IST)),error=None)
            except (ValueError,KeyError,OSError,sqlite3.Error) as exc:
                LT_PREVIEW.update(day=day,plan=None,error=str(exc)[:200])
        preview = LT_PREVIEW.get("plan")
    try:
        research = json.loads((Path(longterm.__file__).with_name("longterm_research.json")).read_text(encoding="utf8"))
    except (OSError,ValueError):
        research = None
    keys = ("mode","trend_tier","universe","lookback","trend_sma","max_move","holdings","keep_rank","sector_cap","invest",
            "weight_cap","size_scale","disaster_stop","trade_from","trade_until","min_coverage","max_spread_bps","ranking")
    return {"settings":{k:cfg[k] for k in keys},"weight":longterm.weight(cfg),"plan":plan or None,"preview":preview,
            "preview_error":LT_PREVIEW.get("error") if preview is None else None,"research":research,
            "exit_text":longterm.EXIT_TEXT,"strategy":longterm.STRATEGY,"rule":longterm.rule_for(cfg)}


def cnc_panel(ledger):
    """What the P&L page shows about CNC positions: the holding lock, deferred stops, trailing stops and revisions,
    the latest research summary and the most recent adaptive-target events."""
    from . import cnc, cnc_research, cnc_target
    now = datetime.now(IST)
    rows = []
    for p in ledger.positions():
        if p.get("product")!="CNC":
            continue
        lock = cnc.sellable(p,now)
        rows.append({"symbol":p["symbol"],"qty":p["qty"],"entry":p["entry"],"mark":p.get("mark"),"stop":p["stop"],
                     "target":p["target"],"initial_stop":p.get("initial_stop"),"initial_target":p.get("initial_target"),
                     "lock":{k:lock[k] for k in ("sellable","locked","release_date","reason")},"lock_text":cnc.lock_text(lock),
                     "lots":lock["lots"],"pending":p.get("pending_exit"),"trail":p.get("trail"),
                     "revisions":p.get("target_revisions") or [],"expires":p.get("expires")})
    res = cnc_research.result()
    keep = ("generated_at","data","gated","baseline_ungated","discovery","holdout","holdout_from","policies","slices",
            "best_holdout_policy","grid","trials","deflated_sharpe","verdict","by_liquidity","own_trades","shadow","seconds",
            "intraday")
    with ledger.tx() as db:
        evs = [{"stamp":r[0],"kind":r[1],"symbol":r[2],"detail":json.loads(r[3] or "{}")} for r in db.execute(
            "SELECT stamp,kind,symbol,detail FROM events WHERE kind IN ('TargetRevisionProposed','TargetRevisionVetoed',"
            "'TargetRevisionSkipped','TargetAutoRevised','TargetRevisionRefused','TargetRevisionDiscarded','TrailStopRaised',"
            "'TrailStopLowered','ChandelierStopMoved','ExitDeferred','ExitLocked','ManualCloseLocked') ORDER BY id DESC LIMIT 40")]
    for e in evs:
        d = e["detail"]
        e["summary"] = {k:d.get(k) for k in ("product","direction","action","reason","design_rule","edge_rule","why","release_date","from","to",
                                            "target_from","target_to","stop_from","stop_to","policy","deferred_until")
                        if d.get(k) is not None}
        e["summary"]["failed_gates"] = [k for k,g in (d.get("gates") or {}).items() if g.get("ok") is False] or None
        e.pop("detail")
    return {"settings":{"holding":cnc.settings(),"adaptive":cnc_target.settings()},"positions":rows,
            "research":{k:res.get(k) for k in keep},"events":evs}


def datafeed_wanted():
    from . import mdconfig
    s = mdconfig.settings()
    return mdconfig.multi(s) and any(mdconfig.route_state(p,"stream",s)!="off" for p in mdconfig.PROVIDERS)


def datafeed_supervisor(every=30):
    """Keep the data worker (python -m india_terminal datafeed) running exactly while the owner has a live-feed route
    switched on in multi-provider mode; restart it if it died (at most every 2 minutes), stop it when switched off."""
    def loop():
        while True:
            try:
                proc = DATAFEED["proc"]
                alive = (proc is not None and proc.poll() is None) or datafeed_pid_alive()
                if datafeed_wanted():
                    if not alive and time.time()-DATAFEED["started"]>120:
                        DATAFEED["proc"] = subprocess.Popen([sys.executable,"-m","india_terminal","datafeed"],cwd=ROOT,
                                                            stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                                            creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                        DATAFEED["started"] = time.time()
                elif alive:
                    proc.terminate()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop,name="datafeed-supervisor",daemon=True).start()


RADARFEED = {"proc": None, "started": 0.0}


def radarfeed_supervisor(every=30):
    """Keep the big-player radar's live feed (python -m india_terminal radarfeed) running on session days between
    09:00 and 15:35 IST; it stops by itself after the session. Restarted at most every 2 minutes. Notification only:
    the paper fleet never reads what it collects."""
    from .fyers_limits import trading_hours
    def loop():
        while True:
            try:
                proc = RADARFEED["proc"]
                alive = (proc is not None and proc.poll() is None) or pid_alive("radarfeed.json")
                if trading_hours() and not alive and time.time()-RADARFEED["started"]>120:
                    RADARFEED["proc"] = subprocess.Popen([sys.executable,"-m","india_terminal","radarfeed"],cwd=ROOT,
                                                         stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                                         creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                    RADARFEED["started"] = time.time()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop,name="radarfeed-supervisor",daemon=True).start()


BIGBOT = {"proc": None, "started": 0.0, "study": None}


def bigbot_supervisor(every=5):
    """The Big Player Paper Bot (owner, 22 Dec 2026; paper only, bigbot.py) has a process only while the owner has a paper
    session open, from 15 minutes before the open until it is settled. Whatever goes wrong here stays here."""
    def loop():
        while True:
            try:
                from . import bigbot
                proc = BIGBOT["proc"]
                alive = (proc is not None and proc.poll() is None) or pid_alive("bigbot.json")
                if bigbot.supervise(time.time()) and not alive and time.time()-BIGBOT["started"]>20:
                    BIGBOT["proc"] = subprocess.Popen([sys.executable,"-m","india_terminal","bigbot"],cwd=ROOT,
                                                      stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                                      creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
                    BIGBOT["started"] = time.time()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop,name="bigbot-supervisor",daemon=True).start()


def bigbot_study_job():
    """Score past alerts again in its own low-priority process (bigbot_research.py: read only, no provider is asked)."""
    if bigbot_study_running():
        raise ValueError("The study is already running")
    BIGBOT["study"] = subprocess.Popen([sys.executable,"-m","india_terminal","bigbot-study"],cwd=ROOT,
                                       stdin=subprocess.DEVNULL,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,
                                       creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))


def bigbot_study_running():
    return BIGBOT["study"] is not None and BIGBOT["study"].poll() is None


def bigbot_action(body,now):
    """The owner's commands to the paper bot's own ledger. There is no other way to change it, and none of them can reach
    an order, another paper account or a setting of the site."""
    import sqlite3
    from . import bigbot, bigbot_tap
    action = body.get("action")
    if action=="recorder":
        if not isinstance(body.get("on"),bool):
            raise ValueError("Say whether the recorder should be on")
        on = bigbot_tap.set_enabled(body["on"])
        return "The recorder is on" if on else "The recorder is off: the bot gets no alerts or prices"
    if action=="study":
        bigbot_study_job()
        return "The study started (about 20 seconds)"
    if action not in ("start","pause","resume","end","close","reconcile"):
        raise ValueError("Unknown action")
    if action=="close" and type(body.get("position")) is not int:
        raise ValueError("Say which simulated position to close")
    if action=="reconcile" and not isinstance(body.get("symbol"),str):
        raise ValueError("Say which stock the price is for")
    try:
        store = bigbot.Store()
        if action=="start":
            sid = store.start(body.get("settings"),now)
            bigbot_tap.set_enabled(True)               # without it the session would get no alerts and no prices
            return f"Paper session {sid} started, the recorder is on"
        if action=="close":
            store.close(body["position"],now)
            return "It closes at the next valid quote"
        if action=="reconcile":
            n = store.reconcile(body["symbol"],body.get("price"),now)
            return f"{n} simulated position{'s' if n!=1 else ''} settled at the typed price"
        getattr(store,action)(now)
    except sqlite3.Error as exc:                   # each command is one transaction: nothing of it was kept
        raise ValueError(f"The paper bot's file is busy or damaged, nothing was changed ({exc})") from exc
    return {"pause":"Entries paused","resume":"Entries resumed","end":"The session is ending"}[action]


def pid_alive(status_file):
    """A worker started by an earlier web server (it outlives a server restart) counts as running."""
    pid = (service.read(status_file,{}) or {}).get("pid")
    if not pid:
        return False
    try:
        os.kill(int(pid),0)
    except (OSError,ValueError):
        return False
    return True


def datafeed_pid_alive():
    """A data worker started by an earlier web server (it outlives a server restart) counts as running."""
    pid = (service.read("datafeed.json",{}) or {}).get("pid")
    if not pid:
        return False
    try:
        os.kill(int(pid),0)
    except (OSError,ValueError):
        return False
    return True


def shutdown():
    """`python -m india_terminal shutdown` (used by `zillers.sh stop`): stop the paper fleet cleanly through its own
    control (it finishes its loop and exits; open positions stay in the ledger) and the data worker. The web server,
    chart feed and Telegram bot are stopped by the launcher itself."""
    ledger = Ledger()
    stopped = []
    if ledger.controls()["running"]:
        ledger.control("stop",datetime.now(IST))
        stopped.append("paper fleet (STOP recorded; it exits after its current step)")
    pid = (service.read("datafeed.json",{}) or {}).get("pid")
    if pid and datafeed_pid_alive():
        try:
            os.kill(int(pid),15)
            stopped.append(f"data worker (pid {pid})")
        except OSError:
            pass
    print("Stopped: "+", ".join(stopped) if stopped else "Paper fleet already stopped; no data worker running")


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
    server_version = "ZienIndia/1"
    def log_message(self,*args):
        pass

    def send(self,status,body,mime="application/json",cookie=None,location=None):
        raw = body if isinstance(body,bytes) else json.dumps(body,allow_nan=False).encode()
        self.send_response(status)
        self.send_header("Content-Type",mime)
        self.send_header("Content-Length",str(len(raw)))
        self.send_header("Cache-Control","no-store")
        self.send_header("X-Content-Type-Options","nosniff")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'self'")
        if self.public():
            self.send_header("Strict-Transport-Security","max-age=31536000")
        if cookie:
            self.send_header("Set-Cookie",cookie)
        if location:
            self.send_header("Location",location)
        self.end_headers()
        self.wfile.write(raw)

    def public(self):
        """True on the public listener (reached only through the tunnel)."""
        return bool(getattr(self.server,"public",False))

    def host_ok(self):
        if self.public():
            return self.headers.get("Host","").lower() in self.server.public_hosts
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
        return "HttpOnly; SameSite=Strict; Path=/" + ("; Secure" if self.public() else "")

    def signed(self):
        """Administrator signed in: the session is stored (hashed) in access.db, so it survives a server restart and
        lasts through the market day (access.admin_expiry)."""
        token = self.cookie("india_session")
        try:
            return bool(token) and access().admin(token)
        except Exception:
            return False

    def viewer(self):
        """Name on the invite behind this browser's viewer session (public listener only)."""
        if not self.public():
            return None
        if not hasattr(self,"_viewer"):
            self._viewer = access().viewer(self.cookie("india_viewer"))
        return self._viewer

    def allowed(self):
        """Local requests keep the original behaviour; public ones need an invite or administrator session."""
        return not self.public() or self.signed() or bool(self.viewer())

    def locked(self,status=401):
        return self.send(status,(ASSETS/"locked.html").read_bytes(),"text/html; charset=utf-8")

    def invite_page(self,token):
        """GET /invite/<token>: a confirm page only. Chat apps fetch links to build previews, so a GET must never
        use one of the invite's devices; the person presses the button (a POST) to open the terminal."""
        info = access().peek(token)
        if not info:
            return self.locked_message(403,"This invite link is not recognised. Check that you opened the whole link "
                                           "(it ends in a long code after /invite/), or ask the administrator for a new one.")
        name = html.escape(info["name"])
        if info["status"]=="REVOKED":
            return self.locked_message(403,f"Hi {name}. This invite link was cancelled by the administrator. Ask them for a new one.")
        if info["status"]=="EXPIRED":
            return self.locked_message(403,f"Hi {name}. This invite link has expired. Ask the administrator for a new one.")
        if info["status"]=="FULL":
            return self.locked_message(200,f"Hi {name}. This invite is already open on its {info['devices']} device"
                                           f"{'s' if info['devices']>1 else ''}. If this is one of them, just open "
                                           f"{html.escape(self.headers.get('Host',''))} in the same browser. Otherwise ask the "
                                           f"administrator to reset your devices.")
        safe = html.escape(token,quote=True)
        until = datetime.fromtimestamp(info["expires"],IST).strftime("%d %b %Y")
        return self.locked_message(200,
            f"<b>Hi {name} 👋</b></p><p>Welcome to Avyakta: live NSE prices, the scanner, the strategy Lab, the "
            f"paper-trading bots and their P&amp;L, read only. Tap the button to open it on this device. Your invite "
            f"works on {info['devices']} device{'s' if info['devices']>1 else ''} until {until}.</p>"
            f'<p><form method="post" action="/invite/{safe}"><button class="btn primary" type="submit" '
            f'style="font-size:15px;padding:10px 22px">Open Avyakta on this device</button></form>')

    def locked_message(self,status,message):
        """The locked page with its two paragraphs replaced by `message` (HTML, already escaped)."""
        page = (ASSETS/"locked.html").read_text(encoding="utf-8")
        page = re.sub(r'<div id="msg">.*?</div>',lambda _: f'<div id="msg"><p>{message}</p></div>',page,flags=re.S)
        return self.send(status,page.encode(),"text/html; charset=utf-8")

    def invite(self,token):
        """POST /invite/<token> (the confirm button): open a viewer session in this browser, then go to the desk."""
        with MUTEX:
            now = time.monotonic()
            while INVITE_FAILS and INVITE_FAILS[0]<now-60:
                INVITE_FAILS.popleft()
            if len(INVITE_FAILS)>=20:
                return self.locked(429)
        try:
            session_token,age = access().redeem(token,self.headers.get("User-Agent",""))
        except ValueError:
            with MUTEX:
                INVITE_FAILS.append(time.monotonic())
            return self.locked(403)
        # Lax (not Strict) so the cookie is sent when the viewer opens the link from a chat or e-mail app.
        flags = "HttpOnly; SameSite=Lax; Path=/" + ("; Secure" if self.public() else "")
        return self.send(303,b"",cookie=f"india_viewer={session_token}; {flags}; Max-Age={age}",location="/")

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
        if self.public():
            if path.startswith("/invite/"):
                return self.invite_page(path[len("/invite/"):])
            if path=="/locked":
                return self.locked(200)
            if not self.allowed():
                if path in LOCKED_STATIC:
                    return self.send(200,(ASSETS/path.lstrip("/")).read_bytes(),STATIC_TYPES[Path(path).suffix])
                if path.startswith("/api/"):
                    return self.send(401,{"error":"Private terminal: open your invite link"})
                return self.locked()
        if path in PAGES:
            return self.send(200,(ASSETS/PAGES[path]).read_bytes(),"text/html; charset=utf-8")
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
        if interval in ("30s","1m","5m","15m","1h") and path in ("/api/candles","/api/desk","/api/lab"):
            from . import chartfeed
            chartfeed.watch(symbol,interval)              # the chart feed worker fetches / builds these bars
        ledger = self.server.ledger
        try:
            if path=="/api/status":
                ctrl = ledger.controls()
                now = datetime.now(IST)
                response = {"mode":ctrl["mode"],"running":bool(ctrl["running"]),"halted":bool(ctrl["halted"]),
                            "reason":ctrl["reason"],"session":session(now),"next_event":next_session_event(now),"authenticated":self.signed(),
                            "viewer":self.viewer(),"public":self.public()}
            elif path=="/api/desk":
                response = {**service.desk(symbol,interval),"fleet":service.read("fleet.json",{})}
            elif path=="/api/markets":
                response = {"rows":[r for r in service.markets() if r["series"]=="EQ"]}
            elif path=="/api/scanner":
                ctrl = ledger.controls()
                response = {**service.scan(),"mode":ctrl["mode"],"running":bool(ctrl["running"]),
                            "rotation":service.read("rotation.json",{}),"history":history_now()}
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
                if not self.signed():
                    startup = without_private(startup)
                from . import models
                response = {"startup":startup,"fleet":service.read("fleet.json",{}),"calendar":CONFIG["calendar"],
                            "sources":CONFIG["sources"],"live":"ARMED (real orders)" if (service.read("live_trading.json",{}) or {}).get("armed") else "Off (paper only)","model_mode":("THX-02 / Laya veto ENFORCED (mean probability below 0.5 blocks the entry)" if models.meta_enforced()
                                         else "THX-02 / Laya opinion recorded only (shadow)"),
                            "device":{"system":platform.system(),"python":platform.python_version(),"cpus":os.cpu_count()},
                            "risk":CONFIG["risk"],"open_risk_cap":(CONFIG.get("brackets") or {}).get("open_risk_cap"),
                            "last_quote":max((q["stamp"] for q in service.read("quotes.json",{}).values()),default=None),
                            "history":history_now(),"backfill":service.read("backfill.json",{}),
                            "backfill_running":universe_running()}
            elif path=="/api/live/controls":
                ctrl = ledger.controls()
                watch = service.read("watchlist.json",{})
                response = {"paused":bool(service.read("entries.json",{}).get("paused")),
                            "shorts":service.read("entries.json",{}).get("shorts") is True,"pinned":watch.get("pinned",[]),
                            "leverage":service.read("entries.json",{}).get("leverage") is not False,
                            "stop_guard":service.read("entries.json",{}).get("stop_guard") is not False,
                            "picks":watch.get("picks",5),"running":bool(ctrl["running"]),"halted":bool(ctrl["halted"])}
            elif path=="/api/live/real":
                if not self.signed():
                    return self.send(401,{"error":"Sign in as administrator"})
                from .live_trading import LiveMirror, token_expiry_from_env
                expiry = token_expiry_from_env()
                response = {**LiveMirror(ledger).status(),"token_expires":expiry,"token_valid":bool(expiry and expiry>time.time()+60),
                            "preflight":service.read("live_preflight.json",None),"fleet_running":bool(ledger.controls()["running"])}
                try:
                    from . import fyers_limits
                    response["data_allowance"] = fyers_limits.snapshot()
                except Exception:
                    response["data_allowance"] = None
            elif path=="/api/direction-rules":
                from . import directions
                response = directions.rules()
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
            elif path=="/api/pit/screen":
                # Qanat-style as-of screen over point-in-time quarterly results (fundamentals.py)
                from . import fundamentals
                clauses = fundamentals.parse_clauses(args.get("q",""))
                day = date.fromisoformat(args.get("as_of") or datetime.now(IST).date().isoformat())
                when = datetime(day.year,day.month,day.day,23,59,tzinfo=IST).timestamp()
                pool = [s["symbol"] for s in service.universe().get("symbols",[])[:min(300,int(args.get("top","100")))]]

                def price_of(sym,at):
                    bars = [b for b in service.records(sym,"1d",limit=600) if b["t"]<=at]
                    return bars[-1]["c"] if bars else None
                actions = service.read("corporate_actions.json",{})
                response = {**fundamentals.screen(pool,when,clauses,price_of,lambda s: actions.get(s,{}).get("events",[])),
                            "as_of_date":day.isoformat()}
            elif path=="/api/flow/river":
                from . import orderflow
                response = orderflow.stock_river(symbol,interval,int(args.get("limit","300")))
            elif path=="/api/flow/market":
                from . import orderflow
                if args.get("by","sector") not in ("sector","stock"):
                    raise ValueError("by must be sector or stock")
                response = flow_market(interval,int(args.get("bars","30")),args.get("by","sector"),int(args.get("top","60")),
                                       int(time.time()//60))
            elif path=="/api/practice/days":
                # Desk radar practice (practice.py): read-only replay data; practice trades stay in the browser
                from . import practice
                response = practice.calendar()
            elif path=="/api/practice/replay":
                from . import practice
                response = practice.replay(args.get("day",""),args.get("until"),args.get("since"))
            elif path=="/api/flow/bigplayer":
                # Big-player radar: notification / research only, never read by the paper fleet (bigplayer.py)
                from . import bigplayer
                threading.Thread(target=bigplayer.collect_deals,name="nse-deals",daemon=True).start()
                response = bigplayer.radar()
            elif path=="/api/flow/bigbot":
                # Big Player Paper Bot (paper only, own ledger). Signed-out visitors see its rules and state, never money.
                from . import bigbot_view
                response = bigbot_view.view(session_id=args.get("session"),private=bool(self.signed() or self.viewer()))
                response["admin"] = bool(self.signed())
            elif path=="/api/flow/bigbot/trade":
                if not (self.signed() or self.viewer()):
                    return self.send(401,{"error":"Sign in to see your paper account"})
                from . import bigbot_view
                if not args.get("id","").isdigit():
                    raise ValueError("Say which simulated trade")
                response = bigbot_view.trade_path(int(args["id"]))
            elif path=="/api/flow/bigbot/study":
                from . import bigbot_view
                response = {**bigbot_view.study(),"running":bigbot_study_running()}
            elif path=="/api/flow/bigbot/export":
                if not (self.signed() or self.viewer()):
                    return self.send(401,{"error":"Sign in to export your paper account"})
                from . import bigbot_view
                response = bigbot_view.export(args.get("kind",""),session_id=args.get("session"))
            elif path=="/api/framework":
                from . import framework
                if "alpha" not in args:
                    return self.send(200,framework.options())
                top = args.get("symbols","").strip()
                pit = int(args["pit"]) if args.get("pit") else None
                if pit:                                      # point-in-time: pool = universe by liquidity rank
                    symbols = tuple(s["symbol"] for s in service.universe().get("symbols",[])[:300])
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
            elif path=="/api/analytics":
                response = service.analytics(symbol)
            elif path=="/api/potential":
                doc = service.potential()
                limit = min(2000,max(1,int(args.get("limit","200"))))
                response = {**{k:v for k,v in doc.items() if k!="rows"},"rows":doc.get("rows",[])[:limit]}
            elif path=="/api/candles":
                response = service.candles(symbol,interval,int(args.get("limit","600")))
            elif path=="/api/live":
                positions = ledger.report()["positions"] if self.signed() or self.viewer() else []
                response = {**service.live(positions),"signed_in":self.signed(),"session":session(datetime.now(IST))}
            elif path=="/api/access":
                if not self.signed():
                    return self.send(401,{"error":"Administrator sign-in required"})
                response = {"public_hosts":sorted(self.server.public_hosts),"invites":access().invites()}
            elif path=="/api/universe":
                doc = service.universe()
                limit = min(2000,max(0,int(args.get("limit","100"))))
                response = {**{k:doc.get(k) for k in ("as_of","size","target","sessions","missing_sessions","min_turnover_included",
                                                      "excluded_count","source","built_at","leverage")},
                            "symbols":doc.get("symbols",[])[:limit],"backfill":service.read("backfill.json",{}),
                            "intraday":service.read("backfill_intraday.json",{}),
                            "running":universe_running()}
            elif path=="/api/providers":
                from . import providers
                response = {"choice":providers.choice(),"choices":[{"key":k,"label":providers.LABELS.get(k,"Automatic")} for k in providers.CHOICES],
                            "status":service.read("provider_status.json",{})}
            elif path=="/api/market-data":
                # System -> Data providers (multi-provider plan): account states, allowances, shadow agreement. No secrets.
                from . import mdpanel
                response = {**mdpanel.panel(),"smoke_running":smoke_running()}
            elif path in ("/api/pnl/cohorts","/api/pnl/export","/api/pnl/shadow"):
                # What worked (audit PAPER-05/06/08): cohorts with denominators, CSV exports with their ids, and the
                # shadow comparison of the AI gate with the deterministic rules. Read-only, like /api/pnl.
                if not (self.signed() or self.viewer()):
                    return self.send(401,{"error":"Sign in to view your paper account"})
                from . import paper_report
                if path=="/api/pnl/cohorts":
                    filters = {k:args[k] for k in paper_report.DIMENSIONS+("from","to") if args.get(k)}
                    response = ledger.cohorts(filters)
                elif path=="/api/pnl/export":
                    kind = args.get("kind","trades")
                    response = {"kind":kind,"filename":f"avyakta-paper-{kind}-{datetime.now(IST):%Y%m%d-%H%M}.csv","csv":ledger.export(kind)}
                else:
                    response = shadow_report(args.get("refresh")=="1")
            elif path=="/api/pnl/longterm":
                # The delivery book's long-term rules (longterm.py): plan, ranking, research. Read-only.
                if not (self.signed() or self.viewer()):
                    return self.send(401,{"error":"Sign in to view your paper account"})
                response = longterm_panel(ledger)
            elif path=="/api/pnl/cnc":
                # CNC holding rule and adaptive target (cnc.py, cnc_target.py, cnc_research.py): paper account views.
                if not (self.signed() or self.viewer()):
                    return self.send(401,{"error":"Sign in to view your paper account"})
                response = {**cnc_panel(ledger),"research_running":cnc_research_running()}
            elif path in ("/api/pnl","/api/bots"):
                if not (self.signed() or self.viewer()):     # invited viewers may watch the paper account (read-only)
                    return self.send(401,{"error":"Sign in to view your paper account"})
                response = ledger.report() if path=="/api/pnl" else {"rows":paperbots.snapshot(ledger)}
                if path=="/api/pnl":
                    # The Intraday panel's SAME / REVERSE switch (owner, 15 Dec 2026): REVERSE · same fills, before
                    # charges, the exact mirror of this same report's intraday book (owner's review, 17 Dec 2026).
                    # Nothing the fleet or the ledger does changes.
                    from . import reverse_view
                    reverse_view.attach(response)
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
        scheme = "https://" if self.public() else "http://"
        path0 = urlsplit(self.path).path
        if self.public() and path0.startswith("/invite/"):
            # The invite page's own form (same-origin POST, no JavaScript). Origin check stops cross-site use.
            if not self.host_ok() or self.headers.get("Origin") not in (scheme+self.headers.get("Host",""),None):
                return self.locked(403)
            self.rfile.read(min(int(self.headers.get("Content-Length","0") or 0),4096))
            return self.invite(path0[len("/invite/"):])
        if not self.host_ok() or self.headers.get("Origin")!=scheme+self.headers.get("Host","") or self.headers.get_content_type()!="application/json":
            return self.send(403,{"error":"Use the local terminal"})
        if not self.allowed():
            # On the public link even the password prompt is only reachable through an invite.
            return self.send(401,{"error":"Private terminal: open your invite link"})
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
                token,expires = access().admin_start()
                age = max(60,int(expires-time.time()))
                return self.send(200,{"ok":True,"expires":expires},
                                 cookie=f"india_session={token}; {self.cookie_flags()}; Max-Age={age}")
            if not self.signed():
                return self.send(401,{"error":"Administrator sign-in required"})
            if path=="/api/logout":
                access().admin_end(self.cookie("india_session"))
                return self.send(200,{"ok":True},cookie=f"india_session=; {self.cookie_flags()}; Max-Age=0")
            if path=="/api/access/invite":
                inv = access().create(body.get("name"),body.get("days",30),body.get("devices",2))
                host = next(iter(sorted(self.server.public_hosts)),None)
                return self.send(200,{"ok":True,"id":inv["id"],"name":inv["name"],"expires":inv["expires"],
                                      "devices":int(body.get("devices",2)),
                                      "link":f"https://{host}/invite/{inv['token']}" if host else None,
                                      "path":f"/invite/{inv['token']}"})
            if path=="/api/access/revoke":
                access().revoke(body.get("id"))
                return self.send(200,{"ok":True})
            if path=="/api/access/reset":
                access().reset(body.get("id"))
                return self.send(200,{"ok":True})
            if path=="/api/control":
                action = body.get("action")
                if action=="release" and not self.password_ok(body.get("password")):
                    return self.send(403,{"error":"Administrator password required to release the halt"})
                if action in ("check","start"):
                    mode = body.get("mode","PAPER")
                    if mode not in ("PAPER","OBSERVE"):
                        raise ValueError("Live order routing is locked")
                    if action=="start":
                        backfill_if_behind(now)       # old candles: the catch-up runs while the fleet starts
                    jobs(mode,action=="start")
                elif action in ("halt","release","stop"):
                    ledger.control(action,now)
                else:
                    raise ValueError("Unknown action")
            elif path in ("/api/live/manual","/api/live/position","/api/live/bot","/api/live/stocks","/api/live/real"):
                # Live controls: administrator session AND the password typed again for every action (paper only).
                if self.password_locked():
                    return self.send(429,{"error":"Too many wrong passwords; wait a minute"})
                if not self.password_ok(body.get("password")):
                    return self.send(401,{"error":"Wrong administrator password"})
                ctrl = ledger.controls()
                listed = {r["symbol"] for r in service.markets() if r["series"]=="EQ"}
                if path=="/api/live/real":
                    # Real-money mirror controls. Arming needs limits set, today's FYERS login and the word LIVE typed.
                    from . import live_trading as lt
                    action = body.get("action")
                    current = service.read(lt.SETTINGS_FILE,{}) or {}
                    if action=="save":
                        new = {**current,**lt.validate_settings(body)}
                        service.write(lt.SETTINGS_FILE,new)
                        return self.send(200,{"ok":True,"settings":lt.settings()})
                    if action=="arm":
                        merged = lt.settings()
                        problem = lt.can_arm(merged)
                        if problem:
                            raise ValueError(problem)
                        if str(body.get("confirm","")).strip()!="LIVE":
                            raise ValueError("Type LIVE to confirm real-money trading")
                        expiry = lt.token_expiry_from_env()
                        if not (expiry and expiry>time.time()+60):
                            raise ValueError("Do today's FYERS login first (zillers.sh login)")
                        service.write(lt.SETTINGS_FILE,{**current,"armed":True,"armed_at":time.time(),"flatten":False,
                                                        "rejections":0,"by":"admin"})
                        lt.LiveMirror(ledger).event("ARMED",capital=merged["capital_inr"],per_trade=merged["per_trade_inr"],
                                                    daily_loss=merged["daily_loss_inr"],shorts=merged["allow_short"],cnc=merged["allow_cnc"])
                        return self.send(200,{"ok":True,"armed":True})
                    if action=="preflight":
                        if not ctrl["running"]:
                            return self.send(409,{"error":"Start the paper fleet first (System page: RUN CHECKS): it runs the checks"})
                        from .commands import CommandQueue
                        return self.send(202,{"ok":True,"command_id":CommandQueue().submit("LIVE_PREFLIGHT",{},"admin")})
                    if action in ("disarm","flatten"):
                        lt.LiveMirror(ledger).disarm("operator "+action,flatten=action=="flatten")
                        return self.send(200,{"ok":True,"armed":False,"flatten":action=="flatten"})
                    raise ValueError("Unknown real-trading action")
                if path=="/api/live/manual":
                    sym = str(body.get("symbol","")).strip().upper()
                    inr,stop,target = float(body["inr"]),float(body["stop_pct"])/100,float(body["target_pct"])/100
                    direction = str(body.get("direction","LONG")).upper()
                    product = body.get("product","CNC")
                    if direction not in ("LONG","SHORT"):
                        raise ValueError("Direction must be LONG or SHORT")
                    if direction=="SHORT" and product!="MIS":
                        raise ValueError("A short is intraday only: choose product MIS")
                    if sym not in listed:
                        raise ValueError(f"{sym or 'symbol'} is not a listed NSE EQ stock")
                    if not (1000<=inr<=1e7 and .005<=stop<=.2 and .002<=target<=1 and product in ("CNC","MIS")):
                        raise ValueError("Amount Rs 1,000 - 1 crore, stop 0.5-20 %, target 0.2-100 %, product CNC or MIS")
                    if ctrl["halted"] or not ctrl["running"]:
                        return self.send(409,{"error":"Start the paper fleet first (and release any halt): it places the order"})
                    from .commands import CommandQueue
                    cid = CommandQueue().submit("MANUAL_SHORT" if direction=="SHORT" else "MANUAL_BUY",{"symbol":sym,"inr":inr,"stop_pct":stop,"target_pct":target,"product":product},"admin")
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
                    action = body.get("action")
                    if action not in ("pause","resume","shorts_on","shorts_off","leverage_on","leverage_off","guard_on","guard_off"):
                        raise ValueError("Unknown bot action")
                    current = service.read("entries.json",{})
                    if action in ("leverage_on","leverage_off"):
                        service.write("entries.json",{**current,"leverage":action=="leverage_on","at":time.time(),"by":"admin"})
                        return self.send(200,{"ok":True,"leverage":action=="leverage_on"})
                    if action in ("shorts_on","shorts_off"):
                        service.write("entries.json",{**current,"shorts":action=="shorts_on","at":time.time(),"by":"admin"})
                        return self.send(200,{"ok":True,"shorts":action=="shorts_on"})
                    if action in ("guard_on","guard_off"):
                        # The stop guard (ledger.stop_guard_on): 3 stop-outs in 4 hours pause that book's new entries.
                        service.write("entries.json",{**current,"stop_guard":action=="guard_on","at":time.time(),"by":"admin"})
                        return self.send(200,{"ok":True,"stop_guard":action=="guard_on"})
                    paused = action=="pause"
                    service.write("entries.json",{**current,"paused":paused,"at":time.time(),"by":"admin"})
                    return self.send(200,{"ok":True,"paused":paused})
                pinned = list(dict.fromkeys(str(x).strip().upper() for x in body.get("pinned",[]) if str(x).strip()))
                bad = [x for x in pinned if x not in listed]
                if bad or len(pinned)>25:
                    raise ValueError("Not listed NSE EQ: "+", ".join(bad[:5]) if bad else "At most 25 pinned stocks")
                picks = int(body.get("picks",5))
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
            elif path=="/api/lab/lean":
                sym,key = str(body.get("symbol","")).strip().upper(),str(body.get("strategy",""))
                if not re.fullmatch(r"[A-Z0-9&-]{1,24}",sym) or not re.fullmatch(r"[a-z0-9_]{1,48}",key):
                    raise ValueError("Choose an NSE stock and a Lab strategy")
                from . import lean_bridge
                lean_bridge.start(sym,key)
                return self.send(202,{"ok":True})
            elif path=="/api/universe":
                if body.get("candles"):
                    universe_job(catch_up=True)
                    return self.send(202,{"ok":True,"note":"Candle backfill started: daily candles up to the last close, "
                                                         "most-traded stocks first (in market hours only the 150 the bot ranks; "
                                                         "the rest in the evening)"})
                universe_job()
                return self.send(202,{"ok":True,"note":"Universe refresh started (NSE reports, then bar backfill)"})
            elif path=="/api/providers":
                from . import providers
                doc = providers.set_choice(body.get("choice",""),"admin")
                return self.send(200,{"ok":True,**doc,"note":"Used from the next check, sync or fleet start"})
            elif path=="/api/market-data":
                from . import mdconfig, mdpanel, smoke
                mdconfig.change(body,"admin",smoke.results(),mdpanel.shadow_sessions())
                return self.send(200,{"ok":True,"note":"Saved. Workers use it from their next fleet start, check or "
                                      "backfill; the data worker follows within 30 s"})
            elif path=="/api/flow/bigbot":
                return self.send(200,{"ok":True,"note":bigbot_action(body,time.time())})
            elif path=="/api/pnl/cnc/research":
                cnc_research_job()
                return self.send(202,{"ok":True,"note":"CNC research started on the local candle archive (about 30 s)"})
            elif path=="/api/market-data/smoke":
                from . import mdconfig
                name = str(body.get("provider","")).upper()
                if name not in mdconfig.PROVIDERS:
                    raise ValueError("Choose " + ", ".join(mdconfig.PROVIDERS))
                smoke_job(name,bool(body.get("stream")))
                return self.send(202,{"ok":True,"note":f"{name} read-only smoke test started (about 10-30 s)"})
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


def make_server(port, ledger, public=False, hosts=()):
    """Both listeners bind to loopback only. The public one is reached solely through the Cloudflare tunnel,
    and `hosts` are the public host names it answers to (also used to build invite links)."""
    # Load native numeric libraries on the main thread before accepting concurrent requests on Windows.
    from . import lab
    server = Server(("127.0.0.1",port),Handler)
    server.ledger = ledger
    server.public = public
    server.public_hosts = {h.strip().lower() for h in hosts if h.strip()}
    return server


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command",nargs="?",default="serve",choices=["serve","setup","check","sync","universe","telegram","token","chartfeed","datafeed","radarfeed","bigbot","bigbot-study","marketdata","cncresearch","shutdown","status"])
    extra = ["ANGEL","UPSTOX","DHAN"]                  # mdconfig.PROVIDERS (kept literal: no config import at parse time)
    parser.add_argument("--smoke",type=str.upper,choices=extra,help="marketdata: run a provider's read-only smoke test")
    parser.add_argument("--stream",action="store_true",help="marketdata --smoke: also try a 10-second live-feed subscription")
    parser.add_argument("--keys",type=str.upper,choices=extra,
                        help="marketdata: type a provider's keys into .env (secrets hidden), then run its read-only test")
    parser.add_argument("--activate",type=str.upper,choices=extra,nargs="+",
                        help="marketdata: multi-provider mode with every route of these providers active")
    parser.add_argument("--single",action="store_true",help="marketdata: everything from FYERS again")
    parser.add_argument("--status",action="store_true",help="marketdata: keys present, last test, routes, shadow sessions")
    parser.add_argument("--setup",action="store_true",help="telegram: link the bot to your group (send /setup there)")
    parser.add_argument("--test",action="store_true",help="telegram: send one test message to the group")
    parser.add_argument("--port",type=int,default=8900)
    parser.add_argument("--symbol",default="BPCL")
    parser.add_argument("--mode",choices=["PAPER","OBSERVE"],default="PAPER")
    parser.add_argument("--launch",action="store_true",help=argparse.SUPPRESS)
    parser.add_argument("--defer-broker",action="store_true",help="Check the local systems without contacting FYERS")
    parser.add_argument("--public-port",type=int,default=int(os.environ.get("INDIA_PUBLIC_PORT","0") or 0),
                        help="Second loopback listener for the Cloudflare tunnel (invite-only viewers)")
    parser.add_argument("--public-host",action="append",default=[h for h in os.environ.get("INDIA_PUBLIC_HOSTS","").split(",") if h.strip()],
                        help="Public host name the tunnel serves, e.g. zillers.example.com (repeatable)")
    args = parser.parse_args()
    if args.command=="setup":
        setup()
    elif args.command=="chartfeed":
        # Its own worker (reads broker keys): 1-minute history and live 30-second bars for the Desk chart.
        from . import chartfeed
        chartfeed.main()
    elif args.command=="shutdown":
        shutdown()
    elif args.command=="status":
        # One line per moving part, for `zillers.sh status` and the run guide.
        ctrl = Ledger().controls()
        fl = service.read("fleet.json",{}) or {}
        age = time.time()-float(fl.get("stamp") or 0)
        print(f"paper fleet: {'RUNNING' if ctrl['running'] else 'stopped'} · mode {ctrl['mode']} · halt {'ON' if ctrl['halted'] else 'off'}"
              + (f" · heartbeat {age:.0f} s ago" if fl.get("stamp") and ctrl["running"] else ""))
        df = service.read("datafeed.json",{}) or {}
        print("data worker: "+("running (pid %s)" % df.get("pid") if datafeed_pid_alive() else "not running (only used with live-feed routes on)"))
        from . import mdconfig
        s = mdconfig.settings()
        from . import cnc_target
        c = cnc_target.settings()
        print(f"market data: {mdconfig.describe(s)}")
        print(f"adaptive target: CNC {c['mode']} · intraday {c['intraday_mode']}")
    elif args.command=="cncresearch":
        # CNC adaptive-target research on the local candle archive (no broker, no network): cnc_research.py.
        from . import cnc_research
        out = cnc_research.run(ledger=Ledger())
        for name,v in (out.get("policies") or {}).items():
            h = v.get("holdout") or {}
            print(f"{name:26} {v.get('verdict'):22} holdout {h.get('mean_delta_bps')} bp (90% {h.get('ci90')}), n={h.get('n')}, DSR {v.get('deflated_sharpe')}")
        print("events",(out.get("data") or {}).get("events"),"in",out.get("seconds"),"s")
    elif args.command=="datafeed":
        # The data worker: the one owner of live-feed connections (multi-provider mode only; see datafeed.py).
        from . import datafeed
        datafeed.main()
    elif args.command=="bigbot":
        from . import bigbot
        bigbot.main()                  # paper only; ends at once when no paper session is open
    elif args.command=="bigbot-study":
        from . import bigbot_research
        bigbot_research.main()
    elif args.command=="radarfeed":
        # The big-player radar's live Upstox snapshots (notification only; see radarfeed.py).
        from . import radarfeed
        radarfeed.main()
    elif args.command=="marketdata":
        # Angel One / Upstox from Terminal (mdcli.py): --keys, --smoke, --activate, --single, --status. Without an option:
        # the System -> Data providers panel as JSON.
        from .env_loader import load_dotenv
        from . import mdcli
        load_dotenv(ROOT/".env")
        if args.keys:
            try:
                mdcli.enter_keys(args.keys)
            except (KeyboardInterrupt,EOFError):
                print("\nCancelled: nothing saved.")
                sys.exit(1)
            sys.exit(0 if mdcli.test(args.keys) else 1)
        if args.smoke:
            sys.exit(0 if mdcli.test(args.smoke,stream=args.stream) else 1)
        if args.activate:
            sys.exit(0 if mdcli.activate(args.activate) else 1)
        if args.single:
            mdcli.single()
            sys.exit(0)
        if args.status:
            mdcli.status()
            sys.exit(0)
        from . import mdpanel
        print(json.dumps(mdpanel.panel(),indent=1,default=str)[:20000])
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
        from . import marketdata as md
        from .fyers_limits import set_process_priority, trading_hours
        set_process_priority("low")       # in market hours the trading fleet's data requests come first
        md.USE.set("backfill")            # multi-provider router: the history route, lowest quota priority
        catch_up = os.environ.get("AVYAKTA_CATCH_UP")=="1"
        try:
            print(universe.build())
        except Exception as exc:
            if not catch_up:
                raise
            # The candle catch-up only needs the existing stock list: NSE being unreachable must not stop it.
            print("Universe not rebuilt; the existing list is used:",type(exc).__name__,exc)
        broker, fallback = providers.build()
        providers.write_status(broker, fallback)
        if getattr(broker,"realtime",False) and not catch_up:
            # 15m bars for the top 100 first: about 100 small requests, so the long daily tail below can never use up
            # the FYERS allowance before the intraday history the Lab and the fleet need is current.
            print(universe.backfill_intraday(broker, top=100))
        # In market hours the catch-up brings only the stocks the bot ranks (the 150 most-traded) up to date; the rest
        # waits for the evening refresh. On 1 Dec 2026 a catch-up over all 1,208 stocks shared FYERS's limit with the
        # trading fleet from 08:59 to 09:40.
        busy = catch_up and trading_hours()
        daily = universe.backfill(broker,catch_up=catch_up,limit=int(CONFIG["scanner"].get("depth_sweep",150)) if busy else None)
        print(daily)
        if getattr(broker,"realtime",False) and catch_up and not busy and not daily.get("quota_deferred"):
            # The catch-up brings the daily candles the stock choice ranks up to date first (one request per stock, the
            # most-traded first, with their 15-minute top-up), so new buys resume sooner; the deep 15-minute pass follows.
            print(universe.backfill_intraday(broker, top=100))
        if getattr(broker,"realtime",False) and not catch_up:
            # These come from NSE, not the FYERS data allowance, so they run even when the daily backfill was cut short.
            # Point-in-time quarterly results (new filings only), for the as-of screen and the PEAD candidate.
            from . import fundamentals
            print(fundamentals.run([s["symbol"] for s in service.universe().get("symbols",[])[:100]]))
            # NSE corporate actions, re-verified through today so the Lab may promote on the newest bars too.
            from datetime import date as _date
            from . import corp_actions
            print(corp_actions.run([s["symbol"] for s in service.universe().get("symbols",[])[:100]],_date(2023,1,1)))
            # The CNC adaptive-target research, refreshed on the day's new candles (local data only, about 30 s).
            try:
                from . import cnc_research
                cnc_research.run(ledger=Ledger())
            except Exception as exc:
                print("CNC research not refreshed:",type(exc).__name__,exc)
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
        if os.environ.get("INDIA_DATAFEED_SUPERVISOR","1")!="0":
            datafeed_supervisor()      # runs the data worker only while a live-feed route is switched on
        if os.environ.get("INDIA_RADARFEED_SUPERVISOR","1")!="0":
            radarfeed_supervisor()     # the big-player radar's live snapshots, session hours only
        if os.environ.get("INDIA_BIGBOT_SUPERVISOR","1")!="0":
            bigbot_supervisor()        # the Big Player Paper Bot's process, only while its owner has a paper session open
        if os.environ.get("INDIA_KEEP_AWAKE","1")!="0":
            keep_awake.supervisor()    # macOS: no idle sleep from 08:45 to 16:00 IST on session days (screen may sleep)
        if args.public_port and not args.public_host:
            raise SystemExit("--public-port needs --public-host (the tunnel's host name)")
        ledger = Ledger()
        with make_server(args.port,ledger,hosts=args.public_host) as server:
            if args.public_port:
                outside = make_server(args.public_port,ledger,public=True,hosts=args.public_host)
                threading.Thread(target=outside.serve_forever,name="public-listener",daemon=True).start()
                print(f"Public listener http://127.0.0.1:{args.public_port} for {', '.join(sorted(outside.public_hosts))} (invite only)",flush=True)
            print(f"India stock terminal http://127.0.0.1:{server.server_port}",flush=True)
            server.serve_forever()


if __name__=="__main__":
    main()
