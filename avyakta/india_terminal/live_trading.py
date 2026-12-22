"""Real-money mirror of the paper fleet through the FYERS order API.

OFF unless an administrator ARMS it on the Live page (password + the word LIVE + money limits). When armed, every
NEW paper position the fleet opens is copied to your FYERS account, smaller if the real-money limits require it:

  entry   a LIMIT IOC order a hair beyond the paper price (buy: +0.2 %, sell: -0.2 %), so a stale price never chases;
  stop    as soon as the entry fills, a protective SL-M order sits at the exchange at the paper stop, so the
          position is protected even if this Mac, the app or the network goes down;
  exit    when the paper position closes (target, stop, square-off, manual close), the stop is cancelled and the
          real position is closed with a market order (FYERS converts it to a market-protection order).

Kill switches: DISARM (no new entries; open real positions keep being managed), FLATTEN (close everything now),
the paper fleet's HALT and loss breaker (no new entries), a real-money daily loss limit (disarm + flatten), three
order rejections in a row (disarm), and any mismatch between the broker's positions and this mirror (disarm).

SEBI's retail-algo rules apply: orders only from the static IP registered on your FYERS app, a FYERS login with
2FA every trading day, at most 10 orders a second (this sends a few a day). Nothing here stores your password.
"""
from __future__ import annotations

import json
import math
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from .directions import LONG, SHORT, direction_of
from .market import IST, RUNTIME, session

BASE = "https://api-t1.fyers.in/api/v3/"
SETTINGS_FILE = "live_trading.json"
DEFAULTS = {"armed": False, "armed_at": None, "capital_inr": 0.0, "slots": 2, "per_trade_inr": 0.0, "max_trades_day": 4,
            "daily_loss_inr": 0.0, "affordable_picks": 5, "allow_short": False, "allow_cnc": False, "flatten": False,
            "leverage": True, "max_leverage": 5.0}
ENTRY_WINDOW = 120          # seconds: a paper entry older than this is never copied (the moment has passed)
ENTRY_SLIP = 0.002          # limit price this far beyond the paper price
MAX_DRIFT = 0.004           # skip when the live price has already moved this far against the paper entry
TICK = 0.05                 # default rounding step; see step_for(): coarse enough to be valid for every NSE tick size
FILLED, CANCELLED, REJECTED, PENDING, TRANSIT, EXPIRED = 2, 1, 5, 6, 4, 7
FINAL = {FILLED, CANCELLED, REJECTED, EXPIRED}


class BrokerError(Exception):
    """A FYERS call failed. `unacknowledged` means the order may or may not exist: look it up before retrying."""

    def __init__(self, message: str, unacknowledged: bool = False):
        super().__init__(message)
        self.unacknowledged = unacknowledged


# ---------------------------------------------------------------------------------------------- broker client
class FyersOrders:
    """The only code in Avyakta that can send a real order. Credentials come from .env (App ID + the daily token)."""

    def __init__(self, credentials: Callable[[], tuple] = None, opener=None, pace=None):
        if credentials is None:
            from .broker import Fyers
            def credentials():
                Fyers.reload_token()
                import os
                return os.environ.get("FYERS_APP_ID", ""), os.environ.get("FYERS_ACCESS_TOKEN", "")
        if pace is None:
            from .broker import Fyers
            if Fyers.PACE is None:
                from .providers.base import Limiter
                Fyers.PACE = Limiter(1 / 1.1)
            pace = Fyers.PACE.wait
        self.credentials, self.opener, self.pace = credentials, opener or urlopen, pace

    def request(self, method: str, path: str, body: Optional[dict] = None, query: str = "") -> dict:
        app, token = self.credentials()
        if not app or not token:
            raise BrokerError("FYERS is not logged in today")
        data = json.dumps(body).encode() if body is not None else None
        req = Request(BASE + path + (("?" + query) if query else ""), data=data, method=method,
                      headers={"Authorization": f"{app}:{token}", "Content-Type": "application/json",
                               "Accept": "application/json", "User-Agent": "Avyakta/1.0"})
        self.pace()
        try:
            with self.opener(req, timeout=10) as reply:
                status = getattr(reply, "status", 200)
                value = json.loads(reply.read(2_000_000) or b"{}")
        except HTTPError as exc:
            try:
                value = json.loads(exc.read(65536) or b"{}")
            except ValueError:
                value = {}
            message = str(value.get("message") or f"HTTP {exc.code}")[:200]
            raise BrokerError(f"FYERS {exc.code}: {message}", unacknowledged=exc.code >= 500 or exc.code == 429) from None
        except Exception as exc:                                   # timeout / network: the order may have gone through
            raise BrokerError(f"FYERS unreachable ({type(exc).__name__})", unacknowledged=True) from None
        if status == 201:
            raise BrokerError("FYERS accepted the request but did not acknowledge it", unacknowledged=True)
        if value.get("s") != "ok":
            raise BrokerError(str(value.get("message") or "FYERS rejected the request")[:200])
        return value

    def place(self, order: dict) -> str:
        return str(self.request("POST", "orders/sync", order)["id"])

    def cancel(self, order_id: str) -> None:
        self.request("DELETE", "orders/sync", {"id": order_id})

    def order(self, order_id: str) -> Optional[dict]:
        rows = self.request("GET", "orders", query=f"id={order_id}").get("orderBook") or []
        return rows[0] if rows else None

    def orderbook(self) -> List[dict]:
        return self.request("GET", "orders").get("orderBook") or []

    def positions(self) -> List[dict]:
        return self.request("GET", "positions").get("netPositions") or []

    def profile(self) -> dict:
        return self.request("GET", "profile").get("data") or {}

    def margin(self, orders: List[dict]) -> dict:
        """FYERS's own margin for proposed orders (multi-order margin calculator). Places nothing. Returns margin_avail
        (free margin in the account) and margin_total (extra margin these orders need)."""
        return self.request("POST", "multiorder/margin", {"data": orders}).get("data") or {}

    def available_funds(self) -> Optional[float]:
        for row in self.request("GET", "funds").get("fund_limit") or []:
            if str(row.get("title", "")).strip().lower() == "available balance":
                return float(row.get("equityAmount") or 0)
        return None


# ---------------------------------------------------------------------------------------------- settings
def settings(read=None) -> dict:
    if read is None:
        from .service import read
    return {**DEFAULTS, **(read(SETTINGS_FILE, {}) or {})}


def validate_settings(raw: dict) -> dict:
    """Money limits the administrator sets. Raises ValueError with a readable message."""
    def number(key, lo, hi):
        try:
            v = float(raw.get(key))
        except (TypeError, ValueError):
            raise ValueError(f"{key.replace('_', ' ')} must be a number") from None
        if not math.isfinite(v) or not lo <= v <= hi:
            raise ValueError(f"{key.replace('_', ' ')} must be between {lo:,.0f} and {hi:,.0f}")
        return v
    out = {"capital_inr": number("capital_inr", 0, 1e8), "slots": int(number("slots", 1, 10)),
           "per_trade_inr": number("per_trade_inr", 0, 1e8) if raw.get("per_trade_inr") not in (None, "") else 0.0,
           "daily_loss_inr": number("daily_loss_inr", 0, 1e7), "max_trades_day": int(number("max_trades_day", 0, 50)),
           "affordable_picks": int(number("affordable_picks", 0, 10)) if raw.get("affordable_picks") not in (None, "") else 5,
           "allow_short": raw.get("allow_short") is True, "allow_cnc": raw.get("allow_cnc") is True,
           "static_ip": static_ip(raw.get("static_ip")),
           "leverage": raw.get("leverage") is not False,
           "max_leverage": number("max_leverage", 1, 5) if raw.get("max_leverage") not in (None, "") else 5.0}
    if out["per_trade_inr"] > out["capital_inr"]:
        raise ValueError("The per-company cap cannot exceed the total real capital")
    if out["daily_loss_inr"] > out["capital_inr"] > 0:
        raise ValueError("The daily loss limit cannot exceed the capital")
    return out


def static_ip(value) -> str:
    """The static IP registered on the FYERS app (optional; '' when not given)."""
    import ipaddress
    text = str(value or "").strip()
    if not text:
        return ""
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        raise ValueError("The static IP must be four numbers like 203.0.113.x") from None


def can_arm(s: dict) -> Optional[str]:
    if not (s["capital_inr"] > 0 and s.get("slots", 0) >= 1 and s["daily_loss_inr"] > 0 and s["max_trades_day"] > 0):
        return "Set the real capital, companies at a time, daily loss limit and trades per day first"
    return None


def budget(s: dict, active: List[dict], realised_today: float = 0.0) -> dict:
    """How the investment amount is split.

    The money is divided between `slots` companies held at the same time. The next company gets an equal share of
    what is still free: free money / free slots. Whatever a purchase does not use (a share costs ₹180 out of a
    ₹250 share) stays free and rolls to the next company. Today's realised profit or loss is added to or taken
    from the pot, so a loss shrinks the next trades and a profit can be re-used the same day.

    With intraday leverage the share is the company's MARGIN: at 5x a ₹250 share buys up to ₹1,250 of stock, and only
    the margin (value / leverage) counts as money in use.
    """
    def margin(r):
        qty = (r["qty"] - r["exited"]) if r["state"] != "ENTERING" else r["want"]
        try:
            lev = max(1.0, float(r.get("leverage") or 1.0))
        except (TypeError, ValueError):
            lev = 1.0
        return (r["entry_px"] or r["paper_entry"]) * qty / lev
    in_use = sum(margin(r) for r in active)
    pot = max(0.0, s["capital_inr"] + realised_today)
    free = max(0.0, pot - in_use)
    free_slots = max(0, int(s.get("slots") or 1) - len(active))
    next_trade = free / free_slots if free_slots else 0.0
    if s.get("per_trade_inr"):
        next_trade = min(next_trade, s["per_trade_inr"])
    return {"pot": round(pot, 2), "in_use": round(in_use, 2), "free": round(free, 2), "free_slots": free_slots,
            "next_trade": round(next_trade, 2)}


def token_expiry_from_env() -> Optional[int]:
    """Expiry of the FYERS access token in .env, read from its JWT payload, without loading it into this process."""
    import base64
    from .market import ROOT
    try:
        for line in (ROOT / ".env").read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() == "FYERS_ACCESS_TOKEN":
                part = value.strip().strip('"').strip("'").split(".")[1]
                return int(json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))["exp"])
    except (OSError, IndexError, ValueError, KeyError, TypeError):
        return None
    return None


def preflight(client: "FyersOrders", s: dict, public_ip: Callable[[], Optional[str]] = None,
              models: Callable[[], List[str]] = None, leverage_status: Callable[[], dict] = None) -> dict:
    """Read-only checks before real trading. Places no order. Each check: name, ok (True/False/None=unknown), detail."""
    checks = []

    def add(name, ok, detail):
        checks.append({"name": name, "ok": ok, "detail": detail})

    logged_in = False
    try:
        prof = client.profile()
        logged_in = True
        add("FYERS login today", True, f"Connected as {str(prof.get('name') or prof.get('fy_id') or 'your account')[:40]}")
    except BrokerError as exc:
        add("FYERS login today", False, f"NOT CONNECTED: {exc}. Run: ~/ZillersIndia/mac/zillers.sh login")
    if logged_in:
        try:
            n = len(client.orderbook())
            add("FYERS order API", True, f"Order book readable ({n} orders today): the trading side of the API answers")
        except BrokerError as exc:
            add("FYERS order API", False, f"NOT CONNECTED: {exc}. Check that trading is activated on your FYERS API app")
    try:
        funds = client.available_funds()
        need = s["capital_inr"]
        add("Funds in FYERS", None if funds is None else funds >= need,
            "Available balance not reported" if funds is None else f"Available ₹{funds:,.2f}; the bot will use up to ₹{need:,.2f}")
    except BrokerError as exc:
        add("Funds in FYERS", False, str(exc))
    if public_ip:
        try:
            ip = public_ip()
        except Exception:
            ip = None
        registered = s.get("static_ip") or ""
        if not ip:
            add("Static IP", None, "Could not look up this Mac's internet address")
        elif not registered:
            add("Static IP", None, f"This Mac sends from {ip}. Enter the static IP registered on your FYERS API app in MONEY & LIMITS "
                "so this can be checked; FYERS rejects orders from any other address.")
        else:
            add("Static IP", ip == registered, f"This Mac sends from {ip}; FYERS app expects {registered}" +
                ("" if ip == registered else ": orders WILL be rejected until they match"))
    if models:
        try:
            names = models()
            add("Local AI debate (Ollama)", bool(names), ", ".join(names[:3]) if names else
                "No chat model answers on port 11434: every trade is rejected until Ollama runs (ollama serve)")
        except Exception:
            add("Local AI debate (Ollama)", False, "Ollama is not running: every trade is rejected until it runs")
    if leverage_status:
        try:
            st = leverage_status()
            add("Zerodha intraday list", st.get("status") == "ready", f"{len(st.get('eligible', {}))} stocks, status {st.get('status')}")
        except Exception as exc:
            add("Zerodha intraday list", False, type(exc).__name__)
    if logged_in and s.get("leverage", True):
        try:
            m = client.margin([{"symbol": "NSE:SBIN-EQ", "qty": 1, "side": 1, "type": 2, "productType": "INTRADAY",
                                "limitPrice": 0.0, "stopPrice": 0.0, "stopLoss": 0.0, "takeProfit": 0.0}])
            add("FYERS margin check", True, f"Answers: 1 SBIN intraday share needs ₹{float(m['margin_total']):,.2f} of margin "
                f"(free margin ₹{float(m['margin_avail']):,.2f}). Each leveraged real entry is sized to FYERS's own margin.")
        except Exception as exc:
            add("FYERS margin check", None, f"Did not answer ({str(exc)[:80]}): real entries then pay the full price (no leverage)")
    problem = can_arm(s)
    add("Real-money limits", problem is None, problem or (f"₹{s['capital_inr']:,.0f} split across {s['slots']} companies at a time, "
        f"stop after a ₹{s['daily_loss_inr']:,.0f} loss, at most {s['max_trades_day']} trades a day"
        + (f", intraday leverage up to {float(s.get('max_leverage') or 5):g}x" if s.get("leverage", True) else ", no leverage")))
    return {"time": time.time(), "checks": checks, "ok": all(c["ok"] is not False for c in checks)}


# ---------------------------------------------------------------------------------------------- helpers
def step_for(price: float) -> float:
    """A price step that is a multiple of the exchange tick at this price level (NSE ticks are 0.01/0.05 below
    ₹1,000 and coarser above), so an order price rounded to it is always accepted."""
    for limit, step in ((1000, 0.05), (5000, 0.10), (10000, 0.50), (20000, 1.0)):
        if price < limit:
            return step
    return 5.0


def tick(price: float, mode: str = "near") -> float:
    step = step_for(price)
    steps = price / step
    steps = math.ceil(steps - 1e-9) if mode == "up" else math.floor(steps + 1e-9) if mode == "down" else round(steps)
    return round(steps * step, 2)


def fyers_symbol(symbol: str) -> str:
    return symbol if symbol.startswith("NSE:") else f"NSE:{symbol}-EQ"


def fyers_product(product: str) -> str:
    return "CNC" if product == "CNC" else "INTRADAY"


def side_code(direction: str, leg: str) -> int:
    buy = (direction == LONG) == (leg == "ENTRY")
    return 1 if buy else -1


# ---------------------------------------------------------------------------------------------- the mirror
class LiveMirror:
    def __init__(self, ledger, client: FyersOrders = None, clock=lambda: datetime.now(IST), path: Path = None,
                 read=None, write=None, quote: Callable[[str], Optional[dict]] = None, token_ok: Callable[[], bool] = None,
                 levels: Callable[[], Dict[str, float]] = None):
        if read is None or write is None:
            from . import service
            read, write = read or service.read, write or service.write
        self.ledger, self.clock, self.read, self.write = ledger, clock, read, write
        self.client = client or FyersOrders()
        self.quote = quote                                           # symbol -> {"bid","ask"} (live depth) or None
        if token_ok is None:
            def token_ok():
                from .broker import Fyers
                exp = Fyers.token_expiry()
                return bool(exp and exp > time.time() + 60)
        self.token_ok = token_ok
        if levels is None:
            def levels():
                from . import leverage
                return leverage.table()
        self.levels = levels                                         # symbol -> Zerodha's MIS leverage
        self.recent: Dict[str, float] = {}
        self.path = Path(path or RUNTIME / "india" / "live.db")
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.last_reconcile = 0.0
        with closing(sqlite3.connect(self.path, timeout=30)) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS live_positions(key TEXT PRIMARY KEY, symbol TEXT, direction TEXT, product TEXT,
              paper_qty INTEGER, want INTEGER DEFAULT 0, qty INTEGER DEFAULT 0, exited INTEGER DEFAULT 0,
              exit_value REAL DEFAULT 0, lookups INTEGER DEFAULT 0, paper_entry REAL, stop REAL,
              entry_px REAL, exit_px REAL, state TEXT, entry_tag TEXT, entry_order TEXT, stop_order TEXT, exit_order TEXT,
              exit_tag TEXT, opened TEXT, closed TEXT, day TEXT, reason TEXT, attempts INTEGER DEFAULT 0, note TEXT);
            CREATE TABLE IF NOT EXISTS live_events(id INTEGER PRIMARY KEY, time TEXT, kind TEXT, symbol TEXT, detail TEXT);
            """)
            if "leverage" not in {row[1] for row in db.execute("PRAGMA table_info(live_positions)")}:
                db.execute("ALTER TABLE live_positions ADD COLUMN leverage REAL DEFAULT 1")
                db.commit()

    # ------------------------------------------------------------------ storage
    def db(self):
        con = sqlite3.connect(self.path, timeout=30, isolation_level=None)
        con.row_factory = sqlite3.Row
        return closing_tx(con)

    def event(self, kind: str, symbol: str = "", quiet: float = 0, **detail):
        if quiet:                                                   # the same notice at most once per `quiet` seconds
            sig = kind + symbol + json.dumps(detail, default=str)
            if time.monotonic() - self.recent.get(sig, -1e9) < quiet:
                return
            self.recent[sig] = time.monotonic()
        with self.db() as db:
            db.execute("INSERT INTO live_events(time,kind,symbol,detail) VALUES(?,?,?,?)",
                       (self.clock().isoformat(), kind, symbol, json.dumps(detail, default=str)))

    def rows(self, where: str = "1", args=()) -> List[dict]:
        with self.db() as db:
            return [dict(r) for r in db.execute(f"SELECT * FROM live_positions WHERE {where} ORDER BY opened", args)]

    def update(self, key: str, **values):
        cols = ",".join(f"{k}=?" for k in values)
        with self.db() as db:
            db.execute(f"UPDATE live_positions SET {cols} WHERE key=?", (*values.values(), key))

    def settings(self) -> dict:
        return settings(self.read)

    def disarm(self, reason: str, flatten: bool = False):
        s = self.read(SETTINGS_FILE, {}) or {}
        if s.get("armed") or (flatten and not s.get("flatten")):
            self.write(SETTINGS_FILE, {**s, "armed": False, "flatten": bool(flatten or s.get("flatten")),
                                       "disarmed_at": time.time(), "disarm_reason": reason})
        self.event("DISARMED", reason=reason, flatten=flatten)

    # ------------------------------------------------------------------ status
    def status(self) -> dict:
        today = self.clock().date().isoformat()
        rows = self.rows("day=? OR state IN ('ENTERING','OPEN','EXITING','STUCK')", (today,))
        with self.db() as db:
            events = [dict(r) for r in db.execute("SELECT * FROM live_events ORDER BY id DESC LIMIT 60")]
        realised = sum(self.pnl(r) for r in rows if r["state"] == "CLOSED" and r["day"] == today)
        return {"settings": self.settings(), "positions": rows, "events": events, "realised_today": realised, "budget": self.budget(),
                "trades_today": sum(1 for r in rows if r["day"] == today and r["qty"] > 0)}

    def realised_today(self) -> float:
        today = self.clock().date().isoformat()
        return sum(self.pnl(r) for r in self.rows("day=? AND state='CLOSED'", (today,)))

    def budget(self) -> dict:
        return budget(self.settings(), self.rows("state IN ('ENTERING','OPEN','EXITING')"), self.realised_today())

    @staticmethod
    def pnl(r: dict, mark: float = None) -> float:
        px = r["exit_px"] if mark is None else mark
        if not r["qty"] or px is None or r["entry_px"] is None:
            return 0.0
        sign = 1 if r["direction"] == LONG else -1
        return sign * (px - r["entry_px"]) * r["qty"]

    # ------------------------------------------------------------------ the loop
    def sync(self) -> None:
        """One pass, called every few seconds by the fleet worker. Never raises: failures become events."""
        try:
            self._sync()
        except BrokerError as exc:
            self.event("BROKER_ERROR", error=str(exc), quiet=300)
        except Exception as exc:                                   # a bug here must never stop the paper fleet
            self.event("LIVE_ERROR", error=f"{type(exc).__name__}: {exc}"[:300], quiet=300)

    def _sync(self):
        s, now = self.settings(), self.clock()
        live = self.rows("state IN ('ENTERING','OPEN','EXITING')")
        if not s["armed"] and not live and not s["flatten"]:
            return
        if session(now)["status"] != "Open":
            return
        if not self.token_ok():
            self.event("LOGIN_NEEDED", note="FYERS daily login has not been done; real orders wait until it is", quiet=1800)
            return
        report = self.ledger.report()
        paper = {f"{p['symbol']}|{p['opened']}": p for p in report["positions"]}
        for r in live:
            self.manage(r, paper, s)
        if s["flatten"] and not self.rows("state IN ('ENTERING','OPEN','EXITING')"):
            self.write(SETTINGS_FILE, {**(self.read(SETTINGS_FILE, {}) or {}), "flatten": False})
            self.event("FLATTENED")
        s = self.settings()
        if s["armed"]:
            self.kill_switches(s, report)
        s = self.settings()
        if s["armed"]:
            self.reconcile()
        s = self.settings()
        if s["armed"] and not self.ledger.controls()["halted"]:
            for key, p in paper.items():
                self.maybe_enter(key, p, s, now)

    # ------------------------------------------------------------------ entries
    def maybe_enter(self, key: str, p: dict, s: dict, now: datetime):
        with self.db() as db:
            if db.execute("SELECT 1 FROM live_positions WHERE key=?", (key,)).fetchone():
                return
        opened = datetime.fromisoformat(p["opened"])
        armed_at = datetime.fromtimestamp(s["armed_at"], IST) if s.get("armed_at") else now
        if opened < armed_at:
            return                                                 # opened before arming: never copied, not recorded
        direction, product = direction_of(p), p.get("product", "MIS")

        def skip(reason):
            with self.db() as db:
                db.execute("""INSERT OR IGNORE INTO live_positions(key,symbol,direction,product,paper_qty,paper_entry,stop,
                    state,opened,day,reason) VALUES(?,?,?,?,?,?,?,?,?,?,?)""",
                           (key, p["symbol"], direction, product, p["qty"], p["entry"], p["stop"], "SKIPPED",
                            p["opened"], now.date().isoformat(), reason))
            self.event("SKIPPED", p["symbol"], reason=reason)

        if (now - opened).total_seconds() > ENTRY_WINDOW:
            return skip("paper entry too old to copy")
        if direction == SHORT and not s["allow_short"]:
            return skip("real shorts are off")
        if direction == SHORT and p.get("setup") and not s.get("copy_short_setups"):
            return skip("research short setup (short_rules): paper only")
        if product == "CNC" and not s["allow_cnc"]:
            return skip("real delivery (CNC) trades are off")
        today = now.date().isoformat()
        active = self.rows("state IN ('ENTERING','OPEN','EXITING')")
        with self.db() as db:
            done_today = db.execute("SELECT count(*) FROM live_positions WHERE day=? AND state NOT IN ('SKIPPED')",
                                    (today,)).fetchone()[0]
        if done_today >= s["max_trades_day"]:
            return skip("real trades-per-day limit reached")
        b = budget(s, active, self.realised_today())
        if b["free_slots"] < 1:
            return skip(f"all {s['slots']} company slots are in use")
        limit_px = tick(p["entry"] * (1 + ENTRY_SLIP), "up") if direction == LONG else tick(p["entry"] * (1 - ENTRY_SLIP), "down")
        lev = self.leverage_for(p["symbol"], product, s)
        buying = b["next_trade"] * lev                                # the company's share is margin: x leverage of stock
        qty = min(int(p["qty"]), int(buying // limit_px)) if b["next_trade"] > 0 else 0
        if qty < 1:
            return skip(f"one share (₹{limit_px:,.2f}) costs more than this company's share of the money (₹{b['next_trade']:,.2f}"
                        + (f" x {lev:g} leverage = ₹{buying:,.2f})" if lev > 1 else ")"))
        if self.quote:
            q = self.quote(p["symbol"]) or {}
            ref = q.get("ask") if direction == LONG else q.get("bid")
            if not ref:
                return skip("no live price")
            drift = (ref / p["entry"] - 1) * (1 if direction == LONG else -1)
            if drift > MAX_DRIFT:
                return skip(f"price already moved {drift:.2%} against the entry")
        if lev > 1:
            qty, lev, why = self.fit_margin(p["symbol"], direction, product, qty, limit_px, b["next_trade"])
            if qty < 1:
                return skip(why)
        limit = limit_px
        with self.db() as db:
            cur = db.execute("""INSERT INTO live_positions(key,symbol,direction,product,paper_qty,want,paper_entry,stop,state,
                opened,day,reason,leverage) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)""", (key, p["symbol"], direction, product, p["qty"], qty,
                                                                     p["entry"], p["stop"], "ENTERING", p["opened"], today, "", lev))
            tag = f"AVYE{cur.lastrowid}"
            db.execute("UPDATE live_positions SET entry_tag=? WHERE key=?", (tag, key))
        order = {"symbol": fyers_symbol(p["symbol"]), "qty": qty, "type": 1, "side": side_code(direction, "ENTRY"),
                 "productType": fyers_product(product), "limitPrice": limit, "stopPrice": 0, "validity": "IOC",
                 "disclosedQty": 0, "offlineOrder": False, "orderTag": tag}
        try:
            oid = self.client.place(order)
        except BrokerError as exc:
            if exc.unacknowledged:
                self.event("ENTRY_UNCONFIRMED", p["symbol"], error=str(exc))   # looked up by tag on the next pass
                return
            self.update(key, state="FAILED", reason=str(exc))
            self.event("ENTRY_REJECTED", p["symbol"], error=str(exc))
            self.count_rejection()
            return
        self.update(key, entry_order=oid)
        self.event("ENTRY_SENT", p["symbol"], direction=direction, qty=qty, limit=limit, order=oid,
                   leverage=round(lev, 2), margin=round(qty * limit / lev, 2))
        self.reset_rejections()
        self.manage(self.rows("key=?", (key,))[0], {key: p}, s)        # IOC settles at once: pick up the fill now

    def leverage_for(self, symbol: str, product: str, s: dict) -> float:
        """Zerodha's MIS leverage for the stock, capped by the max-leverage setting; 1 (full price) for delivery, with
        leverage switched off, or when the Zerodha list is unavailable."""
        if product != "MIS" or s.get("leverage") is False:
            return 1.0
        try:
            lev = float(self.levels().get(symbol, 1.0))
            cap = float(s.get("max_leverage") or 5.0)
        except Exception:
            return 1.0
        if not (math.isfinite(lev) and math.isfinite(cap)):
            return 1.0
        return max(1.0, min(lev, cap, 5.0))

    def fit_margin(self, symbol: str, direction: str, product: str, qty: int, limit_px: float, allowed: float):
        """Ask FYERS how much margin the entry really needs (its leverage can differ from Zerodha's) and shrink the
        quantity to fit both this company's share of the money and the free margin in the account. Without an answer
        the entry falls back to no leverage: the full price must fit. Returns (qty, effective leverage, skip reason)."""
        order = {"symbol": fyers_symbol(symbol), "qty": qty, "side": side_code(direction, "ENTRY"), "type": 1,
                 "productType": fyers_product(product), "limitPrice": limit_px, "stopPrice": 0.0, "stopLoss": 0.0, "takeProfit": 0.0}
        try:
            m = self.client.margin([order])
            need, avail = float(m["margin_total"]), float(m["margin_avail"])
            if not (math.isfinite(need) and math.isfinite(avail) and need > 0):
                raise ValueError("no margin figure")
        except Exception as exc:                                    # any failure: no leverage for this entry, never a crash
            self.event("MARGIN_CHECK_FAILED", symbol, error=f"{type(exc).__name__}: {exc}"[:160], note="this entry pays the full price", quiet=600)
            q = min(qty, int(allowed // limit_px))
            return q, 1.0, (f"one share (₹{limit_px:,.2f}) costs more than this company's share of the money (₹{allowed:,.2f}) "
                            "and FYERS's margin check did not answer, so no leverage")
        per_share = need / qty
        room = min(allowed, avail)
        q = min(qty, int(room // per_share))
        if q < 1:
            return 0, 1.0, (f"FYERS needs ₹{per_share:,.2f} of margin a share; free: this company's share ₹{allowed:,.2f}, "
                            f"the FYERS account ₹{avail:,.2f}")
        return q, max(1.0, min(5.0, limit_px / per_share)), ""

    # ------------------------------------------------------------------ managing a real position
    def find_by_tag(self, tag: str) -> Optional[dict]:
        for o in self.client.orderbook():
            if str(o.get("orderTag", "")).split(":")[-1] == tag:
                return o
        return None

    def manage(self, r: dict, paper: dict, s: dict):
        key = r["key"]
        if r["state"] == "ENTERING":
            o = self.client.order(r["entry_order"]) if r["entry_order"] else self.find_by_tag(r["entry_tag"])
            if o is None:
                if not r["entry_order"]:
                    lookups = r["lookups"] + 1
                    self.update(key, lookups=lookups)
                    if lookups >= 3:
                        self.update(key, state="FAILED", reason="entry never reached FYERS")
                        self.event("ENTRY_LOST", r["symbol"])
                return
            self.update(key, entry_order=str(o["id"]))
            if int(o.get("status", 0)) not in FINAL:
                return
            filled = int(o.get("filledQty") or 0)
            if filled <= 0:
                self.update(key, state="SKIPPED", reason=f"entry not filled ({o.get('message') or 'IOC expired'})"[:200])
                self.event("ENTRY_NOT_FILLED", r["symbol"], status=o.get("status"))
                return
            self.update(key, state="OPEN", qty=filled, entry_px=float(o.get("tradedPrice") or r["paper_entry"]))
            self.event("ENTRY_FILLED", r["symbol"], qty=filled, price=o.get("tradedPrice"))
            r = self.rows("key=?", (key,))[0]
        if r["state"] == "OPEN":
            if r["stop_order"]:
                so = self.client.order(r["stop_order"])
                if so and int(so.get("status", 0)) == FILLED:      # the exchange stop fired: the real position is flat
                    return self.stopped(r, so)
                if so and int(so.get("status", 0)) in FINAL:
                    self.update(key, stop_order=None)              # cancelled / expired (CNC at day end): re-place below
                    r = self.rows("key=?", (key,))[0]
            # Intraday (MIS) positions close at the square-off time even if the paper side has not been marked yet
            # (for example while market data is unavailable), so FYERS never has to square them off itself.
            square_off = r["product"] == "MIS" and session(self.clock())["square_off"]
            if key not in paper or s["flatten"] or square_off:
                return self.exit(r, "flatten" if s["flatten"] else "paper exit" if key not in paper else "intraday square-off time")
            if not r["stop_order"] and not r["exited"]:
                self.place_stop(r)
            elif not r["stop_order"]:
                return self.exit(r, r["reason"] or "exit")           # a part is still open after an incomplete exit
            return
        if r["state"] == "EXITING":
            o = self.client.order(r["exit_order"]) if r["exit_order"] else self.find_by_tag(r["exit_tag"])
            if o is None:
                lookups = r["lookups"] + 1
                self.update(key, lookups=lookups)
                if lookups >= 3:                                    # the exit never reached FYERS: send it again
                    self.update(key, state="OPEN", lookups=0)
                    self.event("EXIT_LOST", r["symbol"])
                return
            self.update(key, exit_order=str(o["id"]), lookups=0)
            if int(o.get("status", 0)) not in FINAL:
                return
            filled = int(o.get("filledQty") or 0)
            done = r["exited"] + filled
            value = r["exit_value"] + filled * float(o.get("tradedPrice") or 0)
            if done >= r["qty"]:
                return self.closed({**r, "exited": done}, value / done if done else 0.0, r["reason"] or "exit", value)
            self.update(key, exited=done, exit_value=value, exit_order=None, exit_tag=None, state="OPEN", stop_order=None)
            self.event("EXIT_INCOMPLETE", r["symbol"], filled=filled, left=r["qty"] - done, message=o.get("message"))
            return                                                  # the next pass sends the remainder

    def place_stop(self, r: dict):
        left = r["qty"] - r["exited"]
        order = {"symbol": fyers_symbol(r["symbol"]), "qty": left, "type": 3, "side": side_code(r["direction"], "EXIT"),
                 "productType": fyers_product(r["product"]), "limitPrice": 0, "stopPrice": tick(r["stop"]),
                 "validity": "DAY", "disclosedQty": 0, "offlineOrder": False, "orderTag": f"AVYS{self.num(r)}"}
        try:
            oid = self.client.place(order)
        except BrokerError as exc:
            # Most often: the price is already through the stop. Never leave a real position unprotected: exit now.
            self.event("STOP_REJECTED", r["symbol"], error=str(exc))
            return self.exit(r, "stop could not be placed")
        self.update(r["key"], stop_order=oid)
        self.event("STOP_PLACED", r["symbol"], stop=order["stopPrice"], qty=left, order=oid)

    def exit(self, r: dict, reason: str):
        key = r["key"]
        if r["stop_order"]:
            try:
                self.client.cancel(r["stop_order"])
            except BrokerError as exc:
                self.event("STOP_CANCEL_FAILED", r["symbol"], error=str(exc))
            so = self.client.order(r["stop_order"])
            if so and int(so.get("status", 0)) == FILLED:
                return self.stopped(r, so)
            if so and int(so.get("status", 0)) not in FINAL:
                return                                              # cancel still in flight: try again next pass
            self.update(key, stop_order=None)
        attempts = r["attempts"] + 1
        if attempts > 5:
            self.update(key, state="STUCK", reason=f"could not close after 5 tries: close it in FYERS yourself")
            self.event("STUCK", r["symbol"], note="close this position in the FYERS app")
            self.disarm(f"could not close real {r['symbol']}")
            return
        tag = f"AVYX{self.num(r)}N{attempts}"
        self.update(key, state="EXITING", reason=reason, exit_tag=tag, exit_order=None, attempts=attempts)
        order = {"symbol": fyers_symbol(r["symbol"]), "qty": r["qty"] - r["exited"], "type": 2,
                 "side": side_code(r["direction"], "EXIT"), "productType": fyers_product(r["product"]), "limitPrice": 0,
                 "stopPrice": 0, "validity": "DAY", "disclosedQty": 0, "offlineOrder": False, "orderTag": tag}
        try:
            oid = self.client.place(order)
        except BrokerError as exc:
            if exc.unacknowledged:
                self.event("EXIT_UNCONFIRMED", r["symbol"], error=str(exc))
                return
            self.update(key, state="OPEN")
            self.event("EXIT_REJECTED", r["symbol"], error=str(exc), attempt=attempts)
            if attempts >= 3:
                self.disarm(f"could not close real {r['symbol']}: {exc}"[:200])
            return
        self.update(key, exit_order=oid)
        self.event("EXIT_SENT", r["symbol"], reason=reason, qty=order["qty"], order=oid)
        self.manage(self.rows("key=?", (key,))[0], {}, self.settings())   # a market order usually fills at once

    @staticmethod
    def num(r: dict) -> str:
        return str(r["entry_tag"] or "")[4:] or "0"

    def stopped(self, r: dict, so: dict):
        left = r["qty"] - r["exited"]
        value = r["exit_value"] + left * float(so.get("tradedPrice") or r["stop"])
        return self.closed({**r, "exited": r["qty"]}, value / r["qty"], "stop (exchange)", value)

    def closed(self, r: dict, price: float, reason: str, value: float = None):
        self.update(r["key"], state="CLOSED", exit_px=price, exited=r["qty"], closed=self.clock().isoformat(), reason=reason,
                    exit_value=value if value is not None else price * r["qty"])
        row = {**r, "exit_px": price}
        self.event("CLOSED", r["symbol"], reason=reason, price=price, gross=round(self.pnl(row), 2))

    # ------------------------------------------------------------------ safety
    def count_rejection(self):
        s = self.read(SETTINGS_FILE, {}) or {}
        n = int(s.get("rejections", 0)) + 1
        self.write(SETTINGS_FILE, {**s, "rejections": n})
        if n >= 3:
            self.disarm("three real orders in a row were rejected (check the static IP and the FYERS app)")

    def reset_rejections(self):
        s = self.read(SETTINGS_FILE, {}) or {}
        if s.get("rejections"):
            self.write(SETTINGS_FILE, {**s, "rejections": 0})

    def kill_switches(self, s: dict, report: dict):
        today = self.clock().date().isoformat()
        marks = {p["symbol"]: p.get("mark") for p in report["positions"]}
        rows = self.rows("day=?", (today,))
        loss = sum(self.pnl(r) for r in rows if r["state"] == "CLOSED")
        loss += sum(self.pnl(r, marks.get(r["symbol"])) for r in rows if r["state"] in ("OPEN", "EXITING")
                    and marks.get(r["symbol"]) is not None)
        if loss <= -s["daily_loss_inr"]:
            self.disarm(f"real-money loss today ₹{-loss:,.0f} reached the ₹{s['daily_loss_inr']:,.0f} limit", flatten=True)

    def reconcile(self, every: float = 30.0):
        """Broker positions must match this mirror for every stock it trades; otherwise stop and tell the operator."""
        if time.monotonic() - self.last_reconcile < every:
            return
        self.last_reconcile = time.monotonic()
        expect: Dict[str, int] = {}
        busy = set()
        for r in self.rows("state IN ('ENTERING','OPEN','EXITING')"):
            sym = f"{fyers_symbol(r['symbol'])}-{fyers_product(r['product'])}"
            if r["state"] != "OPEN":
                busy.add(sym)                                       # an order is in flight: compare next time
                continue
            expect[sym] = expect.get(sym, 0) + (1 if r["direction"] == LONG else -1) * (r["qty"] - r["exited"])
        for sym in busy:
            expect.pop(sym, None)
        if not expect:
            return
        actual = {}
        for p in self.client.positions():
            actual[str(p.get("id"))] = int(p.get("netQty") or 0)
        for sym, qty in expect.items():
            if sym.endswith("-CNC"):
                continue                                           # delivery holdings move to the demat after the day
            if actual.get(sym, 0) != qty:
                self.disarm(f"FYERS shows {actual.get(sym, 0)} for {sym}, the mirror expects {qty}")
                return


class closing_tx:
    """`with` a sqlite connection inside one IMMEDIATE transaction, then close it."""

    def __init__(self, con):
        self.con = con

    def __enter__(self):
        self.con.execute("BEGIN IMMEDIATE")
        return self.con

    def __exit__(self, kind, value, tb):
        try:
            self.con.execute("COMMIT" if kind is None else "ROLLBACK")
        finally:
            self.con.close()
