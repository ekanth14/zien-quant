"""Single-writer transactions for the paper fleet and its durable halt latch.

The Rust core (rust/src/ledger.rs) does the work, one transaction a call. The `python_...` methods are the reference it is
tested against, and take over when it is not available: it changes nothing unless it answers.
"""
from collections import Counter, defaultdict
from contextlib import contextmanager
from datetime import datetime, timedelta
import json
import math
import os
import sqlite3
from . import orderbook, risk_gate, rustcore
from .market import CONFIG, IST, RUNTIME, annual_tax, charges_inr, session

USUAL = (.70,1.45)                                           # a price change outside these is a split or bonus, not a move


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
            """)
            db.execute("INSERT OR IGNORE INTO controls VALUES(1,'PAPER',0,0,'',?)",(CONFIG["risk"]["initial_nav"],))

    @contextmanager
    def tx(self, keep=True):
        db = sqlite3.connect(self.path,timeout=8,isolation_level=None)
        db.row_factory = sqlite3.Row
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.commit() if keep else db.rollback()
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    @staticmethod
    def event(db, now, kind, symbol="", detail=None):
        db.execute("INSERT INTO events(stamp,kind,symbol,detail) VALUES(?,?,?,?)",
                   (now.isoformat(),kind,symbol,json.dumps(detail or {})))

    def _core(self, op, python, now=None, **fields):
        """Rust's answer to one operation, or `python()`. A refusal is a ValueError in both."""
        if now is not None:
            fields.update(at=now.isoformat(),fees=CONFIG["fees"])
        reply = rustcore.run("ledger",lambda: None,repeatable=now is None,op=op,path=os.path.abspath(self.path),
                             risk=CONFIG["risk"],tax=CONFIG["tax"],**fields)
        if reply is None:
            return python()
        if "refused" in reply:
            raise ValueError(reply["refused"])
        return reply["value"]

    def controls(self):
        return self._core("controls",self.python_controls)

    def positions(self):
        return self._core("positions",self.python_positions)

    def report(self):
        report = self._core("report",self.python_report)
        report["tax_years"] = {int(year):tax for year,tax in report["tax_years"].items()}      # JSON made the years text
        return report

    def control(self, action, now, *, mode="PAPER", expected_generation=None):
        python = lambda: self.python_control(action,now,mode=mode,expected_generation=expected_generation)
        return self._core("control",python,now,action=action,mode=mode,generation=expected_generation)

    def quote(self, symbol, bar, now, *, lower, upper, bids=None):
        """Only the fleet supplies current, validated provider bars. Stop first on ambiguous OHLC. With `bids`, the levels of a
        current order book, a sale gets what they pay, and an empty list means that nobody is buying."""
        python = lambda: self.python_quote(symbol,bar,now,lower=lower,upper=upper,bids=bids)
        return self._core("quote",python,now,symbol=symbol,bar=bar,lower=lower,upper=upper,bids=bids)

    def close_now(self, symbol, price, now, reason="manual_close", actor="", bids=None):
        """Operator close at a current broker bid (worker only), or into `bids`. Needs an open NSE session. Returns the price."""
        python = lambda: self.python_close_now(symbol,price,now,reason,actor,bids)
        return self._core("close",python,now,symbol=symbol,price=price,reason=reason,actor=actor,bids=bids)

    def modify(self, symbol, stop, target, now, actor=""):
        """Move an open paper position's stop / target: requires stop < last mark < target."""
        python = lambda: self.python_modify(symbol,stop,target,now,actor)
        return self._core("modify",python,now,symbol=symbol,stop=stop,target=target,actor=actor)

    def revalue(self, closes, at):
        """Values the delivery positions at NSE's closes of the session that ended at `at` ({stock: price}), all in one step. Nothing is
        sold. The answer names the positions that had no newer price."""
        return self._core("revalue",lambda: self.python_revalue(closes,at),at,closes=closes)

    def entry(self, proposal, decision, market, now):
        """APPROVED, DUPLICATE or the vetoes. When Rust approves an order, the OCaml gate tests its size against the limits
        before anything is written, and can add a veto."""
        python = lambda: {"result":self.python_entry(proposal,decision,market,now)}
        order = dict(proposal=proposal,decision=decision,market=market)
        answer = self._core("propose",python,now,**order)
        if "order" in answer:                              # approved, but not written yet
            second = risk_gate.check_orders([answer["order"]],CONFIG["risk"])[0]
            answer = self._core("entry",python,now,**order,second=second)
        return answer["result"]

    AGREED = {"verdict":"APPROVE","conviction":10}

    def refusal(self, proposal, market, now):
        """What refuses this order even if the AI agrees, or "". Nothing is written."""
        order = dict(proposal=proposal,decision=self.AGREED,market=market)
        result = self._core("check",lambda: {"result":self.python_entry(**order,now=now,keep=False)},now,**order)["result"]
        return "" if result=="APPROVED" else result

    def python_controls(self):
        with self.tx() as db:
            return dict(db.execute("SELECT * FROM controls").fetchone())

    def python_control(self, action, now, *, mode="PAPER", expected_generation=None):
        with self.tx() as db:
            current = dict(db.execute("SELECT * FROM controls").fetchone())
            if action == "halt":
                db.execute("UPDATE controls SET halted=1,running=0,reason='Operator halt'")
            elif action == "release":
                if not current["halted"]:
                    return                                 # no halt to release: running bots go on, and a start isn't broken off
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
                db.execute("UPDATE controls SET running=0")
            else:
                raise ValueError("Unknown control")
            self.event(db,now,action.upper(),detail={"mode":mode})

    @staticmethod
    def rows(db,table):
        return [json.loads(r[0]) for r in db.execute("SELECT data FROM "+table)]

    def python_positions(self):
        with self.tx() as db:
            return self.rows(db,"positions")

    def account(self,db):
        positions = self.rows(db,"positions")
        closed = self.rows(db,"closed")
        realised = sum(t["net"] for t in closed)
        cash = CONFIG["risk"]["initial_nav"]+realised-sum(p["qty"]*p["entry"]+p["buy_fee"] for p in positions)
        nav = cash+sum(p["qty"]*p["mark"] for p in positions)
        return positions,closed,cash,nav

    def python_quote(self, symbol, bar, now, *, lower, upper, bids=None):
        with self.tx() as db:
            controls = dict(db.execute("SELECT * FROM controls").fetchone())
            if controls["halted"] or controls["mode"] != "PAPER" or not controls["running"] or session(now)["status"] != "Open":
                return
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                return
            p = json.loads(rec[0])
            if bar["t"] <= p["last_bar"]:
                return
            p.update(mark=bar["c"],last_bar=bar["t"])
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            if not lower < bar["c"] < upper:
                self.breakers(db,now)
                return
            if p.get("due"):                               # its stop was touched on the first day, when it was kept
                price,reason = bar["c"],p["due"]
            elif bar["o"] <= p["stop"]:
                price,reason = bar["o"],"gap_stop"
            elif bar["o"] >= p["target"]:
                price,reason = bar["o"],"gap_target"
            elif bar["l"] <= p["stop"]:
                price,reason = p["stop"],"stop"
            elif bar["h"] >= p["target"]:
                price,reason = p["target"],"target"
            elif p["product"] == "MIS" and session(now)["square_off"]:
                price,reason = bar["c"],"square_off"
            elif now >= datetime.fromisoformat(p["expires"]):
                price,reason = bar["c"],"time"
            else:
                self.breakers(db,now)
                return
            if CONFIG["risk"]["hold_first_day"] and p["product"]=="CNC" and p["opened"][:10]==now.date().isoformat():
                if reason in ("stop","gap_stop"):
                    p["due"] = "stop"
                    db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
                self.breakers(db,now)
                return
            if bids is not None:
                price = orderbook.sale(bids,p["qty"])
                if price is None:                          # still held: the next quote tries again
                    self.breakers(db,now)
                    return
            self._exit(db,now,symbol,p,price,reason)

    def _exit(self, db, now, symbol, p, price, reason):
        prior = db.execute("SELECT 1 FROM fills WHERE json_extract(data,'$.symbol')=? AND json_extract(data,'$.day')=? AND json_extract(data,'$.side')='SELL' AND json_extract(data,'$.product')='CNC'",(symbol,now.date().isoformat())).fetchone()
        fees = charges_inr(p["product"],"SELL",price,p["qty"],dp_due=not prior)
        self.fill(db,now,symbol,"SELL",p["product"],price,p["qty"],fees)
        trade = {**p,"exit":price,"closed":now.isoformat(),"reason":reason,"charges":p["buy_fee"]+fees["total"]}
        trade["net"] = (price-p["entry"])*p["qty"]-trade["charges"]
        db.execute("INSERT INTO closed(data) VALUES(?)",(json.dumps(trade),))
        db.execute("DELETE FROM positions WHERE symbol=?",(symbol,))
        self.event(db,now,"PositionClosed",symbol,{"reason":reason})
        self.breakers(db,now)

    def python_close_now(self, symbol, price, now, reason="manual_close", actor="", bids=None):
        if not (price > 0) or session(now)["status"] != "Open":
            raise ValueError("Closing needs an open NSE session and a current price")
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                raise ValueError(f"No open paper position in {symbol}")
            p = json.loads(rec[0])
            if bids is not None:
                price = orderbook.sale(bids,p["qty"])
                if price is None:
                    raise ValueError(f"Nobody is buying {symbol} right now")
            self.event(db,now,"ManualClose",symbol,{"actor":actor,"price":price})
            self._exit(db,now,symbol,p,price,reason)
            return price

    def python_modify(self, symbol, stop, target, now, actor=""):
        with self.tx() as db:
            rec = db.execute("SELECT data FROM positions WHERE symbol=?",(symbol,)).fetchone()
            if not rec:
                raise ValueError(f"No open paper position in {symbol}")
            p = json.loads(rec[0])
            if not 0 < stop < p["mark"] < target:
                raise ValueError(f"Need stop < last price ({p['mark']:.2f}) < target")
            p.update(stop=float(stop),target=float(target))
            db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),symbol))
            self.event(db,now,"ManualModify",symbol,{"actor":actor,"stop":stop,"target":target})
            return p

    def python_revalue(self, closes, at):
        done = []
        with self.tx() as db:
            for p in self.rows(db,"positions"):
                price = closes.get(p["symbol"])
                if not price or p["product"]!="CNC" or p["last_bar"]>=at.timestamp() or not USUAL[0]<=price/p["mark"]<=USUAL[1]:
                    continue
                self.event(db,at,"Revalued",p["symbol"],{"from":p["mark"],"to":price})
                p.update(mark=price,last_bar=at.timestamp())
                db.execute("UPDATE positions SET data=? WHERE symbol=?",(json.dumps(p),p["symbol"]))
                done.append(p["symbol"])
            if done:
                self.breakers(db,at)
        return done

    def breakers(self,db,now):
        positions,closed,cash,nav = self.account(db)
        peak = max(nav,db.execute("SELECT peak FROM controls").fetchone()[0])
        db.execute("UPDATE controls SET peak=?",(peak,))
        day = now.date().isoformat()
        previous = db.execute("SELECT last FROM equity WHERE day<? ORDER BY day DESC LIMIT 1",(day,)).fetchone()
        opening = previous[0] if previous else CONFIG["risk"]["initial_nav"]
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

    def fill(self,db,now,symbol,side,product,price,qty,fees):
        record = dict(symbol=symbol,side=side,product=product,price=price,qty=qty,charges=fees,
                      time=now.isoformat(),day=now.date().isoformat(),mode="PAPER")
        db.execute("INSERT INTO fills(data) VALUES(?)",(json.dumps(record),))
        self.event(db,now,"Fill",symbol,record)

    def python_entry(self, proposal, decision, market, now, keep=True):
        symbol = proposal["symbol"]
        with self.tx(keep) as db:
            key = f"{symbol}:{proposal['bar_time']}"
            if not db.execute("INSERT OR IGNORE INTO seen VALUES(?)",(key,)).rowcount:
                return "DUPLICATE"
            self.event(db,now,"DebateResult",symbol,decision)
            ctrl = db.execute("SELECT * FROM controls").fetchone()
            positions,closed,cash,nav = self.account(db)
            product = proposal["product"]
            price,stop,target = (proposal[k] for k in ("entry","stop","target"))
            limits = CONFIG["risk"]
            veto = []
            def check(ok,reason):
                if not ok:
                    veto.append(reason)
            check(ctrl["running"] and not ctrl["halted"] and ctrl["mode"]=="PAPER","INACTIVE")
            check(not self.breakers(db,now),"LOSS_BREAKER")
            state = session(now)
            check(state["status"]=="Open" and (product!="MIS" or state["mis_entry"]),"SESSION")
            check(market.get("fresh") and not market.get("exclusions") and market.get("halted") is False,"MARKET_CONTROLS")
            check(0 < market.get("lower",0) <= stop < price < target <= market.get("upper",0),"BAND_OR_BRACKET")
            check(price > 0 and price-stop >= price*limits["stop_floor"]-1e-9,"STOP_FLOOR")
            check(decision.get("verdict")=="APPROVE" and decision.get("conviction",0)>=6,"DEBATE")
            check(not decision.get("meta_veto"),"META_LABEL_SKIP")
            check(not any(p["symbol"]==symbol for p in positions),"ALREADY_LONG")
            check(len(positions)<limits["open_cap"],"OPEN_CAP")
            sector = market.get("sector")
            check(sector not in (None,"","General") and sum(p["sector"]==sector for p in positions)<limits["sector_cap"],"SECTOR_CAP")
            check(not positions or market.get("max_correlation") is not None and market["max_correlation"]<.85,"CORRELATION")
            entries = db.execute("SELECT count(*) FROM fills WHERE json_extract(data,'$.day')=? AND json_extract(data,'$.side')='BUY'",(now.date().isoformat(),)).fetchone()[0]
            check(entries<limits["daily_cap"],"DAILY_CAP")
            last = [t for t in closed if t["symbol"]==symbol]
            check(not last or last[-1]["net"]>=0 or now-datetime.fromisoformat(last[-1]["closed"])>timedelta(hours=1),"LOSS_COOLDOWN")
            # Only what was bought today: the stop of an older position says nothing about today's market.
            stopped = [t for t in closed if t["reason"] in ("stop","gap_stop") and t["opened"][:10]==now.date().isoformat()]
            check(sum(now-datetime.fromisoformat(t["closed"])<timedelta(hours=4) for t in stopped)<3,"STOP_GUARD")
            check(len(last)<5 or sum(t["net"] for t in last[-5:])>0,"LOW_PROFIT")
            qty = 0
            def sized(price):
                cap = min(nav*limits["risk_fraction"]/(price-stop),nav*limits["position_cap"]/price,
                          market["adv"]*limits["participation"]/price,cash/price)
                if proposal.get("manual_inr"):             # an operator's amount can only shrink the risk-capped size
                    cap = min(cap,proposal["manual_inr"]/price)
                shares = math.floor(max(0,cap)*min(1,max(0,market["multiplier"])))
                while shares and shares*price+charges_inr(product,"BUY",price,shares)["total"]>cash:
                    shares -= 1
                return shares
            if not veto:
                qty,asks = sized(price),market.get("asks")
                if qty and asks is not None:               # pay what the shown shares cost, not the best price for all
                    shown,average = orderbook.walk(asks,qty,price*(1+orderbook.SLIP))
                    check(shown>0,"ORDER_BOOK")
                    qty = min(shown,sized(average)) if shown else 0
                    price = orderbook.walk(asks,qty)[1] if qty else price
                check(qty>0 or veto,"MARGIN")
                if qty:
                    fees = charges_inr(product,"BUY",price,qty)
                    roundtrip = fees["total"]+charges_inr(product,"SELL",target,qty)["total"]
                    check((target-price)*qty >= 3*roundtrip,"TARGET_BELOW_COSTS")
            self.event(db,now,"RiskDecision",symbol,{"vetoes":veto,"qty":qty if not veto else 0})
            if veto:
                return ",".join(veto)
            self.event(db,now,"OrderRequest",symbol,{"mode":"PAPER","qty":qty})
            self.fill(db,now,symbol,"BUY",product,price,qty,fees)
            p = {**proposal,"entry":price,"opened":now.isoformat(),"qty":qty,"sector":sector,"buy_fee":fees["total"],
                 "mark":price,"last_bar":int(now.timestamp()),"meta":decision.get("meta",{}),
                 "expires":proposal["expires"]}
            db.execute("INSERT INTO positions VALUES(?,?)",(symbol,json.dumps(p)))
            return "APPROVED"

    def python_report(self):
        with self.tx() as db:
            positions,trades,cash,nav = self.account(db)
            fills = self.rows(db,"fills")
            history = [dict(r) for r in db.execute("SELECT * FROM equity ORDER BY day")]
            funnel = dict(db.execute("SELECT kind,count(*) FROM events GROUP BY kind").fetchall())
            reasons = Counter()
            for r in db.execute("SELECT detail FROM events WHERE kind='RiskDecision'"):
                reasons.update(json.loads(r[0])["vetoes"])
        by = {}
        for field in ("symbol","reason","tier"):
            groups = defaultdict(float)
            for t in trades:
                groups[t[field]] += t["net"]
            by[field] = dict(groups)
        wins = [t["net"] for t in trades if t["net"]>0]
        losses = [-t["net"] for t in trades if t["net"]<=0]
        breakeven = None
        if wins and losses and sum(losses):
            w,l = sum(wins)/len(wins),sum(losses)/len(losses)
            breakeven = l/(w+l)
        return {"nav":nav,"cash":cash,"net":nav-CONFIG["risk"]["initial_nav"],"realised":sum(t["net"] for t in trades),
                "positions":positions,"trades":trades,"fills":fills,"charges":sum(f["charges"]["total"] for f in fills),
                "tax_years":annual_tax(trades),"by":by,"funnel":funnel,"vetoes":dict(reasons),"break_even":breakeven,
                "equity":history,"win_rate":len(wins)/len(trades) if trades else None}
