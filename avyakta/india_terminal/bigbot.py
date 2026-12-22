"""The Big Player Paper Bot (owner, 22 Dec 2026): an independent, paper-only simulator that follows the radar's BIG
alerts. It answers one question with evidence: after a fresh BIG UP or BIG DOWN, does following it with a 1 % target do
better with a 0.3 % or a 0.6 % stop once realistic costs are paid, and how does the opposite side compare?

PAPER ONLY. This module has no network code and imports no broker, fleet, ledger, execution or live-trading module
(tests/test_bigbot.py checks that). It reads two things: the one-way copy of alerts and quotes that the radar's feed writes
(bigbot_tap.py), and the site's own exchange-control files. It writes one thing: its own database, bigbot.db. The radar never
reads it, the paper fleet never reads it, and nothing here can reach a real or another paper portfolio.

It is OFF until the owner starts a paper session on the Flow page. A session is one NSE trading day. The web server then
runs this module as a separate process (`python -m india_terminal bigbot`); with no session, no process runs.

One portfolio per rule runs on the same alerts and the same quotes, each with its own opening balance and its own
limits: the rule the owner chose (primary), the other baseline settings as shadows, and the research rules. No portfolio
ever uses another one's rupees, so the original four stay measurable whatever is tried beside them.

How a trade is simulated (all arithmetic: bigbot_rules.py)
  alert    the radar's own BIG decision, copied at detection. It must have been recorded 0-60 s after its bar closed,
           while the session was accepting entries.
  entry    the first valid quote strictly later than the alert and at most 45 s after it: buy at the ask or sell at the
           bid, level by level through the visible book, plus the stated slippage, to the worse tick. The fill is stamped
           with the time the bot acted, never with the alert's.
  stop     when a trade made after the entry is at or beyond the stop, the bot exits at the other side of that same fresh
           quote with slippage. The price can already be past the stop: the difference is shown, not hidden.
  target   a resting limit order. It fills at the target when the other side of the book reaches it, or when a trade goes
           beyond it. A trade exactly at the target is a touch, not a fill.
  time     60 minutes after the entry quote (research rules may say: at the square-off), or the session's square-off if
           that is earlier: a market exit. The levels are tested first.
  no price no fill. The exit stays pending and visible; after the market has closed it is UNRESOLVED until the owner types
           a price, and no new session can start before that.
"""
from __future__ import annotations

import hashlib
import json
import os
import sqlite3
import time
from contextlib import closing, contextmanager
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from . import bigbot_rules as R
from . import bigbot_tap as tap
from .market import CONFIG, IST, RUNTIME, charges_inr, session

D = Decimal
MAX_LAG = 10                  # seconds between a quote's arrival and the bot acting on it
SCHEDULE_SLACK = 28           # seconds a snapshot may arrive after its scheduled time (the feed waits at most 25)
TRADE_AGE_ENTRY = 60          # seconds since the stock's last trade: older and a new entry is refused
TRADE_AGE_EXIT = 120          # the same for a simulated exit: older and the stock is treated as halted
MIN_ACTIVE = D("0.20")        # share of the radar's stocks that traded in the last minute, below which the market looks halted
LIVE = ("pending", "open", "exiting", "unresolved")
HELD = ("open", "exiting", "unresolved")
DIRECTIONS = {"both": "LONG and SHORT", "long": "LONG only", "short": "SHORT only"}
# Everything except the opening balance and the rule has a suggested starting value. Those two the owner must give.
SUGGESTED = {"risk_pct": "0.25", "max_alloc_pct": "20", "max_positions": 5, "max_exposure_pct": "100", "daily_loss_pct": "2",
             "direction": "both", "slippage_bps": "2", "max_spread_bps": None, "depth_share_pct": "25", "cutoff": None,
             "full_hour": True}


SIZE_WORDS = {"risk": "the risk per trade", "allocation": "the most one trade may use", "exposure": "the limit for all trades together",
              "cash": "the free funds", "liquidity": "the quantity visible in the order book"}


class Refused(ValueError):
    """An owner's request that cannot be carried out; the text says why."""


@dataclass(frozen=True)
class Reason:
    code: str
    text: str
    measured: Any = None
    limit: Any = None


# ---------------------------------------------------------------------------------------------- small helpers
def inr(x, places: int = 2) -> str:
    """Rupees with Indian digit groups: ₹12,34,567.80."""
    x = R.dec(x).quantize(D(1).scaleb(-places))
    whole, _, frac = f"{abs(x):f}".partition(".")
    head, tail = whole[:-3], whole[-3:]
    while head:
        head, tail = head[:-2], head[-2:] + "," + tail
    return ("−" if x < 0 else "") + "₹" + tail + ("." + frac if frac else "")


def hm(ts: float, seconds: bool = False) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%H:%M:%S" if seconds else "%H:%M")


def side_name(d: int) -> str:
    return "LONG" if d > 0 else "SHORT"


def installed() -> Dict[str, Any]:
    """The site's own limits. The owner's settings can be tighter, never looser."""
    sc, cal = CONFIG["scanner"], CONFIG["calendar"]
    return {"max_spread_bps": D(str(sc["max_spread"])) * R.BPS, "min_depth": D(str(sc["min_depth"])),
            "min_price": D(str(sc["min_price"])), "min_turnover": D(str(sc["min_turnover"])), "exclude": list(sc.get("exclude") or []),
            "mis_flat": cal["mis_flat"], "mis_cutoff": cal["mis_cutoff"]}


def suggested() -> Dict[str, Any]:
    lim = installed()
    return {**SUGGESTED, "max_spread_bps": format(lim["max_spread_bps"].normalize(), "f"), "cutoff": lim["mis_flat"]}


def fee_version() -> str:
    return "fees-" + hashlib.sha256(json.dumps(CONFIG["fees"], sort_keys=True, default=str).encode()).hexdigest()[:12]


def mis_charges(side: str, price: Decimal, qty: int) -> Dict[str, Decimal]:
    """The site's own intraday charge calculator (config/india.json), as decimals."""
    return {k: D(str(v)) for k, v in charges_inr("MIS", side, price, qty).items()}


# ---------------------------------------------------------------------------------------------- the owner's settings
def _number(raw: dict, key: str, label: str, low: str, high: str) -> str:
    value = raw.get(key)
    try:
        if value is None or isinstance(value, bool) or str(value).strip() == "":
            raise InvalidOperation
        x = R.dec(str(value).replace(",", "").strip())
    except (InvalidOperation, ValueError):
        raise Refused(f"{label}: enter a number") from None
    if not D(low) <= x <= D(high):
        raise Refused(f"{label}: enter a value from {low} to {high}")
    return format(x.normalize(), "f")


def validate(raw: Dict[str, Any]) -> Dict[str, Any]:
    """Checked settings, or Refused with the field that is missing or out of range."""
    if not isinstance(raw, dict):
        raise Refused("Settings are missing")
    unknown = set(raw) - set(SUGGESTED) - {"rule", "opening_balance"}
    if unknown:
        raise Refused("Unknown setting: " + ", ".join(sorted(map(str, unknown))))
    lim = installed()
    if raw.get("rule") not in R.SELECTABLE:
        raise Refused("Choose the main rule yourself: Follow A (0.3 % stop), Follow B (0.6 % stop) or the experimental Fresh run")
    out = {"rule": raw["rule"], "opening_balance": _number(raw, "opening_balance", "Opening balance (₹)", "1000", "100000000"),
           "risk_pct": _number(raw, "risk_pct", "Risk per trade (%)", "0.01", "5"),
           "max_alloc_pct": _number(raw, "max_alloc_pct", "Most in one trade (%)", "1", "100"),
           "max_exposure_pct": _number(raw, "max_exposure_pct", "Most in all trades (%)", "1", "100"),
           "daily_loss_pct": _number(raw, "daily_loss_pct", "Daily loss limit (%)", "0.1", "20"),
           "slippage_bps": _number(raw, "slippage_bps", "Slippage (bp per side)", "0", "50"),
           "max_spread_bps": _number(raw, "max_spread_bps", "Widest spread (bp)", "0.5", format(lim["max_spread_bps"].normalize(), "f")),
           "depth_share_pct": _number(raw, "depth_share_pct", "Share of the visible book (%)", "1", "100"),
           "max_positions": int(D(_number(raw, "max_positions", "Trades open at once", "1", "20")))}
    if D(str(raw["max_positions"])) != out["max_positions"]:
        raise Refused("Trades open at once: enter a whole number")
    if D(out["max_alloc_pct"]) > D(out["max_exposure_pct"]):
        raise Refused("Most in one trade cannot be more than most in all trades")
    if D(out["daily_loss_pct"]) < D(out["risk_pct"]):
        raise Refused("The daily loss limit must be at least the risk of one trade")
    if raw.get("direction") not in DIRECTIONS:
        raise Refused("Choose the permitted direction: both, long or short")
    out["direction"] = raw["direction"]
    try:
        cutoff = datetime.strptime(str(raw.get("cutoff")), "%H:%M").strftime("%H:%M")
    except ValueError:
        raise Refused("Square-off time: enter it as HH:MM") from None
    if not "10:30" <= cutoff <= lim["mis_flat"]:
        raise Refused(f"Square-off time: from 10:30 to {lim['mis_flat']}, the site's own intraday square-off")
    if not isinstance(raw.get("full_hour"), bool):
        raise Refused("Say whether a trade needs its full hour before the square-off")
    return {**out, "cutoff": cutoff, "full_hour": raw["full_hour"]}


def trading_window(now: float, st: Dict[str, Any]) -> Dict[str, Any]:
    """The trading day a session started now belongs to: today while an entry is still possible, else the next NSE
    trading day of the installed calendar."""
    base, cal = datetime.fromtimestamp(now, IST), CONFIG["calendar"]

    def minutes(text: str) -> int:
        return int(text[:2]) * 60 + int(text[3:])
    for offset in range(15):
        noon = (base + timedelta(days=offset)).replace(hour=12, minute=0, second=0, microsecond=0)
        info = session(noon)
        if not info["open"]:
            continue
        midnight = noon.timestamp() - 12 * 3600
        opens, closes = minutes(info["open"]), minutes(info["close"])
        square = min(minutes(st["cutoff"]), minutes(cal["mis_flat"]), closes - (minutes(cal["cas_close"]) - minutes(cal["mis_flat"])))
        last = min(minutes(cal["mis_cutoff"]), square - (R.HOLD // 60 if st["full_hour"] else 5))
        if last < opens + 15 or (offset == 0 and now >= midnight + last * 60):
            continue
        return {"day": info["date"], "opens_at": midnight + opens * 60, "last_entry": midnight + last * 60,
                "square_off": midnight + square * 60, "closes_at": midnight + closes * 60}
    raise Refused("The installed exchange calendar has no trading day in the next two weeks")


# ---------------------------------------------------------------------------------------------- storage
SCHEMA = """
CREATE TABLE IF NOT EXISTS sessions(id TEXT PRIMARY KEY, active INTEGER UNIQUE, day TEXT NOT NULL, status TEXT NOT NULL,
  rule TEXT NOT NULL, settings TEXT NOT NULL, opening TEXT NOT NULL, created_at REAL NOT NULL, enabled_at REAL NOT NULL,
  ended_at REAL, end_reason TEXT, opens_at REAL NOT NULL, last_entry REAL NOT NULL, square_off REAL NOT NULL,
  closes_at REAL NOT NULL, event_seq INTEGER NOT NULL DEFAULT 0, snap_t REAL NOT NULL DEFAULT 0, fees TEXT, engine TEXT);
CREATE TABLE IF NOT EXISTS portfolios(session_id TEXT, experiment TEXT, role TEXT, opening TEXT, frozen_at REAL,
  frozen_reason TEXT, PRIMARY KEY(session_id, experiment));
CREATE TABLE IF NOT EXISTS events(session_id TEXT, event_id TEXT, seq INTEGER, symbol TEXT, direction TEXT, tier TEXT,
  bar_start REAL, bar_end REAL, first_seen REAL, captured_at REAL, read_at REAL, residual_bps REAL, z REAL, rvol REAL, price TEXT,
  source TEXT, model TEXT, clues TEXT, PRIMARY KEY(session_id, event_id));
CREATE TABLE IF NOT EXISTS decisions(session_id TEXT, experiment TEXT, event_id TEXT, symbol TEXT, side INTEGER, decision TEXT,
  code TEXT, reason TEXT, measured TEXT, limit_value TEXT, at REAL, quote TEXT, PRIMARY KEY(session_id, experiment, event_id));
CREATE TABLE IF NOT EXISTS positions(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT NOT NULL, experiment TEXT NOT NULL,
  event_id TEXT NOT NULL, symbol TEXT NOT NULL, side INTEGER NOT NULL, status TEXT NOT NULL, reserved TEXT NOT NULL,
  created_at REAL, first_seen REAL, qty INTEGER, open_qty INTEGER, tick TEXT, entry TEXT, entry_at REAL, entry_quote_t REAL,
  entry_quote_at REAL, entry_quote TEXT, entry_charges TEXT, sizing TEXT, stop TEXT, target TEXT, deadline REAL, risk TEXT,
  exit_request TEXT, exit_request_at REAL, trigger_kind TEXT, trigger_at REAL, trigger_t REAL, trigger_price TEXT,
  trigger_late INTEGER, touched_at REAL, missed_at REAL, waiting TEXT, waiting_why TEXT, exit_price TEXT, exit_at REAL, exit_quote_t REAL,
  exit_charges TEXT, gross TEXT, charges TEXT, net TEXT, mark TEXT, mark_ltp TEXT, mark_at REAL, mark_ok INTEGER,
  UNIQUE(session_id, experiment, event_id));
CREATE UNIQUE INDEX IF NOT EXISTS one_per_symbol ON positions(session_id, experiment, symbol)
  WHERE status IN ('pending','open','exiting','unresolved');
CREATE TABLE IF NOT EXISTS fills(id INTEGER PRIMARY KEY AUTOINCREMENT, position_id INTEGER, leg TEXT, side TEXT, qty INTEGER,
  price TEXT, at REAL, quote_t REAL, kind TEXT, basis TEXT, charges TEXT);
CREATE TABLE IF NOT EXISTS equity(session_id TEXT, experiment TEXT, t REAL, equity TEXT, realised TEXT, unrealised TEXT,
  exposure TEXT, missing INTEGER, PRIMARY KEY(session_id, experiment, t));
CREATE TABLE IF NOT EXISTS journal(id INTEGER PRIMARY KEY AUTOINCREMENT, session_id TEXT, at REAL, kind TEXT, experiment TEXT,
  event_id TEXT, symbol TEXT, text TEXT, data TEXT);
CREATE INDEX IF NOT EXISTS journal_session ON journal(session_id, id);
CREATE TABLE IF NOT EXISTS saved(id INTEGER PRIMARY KEY CHECK(id=1), settings TEXT, at REAL);
"""


def db_path(runtime=None) -> Path:
    return Path(runtime or RUNTIME) / "bigbot.db"


class Store:
    """The bot's own database and the owner's commands. Every change is one BEGIN IMMEDIATE transaction, so two
    processes can never both act on the same alert, rupee or position: the second one finds the first one's work."""

    def __init__(self, path=None, fast: bool = False):
        self.path, self.fast = Path(path or db_path()), fast
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._open()) as db:
            db.executescript(SCHEMA)

    def _open(self) -> sqlite3.Connection:
        db = sqlite3.connect(self.path, timeout=15, isolation_level=None)
        db.row_factory = sqlite3.Row
        if self.fast:                                        # replays on a throw-away file
            db.execute("PRAGMA synchronous=OFF")
        return db

    @contextmanager
    def tx(self):
        db = self._open()
        try:
            db.execute("BEGIN IMMEDIATE")
            yield db
            db.execute("COMMIT")
        except BaseException:
            if db.in_transaction:
                db.execute("ROLLBACK")
            raise
        finally:
            db.close()

    @contextmanager
    def reading(self):
        db = self._open()
        try:
            db.execute("PRAGMA query_only=ON")
            yield db
        finally:
            db.close()

    # ------------------------------------------------------------------ the owner's commands
    def active(self) -> Optional[dict]:
        with self.reading() as db:
            row = db.execute("SELECT * FROM sessions WHERE active=1").fetchone()
        return dict(row) if row else None

    def start(self, raw: Dict[str, Any], now: float) -> str:
        """Start a paper session with checked settings. Refused while another one is open or unresolved."""
        st = validate(raw)
        w = trading_window(now, st)
        with self.tx() as db:
            old = db.execute("SELECT id, status FROM sessions WHERE active=1").fetchone()
            if old:
                raise Refused("The last session still has a position without an exit price: resolve it first" if old["status"] == "unresolved"
                              else "A paper session is already open: end it first")
            n = db.execute("SELECT count(*) FROM sessions WHERE day=?", (w["day"],)).fetchone()[0] + 1
            sid = f"BP-{w['day'].replace('-', '')}-{n}"
            db.execute("INSERT INTO sessions(id, active, day, status, rule, settings, opening, created_at, enabled_at, opens_at, "
                       "last_entry, square_off, closes_at, fees, engine) VALUES(?,1,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (sid, w["day"], "running", st["rule"], json.dumps(st), st["opening_balance"], now, now, w["opens_at"],
                        w["last_entry"], w["square_off"], w["closes_at"], fee_version(), R.ENGINE_VERSION))
            for key in R.STRATEGIES:
                role = "primary" if key == st["rule"] else "research" if key in R.RESEARCH else "shadow"
                db.execute("INSERT INTO portfolios(session_id, experiment, role, opening) VALUES(?,?,?,?)", (sid, key, role, st["opening_balance"]))
            db.execute("INSERT INTO saved VALUES(1,?,?) ON CONFLICT(id) DO UPDATE SET settings=excluded.settings, at=excluded.at",
                       (json.dumps(st), now))
            log(db, sid, now, "session", f"Paper session started for {w['day']}: {R.STRATEGIES[st['rule']].name}, opening balance "
                f"{inr(st['opening_balance'])}, {DIRECTIONS[st['direction']]}, last entry {hm(w['last_entry'])}, square-off "
                f"{hm(w['square_off'])}. The other {len(R.STRATEGIES) - 1} rules run beside it, each with its own balance.")
        return sid

    def _need(self, db, *statuses) -> sqlite3.Row:
        s = db.execute("SELECT * FROM sessions WHERE active=1").fetchone()
        if s is None:
            raise Refused("No paper session is open")
        if statuses and s["status"] not in statuses:
            raise Refused(f"Not possible while the session is {s['status']}")
        return s

    def pause(self, now: float) -> None:
        with self.tx() as db:
            s = self._need(db, "running")
            db.execute("UPDATE sessions SET status='paused' WHERE id=?", (s["id"],))
            log(db, s["id"], now, "session", "Entries paused. Open simulated positions stay monitored.")
            cancel_pending(db, s["id"], now, Reason("paused", "Entries were paused before the entry quote arrived"))

    def resume(self, now: float) -> None:
        with self.tx() as db:
            s = self._need(db, "paused")
            db.execute("UPDATE sessions SET status='running', enabled_at=? WHERE id=?", (now, s["id"]))
            log(db, s["id"], now, "session", "Entries resumed. Alerts recorded during the pause are not traded.")

    def end(self, now: float) -> None:
        """No more entries; every open simulated position is closed at its next valid quote."""
        with self.tx() as db:
            s = self._need(db, "running", "paused")
            db.execute("UPDATE sessions SET status='ending' WHERE id=?", (s["id"],))
            log(db, s["id"], now, "session", "Ending: no new entries; open simulated positions close at their next valid quote.")
            cancel_pending(db, s["id"], now, Reason("ended", "The session was ended before the entry quote arrived"))
            db.execute("UPDATE positions SET exit_request='session end', exit_request_at=? WHERE session_id=? AND status IN "
                       "('open','exiting') AND exit_request IS NULL", (now, s["id"]))
            finish_if_flat(db, s["id"], now, "ended by the owner")

    def close(self, position_id: int, now: float) -> None:
        with self.tx() as db:
            s = self._need(db, "running", "paused", "ending")
            p = db.execute("SELECT p.*, f.role FROM positions p JOIN portfolios f USING(session_id, experiment) WHERE p.id=? AND "
                           "p.session_id=?", (position_id, s["id"])).fetchone()
            if p is None or p["status"] not in ("open", "exiting"):
                raise Refused("That simulated position is not open")
            if p["role"] != "primary":
                raise Refused("Comparison positions follow their own rules and cannot be closed by hand")
            if p["exit_request"] is None:
                db.execute("UPDATE positions SET exit_request='closed by the owner', exit_request_at=? WHERE id=?", (now, p["id"]))
                log(db, s["id"], now, "request", f"{p['symbol']}: you asked to close it. It exits at the next valid quote.", p["experiment"],
                    p["event_id"], p["symbol"])

    def reconcile(self, symbol: str, price: Any, now: float) -> int:
        """Close every UNRESOLVED position of one stock at a price the owner types. Labelled as typed, never as a fill."""
        try:
            px = R.dec(str(price).replace(",", "").strip())
        except (InvalidOperation, ValueError):
            raise Refused("Type the price as a number") from None
        with self.tx() as db:
            s = self._need(db, "unresolved")
            rows = db.execute("SELECT * FROM positions WHERE session_id=? AND symbol=? AND status='unresolved'", (s["id"], symbol)).fetchall()
            if not rows:
                raise Refused("That stock has no unresolved position")
            entry = D(rows[0]["entry"])
            if not entry * D("0.75") <= px <= entry * D("1.25"):
                raise Refused(f"{inr(px)} is more than 25 % away from the entry {inr(entry)}: check the price")
            for p in rows:
                exit_fill(db, s, dict(p), p["open_qty"], px, "reconciled", "price typed by the owner after the market closed", now, None)
            finish_if_flat(db, s["id"], now, "all positions resolved")
        return len(rows)


def log(db, sid, at, kind, text, experiment=None, event_id=None, symbol=None, data=None) -> None:
    db.execute("INSERT INTO journal(session_id, at, kind, experiment, event_id, symbol, text, data) VALUES(?,?,?,?,?,?,?,?)",
               (sid, at, kind, experiment, event_id, symbol, text, json.dumps(data, default=str) if data else None))


def decide(db, sid, experiment, event_id, symbol, side, decision, why: Reason, at, quote=None) -> None:
    """One row per alert and portfolio. WAIT may become LONG, SHORT or SKIP once; a final decision never changes."""
    def text(v):
        return None if v is None else str(v)
    db.execute("INSERT INTO decisions VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(session_id, experiment, event_id) DO UPDATE SET "
               "decision=excluded.decision, code=excluded.code, reason=excluded.reason, measured=excluded.measured, "
               "limit_value=excluded.limit_value, at=excluded.at, quote=excluded.quote WHERE decisions.decision='WAIT'",
               (sid, experiment, event_id, symbol, side, decision, why.code, why.text, text(why.measured), text(why.limit), at,
                json.dumps(quote, default=str) if quote else None))


def cancel_pending(db, sid, now, why: Reason, where: str = "1=1", args: tuple = ()) -> int:
    rows = db.execute(f"SELECT * FROM positions WHERE session_id=? AND status='pending' AND {where}", (sid, *args)).fetchall()
    for p in rows:
        db.execute("DELETE FROM positions WHERE id=? AND status='pending'", (p["id"],))
        no = why
        if why.code == "no_quote" and p["waiting"]:                  # the real reason is what was wrong with the last quote
            code, measured, limit = json.loads(p["waiting_why"])
            no = Reason(code, f"{why.text}. Last look: {p['waiting']}", measured, limit)
        decide(db, sid, p["experiment"], p["event_id"], p["symbol"], p["side"], "SKIP", no, now)
        log(db, sid, now, "skip", f"{p['symbol']}: not traded. {no.text}.", p["experiment"], p["event_id"], p["symbol"])
    return len(rows)


def finish_if_flat(db, sid, now, reason) -> bool:
    if db.execute("SELECT 1 FROM positions WHERE session_id=? AND status IN ('pending','open','exiting','unresolved') LIMIT 1", (sid,)).fetchone():
        return False
    done = db.execute("UPDATE sessions SET status='ended', active=NULL, ended_at=?, end_reason=? WHERE id=? AND active=1", (now, reason, sid)).rowcount
    if done:
        log(db, sid, now, "session", f"Session over: {reason}. No simulated position is open.")
    return bool(done)


def exit_fill(db, s, p: dict, qty: int, price: Decimal, kind: str, basis: str, now: float, quote_t: Optional[float],
              fees: Callable = mis_charges) -> bool:
    """Book one simulated exit for `qty` shares. When nothing is left, the position closes with its gross, itemised
    charges and net. True when it closed."""
    d, entry, side = p["side"], D(p["entry"]), "SELL" if p["side"] > 0 else "BUY"
    cost = fees(side, price, qty)
    db.execute("INSERT INTO fills(position_id, leg, side, qty, price, at, quote_t, kind, basis, charges) VALUES(?,?,?,?,?,?,?,?,?,?)",
               (p["id"], "exit", side, qty, str(price), now, quote_t, kind, basis, json.dumps(cost, default=str)))
    left = p["open_qty"] - qty
    p["open_qty"] = left
    if left:
        db.execute("UPDATE positions SET open_qty=? WHERE id=?", (left, p["id"]))
        log(db, s["id"], now, "exit", f"{p['symbol']}: {qty} of {p['qty']} shares closed at {inr(price)} ({kind}); {left} wait for more "
            "visible quantity.", p["experiment"], p["event_id"], p["symbol"])
        return False
    rows = db.execute("SELECT qty, price, charges FROM fills WHERE position_id=? AND leg='exit'", (p["id"],)).fetchall()
    value = sum(r["qty"] * D(r["price"]) for r in rows)
    gross = d * (value - p["qty"] * entry)
    parts: Dict[str, Decimal] = {}
    for doc in [json.loads(p["entry_charges"]), *(json.loads(r["charges"]) for r in rows)]:
        for k, v in doc.items():
            parts[k] = parts.get(k, D(0)) + D(v)
    out = {k: sum((D(json.loads(r["charges"])[k]) for r in rows), D(0)) for k in parts}
    net = R.paise(gross - parts["total"])
    db.execute("UPDATE positions SET status='closed', open_qty=0, reserved='0', exit_price=?, exit_at=?, exit_quote_t=?, "
               "exit_charges=?, gross=?, charges=?, net=?, waiting=NULL WHERE id=?",
               (str(value / p["qty"]), now, quote_t, json.dumps(out, default=str), str(R.paise(gross)), json.dumps(parts, default=str),
                str(net), p["id"]))
    log(db, s["id"], now, "exit", f"{p['symbol']} {side_name(d)} closed at {inr(value / p['qty'])} ({kind}): gross {inr(gross)}, charges "
        f"{inr(parts['total'])}, net {inr(net)}.", p["experiment"], p["event_id"], p["symbol"])
    return True


# ---------------------------------------------------------------------------------------------- quotes
@dataclass
class Quote:
    """One stock in one snapshot. bids and asks: [(price, quantity)], best first."""
    symbol: str
    received_at: Optional[float]
    ltp: Decimal
    bids: List[Tuple[Decimal, int]]
    asks: List[Tuple[Decimal, int]]
    trade_at: Optional[float] = None
    lower: Optional[Decimal] = None
    upper: Optional[Decimal] = None
    tick: Optional[Decimal] = None
    source: str = "UPSTOX"
    estimated: bool = False          # a replay's stand-in book built from the last price; the live bot refuses it

    @classmethod
    def from_row(cls, r) -> "Quote":
        def side(text, high_first):
            rows = [(R.dec(p), int(q)) for p, q in json.loads(text or "[]") if p and q and int(q) > 0 and R.dec(p) > 0]
            return sorted(rows, key=lambda x: x[0], reverse=high_first)

        def opt(x):
            return R.dec(x) if x is not None else None
        return cls(r["symbol"], r["received_at"], R.dec(r["ltp"]), side(r["bids"], True), side(r["asks"], False), r["trade_at"],
                   opt(r["lower"]), opt(r["upper"]), opt(r["tick"]), r["source"])

    @property
    def spread(self) -> Optional[Decimal]:
        return self.asks[0][0] - self.bids[0][0] if self.bids and self.asks else None

    def spread_bps(self) -> Decimal:
        return R.BPS * self.spread / ((self.asks[0][0] + self.bids[0][0]) / 2)

    def depth(self) -> Decimal:
        """Rupees shown on the thinner side within 0.2 % of the middle, as the site's scanner measures it."""
        mid = (self.asks[0][0] + self.bids[0][0]) / 2
        return min(sum((p * q for p, q in self.bids if p >= mid * D("0.998")), D(0)),
                   sum((p * q for p, q in self.asks if p <= mid * D("1.002")), D(0)))

    def exit_side(self, d: int) -> List[Tuple[Decimal, int]]:
        return self.bids if d > 0 else self.asks

    def note(self) -> dict:
        return {"ltp": self.ltp, "bid": self.bids[0][0] if self.bids else None, "ask": self.asks[0][0] if self.asks else None,
                "received_at": self.received_at, "trade_at": self.trade_at, "source": self.source,
                "spread_bps": round(self.spread_bps(), 2) if self.bids and self.asks else None, "estimated": self.estimated,
                "tick": self.tick, "lower": self.lower, "upper": self.upper}


@dataclass
class Snap:
    """One snapshot of the radar's feed: its scheduled time, arrival, how many stocks answered and how many had just traded."""
    t: float
    received_at: Optional[float]
    got: int
    active: int
    quotes: Dict[str, Quote] = field(default_factory=dict)


class Stream:
    """Read-only view of the recorder's file."""

    def __init__(self, runtime=None):
        self.path = tap.path(runtime)

    def _open(self):
        db = sqlite3.connect(f"file:{self.path}?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def after(self, day: str, seq: int, t: float) -> List[Tuple[str, Any]]:
        """Everything newer than the session's two cursors, in the order the recorder wrote it."""
        if not self.path.exists():
            return []
        start = datetime.fromisoformat(day).replace(tzinfo=IST).timestamp()
        with closing(self._open()) as db:
            items = [(r["captured_at"], 0, "event", dict(r)) for r in
                     db.execute("SELECT * FROM events WHERE day=? AND seq>? ORDER BY seq", (day, seq))]
            for r in db.execute("SELECT * FROM snaps WHERE t>? AND t>=? AND t<? ORDER BY t", (t, start, start + 86400)).fetchall():
                rows = db.execute("SELECT * FROM quotes WHERE t=?", (r["t"],)).fetchall()
                items.append((r["stored_at"], 1, "snap", Snap(r["t"], r["received_at"], r["got"] or 0, r["active"] or 0,
                                                              {q["symbol"]: Quote.from_row(q) for q in rows})))
        return [(kind, item) for _, _, kind, item in sorted(items, key=lambda x: x[:2])]

    def last(self) -> Optional[dict]:
        if not self.path.exists():
            return None
        with closing(self._open()) as db:
            row = db.execute("SELECT * FROM snaps ORDER BY t DESC LIMIT 1").fetchone()
        return dict(row) if row else None


# ---------------------------------------------------------------------------------------------- the site's own controls
def previous_session(day: str) -> Optional[str]:
    noon = datetime.fromisoformat(day + "T12:00").replace(tzinfo=IST)
    for back in range(1, 15):
        info = session(noon - timedelta(days=back))
        if info["open"]:
            return info["date"]
    return None


class LiveChecks:
    """What must hold before a new paper entry, read from files the site already keeps. Missing or old means blocked:
    the bot never assumes a stock or the market is fine."""

    def __init__(self, runtime=None):
        self.runtime, self._files, self._mis = Path(runtime or RUNTIME), {}, (0.0, {}, "missing")

    def _json(self, name: str) -> dict:
        p = self.runtime / "india" / name
        try:
            stamp = p.stat().st_mtime_ns
            if self._files.get(name, (None,))[0] != stamp:
                self._files[name] = (stamp, json.loads(p.read_text(encoding="utf8")))
            return self._files[name][1] or {}
        except (OSError, ValueError):
            return {}

    def halted(self) -> Optional[bool]:
        """The site's master halt (read only). None: could not be read."""
        p = self.runtime / "india_terminal.db"
        try:
            with closing(sqlite3.connect(f"file:{p}?mode=ro", uri=True, timeout=2)) as db:
                row = db.execute("SELECT halted FROM controls WHERE id=1").fetchone()
            return bool(row[0]) if row else None
        except sqlite3.Error:
            return None

    def market(self, now: float) -> Optional[Reason]:
        halted = self.halted()
        if halted is None:
            return Reason("halt_unknown", "The site's master halt could not be read, so new entries are blocked")
        if halted:
            return Reason("master_halt", "The site's master halt is on")
        info = session(datetime.fromtimestamp(now, IST))
        if info["status"] != "Open":
            return Reason("closed", f"The market is not open ({info['status'].lower()})")
        c = self._json("controls.json")
        if c.get("session_date") == info["date"] and c.get("market_halt") is True:
            return Reason("market_halt", "The exchange's market status shows a halt")
        return None

    def lists(self, now: float) -> Optional[Reason]:
        """The two lists every entry needs: NSE's surveillance list of the last session, and the intraday (MIS) list."""
        from . import leverage
        x, want = self._json("exchange.json"), previous_session(datetime.fromtimestamp(now, IST).date().isoformat())
        if x.get("session_date") != want or not x.get("surveillance_available"):
            return Reason("surveillance_unknown", "NSE's surveillance list for this session is missing", x.get("session_date"), want)
        if time.time() - self._mis[0] > 60:
            st = leverage.status()
            self._mis = (time.time(), leverage.table(st), st["status"])
        if not self._mis[1]:
            return Reason("mis_unknown", f"The intraday (MIS) list is {self._mis[2]}, so intraday and short eligibility are unproven")
        return None

    def symbol(self, symbol: str, now: float) -> Optional[Reason]:
        lim = installed()
        if symbol in lim["exclude"]:
            return Reason("excluded", "The stock is on the site's exclusion list")
        missing = self.lists(now)
        if missing:
            return missing
        row = (self._json("exchange.json").get("symbols") or {}).get(symbol) or {}
        if row.get("surveillance") is not False:
            return Reason("surveillance", "NSE has the stock under surveillance" if row.get("surveillance") else "The stock's surveillance status is unknown")
        if row.get("series") not in (None, "EQ"):
            return Reason("series", "The stock is not in NSE's normal EQ series", row.get("series"), "EQ")
        if not row.get("turnover") or D(str(row["turnover"])) < lim["min_turnover"]:
            return Reason("turnover", "Last session's turnover is below the site's limit", row.get("turnover"), lim["min_turnover"])
        if symbol not in self._mis[1]:
            return Reason("mis", "The stock is not on the site's intraday (MIS) list, so it could not be sold short or squared off intraday")
        return None


# ---------------------------------------------------------------------------------------------- the engine
class Engine:
    """Applies alerts and snapshots to a session. Each call is one transaction with a cursor, so replaying the same
    input, a restart in the middle, or a second worker changes nothing."""

    def __init__(self, store: Store, checks, fees: Callable = mis_charges, estimates: bool = False):
        self.store, self.checks, self.fees, self.estimates = store, checks, fees, estimates

    # ------------------------------------------------------------------ alerts
    def on_event(self, sid: str, ev: Dict[str, Any], now: float) -> None:
        with self.store.tx() as db:
            s = db.execute("SELECT * FROM sessions WHERE id=? AND active=1", (sid,)).fetchone()
            if s is None or ev["seq"] <= s["event_seq"]:
                return
            db.execute("UPDATE sessions SET event_seq=? WHERE id=?", (ev["seq"], sid))
            new = db.execute("INSERT OR IGNORE INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                             (sid, ev["event_id"], ev["seq"], ev["symbol"], ev["direction"], ev["tier"], ev["bar_start"], ev["bar_end"],
                              ev["first_seen"], ev["captured_at"], now, ev.get("residual_bps"), ev.get("z"), ev.get("rvol"),
                              str(ev["close"]) if ev.get("close") else None, ev.get("source"), ev.get("model"), ev.get("clues"))).rowcount
            if not new or ev["tier"] != "big":                 # a duplicate, or a WATCH alert: counted, never traded
                return
            st = json.loads(s["settings"])
            why = self._event_problem(s, st, ev, now)
            if why is None or why.code != "before_start":
                log(db, sid, now, "alert", f"BIG {ev['direction']} {ev['symbol']}: {ev['residual_bps']} bp against the market, Z {ev['z']}, "
                    f"volume {ev['rvol']}x, bar closed {hm(ev['bar_end'])}, first seen {hm(ev['first_seen'], True)}.", None, ev["event_id"], ev["symbol"])
            why = why or self.checks.market(now) or self.checks.symbol(ev["symbol"], now)
            clues = json.loads(ev.get("clues") or "{}")
            for f in db.execute("SELECT * FROM portfolios WHERE session_id=? ORDER BY role, experiment", (sid,)).fetchall():
                strat = R.STRATEGIES[f["experiment"]]
                side, no = strat.side(ev["direction"]), why or self._rule_says_no(strat, ev["direction"], clues)
                bad, planned = (no, None) if no else self._room(db, s, st, f, ev, side, strat.fitted(clues.get("atr")))
                if bad:
                    decide(db, sid, f["experiment"], ev["event_id"], ev["symbol"], side, "SKIP", bad, now)
                    if bad.code != "before_start":
                        log(db, sid, now, "skip", f"{ev['symbol']}: not traded. {bad.text}.", f["experiment"], ev["event_id"], ev["symbol"])
                    continue
                db.execute("INSERT INTO positions(session_id, experiment, event_id, symbol, side, status, reserved, created_at, first_seen) "
                           "VALUES(?,?,?,?,?,'pending',?,?,?)", (sid, f["experiment"], ev["event_id"], ev["symbol"], side, str(planned), now, ev["first_seen"]))
                decide(db, sid, f["experiment"], ev["event_id"], ev["symbol"], side, "WAIT",
                       Reason("waiting", f"Waiting for the first valid quote after the alert, at most {R.ENTRY_WINDOW} s"), now)

    def _event_problem(self, s, st, ev, now) -> Optional[Reason]:
        """Why this alert may not be traded at all, whichever setting is asked."""
        seen, late = ev["first_seen"], ev["first_seen"] - ev["bar_end"]
        if ev["captured_at"] < s["created_at"]:
            return Reason("before_start", "Recorded before this session was started")
        if seen > now + 2 or ev["captured_at"] > now + 2:
            return Reason("future", "Its recorded time is in the future: the clocks disagree")
        if datetime.fromtimestamp(ev["bar_start"], IST).date().isoformat() != s["day"]:
            return Reason("other_day", "It belongs to another trading day")
        if not 0 <= late <= R.FIRST_SEEN_MAX:
            return Reason("late_alert", f"The radar recorded it {late:.0f} s after its bar closed", round(late, 1), R.FIRST_SEEN_MAX)
        if ev["captured_at"] - seen > R.FIRST_SEEN_MAX:
            return Reason("tier_unproven", f"It was copied {ev['captured_at'] - seen:.0f} s after it was first seen, so its strength at detection is "
                          "not proven", round(ev["captured_at"] - seen, 1), R.FIRST_SEEN_MAX)
        if s["status"] == "paused" or ev["captured_at"] < s["enabled_at"]:
            return Reason("paused", "Entries were paused when it was recorded")
        if s["status"] != "running":
            return Reason("ended", "The session is ending: no new entries")
        if now - seen > R.ENTRY_WINDOW:
            return Reason("bot_late", f"The bot read it {now - seen:.0f} s after it was first seen", round(now - seen, 1), R.ENTRY_WINDOW)
        if now >= s["last_entry"]:
            return Reason("cutoff", (f"Less than a full hour before the {hm(s['square_off'])} square-off" if st["full_hour"] else "After the last entry time")
                          + f" (last entry {hm(s['last_entry'])})", hm(now), hm(s["last_entry"]))
        if st["direction"] != "both" and st["direction"] != ("long" if ev["direction"] == "UP" else "short"):
            return Reason("direction", f"BIG {ev['direction']} is outside this session's permitted direction ({DIRECTIONS[st['direction']]})")
        return None

    def _rule_says_no(self, strat: R.Strategy, direction: str, clues: Dict[str, Any]) -> Optional[Reason]:
        """A research rule's own conditions. A missing input means no trade: it is never guessed."""
        if strat.only and strat.only != direction:
            return Reason("not_its_side", f"{strat.name} only takes BIG {strat.only} alerts")
        if strat.in_atr and not clues.get("atr"):
            return Reason("clue_missing", "The stock's usual daily range is unknown (the daily candle archive is missing or old)")
        if strat.clue is None:
            return None
        value = strat.clue.value(direction, clues)
        name = strat.clue.name
        if value is None:
            return Reason("clue_missing", "Too few prices inside the alert candle to judge how steadily it moved" if name == "smooth"
                          else "The day's average price at the alert is unknown")
        if strat.clue.passes(value):
            return None
        limit = strat.clue.below if strat.clue.below is not None else strat.clue.at_least
        text = {"vwap_atr": f"The price had already run {value:.2f} of the stock's usual daily range past the day's average price (limit {limit})",
                "move_atr": f"The alert candle moved {value:.2f} of the stock's usual daily range (needs {limit})",
                "smooth": f"The price went back and forth inside the alert candle: its net change is {value:.2f} of all its one-minute changes (needs {limit})"}[name]
        return Reason(name, text, round(value, 3), limit)

    def _funds(self, db, s, f, but: Optional[int] = None) -> Dict[str, Any]:
        """One portfolio's money right now, from its own rows only."""
        realised = committed = exposure = risk = D(0)
        count = 0
        for p in db.execute("SELECT * FROM positions WHERE session_id=? AND experiment=?", (s["id"], f["experiment"])):
            if p["status"] == "closed":
                realised += D(p["net"])
            elif p["id"] != but:
                count += 1
                committed += D(p["reserved"])
                exposure += p["qty"] * D(p["entry"]) if p["entry"] else D(p["reserved"])
                risk += D(p["risk"] or 0)
        opening = D(f["opening"])
        return {"opening": opening, "realised": realised, "committed": committed, "available": opening + realised - committed,
                "exposure": exposure, "count": count, "risk": risk}

    def _caps(self, st, m) -> Dict[str, Decimal]:
        base = m["opening"]
        return {"risk_budget": base * D(st["risk_pct"]) / 100, "max_notional": base * D(st["max_alloc_pct"]) / 100,
                "exposure_room": base * D(st["max_exposure_pct"]) / 100 - m["exposure"], "cash": m["available"]}

    def _room(self, db, s, st, f, ev, side, strat: R.Strategy) -> Tuple[Optional[Reason], Optional[Decimal]]:
        """Can this portfolio take one more trade? Returns the reason it cannot, or the rupees to set aside for it."""
        if f["frozen_at"]:
            return Reason("loss_limit", f"New entries are frozen: {f['frozen_reason']}"), None
        busy = db.execute(f"SELECT side, status FROM positions WHERE session_id=? AND experiment=? AND symbol=? AND status IN {LIVE}",
                          (s["id"], f["experiment"], ev["symbol"])).fetchone()
        if busy:
            return Reason("occupied", f"{ev['symbol']} already has a {side_name(busy['side'])} {'entry waiting' if busy['status'] == 'pending' else 'position open'}: "
                          "no second entry, no reversal", 1, 1), None
        m = self._funds(db, s, f)
        if m["count"] >= st["max_positions"]:
            return Reason("positions", "The limit of trades open at once is reached", m["count"], st["max_positions"]), None
        price = R.dec(ev.get("close") or 0)
        if price <= 0:
            return Reason("no_price", "The alert has no price"), None
        far = [(price, 10 ** 9)]
        plan = R.size(side, far, far, strat, tick=R.fallback_tick(price), spread=D(0), slip_bps=D(st["slippage_bps"]),
                      charges=lambda a, b, c: self.fees(a, b, c)["total"], depth_share=D(1), **self._caps(st, m))
        if plan.qty < 1:
            return self._zero(plan, price, st, m), None
        return None, min(m["available"], R.paise((plan.notional + plan.round_trip) * D("1.01")))     # 1 % for the price moving until the quote

    def _zero(self, plan: R.Size, price: Decimal, st, m) -> Reason:
        caps = self._caps(st, m)
        text = {"risk": ("One share would risk more than the risk per trade allows", caps["risk_budget"]),
                "allocation": ("One share costs more than one trade may use", caps["max_notional"]),
                "exposure": ("The limit for all trades together is used up", caps["exposure_room"]),
                "cash": ("Not enough free funds for one share", caps["cash"]),
                "liquidity": ("Too little visible quantity for even one share", None)}[plan.bound_by]
        return Reason("size_" + plan.bound_by, f"{text[0]} (price {inr(price)}" + (f", limit {inr(text[1])})" if text[1] is not None else ")"),
                      0, None if text[1] is None else R.paise(text[1]))

    # ------------------------------------------------------------------ snapshots
    def on_snapshot(self, sid: str, snap: Snap, now: float) -> None:
        with self.store.tx() as db:
            s = db.execute("SELECT * FROM sessions WHERE id=? AND active=1", (sid,)).fetchone()
            if s is None or snap.t <= s["snap_t"] or s["status"] == "unresolved":
                return
            db.execute("UPDATE sessions SET snap_t=? WHERE id=?", (snap.t, sid))
            st = json.loads(s["settings"])
            live = snap.received_at is not None and -2 <= now - snap.received_at <= MAX_LAG
            held = db.execute("SELECT count(*) FROM positions WHERE session_id=? AND status IN ('open','exiting')", (sid,)).fetchone()[0]
            if s["snap_t"] and snap.t - s["snap_t"] > R.MAX_GAP and s["snap_t"] >= s["opens_at"]:
                log(db, sid, now, "feed", f"No prices from {hm(s['snap_t'], True)} to {hm(snap.t, True)} ({snap.t - s['snap_t']:.0f} s)"
                    + (f": {held} open simulated positions were not watched meanwhile." if held else "."))
            for f in db.execute("SELECT * FROM portfolios WHERE session_id=? ORDER BY role, experiment", (sid,)).fetchall():
                rows = [dict(r) for r in db.execute("SELECT * FROM positions WHERE session_id=? AND experiment=? AND status IN "
                                                    "('pending','open','exiting') ORDER BY first_seen, event_id", (sid, f["experiment"]))]
                for p in rows:                                   # exits first: they free the funds a new entry may need
                    if p["status"] != "pending":
                        self._manage(db, s, p, snap.quotes.get(p["symbol"]), snap, now, live)
                for p in rows:
                    if p["status"] == "pending":
                        self._enter(db, s, st, f, p, snap.quotes.get(p["symbol"]), snap, now, live)
                self._value(db, s, st, f, snap, now)
            if s["status"] == "ending":
                finish_if_flat(db, sid, now, "ended by the owner")
            elif snap.t >= s["square_off"]:
                finish_if_flat(db, sid, now, f"square-off at {hm(s['square_off'])}")

    # .................................................................. entries
    def _quote_problem(self, st, p, q: Optional[Quote], snap: Snap, now: float, live: bool) -> Optional[Reason]:
        """Why this quote cannot carry an entry. All of these can pass, so the next quote inside the 45 s may still do."""
        if q is None:
            return Reason("no_row", "the snapshot had no quote for the stock")
        if q.received_at is None:
            return Reason("no_receipt", "the quote has no arrival time")
        if not live:
            return Reason("late_quote", f"the bot saw the quote {now - q.received_at:.0f} s after it arrived", round(now - q.received_at, 1), MAX_LAG)
        if not -1 <= q.received_at - snap.t <= SCHEDULE_SLACK:
            return Reason("clock", f"the quote arrived {q.received_at - snap.t:.0f} s from its scheduled time", round(q.received_at - snap.t, 1), SCHEDULE_SLACK)
        if q.received_at <= p["first_seen"]:
            return Reason("not_later", "the quote is not later than the alert")
        if q.estimated and not self.estimates:
            return Reason("estimate", "only a last price is available, without a bid and ask")
        if q.trade_at is None:
            return Reason("trade_time", "the quote has no last-trade time, so its freshness is unknown")
        age = q.received_at - q.trade_at
        if age < -2:
            return Reason("clock", f"the last trade is dated {-age:.0f} s after the quote arrived: the clocks disagree", round(age, 1), -2)
        if age > TRADE_AGE_ENTRY:
            return Reason("stale", f"the stock last traded {age:.0f} s earlier", round(age, 1), TRADE_AGE_ENTRY)
        if not q.bids or not q.asks:
            return Reason("one_sided", "the order book has no " + ("buyers" if not q.bids else "sellers"))
        if q.bids[0][0] >= q.asks[0][0]:
            return Reason("crossed", "the best bid is not below the best ask")
        if q.spread_bps() > D(st["max_spread_bps"]):
            return Reason("spread", f"the spread was {q.spread_bps():.1f} bp, over the {st['max_spread_bps']} bp limit", round(q.spread_bps(), 2), st["max_spread_bps"])
        if q.depth() < installed()["min_depth"]:
            return Reason("depth", f"only {inr(q.depth(), 0)} was visible on the thinner side of the book, under {inr(installed()['min_depth'], 0)}",
                          R.paise(q.depth()), installed()["min_depth"])
        if not q.estimated and (q.tick is None or not all(R.on_grid(x, q.tick) for x in (q.bids[0][0], q.asks[0][0]))):
            return Reason("tick", "the quote's prices do not fit its tick size" if q.tick else "the tick size is missing", q.tick)
        if snap.got and D(snap.active) / snap.got < MIN_ACTIVE:
            return Reason("activity", f"only {100 * snap.active / snap.got:.0f} % of the radar's stocks traded in the last minute: the market looks halted",
                          round(100 * snap.active / snap.got, 1), 100 * MIN_ACTIVE)
        return None

    def _enter(self, db, s, st, f, p, q, snap, now, live) -> None:
        sid, exp = s["id"], f["experiment"]

        def skip(why: Reason) -> None:
            cancel_pending(db, sid, now, why, "id=?", (p["id"],))
        if snap.t <= p["first_seen"]:
            return                                               # not strictly later than the alert
        if snap.t > p["first_seen"] + R.ENTRY_WINDOW:
            return skip(Reason("no_quote", f"No valid quote within {R.ENTRY_WINDOW} s of the alert", round(snap.t - p["first_seen"], 1), R.ENTRY_WINDOW))
        if s["status"] != "running":
            return skip(Reason("paused", "Entries were stopped before the entry quote arrived"))
        if f["frozen_at"] or db.execute("SELECT frozen_at FROM portfolios WHERE session_id=? AND experiment=?", (sid, exp)).fetchone()[0]:
            return skip(Reason("loss_limit", "New entries are frozen by the daily loss limit"))
        bad = self._quote_problem(st, p, q, snap, now, live) or self.checks.market(now)
        if bad:
            db.execute("UPDATE positions SET waiting=?, waiting_why=? WHERE id=?", (bad.text, json.dumps([bad.code, bad.measured, bad.limit], default=str), p["id"]))
            return
        if snap.t > s["last_entry"]:
            return skip(Reason("cutoff", f"The entry quote came after the last entry time {hm(s['last_entry'])}", hm(snap.t, True), hm(s["last_entry"])))
        clues = json.loads(db.execute("SELECT clues FROM events WHERE session_id=? AND event_id=?", (sid, p["event_id"])).fetchone()[0] or "{}")
        lim, d, strat = installed(), p["side"], R.STRATEGIES[exp].fitted(clues.get("atr"))
        if q.ltp < lim["min_price"]:
            return skip(Reason("price", f"The price {inr(q.ltp)} is under the site's {inr(lim['min_price'], 0)} minimum", q.ltp, lim["min_price"]))
        tick = q.tick or R.fallback_tick(q.ltp)
        m = self._funds(db, s, f, but=p["id"])
        book_in, book_out = (q.asks, q.bids) if d > 0 else (q.bids, q.asks)
        z = R.size(d, book_in, book_out, strat, tick=tick, spread=q.spread, slip_bps=D(st["slippage_bps"]),
                   charges=lambda a, b, c: self.fees(a, b, c)["total"], depth_share=D(st["depth_share_pct"]) / 100, **self._caps(st, m))
        if z.qty < 1:
            return skip(self._zero(z, q.ltp, st, m))
        marks = [x for x in (z.stop, z.target) if x is not None]
        plan = f"stop {inr(z.stop)}" + (f" and target {inr(z.target)}" if z.target is not None else "")
        if q.lower and q.upper and not (q.lower < min(marks) and max(marks) < q.upper):
            return skip(Reason("band", f"Today's price band {inr(q.lower)} to {inr(q.upper)} leaves no room for the {plan}",
                               " / ".join(map(str, marks)), f"{q.lower} to {q.upper}"))
        first, last = ("BUY", "SELL") if d > 0 else ("SELL", "BUY")
        cost, back = self.fees(first, z.entry, z.qty), self.fees(last, z.entry, z.qty)
        sizing = {"allowed": z.allowed, "bound_by": z.bound_by, "notional": z.notional, "loss_at_stop": R.paise(z.loss_at_stop), "round_trip": z.round_trip,
                  "slippage_bps": st["slippage_bps"], "delay_s": round(now - p["first_seen"], 1), "stop_pct": round(100 * strat.stop, 4)}
        db.execute("UPDATE positions SET status='open', reserved=?, qty=?, open_qty=?, tick=?, entry=?, entry_at=?, entry_quote_t=?, entry_quote_at=?, "
                   "entry_quote=?, entry_charges=?, sizing=?, stop=?, target=?, deadline=?, risk=?, waiting=NULL WHERE id=? AND status='pending'",
                   (str(z.notional + cost["total"] + back["total"]), z.qty, z.qty, str(tick), str(z.entry), now, snap.t, q.received_at,
                    json.dumps(q.note(), default=str), json.dumps(cost, default=str), json.dumps(sizing, default=str), str(z.stop),
                    str(z.target) if z.target is not None else None, snap.t + strat.hold if strat.hold else None, str(R.paise(z.loss_at_stop)), p["id"]))
        db.execute("INSERT INTO fills(position_id, leg, side, qty, price, at, quote_t, kind, basis, charges) VALUES(?,?,?,?,?,?,?,?,?,?)",
                   (p["id"], "entry", first, z.qty, str(z.entry), now, snap.t, "entry",
                    f"{'ask' if d > 0 else 'bid'} side of the book + {st['slippage_bps']} bp, worse tick" + (" (estimated book)" if q.estimated else ""),
                    json.dumps(cost, default=str)))
        text = (f"{'Bought' if d > 0 else 'Sold short'} {z.qty} at {inr(z.entry)} ({'ask' if d > 0 else 'bid'} {inr(book_in[0][0])}), "
                f"{now - p['first_seen']:.0f} s after the alert, with {plan}; size set by {SIZE_WORDS[z.bound_by]}")
        decide(db, sid, exp, p["event_id"], p["symbol"], d, side_name(d), Reason("entered", text), now, q.note())
        log(db, sid, now, "entry", f"{p['symbol']} {side_name(d)}: {text}.", exp, p["event_id"], p["symbol"], sizing)

    # .................................................................. exits
    def _manage(self, db, s, p, q: Optional[Quote], snap: Snap, now: float, live: bool) -> None:
        """One open position against one snapshot: stop, then target, then the clock or a request, then the exit fill."""
        d, sid = p["side"], s["id"]
        stop, target = D(p["stop"]), D(p["target"]) if p["target"] else None

        def note(kind, text):
            log(db, sid, now, kind, f"{p['symbol']}: {text}", p["experiment"], p["event_id"], p["symbol"])

        def fire(kind: str, price) -> None:
            p.update(status="exiting", trigger_kind=kind)
            db.execute("UPDATE positions SET status='exiting', trigger_kind=?, trigger_at=?, trigger_t=?, trigger_price=?, trigger_late=? WHERE id=?",
                       (kind, now, snap.t, str(price) if price is not None else None, int(not live), p["id"]))
            names = {"stop": f"stop {inr(stop)} reached at {inr(price) if price is not None else 'an unknown price'}", "time": "the 60 minutes are over",
                     "square-off": f"square-off time {hm(s['square_off'])}"}
            note("trigger", names.get(kind, kind) + ("." if live else ". Seen late: the exit needs a fresh quote."))
        if p["status"] == "open" and q is not None:
            new_trade = q.trade_at is None or q.trade_at > p["entry_quote_at"]      # a price from before the entry proves nothing
            gain_stop, gain_target = d * (q.ltp - stop), d * (q.ltp - target) if target is not None else None
            if new_trade and gain_stop <= 0:
                fire("stop", q.ltp)
            elif target is None:
                pass
            elif live and self._target(db, s, p, q, target, new_trade and q.trade_at is not None and gain_target > 0, snap, now):
                return
            elif gain_target >= 0 and new_trade:
                if not live and not p["missed_at"]:
                    db.execute("UPDATE positions SET missed_at=? WHERE id=?", (snap.t, p["id"]))
                    note("recovery", f"the target {inr(target)} was passed at {hm(snap.t, True)} while the bot was not watching. No fill is assumed.")
                elif live and gain_target == 0 and not p["touched_at"]:
                    db.execute("UPDATE positions SET touched_at=? WHERE id=?", (snap.t, p["id"]))
                    note("trigger", f"the target {inr(target)} was touched but not filled: no trade beyond it and nobody on the other side at that price.")
        if p["status"] == "open":
            if p["exit_request"]:
                fire(p["exit_request"], q.ltp if q else None)
            elif p["deadline"] and snap.t >= p["deadline"]:
                fire("time", q.ltp if q else None)
            elif snap.t >= s["square_off"]:
                fire("square-off", q.ltp if q else None)
        if p["status"] != "exiting":
            return
        bad = self._exit_problem(p, q, now, live)
        if bad:
            if p["waiting"] != bad:
                note("wait", f"exit still pending: {bad}.")
            db.execute("UPDATE positions SET waiting=? WHERE id=?", (bad, p["id"]))
            return
        side, slip = "SELL" if d > 0 else "BUY", D(json.loads(s["settings"])["slippage_bps"])
        qty, price = R.market_fill(q.exit_side(d), p["open_qty"], side, slip, D(p["tick"]))
        exit_fill(db, s, p, qty, price, p["trigger_kind"], f"{'bid' if d > 0 else 'ask'} side of the book + {slip} bp, worse tick"
                  + (" (estimated book)" if q.estimated else ""), now, snap.t, self.fees)

    def _target(self, db, s, p, q: Quote, target: Decimal, beyond: bool, snap, now) -> bool:
        """The resting limit at the target. A trade beyond it means everything resting there was filled; otherwise only
        the quantity shown at the target or better on the other side can fill it. True when the position closed."""
        d = p["side"]
        side = "SELL" if d > 0 else "BUY"
        qty = p["open_qty"] if beyond else R.walk(q.exit_side(d), p["open_qty"], side, target)[0]
        if not qty or (q.estimated and not self.estimates):
            return False
        if not beyond and self._exit_problem(p, q, now, True):
            return False
        db.execute("UPDATE positions SET trigger_kind='target', trigger_at=?, trigger_t=?, trigger_price=?, trigger_late=0 WHERE id=?",
                   (now, snap.t, str(q.ltp), p["id"]))
        return exit_fill(db, s, p, qty, target, "target", "resting limit at the target: " + ("a trade went beyond it" if beyond else "the other side reached it"),
                         now, snap.t, self.fees)

    def _exit_problem(self, p, q: Optional[Quote], now: float, live: bool) -> Optional[str]:
        if q is None or q.received_at is None:
            return "no quote for the stock"
        if not live:
            return "waiting for a fresh quote"
        if q.estimated and not self.estimates:
            return "only a last price, no bid and ask"
        if not q.exit_side(p["side"]):
            return "nobody on the other side of the order book"
        if q.bids and q.asks and q.bids[0][0] >= q.asks[0][0]:
            return "the best bid is not below the best ask"
        if q.trade_at is not None and q.received_at - q.trade_at > TRADE_AGE_EXIT:
            return f"the stock last traded {q.received_at - q.trade_at:.0f} s ago: it looks halted"
        return None

    # .................................................................. value, loss limit
    def _value(self, db, s, st, f, snap: Snap, now: float) -> None:
        """Mark this portfolio's open positions at the price they could be closed at, store its equity and apply the
        daily loss limit. A missing mark is stored as missing, never as zero."""
        realised = unrealised = exposure = D(0)
        missing = 0
        for p in db.execute("SELECT * FROM positions WHERE session_id=? AND experiment=? AND status IN ('open','exiting','closed')",
                            (s["id"], f["experiment"])).fetchall():
            if p["status"] == "closed":
                realised += D(p["net"])
                continue
            d, q = p["side"], snap.quotes.get(p["symbol"])
            book = q.exit_side(d) if q else []
            mark = book[0][0] if book else None
            if mark is None:
                missing += 1
                db.execute("UPDATE positions SET mark_ok=0 WHERE id=?", (p["id"],))
                mark = D(p["mark"]) if p["mark"] else D(p["entry"])          # for the loss limit only
            else:
                db.execute("UPDATE positions SET mark=?, mark_ltp=?, mark_at=?, mark_ok=1 WHERE id=?", (str(mark), str(q.ltp), q.received_at, p["id"]))
            unrealised += self.open_net(db, p, mark)
            exposure += p["open_qty"] * mark
        opening = D(f["opening"])
        equity = opening + realised + unrealised
        db.execute("INSERT OR REPLACE INTO equity VALUES(?,?,?,?,?,?,?,?)",
                   (s["id"], f["experiment"], snap.t, None if missing else str(R.paise(equity)), str(realised),
                    None if missing else str(R.paise(unrealised)), None if missing else str(R.paise(exposure)), missing))
        cap = opening * D(st["daily_loss_pct"]) / 100
        if equity - opening <= -cap and not f["frozen_at"]:
            text = f"the day's result {inr(equity - opening)} reached the daily loss limit {inr(-cap)}"
            db.execute("UPDATE portfolios SET frozen_at=?, frozen_reason=? WHERE session_id=? AND experiment=?", (now, text, s["id"], f["experiment"]))
            log(db, s["id"], now, "check", f"New entries frozen for the rest of the session: {text}. Open positions stay monitored.", f["experiment"])

    def open_parts(self, db, p, mark: Decimal) -> Tuple[Decimal, Decimal]:
        """What an open position would make if it closed at `mark` now: (price result, charges of both legs)."""
        d, entry = p["side"], D(p["entry"])
        value, cost = R.gross(d, p["open_qty"], entry, mark), D(json.loads(p["entry_charges"])["total"])
        if p["open_qty"] < p["qty"]:
            for r in db.execute("SELECT qty, price, charges FROM fills WHERE position_id=? AND leg='exit'", (p["id"],)):
                value += R.gross(d, r["qty"], entry, D(r["price"]))
                cost += D(json.loads(r["charges"])["total"])
        return value, cost + self.fees("SELL" if d > 0 else "BUY", mark, p["open_qty"])["total"]

    def open_net(self, db, p, mark: Decimal) -> Decimal:
        value, cost = self.open_parts(db, p, mark)
        return value - cost

    # ------------------------------------------------------------------ housekeeping
    def tick(self, now: float) -> None:
        """What must happen even when no snapshot arrives: expire waiting entries, and settle the day after the close."""
        s = self.store.active()
        if s is None or s["status"] == "unresolved":
            return
        with self.store.reading() as db:
            waiting = db.execute("SELECT min(first_seen) FROM positions WHERE session_id=? AND status='pending'", (s["id"],)).fetchone()[0]
        over = now > s["closes_at"] + 60
        if not over and (waiting is None or now <= waiting + R.ENTRY_WINDOW + SCHEDULE_SLACK):
            return
        with self.store.tx() as db:
            if not db.execute("SELECT 1 FROM sessions WHERE id=? AND active=1 AND status<>'unresolved'", (s["id"],)).fetchone():
                return
            why = Reason("no_quote", f"No valid quote within {R.ENTRY_WINDOW} s of the alert", None, R.ENTRY_WINDOW)
            cancel_pending(db, s["id"], now, why, *(("1=1", ()) if over else ("first_seen<?", (now - R.ENTRY_WINDOW - SCHEDULE_SLACK,))))
            if not over or finish_if_flat(db, s["id"], now, "the market closed"):
                return
            left = db.execute("SELECT symbol, experiment, event_id FROM positions WHERE session_id=? AND status IN ('open','exiting')", (s["id"],)).fetchall()
            db.execute("UPDATE positions SET status='unresolved', trigger_kind=coalesce(trigger_kind,'square-off') WHERE session_id=? AND status IN "
                       "('open','exiting')", (s["id"],))
            db.execute("UPDATE sessions SET status='unresolved' WHERE id=?", (s["id"],))
            for p in left:
                log(db, s["id"], now, "error", f"{p['symbol']}: UNRESOLVED. The market closed before a valid exit price arrived. Type the price to settle it; "
                    "no new session can start before that.", p["experiment"], p["event_id"], p["symbol"])


# ---------------------------------------------------------------------------------------------- the worker process
def worker_file(runtime=None) -> Path:
    return Path(runtime or RUNTIME) / "india" / "bigbot.json"


def _beat(doc: dict, runtime=None) -> None:
    p = worker_file(runtime)
    p.parent.mkdir(parents=True, exist_ok=True)
    part = p.with_suffix(f".{os.getpid()}.part")
    part.write_text(json.dumps(doc), encoding="utf8")
    os.replace(part, p)


def supervise(now: float, runtime=None) -> bool:
    """Called by the web server every few seconds: does a session need its worker process now? Also settles a day that
    ended while nothing was running (the Mac asleep, the server down)."""
    if not db_path(runtime).exists():
        return False
    store = Store(db_path(runtime))
    s = store.active()
    if s is None or s["status"] == "unresolved":
        return False
    if now > s["closes_at"] + 60:
        Engine(store, LiveChecks(runtime)).tick(now)
        return False
    return now >= s["opens_at"] - 900


def run_once(store: Store, stream: Stream, engine: Engine, clock: Callable[[], float] = time.time) -> bool:
    """Read what the recorder has written since the last call and act on it. False when no session is open."""
    s = store.active()
    if s is None or s["status"] == "unresolved":
        return False
    for kind, item in stream.after(s["day"], s["event_seq"], s["snap_t"]):
        (engine.on_event if kind == "event" else engine.on_snapshot)(s["id"], item, clock())
    engine.tick(clock())
    return True


def main(runtime=None, clock=time.time, sleep=time.sleep, every: float = 1.0) -> None:
    from .datafeed import single_instance
    lock = single_instance(Path(runtime or RUNTIME) / "bigbot.lock")
    if lock is None:
        print("Another Big Player Paper Bot worker is already running", flush=True)
        return
    store, stream = Store(db_path(runtime)), Stream(runtime)
    engine = Engine(store, LiveChecks(runtime))
    s = store.active()
    doc = {"pid": os.getpid(), "started": clock(), "session": s["id"] if s else None, "error": None}
    print("Avyakta Big Player Paper Bot (paper only)", flush=True)
    if s:
        with store.tx() as db:
            n = dict(db.execute("SELECT status, count(*) FROM positions WHERE session_id=? AND status IN ('pending','open','exiting') GROUP BY status", (s["id"],)).fetchall())
            log(db, s["id"], clock(), "recovery", "The bot's process started" + (": it picked up " + ", ".join(f"{v} {k}" for k, v in n.items()) + "." if n else "."))
    try:
        _work(store, stream, engine, doc, runtime, clock, sleep, every)
    finally:
        lock.close()


def _work(store, stream, engine, doc, runtime, clock, sleep, every) -> None:
    beat = 0.0
    while True:
        try:
            going = run_once(store, stream, engine, clock)
            doc["error"] = None
        except sqlite3.OperationalError as exc:                  # a locked file: try again in a second
            going, doc["error"] = True, f"{type(exc).__name__}: {exc}"
        s = store.active()
        if not going or s is None or clock() > s["closes_at"] + 120:
            _beat({**doc, "pid": None, "stamp": clock(), "stopped": "no paper session is running"}, runtime)
            return
        if clock() - beat >= 5:
            beat = clock()
            _beat({**doc, "stamp": beat}, runtime)
        sleep(every)
