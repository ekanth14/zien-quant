"""What the Flow page and the CSV exports show of the Big Player Paper Bot. Read only: every file is opened read-only and
nothing here can start, stop or change a session. A value that is not known is None, never zero."""
from __future__ import annotations

import csv
import io
import json
import sqlite3
import time
from collections import Counter
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence

from . import bigbot as B
from . import bigbot_research as S
from . import bigbot_rules as R
from . import bigbot_tap as tap
from .market import IST, RUNTIME, session

D = Decimal
FEED_LATE = 95                 # seconds without a snapshot (they come every 30 s) before the feed counts as stopped
MIN_TRADES, MIN_DAYS = 30, 10  # below either one, no reading is given at all
CURVE_POINTS = 110             # the drawn line is 108 pixels wide
AROUND = 60                    # seconds of prices shown before the alert and after the exit in a trade's chart
# The engine's reason codes in a few words, for the count of skipped alerts. The full reason stays with each decision.
WHY = {"depth": "too little in the order book", "spread": "spread too wide", "one_sided": "no buyers or no sellers", "crossed": "faulty order book", "stale": "the stock hardly trades", "no_quote": "no quote in time",
       "no_row": "no quote for the stock", "no_receipt": "quote without a time", "late_quote": "the bot was late", "bot_late": "the bot was late", "clock": "clocks disagree", "not_later": "quote older than the alert",
       "estimate": "no order book", "trade_time": "quote without a time", "tick": "price off the tick size", "activity": "the market looks halted", "vwap_atr": "had already run too far", "move_atr": "candle too small",
       "smooth": "move not steady", "not_its_side": "other direction", "clue_missing": "a clue was missing", "occupied": "already in the stock", "positions": "too many trades open", "loss_limit": "loss limit reached",
       "cutoff": "too late in the day", "late_alert": "the alert came late", "tier_unproven": "strength not proven", "future": "clocks disagree", "other_day": "another day's alert", "paused": "entries paused",
       "ended": "the session was ending", "direction": "direction not permitted", "halt_unknown": "halt state unknown", "master_halt": "master halt", "closed": "market closed", "market_halt": "market halted",
       "surveillance_unknown": "surveillance list missing", "mis_unknown": "intraday list missing", "excluded": "excluded stock", "surveillance": "under NSE surveillance", "series": "not a normal share", "turnover": "too little turnover",
       "mis": "not on the intraday list", "no_price": "alert without a price", "price": "share price too low", "band": "too close to the price band", "size_risk": "one share risks too much", "size_allocation": "one share costs too much",
       "size_exposure": "limit for all trades used up", "size_cash": "not enough free funds", "size_liquidity": "too little in the order book"}
_ALL: Dict[str, Any] = {}      # the table over all sessions, kept until another trade closes
_STUDY: Dict[str, Any] = {}    # the study file, kept until it is written again


def _open(runtime) -> Optional[sqlite3.Connection]:
    p = B.db_path(runtime)
    if not p.exists():
        return None
    db = sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=5)
    db.row_factory = sqlite3.Row
    return db


def _iso(ts: Optional[float]) -> Optional[str]:
    return datetime.fromtimestamp(ts, IST).isoformat(timespec="seconds") if ts else None


def _j(text: Optional[str]) -> Any:
    return json.loads(text) if text else None


# ---------------------------------------------------------------------------------------------- feed, worker, state
def feed(now: float, runtime=None) -> Dict[str, Any]:
    """The recorder's last snapshot and what the radar's feed says about itself."""
    base = Path(runtime or RUNTIME)
    try:
        radar = json.loads((base / "india" / "radarfeed.json").read_text(encoding="utf8"))
    except (OSError, ValueError):
        radar = {}
    try:
        last = B.Stream(runtime).last()
    except sqlite3.Error:
        last = None
    here = {k: radar.get(k) for k in ("last_sample", "last_count", "symbols", "error", "bot_recorder", "stopped", "waiting")}
    return {"source": "Upstox full-market quotes, one snapshot every 30 s, shared with the radar", "recorder_on": tap.enabled(runtime),
            "last_at": last["received_at"] if last else None, "scheduled": last["t"] if last else None,
            "age": round(now - last["received_at"], 1) if last and last["received_at"] else None, "asked": last["asked"] if last else None,
            "got": last["got"] if last else None, "active": last["active"] if last else None, "quotes": last["quotes"] if last else None, "radar": here}


def worker(now: float, runtime=None) -> Dict[str, Any]:
    try:
        doc = json.loads(B.worker_file(runtime).read_text(encoding="utf8"))
    except (OSError, ValueError):
        return {"alive": False, "stamp": None, "error": None}
    return {"alive": bool(doc.get("pid")) and now - (doc.get("stamp") or 0) < 30, "stamp": doc.get("stamp"), "error": doc.get("error"), "stopped": doc.get("stopped")}


def state(s: Optional[dict], now: float, f: dict, w: dict, market: Optional[B.Reason] = None, lists: Optional[B.Reason] = None, waiting_exits: int = 0) -> Dict[str, str]:
    """One word for the badge and one sentence that says what the bot is doing right now. market, lists: the engine's own
    answers to "may anything be bought now" (LiveChecks), so the panel and the engine cannot disagree."""
    if s is None or s["status"] == "ended":
        return {"key": "off", "word": "OFF", "text": "No paper session is open. The bot trades nothing until you start one."}
    day = datetime.fromisoformat(s["day"]).strftime("%a %d %b")
    if s["status"] == "unresolved":
        return {"key": "unresolved", "word": "NEEDS A PRICE", "text": "The market closed before a valid exit price came. Type the price to settle it; no new session can start before that."}
    if s["status"] == "ending":
        return {"key": "ending", "word": "ENDING", "text": "No new entries. Open simulated positions close at their next valid quote."}
    if now < s["opens_at"]:
        if s["status"] == "paused":
            return {"key": "paused", "word": "PAUSED", "text": f"Entries are paused. Resume them to trade on {day}; the market opens at {B.hm(s['opens_at'])}."}
        return {"key": "waiting", "word": "READY", "text": f"Ready for {day}. The market opens at {B.hm(s['opens_at'])}."}
    if now > s["closes_at"]:
        return {"key": "closing", "word": "CLOSED", "text": "The market is closed. The day is being settled."}
    if market and market.code == "closed":
        return {"key": "closed", "word": "MARKET CLOSED", "text": market.text + "."}
    if market:
        return {"key": "halt", "word": "HALT", "text": market.text + ": no new entries. Open positions stay monitored."}
    if not w["alive"]:
        return {"key": "stale", "word": "STARTING", "text": "The bot's process is not running yet; the web server starts it within a few seconds. No trade is made without it."}
    if not f["recorder_on"]:
        return {"key": "stale", "word": "NO DATA", "text": "The recorder is switched off, so no alert or price reaches the bot. Switch it on under Data health."}
    if f["age"] is None or f["age"] > FEED_LATE:
        since = f" since {B.hm(f['last_at'], True)}" if f["last_at"] else ""
        return {"key": "stale", "word": "NO PRICES", "text": f"No prices{since}. No new entries, and exits wait for the next valid quote."}
    if s["status"] == "paused":
        return {"key": "paused", "word": "PAUSED", "text": "Entries are paused. Open simulated positions stay monitored."}
    if waiting_exits:
        return {"key": "exits", "word": "EXIT PENDING", "text": f"{waiting_exits} simulated exit{'s wait' if waiting_exits > 1 else ' waits'} for a valid quote."}
    if now >= s["last_entry"]:
        return {"key": "late", "word": "NO NEW ENTRIES", "text": f"After {B.hm(s['last_entry'])} nothing new is opened. Open positions are watched until {B.hm(s['square_off'])}."}
    if lists:
        return {"key": "blocked", "word": "ENTRIES BLOCKED", "text": lists.text + ". Open positions stay monitored."}
    return {"key": "running", "word": "RUNNING", "text": "Watching for fresh BIG alerts."}


def health(now: float, runtime=None, needed: bool = False) -> List[Dict[str, Any]]:
    """The checks a new paper entry depends on, as they stand now. ok: True, False, or None when it does not matter now.
    needed: a session is open, so the recorder has to be on."""
    checks, f = B.LiveChecks(runtime), feed(now, runtime)
    info = session(datetime.fromtimestamp(now, IST))
    is_open, day = info["status"] == "Open", datetime.fromtimestamp(now, IST).date().isoformat()
    x, want = checks._json("exchange.json"), B.previous_session(day)
    halted = checks.halted()
    from . import leverage
    try:
        mis = leverage.status()
        listed = len(leverage.table(mis))
    except Exception:
        mis, listed = {"status": "missing"}, 0
    note = f["radar"].get("bot_recorder") or {}
    rows = [("Recorder", True if f["recorder_on"] else False if needed else None,
             "on: copies the radar's alerts and prices for the bot" if f["recorder_on"] else "off: the bot gets no data" if needed else "off: starting a paper session switches it on"),
            ("Prices", (f["age"] is not None and f["age"] <= FEED_LATE) if is_open and (needed or f["recorder_on"]) else None,
             "none recorded yet" if f["last_at"] is None else f"last snapshot {B.hm(f['last_at'], True)} on {_iso(f['last_at'])[:10]}: {f['got']} of {f['asked']} stocks answered, {f['active']} had just traded"),
            ("Recorder writes", bool(note["ok"]) if "ok" in note else None, note.get("error") or ("no errors" if "ok" in note else "nothing written yet")),
            ("Master halt", None if halted is None else not halted, "could not be read: entries blocked" if halted is None else "ON: entries blocked" if halted else "off"),
            ("Market", None if not is_open else True, info["status"] + (f" ({info['reason']})" if info.get("reason") else "")),
            ("Surveillance list", x.get("session_date") == want and bool(x.get("surveillance_available")), f"NSE lists of {x.get('session_date') or 'an unknown day'}" + ("" if x.get("session_date") == want else f", needed: {want}")),
            ("Intraday (MIS) list", bool(listed), f"{listed} stocks, {mis.get('status')}"),
            ("Exchange calendar", datetime.fromtimestamp(now, IST).year in B.CONFIG["calendar"]["years"], "covers " + ", ".join(map(str, B.CONFIG["calendar"]["years"])))]
    return [{"name": n, "ok": ok, "text": text} for n, ok, text in rows]


# ---------------------------------------------------------------------------------------------- numbers of one or more sessions
def evidence(bps: Sequence[float], days: Sequence[str]) -> str:
    n, d = len(bps), len(set(days))
    if n < MIN_TRADES or d < MIN_DAYS:
        return f"Not enough yet: {n} trade{'s' if n != 1 else ''} on {d} day{'s' if d != 1 else ''}. No reading before {MIN_TRADES} trades on {MIN_DAYS} days."
    t = S.stats([b / 100 for b in bps], days, 0)["t"]
    if t is None or abs(t) < 2:
        return f"Not proven: the average could be luck (t = {t})."
    return f"{'Above' if t > 0 else 'Below'} zero beyond luck so far (t = {t}). Past results do not promise later ones."


def _sum(values: Iterable[Any]) -> Decimal:
    return sum((D(v) for v in values), D(0))


def _trade(p: sqlite3.Row, ev: Optional[sqlite3.Row], s: sqlite3.Row) -> Dict[str, Any]:
    sizing, quote, charges = _j(p["sizing"]) or {}, _j(p["entry_quote"]) or {}, _j(p["charges"]) or {}
    worth = p["qty"] * D(p["entry"])
    net = D(p["net"])
    slip = D(sizing.get("slippage_bps") or 0) / 10000 * (worth + p["qty"] * D(p["exit_price"]))
    clock = datetime.fromtimestamp(ev["bar_end"], IST) if ev else None
    return {"id": p["id"], "session": s["id"], "day": s["day"], "rule": p["experiment"], "event_id": p["event_id"], "symbol": p["symbol"], "side": p["side"],
            "alert": ev["direction"] if ev else None, "qty": p["qty"], "entry": p["entry"], "exit": str(R.paise(D(p["exit_price"]))), "stop": p["stop"], "target": p["target"],
            "first_seen": p["first_seen"], "entry_at": p["entry_at"], "exit_at": p["exit_at"], "seconds": round(p["exit_at"] - p["entry_at"]), "how": p["trigger_kind"] or "reconciled",
            "trigger_price": p["trigger_price"], "trigger_at": p["trigger_at"], "gross": p["gross"], "charges": charges, "net": p["net"], "net_bps": round(float(net / worth * 10000), 2),
            "net_r": round(float(net / D(sizing["loss_at_stop"])), 3) if sizing.get("loss_at_stop") and D(sizing["loss_at_stop"]) > 0 else None,
            "net_double_cost": str(R.paise(net - D(charges.get("total", 0)) - slip)), "invested": str(R.paise(worth)), "spread_bps": quote.get("spread_bps"), "delay_s": sizing.get("delay_s"),
            "stop_pct": sizing.get("stop_pct"), "bound_by": sizing.get("bound_by"), "slot": clock.hour * 60 + clock.minute if clock else None, "touched": bool(p["touched_at"])}


PARTS = (("LONG", lambda t: t["side"] > 0), ("SHORT", lambda t: t["side"] < 0), ("before 11:00", lambda t: (t["slot"] or 0) < 660),
         ("11:00 to 13:00", lambda t: 660 <= (t["slot"] or 0) < 780), ("after 13:00", lambda t: (t["slot"] or 0) >= 780), ("first alert of the day", lambda t: t["nth"] == 1),
         ("repeated alert", lambda t: t["nth"] > 1))


def results(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """trades of one rule, oldest first."""
    s = R.summary([D(t["net"]) for t in trades])
    if not trades:
        return {"n": 0, "evidence": evidence([], [])}
    bps, days = [t["net_bps"] for t in trades], [t["day"] for t in trades]
    more, rs = S.stats([b / 100 for b in bps], days, 0), [t["net_r"] for t in trades if t["net_r"] is not None]
    seconds = sorted(t["seconds"] for t in trades)
    return {"n": s["n"], "wins": s["wins"], "losses": s["losses"], "win_pct": round(100 * s["wins"] / s["n"], 1), "net": str(R.paise(s["total"])),
            "gross": str(_sum(t["gross"] for t in trades)), "charges": str(_sum(t["charges"]["total"] for t in trades)),
            "average": str(R.paise(s["average"])), "median": str(R.paise(s["median"])), "profit_factor": round(float(s["profit_factor"]), 2) if s["profit_factor"] is not None else None,
            "largest_loss": str(s["largest_loss"]), "drawdown": str(s["drawdown"]), "median_minutes": round(seconds[len(seconds) // 2] / 60, 1), "net_bps": more["net_bps"],
            "net_r": round(sum(rs) / len(rs), 3) if rs else None, "net_double_cost": str(_sum(t["net_double_cost"] for t in trades)), "days": more["days"],
            "stocks": len({t["symbol"] for t in trades}), "without_best_day_bps": more["without_best_day_bps"], "without_best_3_bps": more["without_best_3_bps"],
            "exits": dict(Counter(t["how"] for t in trades)), "time_gain": sum(t["how"] == "time" and D(t["net"]) > 0 for t in trades),
            "time_loss": sum(t["how"] == "time" and D(t["net"]) < 0 for t in trades), "evidence": evidence(bps, days),
            "parts": {name: {"n": len(g), "net": str(_sum(t["net"] for t in g))} for name, pick in PARTS for g in [[t for t in trades if pick(t)]] if g}}


def _split(trades: List[Dict[str, Any]], key: str, keep: int) -> List[Dict[str, Any]]:
    """Result and number of trades of every rule per day or per stock. Only the first `keep`: the newest days, or the stocks
    traded most often. The CSV has them all."""
    names = Counter(t[key] for t in trades)
    first = sorted(names, reverse=True)[:keep] if key == "day" else [n for n, _ in names.most_common(keep)]
    cells: Dict[tuple, List[str]] = {}
    for t in trades:
        cells.setdefault((t[key], t["rule"]), []).append(t["net"])
    return [{"name": n, "rules": {k: {"n": len(cells[n, k]), "net": str(_sum(cells[n, k]))} for k in R.STRATEGIES if (n, k) in cells}} for n in first]


def _words(codes: Dict[str, int]) -> List[List[Any]]:
    """Reason codes and their counts in plain words, the most common first."""
    out: Counter = Counter()
    for code, n in codes.items():
        out[WHY.get(code, code)] += n
    return [list(x) for x in out.most_common()]


def _judged(db, where: str = "1=1", args: tuple = ()) -> Dict[str, Dict[str, Any]]:
    """What became of the BIG alerts, per rule: taken (a simulated trade), skipped and why, still waiting for a quote, and
    trades without an exit price."""
    out = {k: {"taken": 0, "skipped": 0, "waiting": 0, "unresolved": 0, "why": Counter()} for k in R.STRATEGIES}
    for r in db.execute(f"SELECT experiment, decision, code, count(*) AS n FROM decisions WHERE code IS NOT 'before_start' AND {where} GROUP BY 1, 2, 3", args):
        x = out.get(r["experiment"])
        if x is not None:
            x[{"SKIP": "skipped", "WAIT": "waiting"}.get(r["decision"], "taken")] += r["n"]
            if r["decision"] == "SKIP":
                x["why"][r["code"]] += r["n"]
    for r in db.execute(f"SELECT experiment, count(*) AS n FROM positions WHERE status='unresolved' AND {where} GROUP BY 1", args):
        if r["experiment"] in out:
            out[r["experiment"]]["unresolved"] = r["n"]
    return {k: {**x, "why": _words(x["why"])} for k, x in out.items()}


def _closed(db, where: str, args: tuple) -> List[Dict[str, Any]]:
    sessions = {r["id"]: r for r in db.execute("SELECT * FROM sessions")}
    events = {(r["session_id"], r["event_id"]): r for r in db.execute(f"SELECT * FROM events WHERE {where}", args)}
    nth: Dict[tuple, int] = {}
    count: Counter = Counter()
    for key, e in sorted(events.items(), key=lambda kv: kv[1]["seq"]):
        if e["tier"] == "big":
            count[key[0], e["symbol"]] += 1
            nth[key] = count[key[0], e["symbol"]]
    rows = db.execute(f"SELECT * FROM positions WHERE status='closed' AND {where} ORDER BY exit_at, id", args).fetchall()
    return [{**_trade(p, events.get((p["session_id"], p["event_id"])), sessions[p["session_id"]]), "nth": nth.get((p["session_id"], p["event_id"]), 1)} for p in rows]


def compare(trades: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Every rule on its own trades, and the four baseline rules on exactly the alerts that all four of them traded."""
    per = {k: [t for t in trades if t["rule"] == k] for k in R.STRATEGIES}
    ids = [{(t["session"], t["event_id"]) for t in per[k]} for k in R.BASELINE]
    both = set.intersection(*ids) if ids else set()
    return {"rules": {k: results(v) for k, v in per.items()}, "matched_alerts": len(both),
            "matched": {k: results([t for t in per[k] if (t["session"], t["event_id"]) in both]) for k in R.BASELINE}}


def _all_sessions(db, runtime) -> Dict[str, Any]:
    """The comparison over every session. A closed trade never changes, so the trades are read again only after another one
    has closed."""
    key = tuple(db.execute("SELECT count(*), max(exit_at) FROM positions WHERE status='closed'").fetchone())
    name = str(B.db_path(runtime))
    if _ALL.get("name") != name or _ALL.get("key") != key:
        trades = _closed(db, "1=1", ())
        _ALL.update(name=name, key=key, doc={**compare(trades), "by_day": _split(trades, "day", 30), "by_stock": _split(trades, "symbol", 30)})
    return {**_ALL["doc"], "sessions": db.execute("SELECT count(*) FROM sessions").fetchone()[0], "judged": _judged(db)}


def _fall(opening: Decimal, balances: Iterable[Any]) -> Decimal:
    """The deepest fall of the balance below its highest point so far, open positions included."""
    top, worst = opening, D(0)
    for b in balances:
        top = max(top, D(b))
        worst = max(worst, top - D(b))
    return worst


def _accounts(db, s: sqlite3.Row, st: Dict[str, Any], closed: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Each rule's money. Whatever depends on an open position without a usable price is None, never zero."""
    out, engine = [], B.Engine(None, None)
    for f in db.execute("SELECT * FROM portfolios WHERE session_id=?", (s["id"],)):
        m = engine._funds(db, s, f)
        rows = db.execute("SELECT * FROM positions WHERE session_id=? AND experiment=? AND status IN ('open','exiting','unresolved')", (s["id"], f["experiment"])).fetchall()
        known = [engine.open_parts(db, p, D(p["mark"])) for p in rows if p["mark"] and p["mark_ok"]]
        unknown = len(rows) - len(known)
        now = None if unknown else (_sum(g for g, _ in known), _sum(c for _, c in known))
        unrealised = None if now is None else R.paise(now[0] - now[1])
        done = [t for t in closed if t["rule"] == f["experiment"]]
        total = None if now is None else m["realised"] + unrealised
        curve = db.execute("SELECT t, equity FROM equity WHERE session_id=? AND experiment=? AND equity IS NOT NULL ORDER BY t", (s["id"], f["experiment"])).fetchall()
        step = max(1, len(curve) // CURVE_POINTS)
        low = min([D(r["equity"]) for r in curve], default=None)
        out.append({"rule": f["experiment"], "role": f["role"], "opening": f["opening"], "realised": str(R.paise(m["realised"])), "unrealised": None if unrealised is None else str(unrealised),
                    "unmarked": unknown, "equity": None if total is None else str(R.paise(m["opening"] + total)), "available": str(R.paise(m["available"])), "committed": str(R.paise(m["committed"])),
                    "invested": str(R.paise(_sum(p["open_qty"] * D(p["entry"]) for p in rows))), "gross": str(_sum(t["gross"] for t in done)),
                    "open_gross": None if now is None else str(R.paise(now[0])), "open_charges": None if now is None else str(R.paise(now[1])),
                    "total": None if total is None else str(R.paise(total)), "return_pct": None if total is None else round(float(100 * total / m["opening"]), 3), 
                    "fall": str(R.paise(_fall(m["opening"], [r["equity"] for r in curve] + ([] if total is None else [m["opening"] + total])))),
                    "exposure": str(R.paise(m["exposure"])), "risk": str(R.paise(m["risk"])), "waiting": sum(1 for _ in db.execute("SELECT 1 FROM positions WHERE session_id=? AND experiment=? AND status='pending'", (s["id"], f["experiment"]))),
                    "open": len(rows), "closed": len(done), "charges": str(_sum(t["charges"]["total"] for t in done)), "frozen": f["frozen_reason"],
                    "loss_limit": str(R.paise(m["opening"] * D(st["daily_loss_pct"]) / 100)), "lowest": None if low is None else str(low),
                    "curve": [[r["t"], float(r["equity"])] for r in curve[::step]] + ([[curve[-1]["t"], float(curve[-1]["equity"])]] if curve and (len(curve) - 1) % step else [])})
    order = list(R.STRATEGIES)
    return sorted(out, key=lambda a: (a["role"] != "primary", order.index(a["rule"])))


def _positions(db, s: sqlite3.Row, roles: Dict[str, str]) -> List[Dict[str, Any]]:
    out, engine = [], B.Engine(None, None)
    for p in db.execute("SELECT * FROM positions WHERE session_id=? AND status IN ('pending','open','exiting','unresolved') ORDER BY created_at, id", (s["id"],)):
        row = {k: p[k] for k in ("id", "event_id", "symbol", "side", "status", "qty", "open_qty", "entry", "entry_at", "first_seen", "stop", "target", "mark", "mark_ltp", "mark_at",
                                 "risk", "waiting", "trigger_kind", "trigger_at", "exit_request")}
        row.update(rule=p["experiment"], role=roles.get(p["experiment"]), leaves_at=p["deadline"] or s["square_off"], touched=bool(p["touched_at"]),
                   can_close=roles.get(p["experiment"]) == "primary" and p["status"] in ("open", "exiting") and not p["exit_request"])
        if p["entry"]:
            sizing, quote = _j(p["sizing"]) or {}, _j(p["entry_quote"]) or {}
            ok = bool(p["mark"] and p["mark_ok"])
            gross, cost = engine.open_parts(db, p, D(p["mark"])) if ok else (None, None)
            row.update(invested=str(R.paise(p["qty"] * D(p["entry"]))), mark_ok=ok, gross_now=str(R.paise(gross)) if ok else None, net_now=str(R.paise(gross - cost)) if ok else None, stop_pct=sizing.get("stop_pct"),
                       bound_by=sizing.get("bound_by"), delay_s=sizing.get("delay_s"), spread_bps=quote.get("spread_bps"), entry_charges=(_j(p["entry_charges"]) or {}).get("total"))
        out.append(row)
    return out


def _alerts(db, sid: str) -> Dict[str, Any]:
    big, by = [], {}
    for r in db.execute("SELECT * FROM decisions WHERE session_id=?", (sid,)):
        by.setdefault(r["event_id"], {})[r["experiment"]] = {k: r[k] for k in ("decision", "code", "reason", "measured", "limit_value", "at")}
    others = 0
    for e in db.execute("SELECT * FROM events WHERE session_id=? ORDER BY first_seen DESC, seq DESC", (sid,)):
        if e["tier"] != "big":
            others += 1
            continue
        rules = by.get(e["event_id"]) or {}
        if rules and all(d["code"] == "before_start" for d in rules.values()):
            continue                                            # history from before this session: not part of it
        big.append({k: e[k] for k in ("event_id", "symbol", "direction", "bar_start", "bar_end", "first_seen", "captured_at", "residual_bps", "z", "rvol", "price", "source")} | {"rules": rules})
    return {"big": big, "watch": others}


def view(now: Optional[float] = None, runtime=None, session_id: Optional[str] = None, private: bool = True) -> Dict[str, Any]:
    """Everything the panel draws. Without a sign-in only the rules and the bot's state are shown, never money."""
    now = time.time() if now is None else now
    f, w = feed(now, runtime), worker(now, runtime)
    doc: Dict[str, Any] = {"now": now, "paper_only": True, "private": private, "engine": R.ENGINE_VERSION,
                           "rules": [{"key": s.key, "name": s.name, "words": s.words, "research": s.research, "follow": s.follow, "selectable": s.key in R.SELECTABLE,
                                      "stop": str(s.stop), "in_atr": s.in_atr, "target": str(s.target) if s.target is not None else None, "hold": s.hold} for s in R.STRATEGIES.values()]}
    db = _open(runtime)
    active = shown = None
    waiting_exits = 0
    if db is not None:
        with closing(db):
            row = db.execute("SELECT * FROM sessions WHERE active=1").fetchone()
            active = dict(row) if row else None
            if active:
                waiting_exits = db.execute("SELECT count(*) FROM positions WHERE session_id=? AND status='exiting'", (active["id"],)).fetchone()[0]
            if private:
                rows = db.execute("SELECT * FROM sessions ORDER BY created_at DESC, rowid DESC LIMIT 60").fetchall()
                shown = next((r for r in rows if r["id"] == session_id), None) if session_id else (row or (rows[0] if rows else None))
                if session_id and shown is None:
                    raise ValueError("No such paper session")
                nets = {(r[0], r[1]): r[2] for r in db.execute("SELECT session_id, experiment, sum(cast(net AS REAL)) FROM positions WHERE status='closed' GROUP BY 1, 2")}
                doc["sessions"] = [{"id": r["id"], "day": r["day"], "status": r["status"], "rule": r["rule"], "net": round(nets[r["id"], r["rule"]], 2) if (r["id"], r["rule"]) in nets else None} for r in rows]
                saved = db.execute("SELECT settings FROM saved WHERE id=1").fetchone()
                doc["last_settings"] = _j(saved["settings"]) if saved else None
                doc["all_sessions"] = _all_sessions(db, runtime)
                if shown is not None:
                    st, closed = _j(shown["settings"]), _closed(db, "session_id=?", (shown["id"],))
                    roles = dict(db.execute("SELECT experiment, role FROM portfolios WHERE session_id=?", (shown["id"],)).fetchall())
                    alerts = _alerts(db, shown["id"])
                    doc["session"] = {**{k: shown[k] for k in ("id", "day", "status", "rule", "created_at", "ended_at", "end_reason", "opens_at", "last_entry", "square_off", "closes_at", "fees", "engine")},
                                      "active": bool(shown["active"]), "settings": st, "alerts": len(alerts["big"]), "watch": alerts["watch"]}
                    doc.update(accounts=_accounts(db, shown, st, closed), positions=_positions(db, shown, roles), trades=closed[::-1], alerts=alerts["big"],
                               comparison={**compare(closed), "judged": _judged(db, "session_id=?", (shown["id"],))},
                               journal=[{k: r[k] for k in ("id", "at", "kind", "experiment", "symbol", "text")} for r in
                                        db.execute("SELECT * FROM journal WHERE session_id=? ORDER BY id DESC LIMIT 250", (shown["id"],))])
    checks = B.LiveChecks(runtime)
    doc["state"] = state(active, now, f, w, checks.market(now) if active else None, checks.lists(now) if active else None, waiting_exits)
    doc["feed"], doc["worker"] = f, w
    if not private:
        doc["session"] = None
        return json.loads(json.dumps(doc, default=str))
    lim = B.installed()
    doc["installed"] = {k: str(v) if isinstance(v, D) else v for k, v in lim.items()}
    doc["suggested"], doc["past"] = B.suggested(), _past(runtime)
    doc["evidence_needs"] = {"trades": MIN_TRADES, "days": MIN_DAYS}
    try:
        doc["next_window"] = B.trading_window(now, {"cutoff": lim["mis_flat"], "full_hour": True})
    except B.Refused as exc:
        doc["next_window"] = {"error": str(exc)}
    doc["health"] = health(now, runtime, active is not None)
    return json.loads(json.dumps(doc, default=str))


def _study(runtime=None) -> Optional[Dict[str, Any]]:
    p = S.study_file(runtime)
    try:
        key = (str(p), p.stat().st_mtime_ns)
        if _STUDY.get("key") != key:
            _STUDY.update(key=key, doc=json.loads(p.read_text(encoding="utf8")))
        return _STUDY["doc"]
    except (OSError, ValueError):
        return None


def study(runtime=None) -> Dict[str, Any]:
    """The scored past alerts for the panel. The single alerts are only in the CSV."""
    doc = _study(runtime)
    if doc is None:
        return {"ready": False}
    out = {"ready": True, **{k: v for k, v in doc.items() if k != "scored"}}
    if out.get("replay"):
        out["replay"] = {**out["replay"], "rows": [{**r, "why": _words(r.get("skipped") or {})} for r in out["replay"]["rows"]]}
    return out


def _past(runtime=None) -> Dict[str, Dict[str, List[Dict[str, Any]]]]:
    """What each rule made on past alerts, for the start form: on the year of 15-minute bars and on the one-minute candles. Both
    are shown, so that a rule that did well in only one of them does not look better than it is."""
    doc = _study(runtime) or {}
    return {name: {r["rule"]: [{k: p.get(k) for k in ("period", "n", "net_bps")} for p in r["periods"] if p["n"]] for r in (doc.get(key) or {}).get("rows") or []}
            for name, key in (("year", "history"), ("minutes", "minutes"))}


def trade_path(position_id: int, runtime=None) -> Dict[str, Any]:
    """One simulated trade for its chart: the recorded prices around it, and the alert, the fills and the trigger as separate
    marks, each with its own time and price."""
    db = _open(runtime)
    p = ev = None
    fills: List[sqlite3.Row] = []
    if db is not None:
        with closing(db):
            p = db.execute("SELECT * FROM positions WHERE id=? AND entry IS NOT NULL", (position_id,)).fetchone()
            if p is not None:
                ev = db.execute("SELECT * FROM events WHERE session_id=? AND event_id=?", (p["session_id"], p["event_id"])).fetchone()
                fills = db.execute("SELECT * FROM fills WHERE position_id=? ORDER BY id", (position_id,)).fetchall()
    if p is None:
        raise ValueError("No such simulated trade")
    marks = [{"kind": "alert", "at": ev["first_seen"], "price": ev["price"], "text": f"BIG {ev['direction']} alert first seen (price: its bar's close)"}] if ev else []
    marks += [{"kind": "fill", "at": f["at"], "price": f["price"], "text": f"Simulated {'purchase' if f['side'] == 'BUY' else 'sale'} of {f['qty']} shares"} for f in fills]
    if p["trigger_at"] and p["trigger_price"]:
        marks.append({"kind": "trigger", "at": p["trigger_at"], "price": p["trigger_price"], "text": f"Exit trigger: {p['trigger_kind']} (last traded price)"})
    start, end = p["first_seen"] - AROUND, (p["exit_at"] or p["mark_at"] or p["entry_at"]) + AROUND
    points = []
    if tap.path(runtime).exists():
        with closing(B.Stream(runtime)._open()) as rec:
            for r in rec.execute("SELECT * FROM quotes WHERE symbol=? AND t>=? AND t<=? ORDER BY t", (p["symbol"], start, end)):
                q = B.Quote.from_row(r)
                points.append([r["received_at"] or r["t"], float(q.ltp), float(q.bids[0][0]) if q.bids else None, float(q.asks[0][0]) if q.asks else None])
    order = {"alert": 0, "trigger": 1, "fill": 2}
    return {"id": p["id"], "symbol": p["symbol"], "rule": p["experiment"], "side": p["side"], "stop": p["stop"], "target": p["target"], "points": points,
            "marks": sorted(marks, key=lambda m: (m["at"], order[m["kind"]]))}


# ---------------------------------------------------------------------------------------------- CSV
def _csv(head: Sequence[str], rows: Sequence[Sequence[Any]]) -> str:
    out = io.StringIO()
    w = csv.writer(out, lineterminator="\n")
    w.writerow(head)
    for r in rows:
        w.writerow(["" if x is None else "'" + x if isinstance(x, str) and x[:1] in "=+@" else x for x in r])
    return out.getvalue()


def export(kind: str, runtime=None, session_id: Optional[str] = None) -> Dict[str, str]:
    """events: every decision with its reason. trades: every simulated trade. summary: every rule per session. journal.
    study: every scored past alert under every rule."""
    if kind not in ("events", "trades", "summary", "journal", "study"):
        raise ValueError("Choose events, trades, summary, journal or study")
    if kind == "study":
        rows = (_study(runtime) or {}).get("scored") or []
        if not rows:
            raise ValueError("The past alerts have not been scored yet")
        when = ("first_seen", "reference_at", "result_at")
        return _file(kind, _csv(list(rows[0]), [[B.side_name(v) if k == "side" else _iso(v) if k in when else v for k, v in r.items()] for r in rows]))
    db = _open(runtime)
    if db is None:
        raise ValueError("There is no paper session to export yet")
    where, args = ("session_id=?", (session_id,)) if session_id else ("1=1", ())
    with closing(db):
        if session_id and not db.execute("SELECT 1 FROM sessions WHERE id=?", (session_id,)).fetchone():
            raise ValueError("No such paper session")
        if kind == "events":
            rows = db.execute(f"SELECT d.*, e.direction, e.tier, e.bar_end, e.first_seen, e.captured_at, e.residual_bps, e.z, e.rvol, e.price, e.source, e.model, e.clues FROM decisions d "
                              f"JOIN events e USING(session_id, event_id) WHERE d.{where} ORDER BY e.first_seen, e.event_id, d.experiment", args)
            text = _csv(("session", "alert", "symbol", "direction", "strength", "bar_closed", "first_seen", "copied_at", "residual_bps", "z", "relative_volume", "alert_price", "rule", "side", "decision",
                         "reason_code", "reason", "measured", "limit", "decided_at", "bar_source", "scanner", "clues", "entry_quote"),
                        [(r["session_id"], r["event_id"], r["symbol"], r["direction"], r["tier"], _iso(r["bar_end"]), _iso(r["first_seen"]), _iso(r["captured_at"]), r["residual_bps"], r["z"], r["rvol"], r["price"],
                          r["experiment"], B.side_name(r["side"]), r["decision"], r["code"], r["reason"], r["measured"], r["limit_value"], _iso(r["at"]), r["source"], r["model"], r["clues"], r["quote"]) for r in rows])
        elif kind == "trades":
            parts = ("brokerage", "stt", "exchange", "sebi", "stamp", "ipft", "gst", "total")
            text = _csv(("session", "day", "rule", "alert", "symbol", "side", "quantity", "alert_first_seen", "entry_at", "entry", "stop", "target", "trigger_at", "trigger_price", "exit_at", "exit", "how", "gross_rs",
                         *(f"charges_{k}_rs" for k in parts), "net_rs", "net_bps", "net_per_risk", "net_rs_with_costs_doubled", "invested_rs", "entry_spread_bps", "entry_delay_s", "size_set_by", "target_touched_unfilled"),
                        [(t["session"], t["day"], t["rule"], t["event_id"], t["symbol"], B.side_name(t["side"]), t["qty"], _iso(t["first_seen"]), _iso(t["entry_at"]), t["entry"], t["stop"], t["target"], _iso(t["trigger_at"]),
                          t["trigger_price"], _iso(t["exit_at"]), t["exit"], t["how"], t["gross"], *(t["charges"].get(k) for k in parts), t["net"], t["net_bps"], t["net_r"], t["net_double_cost"], t["invested"], t["spread_bps"], t["delay_s"],
                          t["bound_by"], int(t["touched"])) for t in _closed(db, where, args)])
        elif kind == "summary":
            keys = ("n", "wins", "losses", "win_pct", "gross", "charges", "net", "average", "median", "profit_factor", "largest_loss", "drawdown", "median_minutes", "net_bps", "net_r", "net_double_cost", "evidence")
            sessions, rows = db.execute("SELECT * FROM sessions WHERE " + where.replace("session_id", "id") + " ORDER BY created_at", args).fetchall(), []
            for s in sessions:
                per = compare(_closed(db, "session_id=?", (s["id"],)))["rules"]
                roles = dict(db.execute("SELECT experiment, role FROM portfolios WHERE session_id=?", (s["id"],)).fetchall())
                rows += [(s["id"], s["day"], s["status"], k, roles.get(k), s["opening"], *(per[k].get(x) for x in keys), s["settings"], s["fees"], s["engine"]) for k in R.STRATEGIES]
            text = _csv(("session", "day", "status", "rule", "role", "opening_rs", "trades", "wins", "losses", "win_pct", "gross_rs", "charges_rs", "net_rs", "average_rs", "median_rs", "profit_factor", "largest_loss_rs",
                         "drawdown_rs", "median_minutes", "net_bps", "net_per_risk", "net_rs_with_costs_doubled", "evidence", "settings", "fee_version", "engine"), rows)
        else:
            text = _csv(("session", "at", "kind", "rule", "alert", "symbol", "text"), [(r["session_id"], _iso(r["at"]), r["kind"], r["experiment"], r["event_id"], r["symbol"], r["text"])
                                                                                       for r in db.execute(f"SELECT * FROM journal WHERE {where} ORDER BY id", args)])
    return _file(kind, text)


def _file(kind: str, text: str) -> Dict[str, str]:
    return {"kind": kind, "filename": f"avyakta-bigbot-paper-{kind}-{datetime.now(IST):%Y%m%d-%H%M}.csv", "csv": text}
