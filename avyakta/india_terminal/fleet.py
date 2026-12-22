"""Local event-driven paper fleet. Real orders are only ever sent by live_trading.LiveMirror, and only while an
administrator has armed it; with it disarmed (the default) everything here is paper."""
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
import math
import os
import time
from uuid import uuid4
from . import controls as observations
from . import brackets, directions, execution, paper_context
from . import marketdata as md
from . import cnc, cnc_target, cutoff_recovery, flip_mode, long_rules, longterm, mdconfig
from . import fyers_limits, india_rules, indicators, lab, leverage, models, paperbots, scanner, service, short_rules
from .directions import LONG, SHORT
from .ledger import Ledger
from .market import CONFIG, IST, session

@dataclass(frozen=True)
class Event:
    kind: str
    symbol: str
    values: dict
    timestamp: datetime = field(default_factory=lambda:datetime.now(IST))
    event_id: str = field(default_factory=lambda:uuid4().hex)


BAR_SECONDS = 900          # the fleet trades on 15-minute bars
CLOSE_MARK_AT = "15:45"    # positions still held are valued at NSE's close from then (the closing auction ends 15:38-15:40)
SCAN_MINUTES = 30          # the stocks to watch are chosen again every 30 minutes, from 09:20 to 14:30
BOOK_REUSE = 50*60         # seconds an order book read by a scan may be reused by the next one (every other scan reads)
HISTORY_RECHECK = 120      # seconds between candle-history checks while new buys wait for it (local, no FYERS data)
LOW_DATA = 300             # FYERS data requests left today below which no new entries are looked for
POLL_ALERT_AFTER = 3       # failed polls in a row before a SystemAlert (each is retried within 20 seconds)
SWEEP_FRESH = 300          # a market sweep this recent (the START ALL checks just made one) is used, not repeated
MAIN_WAIT = 15             # seconds the main loop waits at most for a FYERS data request (then fyers_limits.FyersDataBusy)
YAHOO_FRESH = 90           # while FYERS pauses its data: a Yahoo price marks a held stock only if its last trade is this recent
MONITOR_TICK = 2           # seconds between checks of the position monitor (it marks at MARK_EVERY / MARK_NEAR)


def _code_version():
    """Digest of the modules that decide and simulate paper trades: the code vintage stored with each decision."""
    import hashlib
    from pathlib import Path
    h = hashlib.sha256()
    here = Path(__file__).resolve().parent
    for name in ("fleet.py","ledger.py","execution.py","brackets.py","short_rules.py","models.py","directions.py"):
        try:
            h.update((here/name).read_bytes())
        except OSError:
            pass
    return h.hexdigest()[:12]


APP_VERSION = _code_version()


def max_candidate_age():
    """Seconds after its bar closed that a candidate may still be analysed or entered (two-stage stale check)."""
    return float(CONFIG["risk"].get("max_candidate_age_s",150))


_OBS_STORES = {}


def obs_store(ledger):
    """The observation store beside the ledger that cites it (work/runtime/market_observations.db for the real
    ledger; a test's temporary ledger gets its own)."""
    from pathlib import Path
    from .obsstore import Store
    path = Path(ledger.path).parent/"market_observations.db"
    if str(path) not in _OBS_STORES:
        _OBS_STORES[str(path)] = Store(path=path)
    return _OBS_STORES[str(path)]


def record_book(symbol,depth,received_at,ledger=None):
    """Store the order book a paper entry or exit is simulated against as an immutable observation (obsstore) and
    return the depth with its observation_id and provider label. Best effort: a storage failure never blocks a trade."""
    if not isinstance(depth,dict) or depth.get("observation_id") or ledger is None:
        return depth
    try:
        from .providers.multi import depth_observation
        provider = depth.get("provider") or "FYERS"
        obs = depth_observation(provider,"NSE:"+symbol+"-EQ",{**depth,"received_at":depth.get("received_at") or received_at})
        oid = obs_store(ledger).record(obs,"fill")
        label = depth.get("source_label") or f"{md.SOURCE_LABEL.get(provider,provider)} depth"
        return {**depth,"observation_id":oid,"source_label":label,"provider":provider}
    except Exception:
        return depth


def pin_observation(oid,reason,ledger=None):
    try:
        obs_store(ledger).pin(oid,reason)
    except Exception:
        pass


class Bus:
    def __init__(self):
        self.handlers = defaultdict(list)
        self.health = {}

    def on(self,kind,bot,handler):
        self.handlers[kind].append((bot,handler))
        self.health.setdefault(bot,{"state":"waiting","last":None})

    async def send(self,event):
        for name,fn in self.handlers[event.kind]:
            await fn(event)
            self.health[name] = {"state":"ok","last":time.time()}


class Fleet:
    MARK_EVERY = 20         # seconds between quote polls while paper positions or robots are open
    MARK_NEAR = 10          # ... while a position's price is within NEAR_LEVEL of its stop or target
    NEAR_LEVEL = .0015
    BAR_GRACE = 5           # seconds after a 15-minute bar closes before asking for it
    BAR_RETRY = 20          # seconds between re-asks while the provider has not published the closed bar yet
    BAR_RETRIES = 2         # re-asks per bar, then wait for the next one
    RECOVERY_EVERY = 600    # seconds between cut-off recovery attempts while the 1-minute bars are not available yet

    def __init__(self, ledger, broker, judge=models.assess, clock=lambda:datetime.now(IST)):
        self.ledger,self.broker,self.judge,self.clock = ledger,broker,judge,clock
        self.bus = Bus()
        self.processed = {}
        self.selected = []
        self.last_scan = None
        self.daily_checked = {}                         # symbol -> session date its daily promotions were checked
        self.next_bar = {}                              # symbol -> epoch second of its next 15-minute history request
        self.bar_tries = {}                             # symbol -> re-asks spent waiting for the current bar
        self.bands = {}                                 # symbol -> today's price band, for marking open positions
        self.last_mark = 0.0                            # epoch second of the last quote poll for positions and robots
        self.low_data_noted = None                      # session date the low-data warning was logged
        self.recovery_at = 0.0                          # last cut-off recovery attempt (epoch second)
        self.recovery_day = None                        # session date of the forced attempt at the open
        self.mirror = None                              # the real-money mirror (live_trading.LiveMirror), set by run()
        self.rotate_retry_at = 0.0                      # epoch second before which a failed rotation is not retried
        self.last_scan_at = 0.0                         # wall-clock time of the last stock choice (compared with backfills)
        self.history = None                             # the last candle-history check (service.history_coverage)
        self.quiet = {}                                 # alert reason -> when it was last logged
        self.close_marked = None                        # session date whose close the held positions were valued at
        self.backup = None                              # Yahoo prices for the held stocks while FYERS pauses (backup_quotes)
        self.short_setups = {}                          # (symbol, bar time) -> morning short setup or None (short_rules)
        self.run_id = uuid4().hex[:12]                  # every event, order and fill of this fleet process carries it
        self.monitoring = False                         # True when run() keeps positions in their own task (monitor_loop)
        self.queue_mode = False                         # True when run() analyses candidates in their own task
        self.candidates = {}                            # symbol -> newest queued MarketUpdate (one per arbitration key)
        self.candidate_ready = asyncio.Event()
        self.mark_misses = 0                            # held-stock polls without a fresh quote (no price invented)
        self.last_stage = {}                            # latest per-stage timings of a candidate (seconds)
        self.monitor_errors = 0
        self.cnc_state = {}                             # symbol -> adaptive-target state (cnc_target.py)
        self.chandelier_state = {}                      # symbol -> Chandelier trail state (brackets.chandelier_level)
        self.bench_bars = (None,None)                   # (bar boundary, NIFTY 50 15-minute bars) for relative strength
        for kind,name,fn in (
            ("MarketUpdate","AnalystBot",self.analyst),("MarketUpdate","QuantBot",self.quant),
            ("MarketUpdate","LabSignalBot",self.promoted),("MarketUpdate","ShortRulesBot",self.short_rules_signal),
            ("Signal","StrategyBot",self.intent),
            ("TradeIntent","DebateBot",self.debate),("DebateResult","RiskBot",self.risk),
            ("DecisionAudit","JournalBot",self.journal),("Bar","ExecutionBot",self.mark),("Quote","ExecutionBot",self.execute),
            ("Poll","DataBot",self.poll),("Rotation","ScannerBot",self.rotate),
            ("Heartbeat","SupervisorBot",self.heartbeat)):
            self.bus.on(kind,name,fn)

    async def journal(self,e):
        with self.ledger.tx() as db:
            self.ledger.event(db,self.clock(),e.kind,e.symbol,e.values)

    async def heartbeat(self,e):
        now = self.clock().timestamp()
        held = self.ledger.positions()
        ages = [now-float(p.get("mark_at") or p.get("last_bar") or now) for p in held]
        service.write("fleet.json",{"pid":os.getpid(),"stamp":time.time(),"agents":self.bus.health,
                                   "symbols":[r["symbol"] for r in self.selected],"run_id":self.run_id,
                                   "monitor":{"independent":self.monitoring,"positions":len(held),
                                              "oldest_mark_age_s":round(max(ages),1) if ages else None,
                                              "missed_marks":self.mark_misses,"errors":self.monitor_errors,
                                              "pending":[p["symbol"] for p in held if p.get("status") not in (None,"OPEN")]},
                                   "candidates":{"queued":len(self.candidates),"last_stage_s":self.last_stage,
                                                 "paused":bool(service.read("entries.json",{}).get("paused"))}})

    async def rotate(self,e):
        """Choose the stocks to watch: once in each 30-minute slot (from 09:20, 09:50, 10:20 ... 14:20) and once more
        as soon as a price-history refresh finishes. It keeps choosing while positions are open, as long as one more
        could still be bought (a free position slot, entries left today, free money); stocks already held are not
        picked again (they are still checked every few seconds). The run loop starts it in the background, so open
        positions keep being checked during the few-minute market sweep. Nothing is chosen while the market's daily
        candles are too far behind to rank it (history_ready)."""
        now = self.clock()
        minute = now.hour*60+now.minute
        if not 560<=minute<=870 or now.timestamp()<self.rotate_retry_at:
            return
        slot = (now.date(),(minute-560)//SCAN_MINUTES)
        if slot == self.last_scan and not self.history_refreshed():
            return
        if not self.room_for_entry(self.ledger.report(),now):
            return                                     # nothing more could be bought now: looked at again every loop
        if not await self.history_ready(now):
            return
        if not self.sweep_is_recent(now):
            try:
                await asyncio.to_thread(observations.refresh,self.broker,now,depth_max_age=BOOK_REUSE)
            except Exception:
                self.rotate_retry_at = now.timestamp()+60      # a failed market sweep is retried in a minute, not every loop
                raise
        scan = await asyncio.to_thread(service.scan)
        watch = service.read("watchlist.json",{})
        held = {p["symbol"] for p in self.ledger.report()["positions"]}
        eligible = [r for r in scan["rows"] if not r["reasons"] and r["symbol"] not in held]
        pinned = [r for r in scan["rows"] if r["symbol"] in watch.get("pinned",[])]   # risk still vetoes ineligible ones
        picks = max(0,min(20,int(watch.get("picks",5))))
        # The best-ranked stocks whose order book passes: books are read for these few, best first, not for the 150
        # most-traded at every scan (controls.check_books).
        chosen = await asyncio.to_thread(observations.check_books,self.broker,eligible,picks)+pinned
        extra = affordable_picks(eligible,{r["symbol"] for r in chosen})
        if extra:
            extra = await asyncio.to_thread(observations.check_books,self.broker,extra,len(extra))
        self.selected = list({r["symbol"]:r for r in chosen+extra}.values())
        if shorts_enabled() and scan.get("risk_off"):
            limit = int(short_rules.settings().get("watch_when_risk_off",0))
            watch_short = short_rules.risk_off_watch(scan["rows"],held|{r["symbol"] for r in self.selected},3*limit,short_allowed)
            if watch_short and limit>0:
                watch_short = await asyncio.to_thread(observations.check_books,self.broker,watch_short,limit)
                self.selected += watch_short
        weak_n = int(short_rules.settings().get("sector_rank_watch",0)) if shorts_enabled() else 0
        if weak_n>0:
            # The sector-relative short ranking (audit PAPER-09), used to choose since 2 Dec 2026: the stocks weakest
            # against their own sector this week are watched for shorts only (their books checked like the rest).
            weak = short_rules.sector_watch(scan["rows"],short_allowed,held|{r["symbol"] for r in self.selected},3*weak_n)
            if weak:
                self.selected += await asyncio.to_thread(observations.check_books,self.broker,weak,weak_n)
        self.last_scan = slot
        self.last_scan_at = time.time()
        next_slot = 560+SCAN_MINUTES*(slot[1]+1)
        next_scan = now.replace(hour=next_slot//60,minute=next_slot%60,second=0,microsecond=0) if next_slot<=870 else None
        service.write("rotation.json",{"stamp":now.timestamp(),"picks":len(self.selected),
                                      "next":next_scan.timestamp() if next_scan else None})
        with (service.STATE/"scanner_tiers.jsonl").open("a",encoding="utf8") as out:
            import json
            try:                                         # PAPER-09: the sector-relative short ranking, logged with each choice
                shadow = short_rules.downside_rank(scan["rows"],short_allowed) if shorts_enabled() else []
            except Exception:
                shadow = []
            out.write(json.dumps({"time":now.isoformat(),"picks":[[r["symbol"],r["tier"]] for r in self.selected],
                                  "short_shadow_rank":shadow})+"\n")

    def sweep_is_recent(self,now):
        """Did a market sweep of this session finish under SWEEP_FRESH seconds ago? START ALL's checks make one right
        before the fleet starts: its first stock choice uses it instead of spending ~35 FYERS requests again."""
        snap = service.read("controls.json",{}) or {}
        try:
            age = time.time()-float(snap.get("stamp") or 0)
        except (TypeError,ValueError):
            return False
        return snap.get("session_date")==now.date().isoformat() and 0<=age<SWEEP_FRESH

    async def history_ready(self,now):
        """Are enough of the most-traded stocks' daily candles up to the last close to rank them against each other?
        When the evening candle refresh failed, only a handful are, and the 'best' of a handful is not a real choice
        (30 Nov 2026: only ICICIBANK was current, and it was bought). Until enough are, nothing new is chosen or bought
        (stocks already held are still checked every few seconds), no FYERS data is spent on market sweeps, and the
        check repeats every two minutes; the Scanner and System pages and one alert an hour say why."""
        try:
            cov = await asyncio.to_thread(service.history_coverage,now)
        except Exception as exc:                          # an unreadable candle archive is no verified history
            cov = {"ok":False,"reason":alert_reason(exc)}
        self.history = cov
        if cov.get("ok"):
            return True
        self.selected = []
        self.last_scan = None                             # choose as soon as the history is ready, not at the next slot
        self.rotate_retry_at = now.timestamp()+HISTORY_RECHECK
        last = service.read("rotation.json",{})
        service.write("rotation.json",{"stamp":last.get("stamp"),"picks":0,"next":None,"checked":now.timestamp(),
                                      "waiting":"New buys paused: "+service.history_text(cov)+". They resume by themselves "
                                                "once the candle backfill brings enough of them up to date.",
                                      "history":{k:cov.get(k) for k in ("as_of","top","needed","current")}})
        system_alert(self.ledger,now,"New buys paused: the daily candle history is behind (System page: BACKFILL CANDLES)",
                     self.quiet,every=3600)
        return False

    async def close_marks(self):
        """Once a session day, from 15:45 IST: value the positions still held (delivery, CNC) at NSE's close. A closing
        auction sets it (since 7 Dec 2026: 15:31 to 15:38-15:40, after trading stops at 15:30), so the last quote the
        fleet marked can be far from it. One daily-candle request per held stock; valuation only,
        no exit (ledger.revalue): stops and targets are checked again from the next open."""
        now = self.clock()
        if not session(now)["open"] or now.strftime("%H:%M")<CLOSE_MARK_AT or self.close_marked==now.date():
            return []
        self.close_marked = now.date()
        if not self.ledger.report()["positions"]:
            return []
        from .ledger import revalue_at_close
        return await asyncio.to_thread(revalue_at_close,self.ledger,now,
                                       lambda symbol: self.broker.history(symbol,1440,5,fresh=True))

    def room_for_entry(self,report,now):
        """Could one more paper position be opened now? A free position slot, entries left today, at least 1 % of the
        account free as cash, room under the open-risk cap, and no stop guard (3 stop exits in the last 4 hours). When not, a market sweep or a
        new bar would only spend data: nothing could be bought."""
        limits = CONFIG["risk"]
        if len(report["positions"])>=limits["open_cap"]:
            return False
        today = now.date().isoformat()
        if sum(1 for f in report["fills"] if f.get("day")==today and f.get("leg")=="ENTRY")>=limits["daily_cap"]:
            return False
        if report["cash"]<0.01*report["nav"]:
            return False
        rooms = self.ledger.books_room(now)
        if rooms is not None:
            # Two books (books.py): worth looking while either book could still take an entry (its own caps, cash,
            # loss limits and stop guard); the open-risk cap is checked per book at the entry itself.
            return any(not reasons for reasons in rooms.values())
        cfg = brackets.settings()
        if cfg.get("open_risk_cap"):
            from .ledger import min_risk_room
            room = float(cfg["open_risk_cap"])*report["nav"]-report.get("open_stressed_risk",0)
            if room<min_risk_room(report["nav"],cfg):
                return False                               # every open stop together already uses the open-risk cap
        return not self.ledger.stop_guarded(now)        # 3 stops in 4 hours: no entries until they age out

    def history_refreshed(self):
        """True after a price-history refresh (the evening run, the catch-up or REFRESH + BACKFILL) finishes later than
        the last stock choice, so stocks that just became current are picked up at once, not at the next slot."""
        b = service.read("backfill.json",{}) or {}
        try:
            finished = float(b.get("finished") or 0)
        except (TypeError,ValueError):
            return False
        # Only a refresh that brought candles up to date (not one that found everything current or stopped at once at
        # the data limit, as at 13:16 on 1 Dec, which cost a needless 35-request sweep).
        fresh = int(b.get("done") or 0)-int(b.get("skipped") or 0)-int(b.get("failed") or 0)+int(b.get("nse") or 0)
        return not b.get("running") and fresh>0 and finished>self.last_scan_at>0

    async def poll(self,e):
        """Market data for the fleet, kept well inside the FYERS data allowance (Standard plan: 50 requests a minute,
        5,000 a day, shared with the Desk charts and backfills):
          * open paper positions and robots: one batched quote every MARK_EVERY seconds, every MARK_NEAR seconds
            while a price is near its stop or target, slower when the day's allowance runs low; each stock's price
            band is read once a day, again only near a band edge;
          * selected stocks: their 15-minute history only after a new bar has closed, then one batched quote for the
            stocks with a new bar (its best bid and ask; the order book only for a breakout and before an entry).
            Between bar closes nothing else is requested.
        While FYERS pauses its data (a rate-limit cooldown), the held stocks are checked with Yahoo prices and new bars
        wait until it resumes; nothing in this loop waits more than MAIN_WAIT seconds for FYERS (fast)."""
        now = self.clock()
        state = session(now)
        if state["status"]!="Open":
            return
        allowance = self.data_allowance()
        if not self.monitoring:
            await self.monitor_once()                      # run() keeps the positions in their own task instead
        report = self.ledger.report()
        if self.ledger.controls()["halted"] or not self.selected:
            return
        if allowance is not None and allowance<=LOW_DATA:
            self.note_low_data(now,allowance)              # what is left is kept for marking open positions
            return
        if self.data_wait()>MAIN_WAIT:
            return                                         # FYERS is pausing its data: new bars once it resumes
        if not self.room_for_entry(report,now):
            return                                         # nothing could be bought (stop guard, caps): no new bars
        await self.new_bars(now,state)

    async def monitor_once(self):
        """Position monitor: quotes for held stocks and robots at the configured cadence, exits through the
        execution simulator. Runs in its own task (monitor_loop), so a slow AI debate never delays it."""
        now = self.clock()
        if session(now)["status"]!="Open":
            return
        allowance = self.data_allowance()
        bots = paperbots.snapshot(self.ledger)
        positions = self.ledger.positions()
        held = [p["symbol"] for p in positions]
        if (bots or held) and now.timestamp()-self.last_mark>=self.mark_every(allowance,positions):
            self.last_mark = now.timestamp()
            await self.marks(bots,held)
        await self.cutoff_exits(now,positions)
        try:
            await self.adaptive_targets(now)
        except (ValueError,KeyError,OSError,RuntimeError) as exc:     # never disturbs the position monitor
            system_alert(self.ledger,now,"adaptive target "+alert_reason(exc),self.quiet,every=1800)
        try:
            await self.chandelier_trails(now)
        except (ValueError,KeyError,OSError,RuntimeError) as exc:     # never disturbs the position monitor
            system_alert(self.ledger,now,"chandelier trail "+alert_reason(exc),self.quiet,every=1800)

    async def adaptive_targets(self,now):
        """Adaptive target (cnc_target.py, research in cnc_research.py). Every opportunity near a position's target is
        evaluated once per completed 15-minute bar and logged (TargetRevisionProposed / Vetoed / Skipped) with all
        inputs. A position whose mode is "active" (CNC longs: mode; intraday MIS longs and shorts: intraday_mode, active
        since 2 Dec 2026): a proposal takes effect only on a later qualifying observation (ledger.auto_revise,
        version-checked) and a trailing position's stop is tightened bar by bar (a long from the highest high, a short
        from the lowest low). In "shadow" a proposal is only logged. Intraday evaluations: at most intraday_max_per_bar a
        bar and only while at least intraday_min_allowance FYERS requests are left today; trailing updates of open
        positions are never held back by that budget."""
        cfg = cnc_target.settings()
        if (cfg["mode"]=="off" and cfg["intraday_mode"]=="off") or session(now)["status"]!="Open":
            return
        boundary = int(now.timestamp()//BAR_SECONDS)*BAR_SECONDS
        if now.timestamp()<boundary+self.BAR_GRACE:
            return
        intraday_budget = cfg["intraday_max_per_bar"]
        allowance = self.data_allowance()
        for p in self.ledger.positions():
            mode = cnc_target.mode_for(p,cfg)
            if not cnc_target.applies_to(p) or mode=="off":
                continue
            intraday = p.get("product")!="CNC"
            sym = p["symbol"]
            st = self.cnc_state.setdefault(sym,{})
            if p.get("trail"):
                done = float(p["trail"].get("last_bar_end") or datetime.fromisoformat(p["trail"]["since"]).timestamp())
                if done<boundary and now.timestamp()>=st.get("trail_retry",0):
                    bars = await self.cnc_bars(sym,2)
                    fresh = [b for b in bars or [] if done<b["t"]+BAR_SECONDS<=now.timestamp()]
                    if fresh:
                        # every bar completed since the last update (none is skipped when FYERS publishes a bar late),
                        # applied once: a long follows the highest high, a short the lowest low
                        await asyncio.to_thread(self.ledger.trail_update,sym,max(b["h"] for b in fresh),
                                                max(b["t"] for b in fresh)+BAR_SECONDS,now,min(b["l"] for b in fresh))
                    if not fresh or max(b["t"] for b in fresh)+BAR_SECONDS<boundary:
                        st["trail_retry"] = now.timestamp()+self.BAR_RETRY   # the newest bar is not published yet
                continue
            prop = st.get("proposal") if mode=="active" else None
            if prop:
                await self.confirm_revision(p,prop,now,cfg)
                continue
            if st.get("bar")==boundary or not cnc_target.near(p,cfg,atr=st.get("atr")):
                continue
            if intraday:
                # Intraday evaluations only while FYERS data is plentiful (at most a few a bar).
                if intraday_budget<=0 or (allowance is not None and allowance<cfg["intraday_min_allowance"]):
                    continue
                intraday_budget -= 1
            st["bar"] = boundary
            bars = await self.cnc_bars(sym,35)
            if not bars:
                continue
            bk = await self.book_for(sym)
            bench = await self.cnc_bench(boundary)
            daily = await asyncio.to_thread(service.records,sym,"1d")
            from . import cnc_research
            rec = cnc_target.decide(p,now,bars,bk,bench=bench,daily=daily if not intraday else (),
                                    study=cnc_research.result(),cfg=cfg)
            if rec["inputs"].get("atr"):
                st["atr"] = rec["inputs"]["atr"]
            kind = ("TargetRevisionProposed" if rec["action"]=="extend" or rec.get("design_rule") else
                    "TargetRevisionVetoed" if (rec["gates"].get("approach") or {}).get("ok") else
                    "TargetRevisionSkipped" if rec["action"] in ("exit_first","ambiguous") else None)
            if kind:
                with self.ledger.tx() as db:
                    self.ledger.event(db,now,kind,sym,{**{k:rec[k] for k in ("action","reason","gates","proposal","economics",
                                                                             "inputs","version","mode")},
                                                       "design_rule":rec.get("design_rule"),"edge_rule":rec.get("edge_rule"),
                                                       "product":rec.get("product"),"direction":rec.get("direction"),
                                                       "signals":rec["signals"][-8:],"position_id":p.get("position_id")})
            if mode=="active" and rec["action"]=="extend":
                st["proposal"] = {"rec":rec,"created_at":now.timestamp(),"version":rec["version"]}

    async def chandelier_trails(self,now):
        """Chandelier trailing stop for open positions (brackets.chandelier_level; live since 2 Dec 2026 while
        brackets.chandelier_trail is on). Once per completed 15-minute bar for each position that has been trail_after_r
        x its initial risk in profit (by its last mark; no data is spent before that): the stop follows the extreme of
        the last trail_n post-entry bars -/+ trail_k x ATR, one way only (ledger.chandelier_update). CNC and MIS, longs
        and shorts; not on a CNC purchase day (the holding rule defers stops then) and not for a position the adaptive
        target already trails (its own rules)."""
        cfg = brackets.settings()
        if not cfg.get("chandelier_trail") or session(now)["status"]!="Open":
            return
        boundary = int(now.timestamp()//BAR_SECONDS)*BAR_SECONDS
        if now.timestamp()<boundary+self.BAR_GRACE:
            return
        for p in self.ledger.positions():
            if p.get("trail") or p.get("pending_exit") or p.get("status") not in (None,"OPEN") or longterm.managed(p):
                continue                                   # long-term holdings keep their disaster stop (longterm.py)
            sym = p["symbol"]
            st = self.chandelier_state.setdefault(sym,{})
            if st.get("done")==boundary or now.timestamp()<st.get("retry",0):
                continue
            direction = p.get("direction") or LONG
            d = -1 if direction==SHORT else 1
            try:
                entry,start,mark = float(p["entry"]),float(p.get("initial_stop") or p["stop"]),float(p["mark"])
                opened = datetime.fromisoformat(p["opened"]).timestamp()
            except (KeyError,TypeError,ValueError):
                continue
            r0 = d*(entry-start)
            armed = st.get("armed") or p.get("chandelier") or (r0>0 and d*(mark-entry)>=float(cfg["trail_after_r"])*r0)
            if r0<=0 or not armed:
                continue                                   # not 1R in profit yet: nothing to trail, no data spent
            st["armed"] = True
            if p.get("product")=="CNC" and cnc.sellable(p,now)["sellable"]<int(p["qty"]):
                continue                                   # CNC purchase day: stops are deferred, no trail decided today
            bars = await self.cnc_bars(sym,5)
            done = [b for b in bars or [] if b["t"]+BAR_SECONDS<=now.timestamp()]
            if not done or done[-1]["t"]+BAR_SECONDS<boundary:
                st["retry"] = now.timestamp()+self.BAR_RETRY   # the newest bar is not published yet
                continue
            st["done"] = boundary
            post = [b for b in done if b["t"]>=opened]
            level = brackets.chandelier_level(direction,entry,start,done,post,cfg)
            if level is not None:
                await asyncio.to_thread(self.ledger.chandelier_update,sym,level,done[-1]["t"]+BAR_SECONDS,now,
                                        {"bars_after_entry":len(post),"trail_n":cfg["trail_n"],"trail_k":cfg["trail_k"]})

    async def confirm_revision(self,p,prop,now,cfg):
        """Make a stored proposal effective on a later qualifying observation, or discard it."""
        sym = p["symbol"]
        rec, st = prop["rec"], self.cnc_state[sym]
        new = rec["proposal"]
        fresh = float(p.get("mark_at") or 0)>prop["created_at"]
        if now.timestamp()-prop["created_at"]>BAR_SECONDS or p.get("pending_exit"):
            st.pop("proposal",None)
            with self.ledger.tx() as db:
                self.ledger.event(db,now,"TargetRevisionDiscarded",sym,{"why":"exit pending" if p.get("pending_exit") else "expired",
                                                                        "proposal":new})
            return
        if not fresh:
            return
        mark = float(p["mark"])
        short = (p.get("direction") or "LONG")=="SHORT"
        inside = (max(new["target"],float(p["target"]))<mark<new["stop"]) if short else \
            (new["stop"]<mark<min(new["target"],float(p["target"])))
        if not inside:
            st.pop("proposal",None)
            with self.ledger.tx() as db:
                self.ledger.event(db,now,"TargetRevisionDiscarded",sym,{"why":"price left the window","mark":p["mark"],
                                                                        "proposal":new})
            return
        st.pop("proposal",None)
        await asyncio.to_thread(self.ledger.auto_revise,sym,new["target"],new["stop"],now,expected_version=prop["version"],
                                detail={"policy":new.get("policy"),"trail_k":new.get("trail_k"),"atr":new.get("atr"),
                                        "signal_ids":new.get("signal_ids"),"break_even":(rec.get("economics") or {}).get("break_even"),
                                        "decided_at":rec["at"],"book_observation":rec["inputs"].get("book_observation")},
                                max_revisions=cfg["max_revisions"])

    async def cnc_bars(self,symbol,days):
        try:
            with md.using("mark"):
                return await self.fast(self.broker.history,symbol,15,days,fresh=True)
        except (ValueError,KeyError,OSError,fyers_limits.FyersDataBusy):
            return []

    async def cnc_bench(self,boundary):
        if self.bench_bars[0]==boundary:
            return self.bench_bars[1]
        bars = await self.cnc_bars("NSE:NIFTY50-INDEX",35)
        self.bench_bars = (boundary,bars)
        return bars

    async def cutoff_recovery(self,now,force=False):
        """Settle intraday positions whose square-off failed for lack of prices (the laptop asleep, the data down) from
        1-minute bars, as the paper rules would have (cutoff_recovery.py). Runs every RECOVERY_EVERY seconds after the
        session, and once at the next open before the first-fresh-book fallback. Returns the settled symbols."""
        if not force and now.timestamp()-self.recovery_at<self.RECOVERY_EVERY:
            return []
        self.recovery_at = now.timestamp()
        done = []
        for p in self.ledger.positions():
            if cutoff_recovery.why_not(p,now):
                continue
            days = max(1,(now.astimezone(IST).date()-cutoff_recovery.trade_day(p)).days+1)
            try:
                with md.using("exit"):
                    bars = await self.fast(self.broker.history,p["symbol"],1,days,fresh=True)
                out = await asyncio.to_thread(cutoff_recovery.settle,self.ledger,p,bars,self.clock(),
                                              getattr(self.broker,"name",None))
            except Exception as exc:                       # tried again at the next attempt
                system_alert(self.ledger,now,f"cut-off recovery {p['symbol']}: "+alert_reason(exc),self.quiet,every=3600)
                continue
            if out.get("qty"):
                done.append(f"{p['symbol']} {out.get('status')} @ {out.get('price')}")
        if done:
            system_alert(self.ledger,now,"Cut-off recovery: intraday positions left open for lack of prices were settled "
                         "from 1-minute bars as of the square-off: "+", ".join(done),self.quiet,every=0)
        return done

    async def cutoff_exits(self,now,positions):
        """At the MIS square-off (and for positions already pending) try the book even without a fresh quote, so a
        missing price cannot silently leave intraday exposure: what cannot fill becomes UNRESOLVED_AT_CUTOFF."""
        state = session(now)
        today = now.astimezone(IST).date()
        if self.recovery_day!=today and any(p.get("status")=="UNRESOLVED_AT_CUTOFF" and (cutoff_recovery.trade_day(p) or today)<today
                                             for p in positions):
            self.recovery_day = today                      # once, before an earlier day's leftovers meet today's open
            if await self.cutoff_recovery(now,force=True):
                positions = self.ledger.positions()
        for p in positions:
            due = p.get("product")=="MIS" and state["square_off"]
            if not due and p.get("status") not in ("EXIT_PENDING","PARTIAL","UNRESOLVED_AT_CUTOFF"):
                continue
            if cnc.applies(p) and cnc.sellable(p,now)["sellable"]<=0:
                continue                                   # CNC bought on this trading date: the exit waits for its release date
            if now.timestamp()-float(p.get("last_exit_try") or 0)<self.MARK_EVERY and not due:
                continue
            if due and not p.get("pending_exit"):
                self.ledger.arm_exit(p["symbol"],now,"square_off")
            if now.timestamp()-float(p.get("mark_at") or 0)<self.MARK_EVERY and p.get("status") in (None,"OPEN"):
                continue                                   # a fresh quote already went through execute()
            await self.try_exit(p["symbol"],now)

    async def book_for(self,symbol):
        """A fresh order book (bids / asks with sizes) for an exit or entry; None when it cannot be read now. The book is
        stored as an immutable observation (obsstore) and the simulated fill cites its id."""
        try:
            with md.using("exit"):
                depth = await self.fast(self.broker.depth,"NSE:"+symbol+"-EQ")
        except (ValueError,KeyError,OSError,fyers_limits.FyersDataBusy):
            return None
        depth = await asyncio.to_thread(record_book,symbol,depth,self.clock().timestamp(),self.ledger)
        return execution.book(depth,received_at=self.clock().timestamp(),source=depth.get("source_label") or "FYERS depth")

    async def try_exit(self,symbol,now):
        held = next((x for x in self.ledger.positions() if x["symbol"]==symbol),None)
        if held is not None and cnc.applies(held) and cnc.sellable(held,now)["sellable"]<=0:
            # CNC bought on this trading date: no book is read (no FYERS request) until the release date
            return {"status":"NONE","reason":cnc.LOCK_REASON,"qty":0}
        bk = await self.book_for(symbol)
        sim = await asyncio.to_thread(self.ledger.exit_fill,symbol,bk,self.clock())
        if (sim or {}).get("qty") and (bk or {}).get("observation_id"):
            await asyncio.to_thread(pin_observation,bk["observation_id"],"exit fill",self.ledger)
        return sim

    async def execute(self,e):
        """ExecutionBot: mark a held stock at a fresh quote; a stop, target, cut-off or time exit it triggers is
        filled against a fresh book (execution.simulate), never at the last-traded price."""
        q = e.values["quote"]
        action = self.ledger.observe(e.symbol,q,self.clock(),lower=e.values["lower"],upper=e.values["upper"])
        if action:
            await self.try_exit(e.symbol,self.clock())

    async def fast(self,fn,*args,**kw):
        """A FYERS data request from the main loop: it waits at most MAIN_WAIT seconds for the shared allowance and
        raises fyers_limits.FyersDataBusy instead of waiting out a rate-limit pause (up to 5 minutes), so the open
        positions keep being checked and the heartbeat keeps beating (1 Dec 2026: 'Fleet heartbeat lost')."""
        token = fyers_limits.MAX_WAIT.set(MAIN_WAIT)
        try:
            return await asyncio.to_thread(fn,*args,**kw)
        finally:
            fyers_limits.MAX_WAIT.reset(token)

    def data_wait(self):
        """Seconds before the shared FYERS allowance would let a request go now (a rate-limit pause, a full minute);
        0 for other providers."""
        if getattr(self.broker,"name","")!="FYERS":
            return 0.0
        try:
            return float(fyers_limits.snapshot().get("wait") or 0)
        except Exception:
            return 0.0

    async def quotes_for(self,tickers):
        out = {}
        for i in range(0,len(tickers),50):                 # FYERS: at most 50 symbols in one quote request
            out.update(await self.fast(self.broker.quotes,tickers[i:i+50]))
        return out

    async def backup_quotes(self,tickers,why="paused its data for a while (rate limit)"):
        """Yahoo Finance prices for the held stocks while FYERS pauses its data. Yahoo stamps a quote with its last
        trade's time, so marks() uses one only when that trade is under YAHOO_FRESH seconds old."""
        if not tickers:
            return {}
        try:
            if self.backup is None:
                from .providers.yahoo import Yahoo
                self.backup = Yahoo()
            got = await asyncio.to_thread(self.backup.quotes,tickers)
        except Exception as exc:
            system_alert(self.ledger,self.clock(),"FYERS "+why+" and Yahoo prices are unavailable too ("
                         +alert_reason(exc)+"): open positions wait for the next price",self.quiet,every=900)
            return {}
        system_alert(self.ledger,self.clock(),"FYERS "+why+": open positions are checked with Yahoo prices until it "
                     "answers again",self.quiet,every=1800)
        now = self.clock().timestamp()                    # a trade stamped a few seconds ahead (clock skew) counts as now
        return {t:{**q,"stamp":min(float(q["stamp"]),now) if q["stamp"]-now<5 else q["stamp"]} for t,q in got.items()
                if isinstance(q.get("stamp"),(int,float)) and q.get("price")}

    async def marks(self,bots,held):
        tickers = list(dict.fromkeys(["NSE:"+b["symbol"]+"-EQ" for b in bots]+["NSE:"+s+"-EQ" for s in held]))
        try:
            with md.using("mark"):                         # multi-provider mode: an active failover broker answers first
                quotes,fresh = await self.quotes_for(tickers),30
        except (fyers_limits.FyersDataBusy,ValueError,OSError) as exc:
            # FYERS is pausing data requests, or did not answer: the held stocks are checked with Yahoo's last price
            # instead (when fresh and Yahoo's automated use is allowed); the robots wait for broker prices.
            why = "paused its data for a while (rate limit)" if isinstance(exc,fyers_limits.FyersDataBusy) else "did not answer"
            if not mdconfig.yahoo_allowed():
                self.mark_misses += len(held)                # no price is invented: positions keep their last mark
                system_alert(self.ledger,self.clock(),"FYERS "+why+": open positions keep their last mark (Yahoo "
                             "fallback switched off)",self.quiet,every=900)
                return
            quotes,fresh,bots = await self.backup_quotes(["NSE:"+s+"-EQ" for s in dict.fromkeys(held)],why),YAHOO_FRESH,[]
        for bot in bots:
            quote = quotes.get("NSE:"+bot["symbol"]+"-EQ")
            if quote:
                paperbots.advance(self.ledger,bot["id"],quote["price"],quote["stamp"],self.clock())
        default = f"{getattr(self.broker,'name','broker')} quote" if fresh==30 else "Yahoo last trade (mark only)"
        for symbol in dict.fromkeys(held):
            quote = quotes.get("NSE:"+symbol+"-EQ")
            if not quote or not 0<=self.clock().timestamp()-quote["stamp"]<=fresh:
                self.mark_misses += 1                  # no price is invented: the position keeps its last mark
                continue
            band = await self.band(symbol,quote["price"])
            if band is None:
                continue
            # The provider that priced it (multi-provider mode can answer from Angel One / Dhan) is the trigger source.
            source = (f"{quote['source']} quote" if fresh==30 and quote.get("provider") and quote.get("source") else default)
            # A quote marks the position and may trigger an exit; fills come only from a fresh book (execute).
            await self.bus.send(Event("Quote",symbol,{"quote":{**quote,"source":source},
                                                      "lower":band["lower"],"upper":band["upper"]}))

    async def band(self,symbol,price):
        """Today's price band (circuit limits) of a held stock, for the paper exit checks: one order-book request per
        stock a day, asked again only when the price comes within 1 % of an edge (an F&O stock's dynamic band can be
        widened during the day). With a one-sided book (a stock locked at its band) the known band is kept."""
        today = self.clock().date().isoformat()
        known = self.bands.get(symbol)
        if known and known["day"]!=today:
            known = None
        if known and known["lower"]*1.01<price<known["upper"]*.99:
            return known
        try:
            with md.using("mark"):
                depth = await self.fast(self.broker.depth,"NSE:"+symbol+"-EQ")
        except ValueError:
            return known
        except fyers_limits.FyersDataBusy:
            return known or self.nse_band(symbol,today)    # FYERS pausing: NSE's band from the last market sweep
        self.bands[symbol] = {"day":today,"lower":float(depth["lower"]),"upper":float(depth["upper"])}
        return self.bands[symbol]

    def nse_band(self,symbol,today):
        """Today's band of a stock from the last market sweep (controls.json: NSE's price band, or the broker's limits
        when its book was read), for marking while FYERS pauses. Not kept: the broker's band is read once it resumes."""
        snap = service.read("controls.json",{}) or {}
        row = (snap.get("symbols") or {}).get(symbol) or {}
        if snap.get("session_date")!=today or not all(isinstance(row.get(k),(int,float)) for k in ("lower","upper")):
            return None
        return {"day":today,"lower":float(row["lower"]),"upper":float(row["upper"])}

    async def new_bars(self,now,state):
        stamp = now.timestamp()
        hour,minute = map(int,state["open"].split(":"))
        first_close = now.astimezone(IST).replace(hour=hour,minute=minute,second=0,microsecond=0).timestamp()+BAR_SECONDS
        if stamp<first_close+self.BAR_GRACE:
            return                                         # the session's first bar has not closed yet
        boundary = int(stamp//BAR_SECONDS)*BAR_SECONDS     # when the newest 15-minute bar closed
        rows = {r["symbol"]:r for r in self.selected}
        ready = {}
        for symbol in rows:
            if stamp<self.next_bar.get(symbol,0):
                continue
            if stamp<boundary+self.BAR_GRACE:
                self.next_bar[symbol] = boundary+self.BAR_GRACE
                continue
            try:
                with md.using("entry"):
                    bars = await self.fast(self.broker.history,symbol,15,12,fresh=True)
            except fyers_limits.FyersDataBusy:
                self.next_bar[symbol] = stamp+self.BAR_RETRY    # FYERS is pausing its data: asked again in 20 s
                break
            except Exception:
                self.next_bar[symbol] = stamp+self.BAR_RETRY    # a failed request is retried in 20 s, not every loop
                raise
            if bars and 0<=self.clock().timestamp()-bars[-1]["t"]-BAR_SECONDS<BAR_SECONDS:
                self.bar_tries.pop(symbol,None)
                self.next_bar[symbol] = bars[-1]["t"]+2*BAR_SECONDS+self.BAR_GRACE    # when the following bar closes
                if self.processed.get(symbol)!=bars[-1]["t"]:
                    ready[symbol] = bars
                continue
            tries = self.bar_tries.get(symbol,0)+1             # the closed bar is not published yet: ask again soon
            if tries>self.BAR_RETRIES:
                self.bar_tries.pop(symbol,None)
                self.next_bar[symbol] = boundary+BAR_SECONDS+self.BAR_GRACE
            else:
                self.bar_tries[symbol] = tries
                self.next_bar[symbol] = stamp+self.BAR_RETRY
        if not ready:
            return
        try:
            with md.using("entry"):
                quotes = await self.quotes_for(["NSE:"+s+"-EQ" for s in ready])
        except fyers_limits.FyersDataBusy:
            for symbol in ready:
                self.next_bar[symbol] = self.clock().timestamp()+self.BAR_RETRY
            return
        for symbol,bars in ready.items():
            ticker = "NSE:"+symbol+"-EQ"
            quote = quotes.get(ticker)
            if not quote or not 0<=self.clock().timestamp()-quote["stamp"]<=30:
                self.next_bar[symbol] = self.clock().timestamp()+self.BAR_RETRY    # no fresh price: try again soon
                continue
            # The quote's best bid and ask are the prices a signal enters at; the order book itself is read only when a
            # breakout needs its volumes (quant) and before every entry (risk). Quotes without them: the book, as before.
            depth = observations.quote_book(quote)
            if depth is None:
                try:
                    with md.using("entry"):
                        depth = await self.fast(self.broker.depth,ticker)
                except ValueError:                         # one-sided book: locked at its band, nothing to trade
                    self.processed[symbol] = bars[-1]["t"]
                    continue
                except fyers_limits.FyersDataBusy:
                    self.next_bar[symbol] = self.clock().timestamp()+self.BAR_RETRY
                    continue
            self.processed[symbol] = bars[-1]["t"]
            await self.dispatch(Event("MarketUpdate",symbol,{"row":rows[symbol],"bars":bars,"quote":quote,"depth":depth,
                                                              "lineage":{"run_id":self.run_id,"bar_start_at":bars[-1]["t"],
                                                                         "bar_end_at":bars[-1]["t"]+BAR_SECONDS,
                                                                         "received_at":self.clock().timestamp()}}))

    async def dispatch(self,e):
        """Hand a new bar to the analysis: straight away (tests, one-shot use) or, under run(), into a queue that
        keeps only the newest bar per stock, analysed by candidate_loop beside the position monitor."""
        if not self.queue_mode:
            await self.bus.send(e)
            return
        old = self.candidates.pop(e.symbol,None)
        if old is not None:
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"CandidateSuperseded",e.symbol,{"bar_start_at":old.values["lineage"]["bar_start_at"],
                                                                                    "run_id":self.run_id})
        e.values["lineage"]["queued_at"] = self.clock().timestamp()
        self.candidates[e.symbol] = e
        self.candidate_ready.set()

    def stale(self,lineage,stage):
        """Two-stage stale check: a candidate whose bar closed more than max_candidate_age() ago is not analysed
        (stage 'analysis') nor entered (stage 'submit'); the expiry is logged."""
        age = self.clock().timestamp()-float(lineage.get("bar_end_at") or 0)
        return age>max_candidate_age(), round(age,1)

    async def analyse_next(self):
        """candidate_loop's step: the oldest queued stock's newest bar, unless it has gone stale."""
        if not self.candidates:
            return False
        symbol = next(iter(self.candidates))
        e = self.candidates.pop(symbol)
        lin = e.values["lineage"]
        lin["analysis_at"] = self.clock().timestamp()
        too_old,age = self.stale(lin,"analysis")
        if too_old:
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"CandidateExpired",symbol,{"stage":"analysis","age_s":age,**lin})
            return True
        await self.bus.send(e)
        return True

    def data_allowance(self):
        """FYERS data requests left today for all app processes, or None for other providers."""
        if getattr(self.broker,"name","")!="FYERS":
            return None
        try:
            return fyers_limits.snapshot()["remaining"]
        except Exception:
            return None

    def mark_every(self,allowance,positions=()):
        """Seconds between quote polls for open positions: MARK_NEAR while a price is within NEAR_LEVEL of its stop or
        target, else MARK_EVERY; 30 s, then 60 s, when little of the day's data allowance is left."""
        if allowance is not None and allowance<=1000:
            return 30 if allowance>LOW_DATA else 60
        for p in positions:
            try:
                mark = float(p["mark"])
                if min(abs(mark/float(p["stop"])-1),abs(mark/float(p["target"])-1))<=self.NEAR_LEVEL:
                    return self.MARK_NEAR
            except (KeyError,TypeError,ValueError,ZeroDivisionError):
                return self.MARK_NEAR                    # unknown levels: the careful pace
        return self.MARK_EVERY

    def note_low_data(self,now,allowance):
        if self.low_data_noted==now.date():
            return
        self.low_data_noted = now.date()
        with self.ledger.tx() as db:
            self.ledger.event(db,now,"SystemAlert",detail={"reason":f"FYERS data allowance nearly used ({allowance} requests "
                              "left today): no new entries; open positions are still checked every minute"})

    async def mark(self,e):
        self.ledger.quote(e.symbol,e.values["bar"],self.clock(),lower=e.values["lower"],upper=e.values["upper"])

    async def signal(self,e,strategy,confidence,direction=LONG):
        await self.bus.send(Event("Signal",e.symbol,{**e.values,"strategy":strategy,"confidence":confidence,"direction":direction}))

    async def analyst(self,e):
        close = [b["c"] for b in e.values["bars"]]
        if len(close)<22:
            return
        a,b = indicators.ema(close,9),indicators.ema(close,21)
        if a[-1]>b[-1] and close[-1]>=a[-1]:
            await self.signal(e,"EMA 9/21",.75 if a[-2]<=b[-2] else .65)
        elif shorts_enabled() and a[-1]<b[-1] and close[-1]<=a[-1] and not await self.short_setup(e):
            # Mirror image of the long rule, valid because a 9/21 EMA cross is a symmetric trend filter. Intraday only (see intent).
            # When a morning short setup (short_rules) fires on this bar, that setup trades it instead (ShortRulesBot).
            await self.signal(e,"EMA 9/21",.75 if a[-2]>=b[-2] else .65,SHORT)

    async def quant(self,e):
        bars = e.values["bars"]
        if len(bars)<50:
            return
        def gk(b):
            return max(0,.5*math.log(b["h"]/b["l"])**2-(2*math.log(2)-1)*math.log(b["c"]/b["o"])**2)
        previous = [gk(b) for b in bars[-50:-1]]
        squeeze = sum(previous)>0 and sum(previous[-10:])/10 < .7**2*sum(previous)/len(previous)
        up = squeeze and bars[-1]["c"]>max(b["h"] for b in bars[-21:-1])
        down = squeeze and not up and shorts_enabled() and bars[-1]["c"]<min(b["l"] for b in bars[-21:-1])
        if down and await self.short_setup(e):
            down = False                                   # a morning short setup trades this bar (ShortRulesBot)
        if not (up or down):
            return
        imbalance = await self.imbalance(e)                # the book is read only for a breakout like this
        if up and (imbalance or 0)>0:
            await self.signal(e,"Volatility breakout",.8)
        elif down and (imbalance or 0)<0:
            await self.signal(e,"Volatility breakout",.8,SHORT)

    async def imbalance(self,e):
        """Order-book imbalance within 0.2 % of the price, the breakout's confirmation. A quote carries no book volumes,
        so the book is read here, only when a breakout is otherwise there. None when it cannot be read now."""
        depth = e.values.get("depth") or {}
        if "imbalance" in depth:
            return depth["imbalance"]
        try:
            return (await self.fast(self.broker.depth,"NSE:"+e.symbol+"-EQ")).get("imbalance")
        except (ValueError,KeyError,fyers_limits.FyersDataBusy):
            return None

    async def promoted(self,e):
        promotions = service.read("promoted_strategies.json",{})
        # Daily promotions (CNC): judged once per session on the last closed daily bar and entered today, the Lab's
        # next-open convention; brackets come from daily volatility, as in the Lab.
        today = self.clock().date().isoformat()
        daily_promo = promotions.get(f"{e.symbol}.1d.CNC",{})
        if (daily_promo.get("version")==lab.PROMOTION_VERSION and daily_promo.get("strategies")
                and self.daily_checked.get(e.symbol)!=today):
            self.daily_checked[e.symbol] = today
            daily = await asyncio.to_thread(service.records,e.symbol,"1d")
            if daily:
                ctx = await asyncio.to_thread(india_rules.context,e.symbol)
                positions,_ = await asyncio.to_thread(lab.signals,daily,"1d",ctx)
                for name in daily_promo["strategies"]:
                    if name in positions and list(positions[name][1][-2:])==[0,1]:
                        await self.bus.send(Event("Signal",e.symbol,{**e.values,"strategy":name,"confidence":.7,
                                                                     "product":"CNC","bracket_bars":daily}))
                        return
        product = longterm.signal_product(e.values["row"])     # TREND tier: CNC, or MIS / off under the long-term rules
        if product is None:
            return
        key = f"{e.symbol}.15m.{product}"
        promotion = promotions.get(key,{})
        if promotion.get("version")!=lab.PROMOTION_VERSION:
            return
        enabled = promotion.get("strategies",[])
        if not enabled:
            return
        positions,_ = lab.signals(e.values["bars"],"15m")
        for name in enabled:
            if name in positions and list(positions[name][1][-2:])==[0,1]:
                await self.signal(e,name,.7)
                return

    async def setups_for(self,e):
        """Every morning short setup (short_rules.evaluate_all, paper and shadow mode) of this stock's latest bar,
        worked out once per bar from the bars already read plus the local candle archive (no FYERS data)."""
        bars = e.values.get("bars") or []
        if not bars:
            return []
        key = (e.symbol,bars[-1]["t"])
        if key not in self.short_setups:
            if len(self.short_setups)>2000:
                self.short_setups.clear()
            now = self.clock()
            state = session(now)
            found = []
            if state["status"]=="Open" and state["open"] and short_rules.in_window(bars[-1]["t"],now):
                def work():
                    actions = service.read("corporate_actions.json",{}).get(e.symbol,{}).get("events",[])
                    return short_rules.evaluate_all(e.symbol,bars,now,state["open"],service.records(e.symbol,"15m",limit=1500),
                                                    service.records(e.symbol,"1d",limit=80),actions)
                try:
                    found = await asyncio.to_thread(work)
                except Exception:
                    found = []                            # unreadable archive: no setup, the baselines still run
            self.short_setups[key] = found
        return self.short_setups[key]

    async def short_setup(self,e):
        """The PAPER-mode morning short setup of this bar (it takes the bar from the EMA / breakout shorts), or None.
        Shadow-mode setups never trade, so they never displace a baseline signal."""
        if not shorts_enabled():
            return None
        return next((x for x in await self.setups_for(e) if x.get("mode")=="paper"),None)

    async def short_rules_signal(self,e):
        """ShortRulesBot: a SHORT signal for a paper-mode setup; a ShadowCandidate record for a shadow-mode one."""
        setups = await self.setups_for(e)
        paper = next((x for x in setups if x.get("mode")=="paper"),None) if shorts_enabled() else None
        for setup in setups:
            if setup.get("mode")=="shadow":
                await asyncio.to_thread(self.record_shadow,e,setup)
        if paper:
            await self.bus.send(Event("Signal",e.symbol,{**e.values,"strategy":paper["strategy"],"confidence":.65,
                                                         "direction":SHORT,"short_setup":paper}))

    def record_shadow(self,e,setup):
        """A shadow-mode setup as it would have been proposed: a short sold at the quote's bid with the setup's own
        stop / target and its 11:00 cover, plus the portfolio checks that would have blocked it now. Nothing is
        debated, no order book is read, nothing is entered; shadow.py scores it later from the candle archive."""
        now = self.clock()
        depth = e.values.get("depth") or {}
        price = depth.get("bid")
        levels = short_rules.bracket(setup,price,CONFIG["risk"]["stop_floor"]) if price else None
        proposal = {"symbol":e.symbol,"direction":SHORT,"product":"MIS","strategy":setup["strategy"],"entry":price,
                    "stop":levels[0] if levels else None,"target":levels[1] if levels else None,"expires":setup["cover_by"],
                    "mode":"SHADOW","rule":setup["rule"],"rule_version":setup["rule_version"],"evidence":setup.get("evidence"),
                    "bar_time":e.values["bars"][-1]["t"],"proposal_id":uuid4().hex[:16],"run_id":self.run_id,
                    "spread":depth.get("spread")}
        with self.ledger.tx() as db:
            if db.execute("SELECT 1 FROM seen WHERE key=?",(f"shadow:{e.symbol}:{setup['rule']}:{now.date()}",)).fetchone():
                return                                     # one shadow candidate per rule, stock and day (its first trigger)
            db.execute("INSERT INTO seen VALUES(?)",(f"shadow:{e.symbol}:{setup['rule']}:{now.date()}",))
        vetoes = self.ledger.pre_vetoes(e.symbol,now)
        row = e.values.get("row") or {}
        if not short_allowed(e.symbol):
            vetoes.append("SHORT_NOT_ALLOWED")
        vetoes += [r for r in row.get("reasons") or []]
        with self.ledger.tx() as db:
            self.ledger.event(db,now,"ShadowCandidate",e.symbol,{**proposal,"would_be_vetoes":vetoes,
                                                                 "bracket_invalid":levels is None,
                                                                 "shorts_switch":shorts_enabled()})

    async def intent(self,e):
        lin = dict(e.values.get("lineage") or {"run_id":self.run_id})
        lin.update(signal_id=uuid4().hex[:16],signal_at=self.clock().timestamp(),run_id=self.run_id)
        e.values["lineage"] = lin
        with self.ledger.tx() as db:
            direction = e.values.get("direction",LONG)
            lin["signal_event_id"] = self.ledger.event(db,self.clock(),"Signal",e.symbol,{"strategy":e.values["strategy"],
                                                       "direction":direction,"signal_id":lin["signal_id"],"run_id":self.run_id,
                                                       "bar_start_at":lin.get("bar_start_at"),"strategy_version":
                                                       (e.values.get("short_setup") or {}).get("rule_version") or "app "+APP_VERSION})
            if service.read("entries.json",{}).get("paused"):
                self.ledger.event(db,self.clock(),"EntryPaused",e.symbol,{"strategy":e.values["strategy"]})
                return
            if direction==SHORT and not shorts_enabled():
                self.ledger.event(db,self.clock(),"EntryPaused",e.symbol,{"strategy":e.values["strategy"],"direction":direction,"reason":"shorts_off"})
                return
            if direction!=SHORT and e.values.get("row",{}).get("short_only"):
                return                                     # watched for shorts only (risk-off market): no long entry
            key = f"{e.symbol}:{e.values['bars'][-1]['t']}"
            if db.execute("SELECT 1 FROM seen WHERE key=?",(key,)).fetchone():
                # One entry attempt per stock and bar (unchanged policy); the other candidate stays observable.
                self.ledger.event(db,self.clock(),"CandidateArbitrated",e.symbol,{"signal_id":lin["signal_id"],
                                  "strategy":e.values["strategy"],"direction":direction,"reason":"SAME_BAR_ARBITRATION"})
                return
        # Vetoes that no market price or debate can change (already held, caps, loss cooldown, stop guard): no AI
        # debate and no order-book request for a trade that cannot happen. On 1 Dec 2026 the stop guard refused all
        # ~70 signals from 10:41 to 14:30, each after a 45-second debate that held up the position checks.
        planned = "MIS" if direction==SHORT else (e.values.get("product") or longterm.signal_product(e.values.get("row")))
        if planned is None:
            # The long-term rules run the delivery book and longterm.trend_tier is "off": a TREND-tier long is skipped.
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"EntryBlocked",e.symbol,{"strategy":e.values["strategy"],
                                  "direction":direction,"vetoes":["TREND_TIER_OFF"],"primary":"TREND_TIER_OFF",
                                  "signal_id":lin["signal_id"],"run_id":self.run_id})
            return
        blocked = await asyncio.to_thread(self.ledger.pre_vetoes,e.symbol,self.clock(),planned)     # its own book's caps
        if blocked:
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"EntryBlocked",e.symbol,{"strategy":e.values["strategy"],
                                                                         "direction":direction,"vetoes":blocked,
                                                                         "primary":blocked[0],"signal_id":lin["signal_id"],
                                                                         "run_id":self.run_id})
            return
        bars,row = e.values["bars"],e.values["row"]
        product = e.values.get("product") or longterm.signal_product(row) or "MIS"
        if direction==SHORT:
            product = "MIS"                                # a short is intraday only: there is no overnight short in this simulator
        price = e.values["depth"]["bid"] if direction==SHORT else e.values["depth"]["ask"]     # a short sells at the bid
        sized = e.values.get("bracket_bars") or bars          # daily strategies: daily ATR brackets, as in the Lab
        stop,target = lab.brackets(sized[-1]["c"],indicators.atr(sized)[-1],product)
        risk = scanner.flow(bars)
        now = self.clock()
        expiry = now
        if product=="CNC":
            days = 0
            while days<5 and (expiry-now).days<30:
                expiry += timedelta(days=1)
                days += int(bool(session(expiry)["open"]))
        else:
            hour,minute = map(int,CONFIG["calendar"]["mis_flat"].split(":"))
            expiry = now.replace(hour=hour,minute=minute,second=0,microsecond=0)
        setup = e.values.get("short_setup") if direction==SHORT else None
        if setup:
            # A morning short setup brings its own levels (structural stop, VWAP / previous-close / 2R target) and is
            # covered by its cover_by time (11:00 IST) at the latest.
            levels = short_rules.bracket(setup,price,CONFIG["risk"]["stop_floor"])
            if levels is None:
                with self.ledger.tx() as db:
                    self.ledger.event(db,self.clock(),"ShortSetupInvalid",e.symbol,{"strategy":e.values["strategy"],"entry":price,
                                                                              "setup":setup})
                return
            stop_price,target_price = levels
            expiry = min(expiry,datetime.fromisoformat(setup["cover_by"]))
        elif direction==SHORT:
            stop_price,target_price = price*(1+stop),price*(1-target)       # stop above, target below
        else:
            stop_price,target_price = price*(1-stop),price*(1+target)
        chosen = None
        if not setup:
            # The adaptive bracket (brackets.entry_levels; live since 2 Dec 2026 while brackets.adaptive_bracket is on):
            # ATR distance, beyond the last swing, wider than two spreads, a 2R target, from the strategy's own COMPLETED
            # bars (daily strategies: daily bars, so a delivery position keeps a daily-scale stop). The strategy's levels
            # stay on record and are used while ATR / structure warm up.
            span = 86400 if e.values.get("bracket_bars") else BAR_SECONDS
            done = [b for b in sized if b["t"]+span<=now.timestamp()][-80:]
            depth = e.values.get("depth") or {}
            spread = float(depth["ask"])-float(depth["bid"]) if depth.get("ask") and depth.get("bid") else None
            chosen = brackets.entry_levels(direction,price,done,spread,stop_price,target_price)
            stop_price,target_price = chosen["stop"],chosen["target"]
        skip = long_rules.veto(direction,product,price,stop_price,target_price,now)     # long only (8 Dec 2026 review)
        if skip:
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"EntryBlocked",e.symbol,{"strategy":e.values["strategy"],"direction":direction,
                                                                         "vetoes":[skip],"primary":skip,"signal_id":lin["signal_id"],
                                                                         "run_id":self.run_id,"product":product,"entry":price,
                                                                         "stop":stop_price,"target":target_price})
            return
        strategy = e.values["strategy"]
        # Flip mode (flip_mode.py; config flip_mode.enabled, OFF by default): an intraday entry becomes its exact mirror
        # image -- opposite direction, stop and target levels swapped. Delivery entries and short-rule setups never flip.
        flipped = flip_mode.mirror(direction,product,setup,e.values.get("depth") or {},stop_price,target_price)
        if flipped and flipped["direction"]==SHORT and not short_allowed(e.symbol):
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"EntryBlocked",e.symbol,{"strategy":strategy,"direction":direction,
                                                                         "vetoes":["FLIP_SHORT_NOT_ALLOWED"],
                                                                         "primary":"FLIP_SHORT_NOT_ALLOWED",
                                                                         "signal_id":lin["signal_id"],"run_id":self.run_id})
            return
        original = None
        if flipped:
            original = {"direction":direction,"entry":price,"stop":stop_price,"target":target_price}
            direction,price,stop_price,target_price = (flipped[k] for k in ("direction","price","stop","target"))
            strategy += flip_mode.SUFFIX
        intent = dict(symbol=e.symbol,direction=direction,entry=price,stop=stop_price,target=target_price,
                      product=product,expires=expiry.isoformat(),tier=row["tier"],strategy=strategy,
                      confidence=e.values["confidence"],features=risk,bar_time=bars[-1]["t"],
                      proposal_id=uuid4().hex[:16],signal_id=lin["signal_id"],run_id=self.run_id,
                      reprice_policy="fixed_levels" if setup or (chosen or {}).get("policy")=="adaptive" else "shift_pct",
                      strategy_version=(setup or {}).get("rule_version") or "app "+APP_VERSION)
        if setup:
            intent["setup"] = {k:setup[k] for k in ("rule","rule_version","evidence","cover_by")}
        if chosen:
            intent["bracket"] = {k:chosen[k] for k in ("policy","strategy","adaptive")}
        if original:
            intent["flipped_from"] = original
        await self.bus.send(Event("TradeIntent",e.symbol,{**e.values,"proposal":intent}))

    PRESCREEN_NOTIONAL = 10_000_000.0       # Rs 1 crore: a size no paper entry reaches, so its net R is an upper bound
    PRESCREEN_MARGIN = 0.05                 # room for the entry moving to the live book's price before the order

    def prescreen(self,p):
        """The best net R this proposal could have: its levels at a size larger than any real entry (charges weigh
        least there). Below min_net_r - PRESCREEN_MARGIN the ledger would veto it NET_R_BELOW_MIN anyway, so the ~45 s
        model debate is skipped. From 3 to 7 Dec 2026 such debates took the model's time while 64 a day of the other
        candidates expired unjudged in the queue."""
        cfg = brackets.settings()
        if not cfg.get("net_r_gate") or p.get("manual"):
            return None
        try:
            entry = float(p["entry"])
            qty = max(1,int(self.PRESCREEN_NOTIONAL/entry))
            best = brackets.economics(p.get("direction",LONG),p.get("product","MIS"),entry,float(p["stop"]),float(p["target"]),qty,cfg).get("net_r")
        except (KeyError,TypeError,ValueError,ZeroDivisionError):
            return None
        if best is not None and best < float(cfg["min_net_r"])-self.PRESCREEN_MARGIN:
            return best
        return None

    async def debate(self,e):
        lin = e.values.setdefault("lineage",{})
        with self.ledger.tx() as db:
            lin["intent_event_id"] = self.ledger.event(db,self.clock(),e.kind,e.symbol,e.values["proposal"])
        best = self.prescreen(e.values["proposal"])
        if best is not None:
            p = e.values["proposal"]
            ids = {k:p.get(k) for k in ("proposal_id","signal_id","run_id") if p.get(k)}
            with self.ledger.tx() as db:
                self.ledger.event(db,self.clock(),"RiskDecision",e.symbol,{"vetoes":["NET_R_BELOW_MIN"],"qty":0,
                                  "direction":p.get("direction",LONG),**ids,"primary":"NET_R_BELOW_MIN","stage":"prescreen",
                                  "planned_net_r":best,"stop":p.get("stop"),"target":p.get("target")})
            await self.bus.send(Event("DecisionAudit",e.symbol,{"decision":"NET_R_BELOW_MIN","primary":"NET_R_BELOW_MIN",
                                                               "stage":"prescreen","best_net_r":best,**ids,
                                                               "deterministic_vetoes":["NET_R_BELOW_MIN"]}))
            return
        started = time.monotonic()
        lin["model_started_at"] = self.clock().timestamp()
        decision = await asyncio.to_thread(self.judge,e.values["proposal"])
        lin["model_s"] = round(time.monotonic()-started,2)
        lin["decision_at"] = self.clock().timestamp()
        await self.bus.send(Event("DebateResult",e.symbol,{**e.values,"decision":decision}))

    async def risk(self,e):
        p,row = e.values["proposal"],e.values["row"]
        lin = e.values.setdefault("lineage",{})
        ids = {k:p.get(k) for k in ("proposal_id","signal_id","run_id") if p.get(k)}
        if lin.get("bar_end_at"):
            too_old,age = self.stale(lin,"submit")
            if too_old:                                    # e.g. a slow debate: the moment has passed, nothing is entered
                await self.bus.send(Event("DecisionAudit",e.symbol,{"decision":"CANDIDATE_EXPIRED","primary":"CANDIDATE_EXPIRED",
                                                                   "stage":"submit","age_s":age,**ids,"timings":self.timings(lin)}))
                return
        ticker = "NSE:"+e.symbol+"-EQ"
        started = time.monotonic()
        try:
            with md.using("entry"):
                depth = await self.fast(self.broker.depth,ticker)
                received = self.clock().timestamp()
                quote = (await self.fast(self.broker.quotes,[ticker])).get(ticker,{})
                halted = await self.fast(self.broker.halted)
        except fyers_limits.FyersDataBusy:
            # FYERS is pausing its data, so the live book cannot be read now: no entry (the next bar may signal again).
            await self.bus.send(Event("DecisionAudit",e.symbol,{"decision":"DATA_PAUSED","primary":"DATA_PAUSED","retryable":True,**ids}))
            return
        lin["risk_data_s"] = round(time.monotonic()-started,2)
        now = self.clock()
        snap = service.read("controls.json",{})
        controls = snap.get("symbols",{}).get(e.symbol,{})
        fresh = 0<=now.timestamp()-quote.get("stamp",0)<=30 and snap.get("session_date")==now.date().isoformat()
        direction = p.get("direction",LONG)
        p = reprice(p,depth)
        valid_price = depth["bid" if direction==SHORT else "ask"]==p["entry"] and depth["spread"]<=CONFIG["scanner"]["max_spread"] and depth["depth"]>=CONFIG["scanner"]["min_depth"]
        reasons = list(row["reasons"])
        if self.history is not None and not self.history.get("ok"):
            reasons.append("HISTORY_INCOMPLETE")       # the market's candles are behind: nothing new is bought
        if not valid_price or controls.get("surveillance") is not False or controls.get("circuit_locked") is not False:
            reasons.append("RECHECK_MARKET")
        gate = getattr(self.broker,"entry_ok",None)       # multi-provider mode: providers disagree on this stock's price
        if gate is not None:
            agree,why = gate(e.symbol)
            if not agree:
                reasons.append("DATA_DISAGREEMENT")
                lin["data_disagreement"] = why
        depth = await asyncio.to_thread(record_book,e.symbol,depth,received,self.ledger)
        held = [x["symbol"] for x in self.ledger.report()["positions"]]
        market = {**depth,"fresh":fresh,"exclusions":reasons,"halted":halted,"sector":row["sector"],
                  "max_correlation":observations.max_correlation(e.symbol,held),
                  "multiplier":p["features"]["multiplier"]*vix_multiplier(snap.get("regime",{}).get("vix")),"adv":math.exp(row["log_turnover"]),"short_ok":short_allowed(e.symbol),
                  "leverage":paper_leverage(e.symbol),"run_mode":"FORWARD_PAPER",
                  "book":execution.book(depth,received_at=received,source=depth.get("source_label") or "FYERS depth")}
        lin["submitted_at"] = now.timestamp()
        result = self.ledger.entry(p,e.values["decision"],market,now)
        if result=="APPROVED" and depth.get("observation_id"):
            await asyncio.to_thread(pin_observation,depth["observation_id"],"entry fill",self.ledger)
        vetoes = [] if result=="APPROVED" else result.split(",")
        self.last_stage = self.timings(lin)
        await self.bus.send(Event("DecisionAudit",e.symbol,{"decision":result,"primary":vetoes[0] if vetoes else None,
                                                            "secondary":vetoes[1:],**ids,"timings":self.last_stage,
                                                            "model":e.values["decision"].get("model"),
                                                            "deterministic_vetoes":[v for v in vetoes if v not in ("DEBATE","META_LABEL_SKIP")],
                                                            "config_digest":execution.config_digest(),"code_version":APP_VERSION}))
        if result=="APPROVED" and self.mirror is not None:
            # Copy the new paper position to FYERS now (only when armed), not after every other stock's debate in this
            # poll: the mirror skips paper entries older than two minutes.
            await asyncio.to_thread(self.mirror.sync)


    def timings(self,lin):
        """Per-stage seconds of a candidate: waiting in the queue, the model (debate), the risk-time data, and
        bar close -> submit. Observed with this process's clock; not provider latency."""
        t = lambda a,b: round(lin[b]-lin[a],2) if lin.get(a) is not None and lin.get(b) is not None else None
        return {"queue_wait_s":t("queued_at","analysis_at"),"model_s":lin.get("model_s"),"risk_data_s":lin.get("risk_data_s"),
                "bar_close_to_submit_s":t("bar_end_at","submitted_at"),"signal_to_decision_s":t("signal_at","decision_at")}


REPRICE_TOLERANCE = .002          # the debate takes seconds; accept the current price if it moved at most 0.2 %


def reprice(p,depth):
    """Move the proposal to the live price when it drifted a little during the debate, keeping the stop and target
    at the same percentage distances. Further than REPRICE_TOLERANCE: unchanged, so the risk check vetoes it."""
    side = "bid" if p.get("direction",LONG)==SHORT else "ask"
    price = depth.get(side)
    if not price or not math.isfinite(price) or price<=0 or price==p["entry"] or abs(price/p["entry"]-1)>REPRICE_TOLERANCE:
        return p
    if p.get("reprice_policy")=="fixed_levels":       # a setup's levels are its thesis (VWAP, opening high ...): kept
        return {**p,"entry":price,"repriced_from":p["entry"]}
    ratio = price/p["entry"]
    return {**p,"entry":price,"stop":p["stop"]*ratio,"target":p["target"]*ratio,"repriced_from":p["entry"]}


def affordable_picks(eligible,taken):
    """With real money set up, also watch the best-ranked intraday stocks whose share price fits one company's slice of
    the real money, so the paper trades the bot copies are ones it can actually buy (₹500 cannot buy ₹1,500 shares)."""
    try:
        s = service.read("live_trading.json",{}) or {}
        capital,slots,count = float(s.get("capital_inr") or 0),max(1,int(s.get("slots") or 2)),int(s.get("affordable_picks",5))
        max_lev = max(1.0,min(leverage.MAX_LEVERAGE,float(s.get("max_leverage") or leverage.MAX_LEVERAGE)))
    except (TypeError,ValueError):
        return []
    if capital<=0 or count<=0:
        return []
    slice_ = capital/slots
    if s.get("per_trade_inr"):
        slice_ = min(slice_,float(s["per_trade_inr"]))
    levels = leverage.table() if s.get("leverage",True) is not False else {}
    out = []
    for r in eligible:
        price = r.get("price")
        # Intraday leverage: a company's share of the money is its margin, so it buys up to share x leverage of stock.
        buying = slice_*min(max_lev,leverage.intraday(r["symbol"],levels))
        if r["symbol"] in taken or r.get("tier")=="TREND" or not price or price*1.003>buying:
            continue                                     # TREND-tier trades are delivery (CNC): not copied with small money
        out.append({**r,"why":"affordable"})
        if len(out)>=count:
            break
    return out


def leverage_enabled():
    """Intraday leverage for paper trades is ON unless an administrator turned it off (entries.json {"leverage": false})."""
    return service.read("entries.json",{}).get("leverage") is not False


def paper_leverage(symbol):
    """Zerodha's MIS leverage for the stock while leverage is ON, else 1 (full price). The ledger applies it to
    intraday (MIS) positions only; delivery (CNC) is always paid in full."""
    try:
        return leverage.intraday(symbol) if leverage_enabled() else 1.0
    except Exception:
        return 1.0


def shorts_enabled():
    """Automatic short entries are OFF unless an administrator turned them on (entries.json {"shorts": true})."""
    return service.read("entries.json",{}).get("shorts") is True


def short_allowed(symbol):
    """A short is only simulated for stocks Zerodha currently offers for intraday (MIS). Any doubt -> not allowed."""
    try:
        st = leverage.status()
        return st.get("status")=="ready" and symbol in st.get("eligible",{})
    except Exception:
        return False


def vix_multiplier(vix):
    """India VIX regime sizing, risk only: 1.0 up to 20, 0.75 to 25, 0.5 to 30, 0.25 above. The ledger caps the
    combined multiplier at 1, so this can only shrink a position, never add one. Unknown VIX leaves it at 1."""
    if vix is None:
        return 1.0
    for limit,mult in CONFIG["risk"].get("vix_sizing",[[20,1.0],[25,.75],[30,.5]]):
        if vix<=limit:
            return mult
    return .25


# Exchange controls a manual order must still pass; scanner policy reasons (regime, history) are the operator's call.
MANUAL_POLICY_REASONS = {"risk_off","regime_unavailable","insufficient_history"}


async def operator_commands(fleet):
    """Run dashboard commands (manual buy / close) through the paper ledger's own checks."""
    from .commands import CommandQueue
    queue = CommandQueue()
    for cmd in await asyncio.to_thread(queue.pending):
        if not queue.claim(cmd["id"]):
            continue                                       # already taken: never execute twice
        try:
            if cmd["kind"]=="LIVE_PREFLIGHT":
                result = await asyncio.to_thread(live_preflight)
            else:
                result = await (manual_open if cmd["kind"] in ("MANUAL_BUY","MANUAL_SHORT") else manual_close)(fleet,cmd)
            queue.mark(cmd["id"],"DONE" if result.startswith(("Bought","Shorted","Closed","Preflight")) else "FAILED",result)
        except (ValueError,KeyError,TypeError,OSError) as exc:
            queue.mark(cmd["id"],"FAILED",str(exc)[:200])
        with fleet.ledger.tx() as db:
            fleet.ledger.event(db,fleet.clock(),"OperatorCommand",cmd["payload"].get("symbol",""),
                               {"id":cmd["id"],"kind":cmd["kind"],"actor":cmd["actor"],"status":queue.get(cmd["id"])["status"]})


def real_trading_checks():
    """Read-only checks that real trading is connected (FYERS login, order API, funds, static IP, Ollama, limits).
    Run in the worker because only it holds the FYERS credentials. Places no order."""
    from urllib.request import urlopen
    from . import live_trading as lt

    def public_ip():
        with urlopen("https://api.ipify.org",timeout=8) as reply:
            return reply.read(64).decode().strip()
    result = lt.preflight(lt.FyersOrders(),lt.settings(),public_ip=public_ip,models=models.chat_models,leverage_status=leverage.status)
    service.write("live_preflight.json",result)
    return result


def live_preflight():
    result = real_trading_checks()
    bad = [c["name"] for c in result["checks"] if c["ok"] is False]
    return "Preflight: "+("all checks passed" if not bad else "fix "+", ".join(bad))


async def manual_open(fleet,cmd):
    """Manual paper entry: MANUAL_BUY opens a long (buy first); MANUAL_SHORT opens a short (sell first, intraday only)."""
    p, now = cmd["payload"], fleet.clock()
    direction = SHORT if cmd["kind"]=="MANUAL_SHORT" else LONG
    symbol = p["symbol"]
    ticker = "NSE:"+symbol+"-EQ"
    quote = (await asyncio.to_thread(fleet.broker.quotes,[ticker])).get(ticker)
    if not quote or not 0<=now.timestamp()-quote["stamp"]<=30:
        return "No fresh broker quote (needs the session open and a real-time provider)"
    depth = await asyncio.to_thread(fleet.broker.depth,ticker)
    scan = service.scan_cached() or await asyncio.to_thread(service.scan)
    row = next((r for r in scan["rows"] if r["symbol"]==symbol),None)
    if row is None:
        return f"{symbol} is not in the scanner universe"
    price = depth["bid"] if direction==SHORT else depth["ask"]
    product = "MIS" if direction==SHORT else p.get("product","CNC")
    if product=="MIS":
        hour,minute = map(int,CONFIG["calendar"]["mis_flat"].split(":"))
        expiry = now.replace(hour=hour,minute=minute,second=0,microsecond=0)
    else:
        expiry = now+timedelta(days=365)                   # manual delivery trades have no time stop
    stop_price,target_price = ((price*(1+p["stop_pct"]),price*(1-p["target_pct"])) if direction==SHORT
                               else (price*(1-p["stop_pct"]),price*(1+p["target_pct"])))
    proposal = dict(symbol=symbol,direction=direction,entry=price,stop=stop_price,target=target_price,product=product,
                    expires=expiry.isoformat(),tier=row.get("tier") or "MANUAL",strategy="manual",confidence=1.0,
                    features={"multiplier":1.0},bar_time=f"manual-{cmd['id']}",manual_inr=float(p["inr"]))
    snap = service.read("controls.json",{})
    controls = snap.get("symbols",{}).get(symbol,{})
    reasons = [r for r in row["reasons"] if r not in MANUAL_POLICY_REASONS]
    if controls.get("surveillance") is not False or controls.get("circuit_locked") is not False:
        reasons.append("RECHECK_MARKET")
    held = [x["symbol"] for x in fleet.ledger.report()["positions"]]
    market = {**depth,"book":execution.book(depth,received_at=fleet.clock().timestamp()),"run_mode":"FORWARD_PAPER",
              "fresh":snap.get("session_date")==now.date().isoformat(),"exclusions":reasons,
              "halted":await asyncio.to_thread(fleet.broker.halted),"sector":row.get("sector"),
              "max_correlation":observations.max_correlation(symbol,held),
              "multiplier":vix_multiplier(snap.get("regime",{}).get("vix")),"adv":math.exp(row.get("log_turnover") or 0),"short_ok":short_allowed(symbol),
              "leverage":paper_leverage(symbol)}
    decision = {"verdict":"APPROVE","conviction":10,"manual":True,"actor":cmd["actor"],
                "bull":"Manual operator order","bear":"","risk":"Manual: LLM debate skipped by the operator"}
    result = fleet.ledger.entry(proposal,decision,market,now)
    if result!="APPROVED":
        return "Risk limits refused the order: "+result
    pos = next(x for x in fleet.ledger.report()["positions"] if x["symbol"]==symbol)
    return f"{'Shorted' if direction==SHORT else 'Bought'} {pos['qty']} {symbol} @ {pos['entry']:.2f} ({product}, paper)"


async def manual_close(fleet,cmd):
    symbol = cmd["payload"]["symbol"]
    ticker = "NSE:"+symbol+"-EQ"
    held = next((x for x in fleet.ledger.report()["positions"] if x["symbol"]==symbol),None)
    if held is None:
        return f"No open position in {symbol}"
    lock = cnc.sellable(held,fleet.clock())
    if lock["sellable"]<=0 and lock["locked"]:
        # CNC holding rule: shares bought on this NSE trading date are never sold that day (no book is even read).
        return f"Not closed: {cnc.lock_text(lock)}. The position stays monitored; its stop is deferred, not cancelled."
    with md.using("exit"):
        depth = await asyncio.to_thread(fleet.broker.depth,ticker)
    # Same simulator as the automatic exits: buy to cover against the asks, sell against the bids, visible size only.
    bk = execution.book(depth,received_at=fleet.clock().timestamp())
    sim = await asyncio.to_thread(fleet.ledger.close_with_book,symbol,bk,fleet.clock(),"manual_close",cmd["actor"])
    if not sim.get("qty"):
        return f"Close of {symbol} not filled ({sim.get('reason')}): it stays pending and is retried"
    left = f", {sim['remaining']} left pending" if sim.get("remaining") else ""
    locked = f"; {cnc.lock_text(lock)}" if lock["locked"] else ""
    return f"Closed {held['direction'].lower()} {symbol} @ {sim['price']:.2f} (paper, {sim['qty']} shares{left}{locked})"


# ------------------------------------------------------------------ the long-term rules (longterm.py, 8 Dec 2026)
# A refused long-term buy: tried again later (a passing condition), waits for room in the book (the queue stops for
# now), or is dropped (anything else: already held, a cap on its sector, correlation, an invalid level). FYERS not
# answering is never a reason to drop one (lt_failure).
LT_RETRY = {"NO_FRESH_QUOTE","MARKET_CONTROLS","SESSION","NO_LIQUIDITY","INACTIVE","LOSS_BREAKER","DUPLICATE",
            "ALREADY_LONG","ALREADY_SHORT","LOSS_COOLDOWN",      # an intraday position in the stock closes by 15:00
            "WIDE_SPREAD"}                                       # the spread usually narrows after the first minutes
LT_WAIT = {"BOOK_OPEN_CAP","BOOK_DAILY_CAP","BOOK_EXPOSURE_CAP","BOOK_CASH","BOOK_LOSS_LIMIT","BOOK_DRAWDOWN","STOP_GUARD",
           "OPEN_CAP","DAILY_CAP","MARGIN"}


def lt_failure(exc):
    """What a long-term buy that raised means for its place in the queue.
    NO_FRESH_QUOTE  no usable quote yet: tried again.
    NETWORK         FYERS did not answer (a network drop or a timeout, a server error, its rate limit): tried again,
                    and the queue stops until the next pass 30 s later. On 9 Dec 2026 at 10:28 one such outage dropped
                    the whole first build, and the book then stayed in cash.
    WIDE_SPREAD     the order book had only one side, or its sides crossed: tried again, like a wide spread. On
                    22 Dec 2026 at 11:35 one such moment dropped RATNAVEER from the queue for good.
    ERROR ...       anything else: the buy is dropped."""
    if isinstance(exc,(KeyError,fyers_limits.FyersDataBusy)):
        return "NO_FRESH_QUOTE"
    text = str(exc)
    words = text.split()
    status = words[2] if text.startswith("FYERS HTTP ") and len(words)>2 else ""   # broker.py: "FYERS HTTP 503 on ..."
    if isinstance(exc,OSError) or "did not answer" in text or status=="429" or status.startswith("5"):
        return "NETWORK"
    if text.startswith("One-sided or crossed"):        # broker.depth, marketdata.to_depth
        return "WIDE_SPREAD"
    return "ERROR "+text[:80]


async def longterm_step(fleet,quiet):
    """The delivery book's long-term rules. Once a minute, at any hour, check whether the next session's plan is due;
    it is made when the last closed session's daily candles are in the archive (the evening download). During that
    session, every 30 s from trade_from to trade_until, place its paper orders, sells first. Paper mode only (shadow
    plans and never orders), and only while the two books run."""
    cfg = longterm.settings()
    if cfg["mode"]=="off":
        return
    now = fleet.clock()
    if now.timestamp()>=getattr(fleet,"lt_plan_at",0):
        fleet.lt_plan_at = now.timestamp()+60
        plan = await asyncio.to_thread(longterm.refresh,fleet.ledger,now)
        hm = now.strftime("%H:%M")
        if (session(now)["status"]=="Open" and hm>=cfg["trade_from"] and plan.get("for")!=now.date().isoformat()
                and getattr(fleet,"lt_late_alert",None)!=now.date()):
            fleet.lt_late_alert = now.date()
            system_alert(fleet.ledger,now,"Long-term book: no plan for today yet ("+(plan.get("waiting") or
                         "the last closed session's daily candles are not in the archive")+"); its buys wait",quiet,every=3600)
    hm = now.strftime("%H:%M")
    if (cfg["mode"]=="paper" and session(now)["status"]=="Open" and cfg["trade_from"]<=hm<cfg["trade_until"]
            and now.timestamp()>=getattr(fleet,"lt_orders_at",0)):
        fleet.lt_orders_at = now.timestamp()+30
        await longterm_orders(fleet,now)


async def longterm_orders(fleet,now):
    """The plan's paper orders. Sells stay on the plan until filled, even a later plan's. Buys come only from today's
    plan, after the sells were tried, best rank first, while the delivery book has room (its caps, cash, 95 %
    invested and loss pauses); a buy that waits for room stays queued until the next monthly review."""
    plan = service.read(longterm.STATE,{}) or {}
    if not plan.get("for") or fleet.ledger.books_room(now) is None:
        return
    log, changed = plan.setdefault("log",[]), False
    mine = {p["symbol"]:p for p in fleet.ledger.positions() if longterm.managed(p)}
    for s in plan.get("sell",[]):
        if s.get("status") in ("done","gone"):
            continue
        held = mine.get(s["symbol"])
        if held is None:
            s["status"] = "done" if s.get("status") in ("armed","partial") else "gone"
            changed = True
            continue
        if held.get("pending_exit") or held.get("status") not in (None,"OPEN"):
            continue                                       # an exit is already under way (its own stop, or ours)
        lock = cnc.sellable(held,now)
        if lock["sellable"]<=0 and lock["locked"]:
            s["note"],changed = cnc.lock_text(lock),True
            continue
        try:
            with md.using("exit"):
                depth = await asyncio.to_thread(fleet.broker.depth,"NSE:"+s["symbol"]+"-EQ")
            bk = execution.book(depth,received_at=fleet.clock().timestamp())
            sim = await asyncio.to_thread(fleet.ledger.close_with_book,s["symbol"],bk,fleet.clock(),s["code"],
                                          "longterm","LongTermExit")
        except (ValueError,KeyError,TypeError,OSError,fyers_limits.FyersDataBusy) as exc:
            s.update(note=str(exc)[:160],tries=s.get("tries",0)+1)
            changed = True
            continue
        s["tries"],changed = s.get("tries",0)+1,True
        if sim.get("qty"):
            s.update(status="partial" if sim.get("remaining") else "done",price=sim.get("price"),at=now.timestamp(),
                     note=f"{sim['remaining']} shares left, the exit keeps working" if sim.get("remaining") else None)
            log.append({"at":now.timestamp(),"text":f"Sold {sim['qty']} {s['symbol']} @ {sim['price']:.2f}: {s['why']}"})
        else:
            s.update(status="armed",note=f"Not filled yet ({sim.get('reason')}): the exit stays pending and is retried")
    if plan.get("for")==now.date().isoformat():          # after the sells above (a filled sell frees its cash at once)
        for q in plan.get("queue",[]):
            if q.get("status") not in ("queued","retry"):
                continue
            room = (await asyncio.to_thread(fleet.ledger.books_room,now) or {}).get("delivery") or []
            if room:
                plan["buys_wait"],changed = "Buys wait: "+", ".join(room),True
                break
            # A reason and a spread belong only to the attempt that observed them.
            q.pop("check_detail", None)
            q.pop("spread_bps", None)
            try:
                result = await longterm_buy(fleet,q,plan,now)
            except (ValueError,KeyError,TypeError,OSError,fyers_limits.FyersDataBusy) as exc:
                result = lt_failure(exc)
                if isinstance(exc, fyers_limits.FyersDataBusy):
                    q["check_detail"] = "Market data request limit reached"
            q.update(tries=q.get("tries",0)+1,at=fleet.clock().timestamp())
            changed = True
            if result=="APPROVED":
                pos = next((x for x in fleet.ledger.positions() if x["symbol"]==q["symbol"]),{})
                q.update(status="bought",note=None,price=pos.get("entry"),qty=pos.get("qty"))
                plan["buys_wait"] = None
                log.append({"at":now.timestamp(),"text":f"Bought {pos.get('qty')} {q['symbol']} @ {pos.get('entry') or 0:.2f} "
                                                        f"(rank {q.get('rank')})"})
                continue
            if result=="NETWORK":                               # FYERS did not answer: the queue tries again in 30 s
                q.update(status="retry",note=result)
                break
            reasons = set(result.split(","))
            if reasons & LT_WAIT:
                q.update(status="retry",note=result)
                plan["buys_wait"] = "Buys wait: "+result
                break
            q.update(status="retry" if reasons<=LT_RETRY else "dropped",note=result)
            if q["status"]=="dropped":
                log.append({"at":now.timestamp(),"text":f"Dropped {q['symbol']} from the buy queue: {result}"})
    if changed:
        plan["log"] = log[-40:]
        service.write(longterm.STATE,plan)


def lt_control_detail(controls, market):
    """Explain the ledger's MARKET_CONTROLS result using the inputs from that attempt."""
    reasons = []
    if not market["fresh"]:
        reasons.append("Exchange checks missing for this session")
    elif not controls:
        reasons.append("Stock missing from exchange checks")
    else:
        if controls.get("surveillance") is not False:
            reasons.append("Surveillance flag active" if controls.get("surveillance") is True
                           else "Surveillance status unavailable")
        if controls.get("circuit_locked") is not False:
            reasons.append("At or near a circuit limit" if controls.get("circuit_locked") is True
                           else "Circuit status unavailable")
    if market["halted"] is not False:
        reasons.append("Market halted" if market["halted"] is True else "Market halt status unavailable")
    return " · ".join(reasons)


def lt_spread_bps(depth):
    """The bid-ask spread in basis points of the mid price, or None for a book without both sides (or crossed)."""
    try:
        bid,ask = float(depth["bid"]),float(depth["ask"])
    except (KeyError,TypeError,ValueError):
        return None
    if not (math.isfinite(bid) and math.isfinite(ask) and 0<bid<ask):
        return None
    return 1e4*(ask-bid)/((ask+bid)/2)


async def longterm_buy(fleet,q,plan,now):
    """One long-term buy through the paper ledger, like an operator's order: a fresh quote and order book, today's
    exchange controls, the book's caps. Sized by the rules' share of the book (ledger.entry, exit_policy longterm)."""
    symbol = q["symbol"]
    ticker = "NSE:"+symbol+"-EQ"
    q.setdefault("first_try",now.timestamp())
    # A stock on today's NSE surveillance list cannot be bought (the ledger refuses it: MARKET_CONTROLS), whatever its
    # price: it waits here without asking anyone. On 22 Dec 2026 three such stocks were asked about 1,365 times, which
    # took 1,442 of the day's 1,506 FYERS requests. controls.json is read each time, so a lifted flag is seen at once.
    snap = service.read("controls.json",{}) or {}
    if (snap.get("session_date")==now.date().isoformat()
            and snap.get("symbols",{}).get(symbol,{}).get("surveillance") is True):
        q["check_detail"] = "Surveillance flag active"
        return "MARKET_CONTROLS"
    quote = (await asyncio.to_thread(fleet.broker.quotes,[ticker])).get(ticker)
    # Ages by the clock read after each reply, as the intraday risk check does. Upstox, the lead quote and book
    # provider, stamps a reply with the moment it arrived, after the pass's `now`: on 16 Dec 2026 every buy failed
    # NO_FRESH_QUOTE and was asked again every 30 s (about 1,300 Upstox quote requests an hour, the allowance the
    # other Upstox users share). The order is then simulated on its book at the time that book arrived, so a buy late
    # in a pass is not refused as stale either (execution.problem allows a book at most 5 s ahead of the order).
    now = fleet.clock()
    if not quote:
        q["check_detail"] = "Quote unavailable"
        return "NO_FRESH_QUOTE"
    stamp = quote.get("stamp")
    if not isinstance(stamp, (int, float)) or not math.isfinite(stamp) or stamp <= 0:
        q["check_detail"] = "Quote timestamp unavailable"
        return "NO_FRESH_QUOTE"
    age = now.timestamp() - stamp
    if not 0 <= age <= 30:
        q["check_detail"] = ("Quote timestamp ahead of the clock" if age < 0
                             else f"Quote age {math.ceil(age)} s exceeds the 30 s limit")
        return "NO_FRESH_QUOTE"
    depth = await asyncio.to_thread(fleet.broker.depth,ticker)
    now = fleet.clock()
    price = float(depth["ask"])
    cfg = longterm.settings()
    # The research lab's entry check (15 Dec 2026): no long-term buy into a wide or broken book; it waits 30 s.
    spread = lt_spread_bps(depth)
    q["spread_bps"] = None if spread is None else round(spread,1)
    if spread is None or spread>float(cfg["max_spread_bps"]):
        return "WIDE_SPREAD"
    snap = service.read("controls.json",{}) or {}
    controls = snap.get("symbols",{}).get(symbol,{})
    exclusions = [] if controls.get("surveillance") is False and controls.get("circuit_locked") is False else ["RECHECK_MARKET"]
    held = [x["symbol"] for x in fleet.ledger.positions()]
    rule = plan.get("rule") or longterm.RULE        # the ranking that chose this buy (momentum_v2: the blend, 15 Dec 2026)
    ranking = "the blend" if plan.get("ranking")=="blend" else "the momentum"
    proposal = dict(symbol=symbol,direction=LONG,entry=price,stop=price*(1-float(cfg["disaster_stop"])),target=price*10,
                    product="CNC",expires=(now+timedelta(days=3650)).isoformat(),tier="LONGTERM",
                    strategy=longterm.STRATEGY,confidence=1.0,features={"multiplier":1.0},
                    bar_time=f"longterm-{symbol}-{now:%Y%m%d%H%M%S}",exit_policy=longterm.POLICY,
                    weight=float(plan.get("weight") or longterm.weight(cfg)),proposal_id=uuid4().hex[:16],
                    run_id=fleet.run_id,strategy_version=rule,
                    longterm={"rule":rule,"ranking":plan.get("ranking") or "clenow","rank":q.get("rank"),"score":q.get("score"),
                              "plan_as_of":plan.get("as_of"),"plan_for":plan.get("for")})
    market = {**depth,"book":execution.book(depth,received_at=fleet.clock().timestamp()),"run_mode":"FORWARD_PAPER",
              "fresh":snap.get("session_date")==now.date().isoformat(),"exclusions":exclusions,
              "halted":await asyncio.to_thread(fleet.broker.halted),"sector":q.get("sector"),
              "max_correlation":await asyncio.to_thread(observations.max_correlation,symbol,held),"multiplier":1.0,
              "adv":float(q.get("turnover20") or 0),"short_ok":False,"leverage":None}
    decision = {"verdict":"APPROVE","conviction":10,"actor":"longterm","bear":"",
                "bull":f"Long-term rules ({rule}): rank {q.get('rank')} of {ranking} ranking",
                "risk":"An order of the long-term rules: no AI debate"}
    result = await asyncio.to_thread(fleet.ledger.entry,proposal,decision,market,now)
    if "MARKET_CONTROLS" in result.split(","):
        q["check_detail"] = lt_control_detail(controls, market)
    return result


def live_mirror(broker,ledger):
    """The real-money mirror (does nothing until armed). A failure to build it never stops the paper fleet."""
    try:
        from .live_trading import LiveMirror
        return LiveMirror(ledger,quote=lambda s: broker.depth("NSE:"+s+"-EQ"))
    except Exception as exc:
        with ledger.tx() as db:
            ledger.event(db,datetime.now(IST),"SystemAlert",detail={"reason":"live mirror "+type(exc).__name__})
        return None


def system_alert(ledger,now,reason,quiet,every=300):
    """Log a SystemAlert, at most once every `every` seconds for the same reason: the Telegram bot forwards each one,
    and a broker outage would otherwise repeat it every few seconds."""
    if now.timestamp()-quiet.get(reason,float("-inf"))<every:
        return False
    quiet[reason] = now.timestamp()
    with ledger.tx() as db:
        ledger.event(db,now,"SystemAlert",detail={"reason":reason})
    return True


def alert_reason(exc):
    text = str(exc).strip().replace("\n"," ")
    return type(exc).__name__+(": "+text[:140] if text else "")


async def monitor_loop(fleet,quiet):
    """The position monitor's own task: marks, exits and the cut-off keep their cadence however long a debate or a
    market sweep takes (audit PAPER-03)."""
    while fleet.ledger.controls()["running"]:
        try:
            await fleet.monitor_once()
        except Exception as exc:                          # never stops the monitor; said once per reason a minute
            fleet.monitor_errors += 1
            system_alert(fleet.ledger,fleet.clock(),"position monitor: "+alert_reason(exc),quiet,every=60)
        await asyncio.sleep(MONITOR_TICK)


async def candidate_loop(fleet,quiet):
    """Analysis of new bars (signals, AI debate, risk) in its own task, newest bar per stock first-in first-out."""
    while fleet.ledger.controls()["running"]:
        try:
            if not await fleet.analyse_next():
                fleet.candidate_ready.clear()
                try:
                    await asyncio.wait_for(fleet.candidate_ready.wait(),timeout=5)
                except asyncio.TimeoutError:
                    pass
        except Exception as exc:
            system_alert(fleet.ledger,fleet.clock(),"candidate analysis: "+alert_reason(exc),quiet,every=60)
            await asyncio.sleep(1)


async def run(broker,ledger):
    # The fleet sees market data only (paper_context.DataOnly); the owner-armed real-money mirror keeps its own client.
    fleet = Fleet(ledger,paper_context.data_only(broker))
    fleet.monitoring = fleet.queue_mode = True
    mirror = fleet.mirror = live_mirror(broker,ledger)
    quiet = {}
    tasks = [asyncio.create_task(monitor_loop(fleet,quiet)),asyncio.create_task(candidate_loop(fleet,quiet))]
    failures = []                                         # consecutive failed polls (a one-off network blip is not alerted)
    rotation = None                                       # the stock choice runs beside the polling (its sweep takes minutes)
    try:
        while ledger.controls()["running"]:
            await fleet.bus.send(Event("Heartbeat","",{}))
            try:
                await operator_commands(fleet)
            except Exception as exc:                      # a bad command never stops the fleet
                system_alert(ledger,fleet.clock(),"command "+type(exc).__name__,quiet)
            if mirror is not None:
                await asyncio.to_thread(mirror.sync)      # copies new paper positions / exits to FYERS only when armed
            if session(fleet.clock())["status"]=="Open":
                rotation = await rotation_step(fleet,rotation,ledger,quiet)
                try:
                    await fleet.bus.send(Event("Poll","",{}))
                    failures.clear()
                except (ValueError,KeyError,OSError,RuntimeError) as exc:
                    failures.append(exc)
                    if len(failures)>=POLL_ALERT_AFTER:
                        system_alert(ledger,fleet.clock(),alert_reason(exc)+f" ({len(failures)} times in a row)",quiet)
            else:
                try:
                    await fleet.close_marks()             # after the session: held positions at NSE's close
                    if session(fleet.clock())["date"] and fleet.clock().strftime("%H:%M")>=CLOSE_MARK_AT:
                        await asyncio.to_thread(ledger.unresolved_after_close,fleet.clock())
                    await fleet.cutoff_recovery(fleet.clock())    # square-offs that failed for lack of prices
                except Exception as exc:                  # never stops the fleet; the server values from the archive too
                    system_alert(ledger,fleet.clock(),alert_reason(exc),quiet)
            try:
                await longterm_step(fleet,quiet)          # the long-term book's plan and orders (longterm.py)
            except Exception as exc:                      # never stops the fleet
                system_alert(ledger,fleet.clock(),"Long-term rules: "+alert_reason(exc),quiet,every=1800)
            await asyncio.sleep(5)
    finally:
        if rotation is not None and not rotation.done():
            rotation.cancel()
        for t in tasks:
            t.cancel()
        residual = ledger.positions()
        if residual:                                      # stopped or halted with positions: nothing watches them now
            with ledger.tx() as db:
                ledger.event(db,fleet.clock(),"MonitoringStopped",detail={"positions":[{"symbol":x["symbol"],"qty":x["qty"],
                             "status":x.get("status","OPEN"),"product":x.get("product")} for x in residual],
                             "reason":"fleet stopped or halted: open positions are not monitored until START"})


async def rotation_step(fleet,rotation,ledger,quiet):
    """Report a finished background stock choice (its error, if any) and start the next check. Returns the running task."""
    if rotation is not None and rotation.done():
        exc = None if rotation.cancelled() else rotation.exception()
        if exc is None:
            fleet.sweep_failures = 0
        else:                                             # retried in a minute; said only if the retry fails too
            fleet.sweep_failures = getattr(fleet,"sweep_failures",0)+1
            if fleet.sweep_failures>=2:
                system_alert(ledger,fleet.clock(),"Stock choice failed twice in a row: "+alert_reason(exc),quiet)
        rotation = None
    if rotation is None:
        rotation = asyncio.create_task(fleet.bus.send(Event("Rotation","",{})))
    return rotation
