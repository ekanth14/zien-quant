"""Read-only account smoke tests for a market-data provider (plan section 5, step 2):
`python -m india_terminal marketdata --smoke UPSTOX` (or ANGEL, DHAN), also started from System -> Data providers -> TEST.

Each check is one small request inside the provider's own quota (priority "smoke"):
  credentials present -> login / token lifetime -> data entitlement -> instrument map (RELIANCE, NIFTY 50, tick size)
  -> one quote (positive price, which clocks it carries, validation flags) -> a two-sided book with sizes (warning
  outside the session) -> one recent closed candle on the session grid (clock basis) -> optional bounded live-feed
  subscription (one stock, at most 10 s, session only).
The result (no secret, no account number) is saved to market_data_smoke.json. A provider's routes can be switched to
shadow or active only after its critical checks passed (mdconfig.change).

A provider's RATE LIMITER refusing the candle request (a throttle, not wrong keys, no entitlement or a bad request) is a
WARN, not a failure: on 2 Dec 2026 Angel One answered the owner's very first getCandleData with HTTP 403 "exceeding
access rate" after login, entitlement, instrument map, quote and book had all passed (a known, unresolved SmartAPI
issue). The provider then still serves quotes, books and the live feed; candle history falls back to FYERS in the
router, and the lane's own pause-and-retry (quota.note_throttled) lets Angel One take candles over once it serves
them. The result records candles = "throttled" so the panel and `--activate` say so.
"""
from __future__ import annotations

import time
from datetime import datetime
from typing import Any, Callable, Dict, List

from . import marketdata as md
from . import service
from .market import IST, session

FILE = "market_data_smoke.json"
CRITICAL = ("Credentials", "Login", "Entitlement", "Instrument map", "Quote", "Closed candle")
THROTTLE_OK = ("Closed candle",)          # a rate-limiter refusal here warns; everything else about it must pass


def throttled(exc: BaseException) -> bool:
    """A provider rate-limiter refusal (netio kind "throttled") or a lane paused after one (quota.QuotaBusy)."""
    from . import quota
    return getattr(exc, "kind", None) == "throttled" or isinstance(exc, quota.QuotaBusy)


def run(name: str, stream: bool = False, make: Callable = None, now: Callable = time.time) -> Dict[str, Any]:
    name = str(name).upper()
    checks: List[Dict[str, Any]] = []
    out: Dict[str, Any] = {"provider": name, "at": now(), "checks": checks, "ok": False}
    is_open = session(datetime.now(IST)).get("status") == "Open"

    def check(label, fn, critical=True):
        start = time.monotonic()
        soft = False
        try:
            detail = fn()
            status = "ok" if detail is not False else ("fail" if critical else "warn")
        except Exception as exc:                          # messages from netio are already secret-free
            detail, status = f"{type(exc).__name__}: {str(exc)[:160]}", "fail" if critical else "warn"
            if label in THROTTLE_OK and throttled(exc):
                soft, status = True, "warn"
                out["candles"] = "throttled"
                detail = (f"the provider's rate limiter refused it ({str(exc)[:110]}). Quotes and books still work; candle "
                          "history falls back to FYERS and moves over by itself once the provider serves it")
        checks.append({"name": label, "status": status, "detail": str(detail)[:260],
                       "ms": round(1000 * (time.monotonic() - start)), **({"throttled": True} if soft else {})})
        return status == "ok"

    prov = {}

    def creds():
        from . import providers
        prov["p"] = (make or providers._make)(name)
        if hasattr(prov["p"], "login_backoff"):
            prov["p"].login_backoff = False          # a person asked for this test: try the login now
        return "keys found in .env (values never shown)"
    if not check("Credentials", creds):
        return _save(out)
    p = prov["p"]

    def login():
        st = p.status()
        exp = st.get("expires")
        out["token_expires"] = exp
        if exp and exp <= time.time():
            raise ValueError("the saved token expired " + datetime.fromtimestamp(exp, IST).strftime("%d %b %H:%M IST")
                             + (" (it was Upstox's daily token: generate the 1-year Analytics Token and run "
                                "`marketdata --keys UPSTOX`)" if name == "UPSTOX" else ""))
        return "logged in" + (f"; token valid until {datetime.fromtimestamp(exp, IST):%d %b %Y %H:%M} IST" if exp else "")
    check("Login", login)

    def entitlement():
        prof = p.profile() if hasattr(p, "profile") else {}
        out["entitled"] = bool(prof.get("entitled", True))
        plan = f" (plan: {prof.get('data_plan')})" if prof.get("data_plan") else ""
        if not out["entitled"]:
            if name == "DHAN":
                raise ValueError(f"no Data API plan on this Dhan account{plan}. Dhan's free plan covers trading only; "
                                 "quotes, candles and the live feed need the Data API (Rs 499 + tax a month)")
            raise ValueError(f"market-data access is not active on this account{plan}")
        return "market data entitled" + plan
    check("Entitlement", entitlement)
    if out.get("entitled") is False:
        # nothing below can work without a data plan: say so once instead of three misleading errors
        checks.append({"name": "Data checks", "status": "skip", "ms": 0,
                       "detail": "quote, order book and candle not tried: no market-data plan on this account"})
        return _save(out)

    def mapping():
        found = []
        for t in ("NSE:RELIANCE-EQ", "NSE:NIFTY50-INDEX"):
            kind, sym = md.split(t)
            key = p.security(kind, sym)[1] if hasattr(p, "security") else p.token(kind, sym)
            found.append(f"{sym} -> {key}")
        return "; ".join(found)
    check("Instrument map", mapping)

    snap = {}

    def quote():
        got = p.snapshot(["NSE:RELIANCE-EQ"], priority="smoke")
        o = got.get("NSE:RELIANCE-EQ")
        if not o or not o.get("ltp"):
            raise ValueError("no RELIANCE quote")
        snap["o"] = o
        ok, flags, why = md.validate(o, time.time(), "mark", open_session=is_open)
        clocks = [k.replace("exchange_", "").replace("_at", " time") for k in ("exchange_feed_at", "exchange_trade_at") if o.get(k)]
        return (f"LTP {o['ltp']} · clocks: receipt" + (", " + ", ".join(clocks) if clocks else " only") +
                (f" · flags {', '.join(flags)}" if flags else "") + ("" if ok or not is_open else f" · NOT USABLE: {why}"))
    check("Quote", quote)

    def book():
        o = snap.get("o") or {}
        if not o.get("bids") or not o.get("asks"):
            if not is_open:
                return False
            raise ValueError("one-sided or empty book during the session")
        sized = o.get("evidence_kind") == "QUOTE_BOOK"
        return f"{len(o['bids'])} bid / {len(o['asks'])} ask levels, sizes {'shown' if sized else 'missing'}"
    check("Order book", book, critical=False)

    def candle():
        tf, days = (15, 5) if is_open else (1440, 10)
        with md.using("smoke"):
            rows = p.history("RELIANCE", tf, days)
        if not rows:
            raise ValueError("no closed candle returned")
        last = rows[-1]
        shifted = any(r.get("clock_basis") for r in rows)
        return (f"{len(rows)} closed {tf if tf < 1440 else 'daily'} candles, last {datetime.fromtimestamp(last['t'], IST):%d %b %H:%M} IST"
                + (" · times were IST wall-clock, corrected" if shifted else ""))
    check("Closed candle", candle)

    from .mdconfig import STREAMING
    if stream and name not in STREAMING:
        checks.append({"name": "Live feed", "status": "skip", "ms": 0,
                       "detail": "no live-feed client for this provider in Avyakta (Angel One streams prices)"})
    elif stream:
        def feed():
            if not is_open:
                return False
            from .feeds import AngelStream, DhanStream
            got = []
            s = (DhanStream if name == "DHAN" else AngelStream)(p, got.append)
            s.want(["NSE:RELIANCE-EQ"])
            import threading
            th = threading.Thread(target=s.run, daemon=True)
            th.start()
            deadline = time.time() + 10
            while time.time() < deadline and not got and not s.stats.get("fatal"):
                time.sleep(0.2)
            s.stop.set()
            if s.stats.get("fatal"):
                raise ValueError(s.stats["fatal"])
            if not got:
                raise ValueError("no feed message within 10 s")
            return f"{len(got)} feed messages in {s.stats['messages']} frames; clock basis {s.clock.basis or 'not decided yet'}"
        check("Live feed", feed, critical=False)

    out["ok"] = all(c["status"] == "ok" or c.get("throttled") for c in checks if c["name"] in CRITICAL) and \
        {c["name"] for c in checks} >= set(CRITICAL)
    return _save(out)


def _save(out: Dict[str, Any]) -> Dict[str, Any]:
    doc = service.read(FILE, {}) or {}
    doc[out["provider"]] = out
    service.write(FILE, doc)
    return out


def results() -> Dict[str, Any]:
    return service.read(FILE, {}) or {}
