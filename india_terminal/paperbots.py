"""Independent paper wallets for weekly SIP and grid cycles on broker quotes. Rust (rust/src/wallets.rs) runs them; the
`python_...` functions are the reference and the fallback."""
from datetime import datetime
import json
import math
from .market import CONFIG, IST, charges_inr, session


def schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS bot_wallets (
        id INTEGER PRIMARY KEY REFERENCES robots(id), data TEXT NOT NULL)""")


def create(ledger,symbol,kind,budget,step,now,liquid):
    return ledger._core("create_bot",lambda: python_create(ledger,symbol,kind,budget,step,now,liquid),now,
                        symbol=symbol,kind=kind,budget=budget,step=step,liquid=bool(liquid))


def snapshot(ledger):
    return ledger._core("bots",lambda: python_snapshot(ledger))


def advance(ledger,bot_id,price,stamp,now):
    return ledger._core("advance_bot",lambda: python_advance(ledger,bot_id,price,stamp,now),now,id=bot_id,price=price,stamp=stamp)


def python_create(ledger,symbol,kind,budget,step,now,liquid):
    if kind not in ("SIP","GRID") or not 1000<=budget<=CONFIG["risk"]["initial_nav"] or not .002<=step<=.15:
        raise ValueError("Invalid bot type, capital or grid spacing")
    if kind=="GRID" and not liquid:
        raise ValueError("Grid requires verified liquid daily turnover")
    with ledger.tx() as db:
        if db.execute("SELECT halted FROM controls").fetchone()[0]:
            raise ValueError("Halt engaged")
        schema(db)
        key = db.execute("INSERT INTO robots(symbol,kind,budget,step,created) VALUES(?,?,?,?,?)",
                         (symbol,kind,budget,step,now.isoformat())).lastrowid
        wallet = dict(cash=budget,lots=[],fills=[],mark=None,first=None,week="",day="",last_stamp=0)
        db.execute("INSERT INTO bot_wallets VALUES(?,?)",(key,json.dumps(wallet)))
    return key


def python_snapshot(ledger):
    with ledger.tx() as db:
        schema(db)
        rows = db.execute("SELECT r.*,w.data FROM robots r JOIN bot_wallets w ON w.id=r.id").fetchall()
    result = []
    for row in rows:
        r = dict(row)
        w = json.loads(r.pop("data"))
        shares = sum(l["qty"] for l in w["lots"])
        equity = w["cash"]+shares*(w["mark"] or 0)
        hold = r["budget"]*(w["mark"]/w["first"]-1) if w["first"] else None
        result.append({**r,"invested":sum(l["cost"] for l in w["lots"]),"qty":shares,"equity":equity,
                       "net":equity-r["budget"],"vs_hold":equity-r["budget"]-hold if hold is not None else None,
                       "fills":len(w["fills"]),"last_quote":w["last_stamp"] or None})
    return result


def python_advance(ledger,bot_id,price,stamp,now):
    if not math.isfinite(price) or price<=0 or not 0<=now.timestamp()-stamp<=30 or session(now)["status"]!="Open":
        return
    with ledger.tx() as db:
        control = db.execute("SELECT * FROM controls").fetchone()
        if not control["running"] or control["halted"] or control["mode"]!="PAPER":
            return
        row = db.execute("SELECT r.*,w.data FROM robots r JOIN bot_wallets w ON w.id=r.id WHERE r.id=?",(bot_id,)).fetchone()
        w = json.loads(row["data"])
        if stamp<=w["last_stamp"]:
            return
        today,week = now.date().isoformat(),now.strftime("%G-W%V")
        w.update(mark=price,first=w["first"] or price,last_stamp=stamp)
        grid = row["kind"]=="GRID"
        ref = min((l["price"] for l in w["lots"]),default=price)
        if grid:
            for lot in list(w["lots"]):
                if price<lot["price"]*(1+row["step"]) or lot["day"]==today:
                    continue
                charge = charges_inr("CNC","SELL",price,lot["qty"],dp_due=w["day"]!=today)["total"]
                w["cash"] += price*lot["qty"]-charge
                w["fills"].append([stamp,"SELL",price,lot["qty"],charge])
                w["day"] = today
                w["lots"].remove(lot)
        buy = (not w["lots"] or price<=ref*(1-row["step"])) if grid else w["week"]!=week
        if buy:
            amount = min(w["cash"],row["budget"]/(10 if grid else 12))
            qty = int(amount/price)
            while qty>0:
                fee = charges_inr("CNC","BUY",price,qty)["total"]
                cost = qty*price+fee
                if cost<=amount:
                    w["cash"] -= cost
                    w["lots"].append(dict(price=price,qty=qty,cost=cost,day=today))
                    w["fills"].append([stamp,"BUY",price,qty,fee])
                    w["week"] = week
                    break
                qty -= 1
        db.execute("UPDATE bot_wallets SET data=? WHERE id=?",(json.dumps(w),bot_id))
