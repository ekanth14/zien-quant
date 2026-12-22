"""Single-writer transactions for the paper fleet and its durable halt latch."""
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import math
import sqlite3
from uuid import uuid4
from . import books, brackets, directions, execution
from . import cnc
from .directions import LONG, SHORT, SIDES
from .market import CONFIG, IST, RUNTIME, annual_tax, charges_inr, session


STOP_REASONS = ("stop","gap_stop","open_gap_stop","deferred_stop")    # exits that count towards the stop guard (one per position)
PENDING, PARTIAL, UNRESOLVED = "EXIT_PENDING","PARTIAL","UNRESOLVED_AT_CUTOFF"
CUTOFF_REASONS = ("square_off","time","unresolved_recovery")
NAV_MARK_EVERY = 60                                       # seconds between timestamped NAV marks (and on every fill)


def stop_exits(closed, now, hours=4):
    """Positions stopped out in the last `hours` hours. A position closed in several partial fills counts once."""
    seen = set()
    for t in closed:
        if t.get("reason") in STOP_REASONS and now-datetime.fromisoformat(t["closed"])<timedelta(hours=hours):
            seen.add(t.get("position_id") or ("row",t.get("symbol"),t.get("opened"),t.get("closed")))
    return len(seen)


# The LIVE page's bot switches (the file service.read("entries.json") reads). Read here, on every check, so the fleet,
# the server and the P&L page all follow a change at once, without a restart.
ENTRIES = RUNTIME/"india"/"entries.json"


def stop_guard_on():
    """The stop guard (3 stop-outs in 4 hours: that book takes no new entries until they age out) is ON unless an
    administrator turned it off with the LIVE page's STOP GUARD switch: entries.json {"stop_guard": false} (owner,
    17 Dec 2026). A missing or unreadable file leaves it ON."""
    try:
        return json.loads(ENTRIES.read_text(encoding="utf8")).get("stop_guard") is not False
    except (OSError,ValueError,AttributeError):
        return True


def open_stressed_loss(p):
    """A position's stressed loss at its CURRENT stop and quantity: the value recorded at entry while the stop and the
    quantity are unchanged; recomputed (never below zero) after a partial exit or once the stop has moved (tightened
    by hand, an adaptive revision or a trailing stop), so the open-risk cap counts only risk that still exists."""
    recorded = p.get("stressed_loss_inr")
    moved = p.get("initial_stop") is not None and abs(float(p["stop"])-float(p["initial_stop"]))>1e-9
    if recorded is not None and not moved:
        init = int(p.get("initial_qty") or p.get("qty") or 0)
        return float(recorded)*int(p["qty"])/init if init>0 else float(recorded)
    if moved:
        try:
            d = directions.direction_of(p)
            fill = brackets.stressed_stop(d,float(p["stop"]))
            per = (fill-float(p["entry"])) if d==SHORT else (float(p["entry"])-fill)
            exit_fee = charges_inr(p.get("product","MIS"),SIDES[d]["exit"],fill,int(p["qty"]))["total"]
            return max(0.0,per*int(p["qty"])+directions.entry_fee(p)+exit_fee)
        except (KeyError,TypeError,ValueError):
            pass
    if recorded is not None:
        return float(recorded)
    try:
        out = brackets.economics(directions.direction_of(p),p.get("product","MIS"),float(p["entry"]),float(p["stop"]),
                                 float(p["target"]),int(p["qty"]))
        return float(out.get("stressed_loss") or 0)
    except (KeyError,TypeError,ValueError):
        return 0.0


def open_risk_room(positions, nav, cfg=None):
    """Rupees of stressed loss still allowed under brackets.open_risk_cap (a fraction of NAV for every open position's
    stressed loss at its stop together), or None when no cap is set."""
    cfg = cfg or brackets.settings()
    cap = cfg.get("open_risk_cap")
    if not cap:
        return None
    return nav*float(cap)-sum(open_stressed_loss(p) for p in positions)


def min_risk_room(nav, cfg=None):
    """The least room under the open-risk cap worth a new trade: min_risk_room x the per-trade risk budget (Rs 500 of
    Rs 5,000 by default). Below it new entries wait, so a nearly full cap does not fill up with tiny positions."""
    cfg = cfg or brackets.settings()
    return nav*CONFIG["risk"]["risk_fraction"]*float(cfg.get("min_risk_room",0.1))


def open_ts(now):
    """Today's session open (epoch seconds), or None when the market has no session today."""
    st = session(now)
    if not st["open"]:
        return None
    hour,minute = map(int,st["open"].split(":"))
    return now.astimezone(IST).replace(hour=hour,minute=minute,second=0,microsecond=0).timestamp()


def intraday_leverage(product, offered):
    """Leverage a new paper position uses: the stock's Zerodha MIS leverage (1 to 5) for intraday, never for delivery."""
    if product!="MIS":
        return 1.0
    try:
        lev = float(offered or 1.0)
    except (TypeError,ValueError):
        return 1.0
    return min(5.0,lev) if math.isfinite(lev) and lev>=1.0 else 1.0


class Ledger:
    def __init__(self, path=None):
        self.path = path or RUNTIME / "india_terminal.db"
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.tx() as db:
            db.executescript("""
                CREATE TABLE IF NOT EXISTS controls (id INTEGER PRIMARY KEY CHECK(id=1), mode TEXT, running INTEGER, halted INTEGER, reason TEXT, peak REAL);
                CREATE TABLE IF NOT EXISTS events(id INTEGER PRIMARY KEY, stamp TEXT, kind TEXT, symbol TEXT, detail TEXT);
                CREATE TABLE IF NOT EXISTS seen(key TEXT PRIMARY KEY);
                CREATE TABLE IF NOT EXISTS positions(symbol TEXT PRIMARY KEY, data TEXT);
                CREATE TABLE IF NOT EXISTS closed(id INTEGER PRIMARY KEY, data TEXT);
                CREATE TABLE IF NOT EXISTS fills(id INTEGER PRIMARY KEY, data TEXT);
                CREATE TABLE IF NOT EXISTS robots(id INTEGER PRIMARY KEY, symbol TEXT, kind TEXT, budget REAL, step REAL, created TEXT);
                CREATE TABLE IF NOT EXISTS admins(id INTEGER PRIMARY KEY CHECK(id=1), hash TEXT);
                CREATE TABLE IF NOT EXISTS equity(day TEXT PRIMARY KEY, opening REAL, last REAL, low REAL, high REAL);
                CREATE TABLE IF NOT EXISTS nav_marks(id INTEGER PRIMARY KEY, at REAL, nav REAL, cash REAL, exposure REAL,
                    margin REAL, realised REAL, positions INTEGER, source TEXT);
                CREATE TABLE IF NOT EXISTS book_equity(day TEXT, book TEXT, opening REAL, last REAL, low REAL, high REAL,
                    PRIMARY KEY(day, book));
                CREATE TABLE IF NOT EXISTS book_marks(id INTEGER PRIMARY KEY, at REAL, book TEXT, nav REAL, cash REAL,
                    exposure REAL, margin REAL, realised REAL, positions INTEGER);
                CREATE UNIQUE INDEX IF NOT EXISTS fills_fill_id ON fills(json_extract(data,'$.fill_id'))
                    WHERE json_extract(data,'$.fill_id') IS NOT NULL;
            """)
            db.execute("INSERT OR IGNORE INTO controls VALUES(1,'PAPER',0,0,'',?)",(CONFIG["risk"]["initial_nav"],))

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path,timeout=8,isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def event(db, now, kind, symbol="", detail=None):
        """Append an event; returns its id (the parent_event_id of what follows from it)."""
        return db.execute("INSERT INTO events(stamp,kind,symbol,detail) VALUES(?,?,?,?)",
                          (now.isoformat(),kind,symbol,json.dumps(detail or {},default=str))).lastrowid

    def controls(self):
        with self.tx() as db:
            return dict(db.execute("SELECT * FROM controls").fetchone())

    def control(self, action, now, *, mode="PAPER", expected_generation=None):
        with self.tx() as db:
            current = dict(db.execute("SELECT * FROM controls").fetchone())
            if action == "halt":
                db.execute("UPDATE controls SET halted=1,running=0,reason='Operator halt'")
            elif action == "release":
                db.execute("UPDATE controls SET halted=0,running=0,reason=''")
            elif action == "start":
                generation = db.execute("SELECT coalesce(max(id),0) FROM events WHERE kind IN ('HALT','STOP','RELEASE')").fetchone()[0]
                if expected_generation is not None and generation != expected_generation:
                    raise ValueError("Operator changed controls during startup")
                if current["halted"] or mode not in ("PAPER","OBSERVE"):
                    raise ValueError("Halt engaged or mode unavailable")
                if current["running"]:
                    raise ValueError("Fleet already active")
                if current["mode"] != mode and db.execute("SELECT 1 FROM positions").fetchone():
                    raise ValueError("Close positions before changing mode")
                db.execute("UPDATE controls SET running=1,mode=?",(mode,))
            elif action == "stop":
                if not current["running"]:
                    # Already stopped: nothing to record. A fleet that exits after STOP FLEET used to log a second
                    # STOP when its loop finished (after a debate or a FYERS pause); landing after the next START ALL
                    # began, it cancelled that start (1 Dec 2026, 10:03 and 10:49: "Operator changed controls").
                    return
                db.execute("UPDATE controls SET running=0")
            else:
                raise ValueError("Unknown control")
            self.event(db,now,action.upper(),detail={"mode":mode})

    @staticmethod
    def rows(db,table):
        return [json.loads(r[0]) for r in db.execute("SELECT data FROM "+table)]

    def account(self,db,now=None):
        positions = self.rows(db,"positions")
        closed = self.rows(db,"closed")
        if books.active(now):
            # Two books (books.py) since their start: the total is their sum, fresh capital plus what they have
            # realised since; trades closed before the start (the old single pot) stay on record only.
            start = books.since()
            realised = sum(t["net"] for t in closed if books.counts(t,start))
            base = books.total_capital()
        else:
            realised = sum(t["net"] for t in closed)
            base = CONFIG["risk"]["initial_nav"]
        # Each open position blocks its margin: the full entry value, or value / leverage for a leveraged intraday one.
        cash = base+realised-sum(directions.margin(p)+directions.entry_fee(p) for p in positions)
        # The blocked money comes back plus the position's gain or loss so far (unleveraged: a long is worth qty x mark,
        # a short's collateral qty x entry comes back plus (entry - mark) x qty, exactly as before leverage).
        nav = cash+sum(directions.margin(p)+directions.gross(p,p["mark"]) for p in positions)
        return positions,closed,cash,nav

    @staticmethod
    def book_account(positions, closed, name, start=None):
        """One book's open positions, counted closed trades, cash and value (NAV): its own capital plus what it has
        realised since the books started, less the margin and entry fees its open positions block."""
        own = books.of(positions,name)
        done = [t for t in books.of(closed,name) if books.counts(t,start)]
        cash = float(books.settings()[name]["capital"])+sum(t["net"] for t in done)-sum(
            directions.margin(p)+directions.entry_fee(p) for p in own)
        nav = cash+sum(directions.margin(p)+directions.gross(p,p["mark"]) for p in own)
        return own,done,cash,nav

    def book_state(self, db, name, now, positions, closed):
        """Everything entry() and the P&L page need about one book now: value, cash, exposure, today's opening value,
        peak, entries today, and why it takes no new entries (if it does not)."""
        start = books.since()
        lim = books.limits(name)
        own,done,cash,nav = self.book_account(positions,closed,name,start)
        day = now.date().isoformat()
        first = start.date().isoformat() if start else ""
        row = db.execute("SELECT opening FROM book_equity WHERE day=? AND book=?",(day,name)).fetchone()
        if row:
            opening = row[0]
        else:
            prev = db.execute("SELECT day,last FROM book_equity WHERE day<? AND book=? ORDER BY day DESC LIMIT 1",
                              (day,name)).fetchone()
            opening = prev[1] if prev and prev[0]>=first else float(lim["capital"])
        frm = lim.get("peak_from") or first
        high = db.execute("SELECT max(high) FROM book_equity WHERE book=? AND day>=?",(name,frm)).fetchone()[0]
        peak = max(v for v in (high,nav,None if lim.get("peak_from") else float(lim["capital"])) if v is not None)
        entries = db.execute("""SELECT count(*) FROM fills WHERE json_extract(data,'$.day')=? AND json_extract(data,'$.product')=?
            AND coalesce(json_extract(data,'$.leg'),CASE json_extract(data,'$.side') WHEN 'BUY' THEN 'ENTRY' ELSE 'EXIT' END)='ENTRY'""",
                             (day,books.PRODUCTS[name])).fetchone()[0]
        exposure = sum(p["qty"]*p["mark"] for p in own)
        paused = []
        if nav<=opening*(1-float(lim["loss_limit"])):
            paused.append("BOOK_LOSS_LIMIT")
        if nav<=peak*(1-float(lim["drawdown_limit"])):
            paused.append("BOOK_DRAWDOWN")
        return {"name":name,"limits":lim,"own":own,"done":done,"cash":cash,"nav":nav,"opening":opening,"peak":peak,"day":day,
                "entries_today":entries,"exposure":exposure,"margin":sum(directions.margin(p) for p in own),
                "stop_exits":stop_exits(books.of(closed,name),now),"stop_guard":stop_guard_on(),"paused":paused}

    def book_room(self, state, symbol=None):
        """The book-level reasons a new entry would be refused now (empty: there is room)."""
        lim,veto = state["limits"],list(state["paused"])
        if len(state["own"])>=lim["open_cap"]:
            veto.append("BOOK_OPEN_CAP")
        if state["entries_today"]>=lim["daily_cap"]:
            veto.append("BOOK_DAILY_CAP")
        if state["stop_exits"]>=3 and state.get("stop_guard",True):
            veto.append("STOP_GUARD")
        if state["exposure"]>=float(lim["max_exposure"])*state["nav"]:
            veto.append("BOOK_EXPOSURE_CAP")
        if state["cash"]<0.01*state["nav"]:
            veto.append("BOOK_CASH")
        return veto

    def books_room(self, now):
        """Per book, the reasons it takes no new entry now ({} entries mean there is room), or None before the books."""
        if not books.active(now):
            return None
        with self.tx() as db:
            positions,closed,_,_ = self.account(db,now)
            return {n:self.book_room(self.book_state(db,n,now,positions,closed)) for n in books.ORDER}

    def quote(self, symbol, bar, now, *, lower, upper):
        """Only the fleet supplies current, validated provider bars. Stop first on ambiguous OHLC."""
        with self.tx() as db:
            controls = dict(db.execute("SELECT * FROM controls").fetchone())
            if controls["halted"] or controls["mode"] != "PAPER" or not controls["running"] or session(now)["status"] != "Open":
                return
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return
            p = json.loads(rec[0])
            if not directions.finite(*(bar.get(k) for k in ("o","h","l","c"))) or min(bar["o"],bar["h"],bar["l"],bar["c"])<=0 or bar["h"]<bar["l"]:
                self.event(db,now,"InvalidBar",symbol,{"reason":"non-finite or impossible OHLC"})
                return
            if bar["t"] <= p["last_bar"]:
                return
            p.update(mark=bar["c"],last_bar=bar["t"])
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            if not lower < bar["c"] < upper:
                self.breakers(db,now)
                return
            short = directions.direction_of(p)==SHORT
            lock = cnc.sellable(p,now)
            if lock["locked"]:
                # CNC holding rule: no bar-based sale of shares bought on this NSE trading date. Marked, not sold.
                breached = bar["l"] <= p["stop"] or bar["h"] >= p["target"]
                if breached:
                    self.event(db,now,"ExitLocked",symbol,{"path":"bar","reason":lock["reason"],"release_date":lock["release_date"],
                                                           "low":bar["l"],"high":bar["h"],"stop":p["stop"],"target":p["target"]})
                self.breakers(db,now)
                return
            if (bar["o"] >= p["stop"]) if short else (bar["o"] <= p["stop"]):
                price,reason = bar["o"],"gap_stop"
            elif (bar["o"] <= p["target"]) if short else (bar["o"] >= p["target"]):
                price,reason = bar["o"],"gap_target"
            elif (bar["h"] >= p["stop"]) if short else (bar["l"] <= p["stop"]):
                price,reason = p["stop"],"stop"
            elif (bar["l"] <= p["target"]) if short else (bar["h"] >= p["target"]):
                price,reason = p["target"],"target"
            elif p["product"] == "MIS" and session(now)["square_off"]:
                price,reason = bar["c"],"square_off"
            elif now >= datetime.fromisoformat(p["expires"]):
                price,reason = bar["c"],"time"
            else:
                self.breakers(db,now)
                return
            self._exit(db,now,symbol,p,price,reason)

    def revalue(self, symbol, price, at, source="NSE close"):
        """Value an open position at a price set outside the continuous session (NSE's close): its mark, gain or loss
        and the day's equity follow it, but no stop or target exit happens here; the next session's first quote checks
        them (a gap exit at that quote if the price is already past one). `at` is when the price became final (15:35
        IST of its session day). A price older than the position's last mark, or from before it was opened, changes
        nothing. Needs no running fleet: the server also values from the candle archive."""
        if not directions.finite(price) or not price>0:
            return False
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return False
            p = json.loads(rec[0])
            last = float(p.get("last_bar") or 0)
            opened = datetime.fromisoformat(p["opened"]) if p.get("opened") else None
            if (opened and at<=opened) or at.timestamp()<last or (at.timestamp()==last and float(p["mark"])==float(price)):
                return False
            p.update(mark=float(price),last_bar=at.timestamp(),mark_source=source)
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            self.event(db,at,"Revalued",symbol,{"price":float(price),"source":source})
            self.breakers(db,at)
            return True

    def _exit(self, db, now, symbol, p, price, reason):
        d = directions.direction_of(p)
        side = SIDES[d]["exit"]
        prior = db.execute("SELECT 1 FROM fills WHERE json_extract(data,'$.symbol')=? AND json_extract(data,'$.day')=? AND json_extract(data,'$.side')='SELL' AND json_extract(data,'$.product')='CNC'",(symbol,now.date().isoformat())).fetchone()
        fees = charges_inr(p["product"],side,price,p["qty"],dp_due=not prior)
        evidence = {"evidence":execution.BAR_PROXY if reason!="manual_close" else "OPERATOR_PRICE"}
        self.fill(db,now,symbol,side,p["product"],price,p["qty"],fees,direction=d,leg="EXIT",position_id=p.get("position_id"),
                  provenance=evidence,fill_model_version=execution.FILL_MODEL_VERSION,fee_version=execution.fee_version())
        entry_fee = directions.entry_fee(p)
        trade = {**p,"exit":price,"closed":now.isoformat(),"reason":reason,"charges":entry_fee+fees["total"],"exit_evidence":evidence}
        trade["gross"] = directions.sign(d)*(price-p["entry"])*p["qty"]
        trade["net"] = trade["gross"]-trade["charges"]
        trade.update(direction=d,entry_side=SIDES[d]["entry"],exit_side=side,entry_fee=entry_fee,exit_fee=fees["total"],status="CLOSED")
        db.execute("INSERT INTO closed(data) VALUES(?)",(json.dumps(trade),))
        db.execute("DELETE FROM positions WHERE symbol=?",(symbol,))
        self.event(db,now,"PositionClosed",symbol,{"reason":reason})
        self.breakers(db,now)

    def close_now(self, symbol, price, now, reason="manual_close", actor=""):
        """Operator close at a current broker bid (worker only). Needs an open NSE session."""
        if not directions.finite(price) or not (price > 0) or session(now)["status"] != "Open":
            raise ValueError("Closing needs an open NSE session and a current price")
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                raise ValueError(f"No open paper position in {symbol}")
            p = json.loads(rec[0])
            lock = cnc.sellable(p,now)
            if lock["locked"]:
                raise ValueError(cnc.lock_text(lock))
            self.event(db,now,"ManualClose",symbol,{"actor":actor,"price":price})
            self._exit(db,now,symbol,p,price,reason)

    def modify(self, symbol, stop, target, now, actor=""):
        """Move an open paper position's stop / target: requires stop < last mark < target."""
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                raise ValueError(f"No open paper position in {symbol}")
            p = json.loads(rec[0])
            short = directions.direction_of(p) == SHORT
            if short:
                if not directions.finite(stop,target) or not 0 < target < p["mark"] < stop:
                    raise ValueError(f"A short needs target < last price ({p['mark']:.2f}) < stop")
            elif not directions.finite(stop,target) or not 0 < stop < p["mark"] < target:
                raise ValueError(f"Need stop < last price ({p['mark']:.2f}) < target")
            # The risk approved at entry is frozen (initial_*). Tightening is always allowed; a stop that would lose
            # more than that approved risk is refused (it needs a new risk decision, not an edit).
            loss = lambda level: max(0.0,(level-p["entry"]) if short else (p["entry"]-level))*p["qty"]
            approved = float(p.get("initial_risk_inr") or loss(p.get("initial_stop",p["stop"])))
            before,after = loss(p["stop"]),loss(float(stop))
            if after > approved+0.01:
                raise ValueError(f"That stop risks Rs {after:,.2f}, more than the Rs {approved:,.2f} approved at entry: "
                                 "only a tighter stop can be set on an open position")
            p.setdefault("initial_stop",p["stop"]); p.setdefault("initial_target",p["target"])
            p.setdefault("initial_risk_inr",execution.paise(approved))
            p.setdefault("stop_changes",[]).append({"at":now.isoformat(),"actor":actor,"stop_from":p["stop"],"stop_to":float(stop),
                                                     "target_from":p["target"],"target_to":float(target),
                                                     "risk_before":execution.paise(before),"risk_after":execution.paise(after),
                                                     "rounding":"levels stored unrounded; fills use executable book prices"})
            p.update(stop=float(stop),target=float(target))
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            self.event(db,now,"ManualModify",symbol,{"actor":actor,"stop":stop,"target":target,"position_id":p.get("position_id"),
                                                      "risk_before":before,"risk_after":after})
            return p

    def auto_revise(self, symbol, target, stop, now, *, expected_version, detail=None, max_revisions=2):
        """Automatic adaptive-target revision (cnc_target.py: CNC longs in mode "active", intraday MIS longs and shorts
        in intraday_mode "active"): its own event type, never a manual edit. Optimistic version check: a revision
        computed from an older position state (an exit or another revision was recorded meanwhile, e.g. a delayed BUY
        signal racing a stop) is refused. It never adds shares, never loosens the stop, moves the target only further
        in the position's direction, keeps the approved risk (initial_*) and the holding deadline (the MIS square-off),
        and stops at max_revisions."""
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return {"ok":False,"why":"NO_POSITION"}
            p = json.loads(rec[0])
            version = int(p.get("revision_version") or 0)
            revs = list(p.get("target_revisions") or [])
            short = directions.direction_of(p)==SHORT
            why = None
            if version!=int(expected_version):
                why = "STALE_VERSION"
            elif p.get("pending_exit") or p.get("status") not in (None,"OPEN"):
                why = "EXIT_PENDING"
            elif p.get("product") not in ("CNC","MIS") or (p.get("product")=="CNC" and short):
                why = "NOT_ELIGIBLE"
            elif len(revs)>=max_revisions:
                why = "REVISION_CAP"
            elif not (directions.finite(target,stop) and
                      ((target<p["mark"]<stop and target<p["target"] and stop<=p["stop"]) if short else
                       (stop<p["mark"]<target and target>p["target"] and stop>=p["stop"]))):
                why = "INVALID_LEVELS"
            if why:
                self.event(db,now,"TargetRevisionRefused",symbol,{"why":why,"target":target,"stop":stop,
                                                                  "position_id":p.get("position_id"),"version":version})
                return {"ok":False,"why":why}
            p.setdefault("initial_stop",p["stop"]); p.setdefault("initial_target",p["target"])
            revs.append({"at":now.isoformat(),"target_from":p["target"],"target_to":float(target),"stop_from":p["stop"],
                         "stop_to":float(stop),**(detail or {})})
            p.update(target=float(target),stop=float(stop),target_revisions=revs,revision_version=version+1)
            d = detail or {}
            if d.get("policy")=="bounded_trail" and d.get("trail_k") and d.get("atr"):
                # From here a Chandelier stop exits: a long's highest completed-bar high since the switch - k ATR, never
                # lowered; a short's lowest low + k ATR, never raised.
                p["trail"] = {"k":float(d["trail_k"]),"atr":float(d["atr"]),("ll" if short else "hh"):float(p["mark"]),
                              "since":now.isoformat()}
            p["consumed_signals"] = sorted(set(p.get("consumed_signals") or [])|set(d.get("signal_ids") or []))
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            self.event(db,now,"TargetAutoRevised",symbol,{"position_id":p.get("position_id"),"version":version+1,**revs[-1]})
            return {"ok":True,"version":version+1}

    def trail_update(self, symbol, bar_high, bar_end, now, bar_low=None):
        """Tighten a trailing position's stop after completed bars. A long: max(stop, floor-to-tick(highest high - k ATR)),
        never lowered. A short (intraday): min(stop, ceil-to-tick(lowest low + k ATR)), never raised; it needs bar_low.
        Does nothing while an exit is pending. Returns the new stop or None."""
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return None
            p = json.loads(rec[0])
            tr = p.get("trail")
            short = directions.direction_of(p)==SHORT
            extreme = bar_low if short else bar_high
            if not tr or p.get("pending_exit") or not directions.finite(extreme) or bar_end<=float(tr.get("last_bar_end") or 0):
                return None
            tr["last_bar_end"] = float(bar_end)
            old = float(p["stop"])
            if short:
                tr["ll"] = min(float(tr.get("ll",p["mark"])),float(bar_low))
                level = tr["ll"]+tr["k"]*tr["atr"]
                step = execution.tick_size(level)
                level = round(math.ceil(level/step-1e-9)*step,2)
                moved = level<old and level>float(p["mark"])
            else:
                tr["hh"] = max(float(tr["hh"]),float(bar_high))
                level = tr["hh"]-tr["k"]*tr["atr"]
                step = execution.tick_size(level)
                level = round(math.floor(level/step+1e-9)*step,2)
                moved = level>old and level<float(p["mark"])
            if moved:
                p["stop"] = level
                p.setdefault("trail_moves",[]).append({"at":now.isoformat(),"from":old,"to":level,
                                                       **({"ll":tr["ll"]} if short else {"hh":tr["hh"]})})
            p["trail"] = tr
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            if moved and short:
                self.event(db,now,"TrailStopLowered",symbol,{"position_id":p.get("position_id"),"from":old,"to":level,
                                                             "lowest_low":tr["ll"],"atr":tr["atr"],"k":tr["k"]})
            elif moved:
                self.event(db,now,"TrailStopRaised",symbol,{"position_id":p.get("position_id"),"from":old,"to":level,
                                                            "highest_high":tr["hh"],"atr":tr["atr"],"k":tr["k"]})
            return level if moved else None

    def chandelier_update(self, symbol, level, bar_end, now, detail=None):
        """The live Chandelier trailing stop (brackets.chandelier_level via fleet.chandelier_trails): tighten the stop to
        `level` once per completed bar when that is tighter and still on the safe side of the last mark. Never loosens
        it; does nothing while an exit is pending or once the adaptive target trails the position (its own trail
        rules). The approved risk (initial_stop) is kept. Returns the new stop or None."""
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return None
            p = json.loads(rec[0])
            ch = dict(p.get("chandelier") or {})
            if (p.get("pending_exit") or p.get("trail") or p.get("status") not in (None,"OPEN")
                    or not directions.finite(level) or bar_end<=float(ch.get("last_bar_end") or 0)):
                return None
            short = directions.direction_of(p)==SHORT
            old, mark = float(p["stop"]), float(p["mark"])
            tighter = (level<old and level>mark) if short else (level>old and level<mark)
            ch["last_bar_end"] = float(bar_end)
            if tighter:
                p.setdefault("initial_stop",old)
                ch.setdefault("since",now.isoformat())
                ch["moves"] = int(ch.get("moves") or 0)+1
                p["stop"] = float(level)
                p.setdefault("trail_moves",[]).append({"at":now.isoformat(),"from":old,"to":float(level),"policy":"chandelier"})
            p["chandelier"] = ch
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            if tighter:
                self.event(db,now,"ChandelierStopMoved",symbol,{"position_id":p.get("position_id"),"from":old,"to":float(level),
                                                                "direction":SHORT if short else "LONG",**(detail or {})})
            return float(level) if tighter else None

    def breakers(self,db,now,mark_source="valuation",force_mark=False):
        positions,closed,cash,nav = self.account(db,now)
        on = books.active(now)
        # Timestamped NAV marks (at most one a minute, and at every fill) give a chronological drawdown; the daily
        # equity rows below stay as they were (close-to-close).
        last = db.execute("SELECT at FROM nav_marks ORDER BY id DESC LIMIT 1").fetchone()
        marking = force_mark or last is None or now.timestamp()-last[0]>=NAV_MARK_EVERY
        if on:
            self.book_marks(db,now,positions,closed,marking)
        if marking:
            db.execute("INSERT INTO nav_marks(at,nav,cash,exposure,margin,realised,positions,source) VALUES(?,?,?,?,?,?,?,?)",
                       (now.timestamp(),nav,cash,sum(p["qty"]*p["mark"] for p in positions),
                        sum(directions.margin(p) for p in positions),sum(t["net"] for t in closed),len(positions),mark_source))
        peak = max(nav,db.execute("SELECT peak FROM controls").fetchone()[0])
        db.execute("UPDATE controls SET peak=?",(peak,))
        day = now.date().isoformat()
        previous = db.execute("SELECT day,last FROM equity WHERE day<? ORDER BY day DESC LIMIT 1",(day,)).fetchone()
        if on and (previous is None or previous[0]<books.since().date().isoformat()):
            opening = books.total_capital()                # the books' first day opens on their fresh capital
            # A row the single-pot fleet wrote earlier that day (still running the old code until START ALL) is put
            # on the books' basis, so the day's change and the fleet-wide loss latch measure from the fresh capital.
            db.execute("UPDATE equity SET opening=?,low=?,high=? WHERE day=? AND opening<>?",
                       (opening,min(opening,nav),max(opening,nav),day,opening))
        else:
            opening = previous[1] if previous else CONFIG["risk"]["initial_nav"]
        db.execute("""INSERT INTO equity VALUES(?,?,?,?,?) ON CONFLICT(day) DO UPDATE SET
                   last=excluded.last,low=min(low,excluded.low),high=max(high,excluded.high)""",
                   (day,opening,nav,min(opening,nav),max(opening,nav)))
        opening_nav = db.execute("SELECT opening FROM equity WHERE day=?",(day,)).fetchone()[0]
        risk = CONFIG["risk"]
        if nav <= opening_nav*(1-risk["loss_limit"]) or nav <= peak*(1-risk["drawdown_limit"]):
            db.execute("UPDATE controls SET running=0,halted=1,reason='Loss breaker'")
            self.event(db,now,"HALT",detail={"nav":nav})
            return True
        return False

    def book_marks(self,db,now,positions,closed,marking):
        """Each book's daily value row (opening, last, low, high) and, with the total's minute marks, its own mark."""
        start = books.since()
        day = now.date().isoformat()
        for name in books.ORDER:
            own,done,cash,nav = self.book_account(positions,closed,name,start)
            prev = db.execute("SELECT day,last FROM book_equity WHERE day<? AND book=? ORDER BY day DESC LIMIT 1",(day,name)).fetchone()
            opening = prev[1] if prev and prev[0]>=start.date().isoformat() else float(books.settings()[name]["capital"])
            db.execute("""INSERT INTO book_equity VALUES(?,?,?,?,?,?) ON CONFLICT(day,book) DO UPDATE SET
                       last=excluded.last,low=min(low,excluded.low),high=max(high,excluded.high)""",
                       (day,name,opening,nav,min(opening,nav),max(opening,nav)))
            if marking:
                db.execute("INSERT INTO book_marks(at,book,nav,cash,exposure,margin,realised,positions) VALUES(?,?,?,?,?,?,?,?)",
                           (now.timestamp(),name,nav,cash,sum(p["qty"]*p["mark"] for p in own),
                            sum(directions.margin(p) for p in own),sum(t["net"] for t in done),len(own)))

    def fill(self,db,now,symbol,side,product,price,qty,fees,direction=None,leg=None,**lineage):
        record = dict(symbol=symbol,side=side,product=product,price=price,qty=qty,charges=fees,
                      time=now.isoformat(),day=now.date().isoformat(),mode="PAPER")
        if direction:
            record.update(direction=direction,leg=leg)
        record.update({k:v for k,v in lineage.items() if v is not None})   # fill_id, order_id, position_id, provenance ...
        db.execute("INSERT INTO fills(data) VALUES(?)",(json.dumps(record),))
        self.event(db,now,"Fill",symbol,record)

    def entry(self, proposal, decision, market, now):
        """Open a paper position, LONG (buy first) or SHORT (sell first, intraday only). Returns "APPROVED" or the
        comma-joined veto reasons. A proposal without a direction is a long, exactly as before shorts existed."""
        try:
            symbol = proposal["symbol"]
            d = proposal.get("direction") or LONG
            price,stop,target = (proposal[k] for k in ("entry","stop","target"))
            product = proposal["product"]
            proposal["bar_time"]
        except (KeyError,TypeError):
            return "INVALID_PROPOSAL"
        if d not in SIDES:
            return "INVALID_DIRECTION"
        if not directions.finite(price,stop,target) or not isinstance(symbol,str) or not symbol or product not in ("CNC","MIS"):
            return "INVALID_PROPOSAL"
        bcfg = brackets.settings()
        if bcfg.get("round_levels") and stop>0 and target>0:
            # Levels on the NSE tick grid: the stop away from the entry, the target toward it (brackets.round_levels).
            rounded = brackets.round_levels(d,stop,target)
            if rounded!=(stop,target):
                proposal = {**proposal,"stop":rounded[0],"target":rounded[1],"unrounded_levels":[stop,target]}
                stop,target = rounded
        entry_side,exit_side = SIDES[d]["entry"],SIDES[d]["exit"]
        short = d == SHORT
        with self.tx() as db:
            key = f"{symbol}:{proposal['bar_time']}"
            if not db.execute("INSERT OR IGNORE INTO seen VALUES(?)",(key,)).rowcount:
                return "DUPLICATE"
            self.event(db,now,"DebateResult",symbol,decision)
            ctrl = db.execute("SELECT * FROM controls").fetchone()
            positions,closed,cash,nav = self.account(db,now)
            limits = CONFIG["risk"]
            # Two books (books.py): the position's own book sizes it and checks its caps and loss limits.
            book = self.book_state(db,books.book_of(product),now,positions,closed) if books.active(now) else None
            veto = []
            def check(ok,reason):
                if not ok:
                    veto.append(reason)
            check(ctrl["running"] and not ctrl["halted"] and ctrl["mode"]=="PAPER","INACTIVE")
            check(not self.breakers(db,now),"LOSS_BREAKER")
            state = session(now)
            check(state["status"]=="Open" and (product!="MIS" or state["mis_entry"]),"SESSION")
            check(market.get("fresh") and not market.get("exclusions") and market.get("halted") is False,"MARKET_CONTROLS")
            # A buy by the long-term rules (longterm.py, 8 Dec 2026): CNC, long only, sized by its share of the book.
            lt = not short and proposal.get("exit_policy")=="longterm"
            if short:
                check(product=="MIS","SHORT_REQUIRES_MIS")
                check(market.get("short_ok") is True,"SHORT_NOT_ALLOWED")
                check(0 < market.get("lower",0) <= target < price < stop <= market.get("upper",0) and target > 0,"BAND_OR_BRACKET")
                risk_per_share = stop-price
            elif lt:
                # Its disaster stop (25 % down) and far target are reference levels watched by the paper monitor, not
                # orders at the exchange, so they may lie outside today's price band; only their order is checked.
                check(product=="CNC" and 0 < stop < price < target,"BAND_OR_BRACKET")
                risk_per_share = price-stop
            else:
                check(0 < market.get("lower",0) <= stop < price < target <= market.get("upper",0),"BAND_OR_BRACKET")
                risk_per_share = price-stop
            check(price > 0 and risk_per_share >= price*limits["stop_floor"]-1e-9,"STOP_FLOOR")
            check(decision.get("verdict")=="APPROVE" and decision.get("conviction",0)>=6,"DEBATE")
            check(not decision.get("meta_veto"),"META_LABEL_SKIP")
            held = next((p for p in positions if p["symbol"]==symbol),None)
            check(held is None,"ALREADY_"+directions.direction_of(held) if held else "ALREADY_LONG")
            check(len(positions)<limits["open_cap"],"OPEN_CAP")
            sector = market.get("sector")
            check(sector not in (None,"","General") and sum(p["sector"]==sector for p in positions)<limits["sector_cap"],"SECTOR_CAP")
            if book:
                for reason in self.book_room(book):
                    if reason!="STOP_GUARD":           # the stop guard is checked below, for this book only
                        check(False,reason)
                check(sum(p.get("sector")==sector for p in book["own"])<book["limits"]["sector_cap"],"BOOK_SECTOR_CAP")
            check(not positions or market.get("max_correlation") is not None and market["max_correlation"]<.85,"CORRELATION")
            # Entries today, whichever side opened them. Fills from before directions existed have no leg: their BUYs are entries.
            entries = db.execute("""SELECT count(*) FROM fills WHERE json_extract(data,'$.day')=? AND
                coalesce(json_extract(data,'$.leg'),CASE json_extract(data,'$.side') WHEN 'BUY' THEN 'ENTRY' ELSE 'EXIT' END)='ENTRY'""",(now.date().isoformat(),)).fetchone()[0]
            check(entries<limits["daily_cap"],"DAILY_CAP")
            last = [t for t in closed if t["symbol"]==symbol]
            check(not last or last[-1]["net"]>=0 or now-datetime.fromisoformat(last[-1]["closed"])>timedelta(hours=1),"LOSS_COOLDOWN")
            guard = book.get("stop_guard",True) if book else stop_guard_on()     # the LIVE page's STOP GUARD switch
            check(not guard or (book["stop_exits"] if book else stop_exits(closed,now))<3,"STOP_GUARD")
            check(lt or len(last)<5 or sum(t["net"] for t in last[-5:])>0,"LOW_PROFIT")     # an intraday-trading rule
            qty = 0
            planned = None                                 # planned money on both paths (brackets.economics)
            lev = intraday_leverage(product,market.get("leverage"))
            if not veto:
                # Intraday leverage lowers the money blocked, never the size limit: a company is at most position_cap
                # of NAV in shares (₹1.5 lakh of ₹10 lakh) and at 5x only a fifth of that (₹30,000) is blocked as
                # margin, so the money left free buys more companies (owner's rule, 1 Dec 2026). The margin must fit
                # the free cash; an operator's amount is the margin. The risk cap (loss at the stop) is unchanged.
                mult = min(1,max(0,market["multiplier"]))
                # With the books, everything below is the position's own book: its value, its free cash, its risk
                # budget and caps (intraday: Rs 2 lakh, leveraged; delivery: Rs 10 lakh, cash only).
                lim = book["limits"] if book else limits
                b_nav,b_cash,b_open = (book["nav"],book["cash"],book["own"]) if book else (nav,cash,positions)
                if book and not lim.get("leverage"):
                    lev = 1.0
                budget = b_nav*lim["risk_fraction"]*mult      # rupees allowed to be lost at the stop
                room = None if lt else open_risk_room(b_open,b_nav,bcfg)
                room_bound = room is not None and room<budget
                if room_bound:
                    # The open-risk cap is a shared budget: a new trade gets what is left of it, sized down to fit
                    # (the adaptive engine's rule); with too little left it is refused (OPEN_RISK_CAP).
                    budget = room if room>=min_risk_room(b_nav,bcfg) else 0.0
                cap = min(b_nav*lim["position_cap"]/price,market["adv"]*limits["participation"]/price,b_cash*lev/price)
                exposure_bound = False
                if book:                                    # the book's shares in all (intraday: up to 4x its value)
                    room_shares = max(0.0,float(lim["max_exposure"])*b_nav-book["exposure"])/price
                    exposure_bound = room_shares<cap
                    cap = min(cap,room_shares)
                if proposal.get("manual_inr"):             # an operator's amount can only shrink the risk-capped size
                    cap = min(cap,proposal["manual_inr"]*lev/price)
                cap = math.floor(max(0,cap)*mult)
                if lt:
                    # Long-term rules: the rules' share of the book (`weight`: 3.96 % since 15 Dec 2026) within the caps. The
                    # disaster stop protects; it does not size (no risk budget at the stop, no open-risk cap).
                    qty = max(0,math.floor(min(cap,float(proposal.get("weight") or 0)*b_nav/price)))
                elif bcfg.get("stressed_sizing"):
                    # The loss at the stop includes slippage, a stress allowance and both legs' charges.
                    qty = brackets.size_for_risk(d,product,price,stop,budget,cap,bcfg)
                else:
                    qty = min(cap,math.floor(budget/risk_per_share)) if risk_per_share>0 else 0
                fill_price,sim = price,None
                bk = market.get("book")
                if qty and bk is not None:
                    # Paper entry = an IOC limit ENTRY_LIMIT beyond the best price, filled only against the visible
                    # quantity of the executable side (asks for a buy, bids for a short sale). Less shown = fewer shares.
                    limit = price*(1+execution.ENTRY_LIMIT) if entry_side=="BUY" else price*(1-execution.ENTRY_LIMIT)
                    sim = execution.simulate(entry_side,qty,bk,now.timestamp(),limit=limit)
                    if sim["qty"] and not lt:
                        per = (stop-sim["price"]) if short else (sim["price"]-stop)
                        if bcfg.get("stressed_sizing"):
                            allowed = brackets.size_for_risk(d,product,sim["price"],stop,budget,sim["qty"],bcfg)
                        else:
                            allowed = math.floor(budget/per) if per>0 else 0
                        if allowed<sim["qty"]:            # a worse average price may not raise the loss at the stop
                            sim = execution.simulate(entry_side,max(0,allowed),bk,now.timestamp(),limit=limit) if allowed>0 else {**sim,"qty":0}
                    qty,fill_price = sim["qty"],(sim["price"] or price)
                    check(qty>0,"NO_LIQUIDITY" if not sim.get("reason") or "LIQUIDITY" in sim["reason"] else "BOOK_"+sim["reason"])
                while qty and qty*fill_price/lev+charges_inr(product,entry_side,fill_price,qty)["total"]>b_cash:
                    qty -= 1
                check(qty>0,"OPEN_RISK_CAP" if room_bound else "BOOK_EXPOSURE_CAP" if exposure_bound else "MARGIN")
                if qty:
                    fees = charges_inr(product,entry_side,fill_price,qty)
                    roundtrip = fees["total"]+charges_inr(product,exit_side,target,qty)["total"]
                    check(lt or ((fill_price-target) if short else (target-fill_price))*qty >= 3*roundtrip,"TARGET_BELOW_COSTS")
                    planned = brackets.economics(d,product,fill_price,stop,target,qty,bcfg)
                    if room is not None:              # final guard: every open stressed loss plus this one within the cap
                        check(planned["stressed_loss"] <= room+0.01,"OPEN_RISK_CAP")
                    if bcfg.get("net_r_gate") and not decision.get("manual") and not lt and planned.get("net_r") is not None:
                        # live since 2 Dec 2026: the reward at the target, after both legs' charges, must be at least
                        # min_net_r x the stressed loss at the stop (manual orders keep the operator's levels)
                        check(planned["net_r"] >= float(bcfg["min_net_r"]),"NET_R_BELOW_MIN")
            lineage = {k:proposal.get(k) for k in ("proposal_id","signal_id","run_id") if proposal.get(k)}
            self.event(db,now,"RiskDecision",symbol,{"vetoes":veto,"qty":qty if not veto else 0,"direction":d,**lineage,
                                                     **({"book":book["name"]} if book else {}),
                                                     "primary":veto[0] if veto else None,
                                                     "planned_net_r":(planned or {}).get("net_r"),"stop":stop,"target":target})
            if veto:
                return ",".join(veto)
            position_id = uuid4().hex[:16]
            order_id = position_id+"-E"
            evidence = (sim or {}).get("evidence") or {"evidence":"NO_BOOK_SUPPLIED"}
            run_mode = market.get("run_mode") or "FORWARD_PAPER"
            self.event(db,now,"OrderRequest",symbol,{"mode":"PAPER","qty":qty,"direction":d,"side":entry_side,"order_id":order_id,
                                                     "position_id":position_id,"limit":(sim or {}).get("limit"),**lineage})
            self.fill(db,now,symbol,entry_side,product,fill_price,qty,fees,direction=d,leg="ENTRY",fill_id=order_id+"-1",
                      order_id=order_id,position_id=position_id,provenance=evidence,intended_price=price,run_mode=run_mode,
                      fill_model_version=execution.FILL_MODEL_VERSION,fee_version=execution.fee_version(),**lineage)
            per = (stop-fill_price) if short else (fill_price-stop)
            p = {**proposal,"direction":d,"entry_side":entry_side,"exit_side":exit_side,"opened":now.isoformat(),"qty":qty,
                 "sector":sector,"entry_fee":fees["total"],"mark":fill_price,"last_bar":int(now.timestamp()),
                 "meta":decision.get("meta",{}),"expires":proposal["expires"],"leverage":lev,"margin":round(qty*fill_price/lev,2),
                 "entry":fill_price,"intended_entry":price,"position_id":position_id,"order_id":order_id,"status":"OPEN",
                 "initial_stop":stop,"initial_target":target,"initial_risk_inr":execution.paise(per*qty),"initial_qty":qty,
                 "entry_evidence":evidence,"run_mode":run_mode,"config_digest":execution.config_digest(),
                 "fill_model_version":execution.FILL_MODEL_VERSION,"fee_version":execution.fee_version(),
                 "mark_at":now.timestamp(),"mark_source":"entry fill","exit_seq":0,
                 **({"book":book["name"]} if book else {}),
                 "planned":planned,"stressed_loss_inr":(planned or {}).get("stressed_loss")}
            if not short:
                p["buy_fee"] = fees["total"]               # the field long positions have always carried
            if cnc.applies(p):
                # CNC holding rule: the entry fill is a lot dated to this NSE trading date (no sale until a later one).
                p["lots"] = [cnc.new_lot(order_id+"-1",qty,now)]
                p["revision_version"] = 0
            db.execute("INSERT INTO positions VALUES(?,?)",(symbol,json.dumps(p)))
            self.breakers(db,now,"entry fill",force_mark=True)
            return "APPROVED"

    # ------------------------------------------------------------------ quote-driven monitoring (execution.py)
    def positions(self):
        with self.tx() as db:
            return self.rows(db,"positions")

    def observe(self, symbol, quote, now, *, lower, upper):
        """Mark an open position at a fresh quote and decide whether it must exit. Returns the pending exit
        ({"reason","kind","limit","trigger_price","triggered_at"}) or None. Never fills: exit_fill() does, against a
        fresh book. LTP marks and can trigger a stop; only the executable side triggers a target."""
        with self.tx() as db:
            controls = dict(db.execute("SELECT * FROM controls").fetchone())
            if controls["halted"] or controls["mode"] != "PAPER" or not controls["running"] or session(now)["status"] != "Open":
                return None
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return None
            p = json.loads(rec[0])
            lp = quote.get("price")
            if not directions.finite(lp) or lp<=0:
                self.event(db,now,"InvalidQuote",symbol,{"reason":"non-finite or non-positive price"})
                return None
            stamp = float(quote.get("stamp") or now.timestamp())
            if stamp <= float(p.get("last_bar") or 0):
                return p.get("pending_exit") if p.get("status") in (PENDING,PARTIAL,UNRESOLVED) else None
            bid,ask = quote.get("bid"),quote.get("ask")
            bid = bid if directions.finite(bid) and bid>0 else None
            ask = ask if directions.finite(ask) and ask>0 else None
            session_open = open_ts(now)
            first_of_session = session_open is not None and float(p.get("last_bar") or 0) < session_open <= stamp
            gap_s = stamp-float(p.get("mark_at") or p.get("last_bar") or stamp)
            p.update(mark=lp,last_bar=stamp,mark_at=stamp,mark_source=quote.get("source") or "broker quote",
                     last_bid=bid,last_ask=ask,observation_gap_s=round(gap_s,1))
            d = directions.direction_of(p)
            status = p.get("status") or "OPEN"
            action = p.get("pending_exit") if status in (PENDING,PARTIAL,UNRESOLVED) else None
            hit = execution.trigger(d,p["stop"],p["target"],lp,bid,ask) if lower < lp < upper else None
            lock = cnc.sellable(p,now)
            if lock["sellable"]<=0 and lock["locked"]:
                # CNC holding rule, purchase date: a target touch is an observation only (no fictional profit later);
                # a stop breach becomes a deferred protective exit that keeps precedence even if the price recovers.
                if hit in ("target","target_touched"):
                    if p.get("target_touched_locked")!=now.date().isoformat():
                        p["target_touched_locked"] = now.date().isoformat()
                        self.event(db,now,"TriggerObserved",symbol,{"position_id":p.get("position_id"),"state":"TARGET_TOUCH_LOCKED",
                                                                    "ltp":lp,"bid":bid,"ask":ask,"target":p["target"],
                                                                    "release_date":lock["release_date"]})
                    hit = None
                elif hit=="stop" and (action is None or action.get("kind")=="limit"):
                    action = {"reason":"deferred_stop","kind":"market","trigger_price":p["stop"],"deferred":True,
                              "deferred_until":lock["release_date"],"triggered_at":stamp,"ltp":lp,"bid":bid,"ask":ask,
                              "source":quote.get("source") or "broker quote","observation_id":quote.get("observation_id")}
                    p["pending_exit"] = action
                    p["status"] = PENDING
                    self.event(db,now,"ExitDeferred",symbol,{"position_id":p.get("position_id"),**action,
                                                             "why":cnc.lock_text(lock)})
                    hit = None
            new = None
            if status==UNRESOLVED and (action or {}).get("reason") not in ("unresolved_recovery",) and \
                    datetime.fromtimestamp(float((action or {}).get("triggered_at") or 0),IST).date()<now.date():
                new = {"reason":"unresolved_recovery","kind":"market"}       # carried from an earlier session
            elif hit=="stop" and (action is None or action.get("kind")=="limit"):
                new = {"reason":"open_gap_stop" if first_of_session else "stop","kind":"market","trigger_price":p["stop"]}
            elif p["product"]=="MIS" and session(now)["square_off"] and (action is None or action.get("kind")=="limit"):
                new = {"reason":"square_off","kind":"market"}
            elif now >= datetime.fromisoformat(p["expires"]) and (action is None or action.get("kind")=="limit"):
                new = {"reason":"time","kind":"market"}
            elif hit=="target" and action is None:
                new = {"reason":"open_gap_target" if first_of_session else "target","kind":"limit","limit":p["target"],
                       "trigger_price":p["target"]}
            elif hit=="target_touched" and action is None and not p.get("target_touched_at"):
                p["target_touched_at"] = stamp           # LTP at the target without a bid/ask to sell/buy into: no fill
                self.event(db,now,"TriggerObserved",symbol,{"position_id":p.get("position_id"),"state":"TRIGGER_OBSERVED",
                                                            "ltp":lp,"bid":bid,"ask":ask,"target":p["target"]})
            if new:
                # The price-trigger source is kept apart from the fill-evidence source (multi-provider plan, section 5).
                action = {**new,"triggered_at":stamp,"ltp":lp,"bid":bid,"ask":ask,
                          "source":quote.get("source") or "broker quote","observation_id":quote.get("observation_id")}
                p["pending_exit"] = action
                if status not in (PARTIAL,UNRESOLVED):
                    p["status"] = PENDING
                self.event(db,now,"ExitTriggered",symbol,{"position_id":p.get("position_id"),**action})
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            self.breakers(db,now,quote.get("source") or "broker quote")
            return action

    def arm_exit(self, symbol, now, reason, kind="market", limit=None):
        """Make an exit pending without a quote (the MIS cut-off with no fresh price, a manual close)."""
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return None
            p = json.loads(rec[0])
            pending = p.get("pending_exit")
            if pending and pending.get("kind")=="market" and reason not in ("manual_close",):
                return pending
            action = {"reason":reason,"kind":kind,"limit":limit,"triggered_at":now.timestamp()}
            p["pending_exit"] = action
            if p.get("status") not in (PARTIAL,UNRESOLVED):
                p["status"] = PENDING
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            self.event(db,now,"ExitTriggered",symbol,{"position_id":p.get("position_id"),**action})
            return action

    def exit_fill(self, symbol, bk, now, actor=""):
        """One simulated IOC exit order for a position's pending exit against a book (execution.simulate). Fills what
        the book shows; the rest stays open (PARTIAL). A cut-off exit that cannot fill leaves the position
        UNRESOLVED_AT_CUTOFF, visible with its quantity and margin, and is retried while the session is open."""
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return {"status":"NONE","reason":"NO_POSITION","qty":0}
            p = json.loads(rec[0])
            action = p.get("pending_exit")
            if not action:
                return {"status":"NONE","reason":"NOTHING_PENDING","qty":0}
            d = directions.direction_of(p)
            side = SIDES[d]["exit"]
            qty = int(p["qty"])
            lock = cnc.sellable(p,now)
            if lock["sellable"]<=0:
                # CNC holding rule: nothing bought on this NSE trading date is sold. The intent stays pending (a deferred
                # stop keeps precedence) and is tried again from the release date against a fresh executable book.
                if p.get("last_exit_problem")!=lock["reason"]:
                    p["last_exit_problem"] = lock["reason"]
                    db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
                    self.event(db,now,"ExitLocked",symbol,{"position_id":p.get("position_id"),"reason":lock["reason"],
                                                           "release_date":lock["release_date"],"intent":action.get("reason"),
                                                           "locked":lock["locked"]})
                return {"status":"NONE","reason":lock["reason"],"qty":0,"release_date":lock["release_date"],
                        "locked":lock["locked"]}
            sell_qty = min(qty,int(lock["sellable"]))             # mixed lots: only the eligible shares, oldest first
            seq = int(p.get("exit_seq") or 0)+1
            p["exit_seq"] = seq
            order_id = f"{p.get('position_id') or symbol}-X{seq}"
            opened = datetime.fromisoformat(p["opened"]).timestamp() if p.get("opened") else None
            not_before = max(x for x in (action.get("triggered_at"),opened) if x is not None) if (action.get("triggered_at") or opened) else None
            sim = execution.simulate(side,sell_qty,bk,now.timestamp(),limit=action.get("limit"),not_before=not_before,
                                     trigger_price=action.get("trigger_price"))
            self.event(db,now,"OrderRequest",symbol,{"mode":"PAPER","order_id":order_id,"position_id":p.get("position_id"),
                                                     "side":side,"qty":sell_qty,"kind":action["kind"],"limit":action.get("limit"),
                                                     "reason":action["reason"],"actor":actor,"result":sim["status"],
                                                     "why":sim.get("reason")})
            cutoff = action["reason"] in CUTOFF_REASONS or (p["product"]=="MIS" and session(now)["square_off"])
            if not sim["qty"]:
                p["last_exit_problem"] = sim.get("reason")
                if cutoff and p.get("status")!=UNRESOLVED:
                    p["status"] = UNRESOLVED
                    self.event(db,now,"SystemAlert",symbol,{"reason":f"{symbol}: {action['reason']} exit could not fill "
                                                            f"({sim.get('reason')}); position stays open as UNRESOLVED_AT_CUTOFF"})
                db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
                self.event(db,now,"ExitNotFilled",symbol,{"position_id":p.get("position_id"),"order_id":order_id,
                                                          "reason":sim.get("reason"),"state":p.get("status")})
                return sim
            part,price = sim["qty"],sim["price"]
            prior = db.execute("SELECT 1 FROM fills WHERE json_extract(data,'$.symbol')=? AND json_extract(data,'$.day')=? AND json_extract(data,'$.side')='SELL' AND json_extract(data,'$.product')='CNC'",(symbol,now.date().isoformat())).fetchone()
            fees = charges_inr(p["product"],side,price,part,dp_due=not prior)
            share = part/qty
            entry_fee_all = directions.entry_fee(p)
            entry_fee_part = execution.paise(entry_fee_all*share) if part<qty else entry_fee_all
            fill_id = order_id+"-1"
            self.fill(db,now,symbol,side,p["product"],price,part,fees,direction=d,leg="EXIT",fill_id=fill_id,order_id=order_id,
                      position_id=p.get("position_id"),provenance=sim["evidence"],trigger=action,
                      fill_model_version=execution.FILL_MODEL_VERSION,fee_version=execution.fee_version(),
                      run_mode=p.get("run_mode"),proposal_id=p.get("proposal_id"),signal_id=p.get("signal_id"))
            gross = directions.sign(d)*(price-p["entry"])*part
            charges = entry_fee_part+fees["total"]
            lots_sold = cnc.consume(p,part,now)                   # CNC: which lots (FIFO) this sale took
            trade = {k:v for k,v in p.items() if k not in ("pending_exit","last_exit_problem")}
            trade.update(qty=part,exit=price,closed=now.isoformat(),reason=action["reason"],charges=charges,gross=gross,
                         net=gross-charges,direction=d,entry_side=SIDES[d]["entry"],exit_side=side,entry_fee=entry_fee_part,
                         exit_fee=fees["total"],status="CLOSED" if part==qty else "PARTIAL_EXIT",order_id=order_id,
                         fill_id=fill_id,exit_evidence=sim["evidence"],trigger=action,remaining_qty=qty-part,
                         margin=execution.paise(directions.margin(p)*share))
            if lots_sold:
                trade["lots_sold"] = lots_sold
            planned_loss = float(p.get("stressed_loss_inr") or 0)*share
            if trade["net"]<0 and planned_loss and -trade["net"]>planned_loss+0.01:
                # e.g. a purchase-day stop deferred to the next session and filled after an overnight gap
                trade["excess_loss"] = execution.paise(-trade["net"]-planned_loss)
            if "buy_fee" in trade:
                trade["buy_fee"] = entry_fee_part
            db.execute("INSERT INTO closed(data) VALUES(?)",(json.dumps(trade),))
            if part<qty:
                p["qty"] = qty-part
                p["margin"] = execution.paise(directions.margin(p)*(1-share)) if "margin" in p else p.get("margin")
                p["entry_fee"] = execution.paise(entry_fee_all-entry_fee_part)
                if "buy_fee" in p:
                    p["buy_fee"] = p["entry_fee"]
                if p.get("status")!=UNRESOLVED:
                    p["status"] = PARTIAL
                db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
                self.event(db,now,"PartialExit",symbol,{"position_id":p.get("position_id"),"order_id":order_id,"filled":part,
                                                        "remaining":qty-part,"price":price,"reason":action["reason"]})
            else:
                db.execute("DELETE FROM positions WHERE symbol=?",(symbol,))
                self.event(db,now,"PositionClosed",symbol,{"reason":action["reason"],"position_id":p.get("position_id"),
                                                           "order_id":order_id,"price":price})
            self.breakers(db,now,"exit fill",force_mark=True)
            return sim

    def close_with_book(self, symbol, bk, now, reason="manual_close", actor="", event="ManualClose"):
        """Operator close: a market exit through the same simulator as the automatic exits. CNC shares bought on this
        NSE trading date are not sold (holding rule): fully locked -> refused with the release date; partly locked
        (a same-day top-up) -> only the eligible lots are sold and the rest is reported. The long-term rules sell
        through it too (event "LongTermExit", reason lt_rank / lt_trend / lt_filter)."""
        if session(now)["status"] != "Open":
            raise ValueError("Closing needs an open NSE session")
        rec = [p for p in self.positions() if p.get("symbol")==symbol]
        if rec:
            lock = cnc.sellable(rec[0],now)
            if lock["sellable"]<=0 and lock["locked"]:
                with self.tx() as db:
                    self.event(db,now,"ManualCloseLocked",symbol,{"actor":actor,"locked":lock["locked"],
                                                                  "release_date":lock["release_date"]})
                raise ValueError(cnc.lock_text(lock))
        if not self.arm_exit(symbol,now,reason):
            raise ValueError(f"No open paper position in {symbol}")
        with self.tx() as db:
            self.event(db,now,event,symbol,{"actor":actor,**({"reason":reason} if event!="ManualClose" else {})})
        return self.exit_fill(symbol,bk,now,actor)

    def recover_cutoff(self, symbol, plan, bk, actor=""):
        """Cut-off recovery (cutoff_recovery.py): an UNRESOLVED_AT_CUTOFF position whose square-off failed for lack of
        prices is settled as the paper rules would have settled it, from 1-minute bars: its pending exit becomes the
        replayed one (stop / target / square-off at its own time) and the fill goes through exit_fill, dated then."""
        at = datetime.fromtimestamp(plan["at"],IST)
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return {"status":"NONE","reason":"NO_POSITION","qty":0}
            p = json.loads(rec[0])
            if p.get("status")!=UNRESOLVED:
                return {"status":"NONE","reason":"NOT_UNRESOLVED","qty":0}
            p["pending_exit"] = plan["action"]
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            self.event(db,datetime.now(IST),"CutoffRecovery",symbol,
                       {"position_id":p.get("position_id"),"actor":actor,"replayed_as":plan["outcome"],"at":at.isoformat(),
                        "price":plan["price"],"bar_price":plan.get("bar_exit"),"half_spread":plan.get("half_spread"),
                        "window":plan.get("window"),"bars":plan.get("bars"),"provider":plan.get("provider"),
                        "ambiguous":plan.get("ambiguous",False)})
        return self.exit_fill(symbol,bk,at,actor)

    def unresolved_after_close(self, now):
        """After the session: intraday (MIS) positions still open could not be squared off. They stay visible as
        UNRESOLVED_AT_CUTOFF (quantity and margin kept) and are retried at the next session's first fresh book."""
        out = []
        with self.tx() as db:
            for rec in db.execute("SELECT symbol,data FROM positions").fetchall():
                p = json.loads(rec[1])
                if p.get("product")!="MIS" or p.get("status")==UNRESOLVED:
                    continue
                p["status"] = UNRESOLVED
                p.setdefault("pending_exit",{"reason":"square_off","kind":"market","triggered_at":now.timestamp()})
                db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),rec[0]))
                self.event(db,now,"SystemAlert",rec[0],{"reason":f"{rec[0]}: intraday position still open after the session; "
                                                        "UNRESOLVED_AT_CUTOFF until it can be closed"})
                out.append(rec[0])
        return out

    def stop_guarded(self, now):
        """3 or more stop exits in the last 4 hours: no new entries (entry's STOP_GUARD) until they age out. Never while
        the LIVE page's STOP GUARD switch is off (stop_guard_on)."""
        if not stop_guard_on():
            return False
        with self.tx() as db:
            closed = self.rows(db,"closed")
        return stop_exits(closed,now)>=3

    def pre_vetoes(self, symbol, now, product=None):
        """The vetoes entry() would give this stock whatever the market and the AI debate say (held already, open and
        daily caps, loss cooldown, stop guard, low profit, no open-risk room). The fleet checks them before the debate, so a trade that
        cannot happen costs no LLM time and no order-book request. entry() still checks everything itself."""
        limits = CONFIG["risk"]
        with self.tx() as db:
            positions,closed,_,nav = self.account(db,now)
            # With the books, the trade's own book (product known) decides the caps, stop guard and risk room.
            book = self.book_state(db,books.book_of(product),now,positions,closed) if product and books.active(now) else None
            entries = db.execute("""SELECT count(*) FROM fills WHERE json_extract(data,'$.day')=? AND
                coalesce(json_extract(data,'$.leg'),CASE json_extract(data,'$.side') WHEN 'BUY' THEN 'ENTRY' ELSE 'EXIT' END)='ENTRY'""",
                                 (now.date().isoformat(),)).fetchone()[0]
        veto = []
        held = next((p for p in positions if p["symbol"]==symbol),None)
        if held is not None:
            veto.append("ALREADY_"+directions.direction_of(held))
        if len(positions)>=limits["open_cap"]:
            veto.append("OPEN_CAP")
        if entries>=limits["daily_cap"]:
            veto.append("DAILY_CAP")
        last = [t for t in closed if t["symbol"]==symbol]
        if last and last[-1]["net"]<0 and now-datetime.fromisoformat(last[-1]["closed"])<=timedelta(hours=1):
            veto.append("LOSS_COOLDOWN")
        guard = book.get("stop_guard",True) if book else stop_guard_on()         # the LIVE page's STOP GUARD switch
        if guard and (book["stop_exits"] if book else stop_exits(closed,now))>=3:
            veto.append("STOP_GUARD")
        if len(last)>=5 and sum(t["net"] for t in last[-5:])<=0:
            veto.append("LOW_PROFIT")
        if book:
            veto += [r for r in self.book_room(book) if r!="STOP_GUARD"]
        b_open,b_nav = (book["own"],book["nav"]) if book else (positions,nav)
        room = open_risk_room(b_open,b_nav)
        if room is not None and room<min_risk_room(b_nav):
            veto.append("OPEN_RISK_CAP")                # every open stop together already uses (nearly) the whole cap
        return veto

    def report(self):
        now = datetime.now(IST)
        on = books.active(now)
        configured = bool(books.settings().get("enabled") and books.since())
        with self.tx() as db:
            positions,trades,cash,nav = self.account(db,now)
            # Each book as it stands (before the start: a preview of how it will open).
            states = {n:self.book_state(db,n,now,positions,trades) for n in books.ORDER} if configured else {}
            book_equity = [dict(r) for r in db.execute("SELECT * FROM book_equity ORDER BY day,book")] if configured else []
            book_marks = [dict(r) for r in db.execute("SELECT at,book,nav,cash,exposure,margin,realised,positions FROM book_marks "
                                                      "WHERE id>(SELECT coalesce(max(id),0)-6000 FROM book_marks) ORDER BY at,id")] if configured else []
            positions = [directions.normalise_position(p) for p in positions]
            trades = [directions.normalise_trade(t) for t in trades]
            fills = [directions.normalise_fill(f) for f in self.rows(db,"fills")]
            history = [dict(r) for r in db.execute("SELECT * FROM equity ORDER BY day")]
            funnel = dict(db.execute("SELECT kind,count(*) FROM events GROUP BY kind").fetchall())
            marks = [dict(r) for r in db.execute("SELECT at,nav,cash,exposure,margin,realised,positions,source FROM nav_marks ORDER BY at,id")]
            running = bool(db.execute("SELECT running FROM controls").fetchone()[0])
            reasons = Counter()
            for r in db.execute("SELECT detail FROM events WHERE kind='RiskDecision'"):
                reasons.update(json.loads(r[0])["vetoes"])
        by = {}
        for field in ("symbol","reason","tier"):
            groups = defaultdict(float)
            for t in trades:
                groups[t[field]] += t["net"]
            by[field] = dict(groups)
        groups = defaultdict(float)
        for t in trades:
            groups[t["direction"]] += t["net"]
        by["direction"] = dict(groups)
        by_direction = {}
        for d in (LONG,SHORT):
            own = [t for t in trades if t["direction"]==d]
            by_direction[d] = {"closed":len(own),"open":sum(p["direction"]==d for p in positions),
                               "wins":sum(t["net"]>0 for t in own),"gross":sum(t["gross"] for t in own),
                               "fees":sum(t["charges"] for t in own),"net":sum(t["net"] for t in own)}
        wins = [t["net"] for t in trades if t["net"]>0]
        losses = [-t["net"] for t in trades if t["net"]<=0]
        breakeven = None
        if wins and losses and sum(losses):
            w,l = sum(wins)/len(wins),sum(losses)/len(losses)
            breakeven = l/(w+l)
        from . import paper_report
        now_ts = now.timestamp()
        views = [paper_report.position_view(p,now_ts,running) for p in positions]
        start = books.since() if configured else None
        base = books.total_capital() if on else CONFIG["risk"]["initial_nav"]
        counted = [t for t in trades if books.counts(t,start)] if on else trades
        if on:                                     # drawdowns of the books' period only, from their fresh capital
            first = start.date().isoformat()
            drawdown = paper_report.drawdowns([h for h in history if h["day"]>=first],
                                              [m for m in marks if m["at"]>=start.timestamp()],counted,start=base)
        else:
            drawdown = paper_report.drawdowns(history,marks,trades)
        legacy = [t for t in trades if not books.counts(t,start)] if configured else []
        book_views = {n:self.book_view(states[n],views,book_equity,book_marks) for n in states}
        return {"nav":nav,"cash":cash,"net":nav-base,"realised":sum(t["net"] for t in counted),"start_capital":base,
                "books":({"active":on,"since":start.isoformat(),"order":list(books.ORDER),"total_capital":books.total_capital(),
                          **book_views} if configured else None),
                "legacy":({"trades":len(legacy),"net":sum(t["net"] for t in legacy),"gross":sum(t.get("gross") or 0 for t in legacy),
                           "charges":sum(t.get("charges") or 0 for t in legacy),"wins":sum(t["net"]>0 for t in legacy),
                           "from":min((t.get("opened") or "" for t in legacy),default=None),
                           "to":max((t.get("closed") or "" for t in legacy),default=None),
                           "capital":CONFIG["risk"]["initial_nav"]} if legacy else None),
                "margin_used":sum(p["margin"] for p in positions),"exposure":sum(p["exposure"] for p in positions),
                "positions":views,"trades":[paper_report.trade_view(t) for t in trades],"fills":fills,
                "charges":sum(f["charges"]["total"] for f in fills),
                "tax_years":annual_tax(trades),"by":by,"funnel":funnel,"vetoes":dict(reasons),"break_even":breakeven,
                "equity":history,"win_rate":len(wins)/len(trades) if trades else None,"by_direction":by_direction,
                "drawdown":drawdown,"nav_marks":marks[-2000:],"monitoring":running,
                "unrealised_after_entry_fees":sum(v["unrealised"] for v in views),
                "estimated_exit_charges":sum(v["estimated_exit_charges"] or 0 for v in views),
                "pending":[v["symbol"] for v in views if v.get("status") not in (None,"OPEN")],
                # If every open stop filled at its stressed price at once (a scenario, not a maximum).
                "open_stressed_risk":sum(v["stressed_loss"] for v in views),
                "open_stressed_risk_pct":sum(v["stressed_loss"] for v in views)/nav if nav else None,
                "open_risk_cap":brackets.settings().get("open_risk_cap"),"loss_limit":CONFIG["risk"]["loss_limit"]}

    def book_view(self, st, views, book_equity, book_marks):
        """One book for the P&L page: value, P&L, cash, margin, shares held, leverage in use, room left, limits and
        whether it is taking new entries, with its own daily value rows and marks."""
        name,lim = st["name"],st["limits"]
        own = [v for v in views if books.book_of(v)==name]
        done = [directions.normalise_trade(t) for t in st["done"]]
        wins = [t for t in done if t["net"]>0]
        capital = float(lim["capital"])
        most = (5.0 if lim.get("leverage") else 1.0)      # Zerodha's MIS leverage is at most 5x
        paid = directions.charges_paid(st["done"],st["own"],st["day"])   # the Intraday panel's P&L before charges
        return {"name":name,"label":lim.get("label") or name.title(),"product":books.PRODUCTS[name],"capital":capital,
                "nav":st["nav"],"cash":st["cash"],"net":st["nav"]-capital,"realised":sum(t["net"] for t in done),
                "unrealised":sum(v.get("unrealised") or 0 for v in own),"opening":st["opening"],"today":st["nav"]-st["opening"],
                "peak":st["peak"],"drawdown":(st["peak"]-st["nav"])/st["peak"] if st["peak"] else 0.0,
                "exposure":st["exposure"],"margin":st["margin"],"leverage_used":st["exposure"]/st["nav"] if st["nav"] else None,
                "room_value":max(0.0,min(float(lim["max_exposure"])*st["nav"]-st["exposure"],st["cash"]*most)),
                "open":len(own),"positions":own,"closed":len(done),"wins":len(wins),
                "win_rate":len(wins)/len(done) if done else None,
                "gross":sum(t.get("gross") if t.get("gross") is not None else t["net"]+(t.get("charges") or 0) for t in done),
                "charges":sum(t.get("charges") or 0 for t in done),"entries_today":st["entries_today"],
                "gross_unrealised":sum(v.get("gross_unrealised") or 0 for v in own),
                "charges_paid":paid["total"],"charges_today":paid["today"],
                "net_before_charges":st["nav"]-capital+paid["total"],"today_before_charges":st["nav"]-st["opening"]+paid["today"],
                "stop_exits":st["stop_exits"],"stop_guard":st.get("stop_guard",True),"open_stressed_risk":sum(v.get("stressed_loss") or 0 for v in own),
                "room":self.book_room(st),"paused":st["paused"],
                "limits":{k:lim.get(k) for k in ("capital","leverage","risk_fraction","position_cap","max_exposure","open_cap",
                                                 "sector_cap","daily_cap","loss_limit","drawdown_limit","peak_from")},
                "equity":[r for r in book_equity if r["book"]==name],
                "marks":[m for m in book_marks if m["book"]==name][-1500:]}

    def cohorts(self, filters=None):
        from . import paper_report
        with self.tx() as db:
            trades = self.rows(db,"closed")
        return paper_report.cohorts(trades,filters)

    def export(self, kind):
        """CSV of closed trades (with their order / fill / position / proposal ids) or of every candidate."""
        from . import paper_report
        with self.tx() as db:
            if kind=="trades":
                rows = [paper_report.trade_view(t) for t in self.rows(db,"closed")]
                return paper_report.to_csv(rows,paper_report.TRADE_COLUMNS)
            if kind=="candidates":
                return paper_report.to_csv(paper_report.candidates(paper_report.load_events(db)),paper_report.CANDIDATE_COLUMNS)
        raise ValueError("Export trades or candidates")


def revalue_at_close(ledger, now, daily):
    """Value each open position at its newest closed daily candle, when that close came after the position's last mark:
    NSE's close, which for CAS stocks the closing auction sets after their continuous market stops at 15:15 (30 Nov
    2026: ICICIBANK last marked 1,636.4 at 15:14, closed at 1,685.1). `daily(symbol)` gives closed daily candles keyed
    09:15 IST of their session date. Returns the symbols revalued; one whose candles cannot be read is skipped."""
    with ledger.tx() as db:
        held = ledger.rows(db,"positions")
    done = []
    for p in held:
        try:
            bars = daily(p["symbol"])
        except Exception:
            continue
        if not bars:
            continue
        bar = bars[-1]
        at = datetime.fromtimestamp(bar["t"],IST).replace(hour=15,minute=35,second=0,microsecond=0)
        if at<=now and ledger.revalue(p["symbol"],bar["c"],at):
            done.append(p["symbol"])
    return done
