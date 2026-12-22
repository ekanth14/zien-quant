"""Dhan (DhanHQ API v2): read-only market data with your own Dhan account and its Data API subscription.

.env (worker only): DHAN_CLIENT_ID and DHAN_ACCESS_TOKEN (the 24-hour token from web.dhan.co -> My Profile ->
Access DhanHQ APIs). Optional DHAN_PIN + DHAN_TOTP_SECRET let the worker make a new token itself through Dhan's
documented PIN + TOTP endpoint when the current one has expired. A token close to expiry is renewed through Dhan's
RenewToken call; the renewed token is kept in work/runtime/dhan_session.json (owner-only file), never in a log.

Endpoints (DhanHQ-py src/dhanhq @ a7b384ab2aa7621fa3c2b9801f62fd9052831858, dhanhq-skills references @ 6b43f98b):
  POST /v2/marketfeed/quote     up to 1,000 instruments, 1 request a second: LTP, last trade time, day volume,
                                5-level depth with quantities and the circuit limits (one reply serves quote and book)
  POST /v2/charts/historical    daily candles from listing; POST /v2/charts/intraday 1/5/15/25/60-minute candles,
                                up to 5 years, at most 90 days a request
  GET  /v2/profile              token validity and the Data API plan (entitlement check)
  GET  /v2/RenewToken           24-hour renewal of a web-generated token
  GET  /v2/instrument/NSE_EQ    the segment's instrument list (security ids, ISIN, tick size)
Live feed (optional, the data worker): wss://api-feed.dhan.co?version=2 (feeds.py).
Nothing here can place, modify or cancel an order (netio.ALLOW).
"""
from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import statistics
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from .. import marketdata as md
from .. import netio
from ..market import IST, RUNTIME
from .base import Provider, ProviderError, cached_file, daily_stamp, split, ticker, valid_bar

API = netio.DHAN_API
AUTH = "https://auth.dhan.co"
ENV = ("DHAN_CLIENT_ID", "DHAN_ACCESS_TOKEN")
INTRADAY = {1: "1", 5: "5", 15: "15", 25: "25", 60: "60"}
CHUNK_DAYS = 88                         # intraday requests stay inside Dhan's 90-day window
# Our index names -> Dhan IDX_I names (normalised: upper case, no spaces). Fallback ids from dhanhq-skills
# references/instruments.md ("re-check the security master"): NIFTY 50 13, BANK NIFTY 25, FINNIFTY 27.
INDEX_ALIASES = {"NIFTY50": ("NIFTY", "NIFTY50"), "NIFTYBANK": ("BANKNIFTY", "NIFTYBANK"), "INDIAVIX": ("INDIAVIX",),
                 "NIFTYIT": ("NIFTYIT", "CNXIT"), "NIFTYPHARMA": ("NIFTYPHARMA", "CNXPHARMA"),
                 "NIFTYAUTO": ("NIFTYAUTO", "CNXAUTO"), "NIFTYFMCG": ("NIFTYFMCG", "CNXFMCG"),
                 "NIFTYMETAL": ("NIFTYMETAL", "CNXMETAL"), "NIFTYREALTY": ("NIFTYREALTY", "CNXREALTY"),
                 "NIFTYENERGY": ("NIFTYENERGY", "CNXENERGY"), "NIFTYPSUBANK": ("NIFTYPSUBANK", "CNXPSUBANK"),
                 "NIFTYFINSERVICE": ("FINNIFTY", "NIFTYFINSERVICE", "NIFTYFINANCIALSERVICES"),
                 "NIFTYMEDIA": ("NIFTYMEDIA", "CNXMEDIA")}
INDEX_FALLBACK = {"NIFTY50": "13", "NIFTYBANK": "25", "NIFTYFINSERVICE": "27"}
_SESSION_LOCK = threading.Lock()


def parse_master(text: str) -> Tuple[Dict[str, dict], str]:
    """Dhan instrument CSV (segment list or the compact / detailed scrip master; columns found by name) ->
    {"EQ:RELIANCE" / "INDEX:NIFTY": {"id","isin","tick","symbol","series"}}, plus a digest of the file."""
    rows = list(csv.DictReader(io.StringIO(text)))
    if not rows:
        raise ProviderError("Dhan instrument list is empty")

    def col(r, *names):
        for n in names:
            v = r.get(n)
            if v not in (None, ""):
                return str(v).strip()
        return ""
    out, ticks = {}, []
    for r in rows:
        exch = col(r, "SEM_EXM_EXCH_ID", "EXCH_ID").upper()
        if exch and exch != "NSE":
            continue
        inst = col(r, "SEM_INSTRUMENT_NAME", "INSTRUMENT").upper()
        sid = col(r, "SEM_SMST_SECURITY_ID", "SECURITY_ID")
        if not sid:
            continue
        sym = ""
        for name in ("SEM_TRADING_SYMBOL", "TRADING_SYMBOL", "UNDERLYING_SYMBOL", "SYMBOL_NAME"):
            v = col(r, name).upper()
            if v and " " not in v:
                sym = v
                break
        tick = md.num(col(r, "SEM_TICK_SIZE", "TICK_SIZE"))
        if inst == "EQUITY":
            series = col(r, "SEM_SERIES", "SERIES").upper()
            if series and series != "EQ":
                continue
            if sym.endswith("-EQ"):
                sym = sym[:-3]
            if sym:
                out["EQ:" + sym] = {"id": sid, "isin": col(r, "ISIN", "SEM_ISIN") or None, "tick": tick, "symbol": sym,
                                    "series": "EQ"}
                if tick:
                    ticks.append(tick)
        elif inst == "INDEX":
            names = [col(r, n).upper() for n in ("SEM_TRADING_SYMBOL", "TRADING_SYMBOL", "UNDERLYING_SYMBOL",
                                                 "SEM_CUSTOM_SYMBOL", "SM_SYMBOL_NAME", "DISPLAY_NAME", "SYMBOL_NAME")]
            for name in names:
                key = name.replace(" ", "")                     # "INDIA VIX" -> INDIAVIX, "NIFTY 50" -> NIFTY50
                if key:
                    out.setdefault("INDEX:" + key, {"id": sid, "isin": None, "tick": tick, "symbol": key, "series": "INDEX"})
    # Tick size unit: a whole-file vote (NSE equity ticks are 0.01-0.10 rupees; a median of 1 or more means paise).
    if ticks and statistics.median(ticks) >= 1:
        for v in out.values():
            if v["tick"]:
                v["tick"] = round(v["tick"] / 100, 4)
    return out, hashlib.sha256(text.encode()).hexdigest()[:16]


def parse_trade_time(value) -> Optional[float]:
    """Dhan REST last_trade_time: 'dd/mm/yyyy HH:MM:SS' (IST wall clock), an ISO string or epoch. 01/01/1980 means
    no trade yet -> None."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)):
        v = float(value)
        return v if v > 1e9 else None
    s = str(value).strip()
    for fmt in ("%d/%m/%Y %H:%M:%S", "%Y-%m-%d %H:%M:%S", "%d-%m-%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(s, fmt).replace(tzinfo=IST)
        except ValueError:
            continue
        return None if dt.year < 2000 else dt.timestamp()
    return None


class Dhan(Provider):
    name = "DHAN"
    source = "DHAN"
    realtime = True
    history_rate = 2.5
    quote_batch = 1000

    def __init__(self, runtime: Path = RUNTIME, env: Optional[Dict[str, str]] = None):
        super().__init__(runtime)
        e = env if env is not None else os.environ
        missing = [k for k in ENV if not e.get(k)]
        if missing:
            raise ProviderError("Dhan keys missing in .env: " + ", ".join(missing))
        self.client_id = str(e["DHAN_CLIENT_ID"]).strip()
        self._env_token = str(e["DHAN_ACCESS_TOKEN"]).strip()
        self._pin, self._totp = e.get("DHAN_PIN") or "", e.get("DHAN_TOTP_SECRET") or ""
        self._token = self._env_token
        self._lock = threading.RLock()
        self._ids: Dict[str, dict] = {}
        self._by_id: Dict[str, str] = {}
        self.master_digest = None
        self._load_session()

    # ---------------------------------------------------------------------------------- credentials
    def secrets(self) -> List[str]:
        return [x for x in (self._token, self._env_token, self._pin, self._totp, self.client_id) if x]

    @property
    def session_file(self) -> Path:
        return self.runtime / "dhan_session.json"

    def _load_session(self) -> None:
        """Use the newest valid token: the one in .env or a renewed one in dhan_session.json."""
        try:
            doc = json.loads(self.session_file.read_text())
            tok = doc.get("access_token") if doc.get("client_id_hash") == self._client_hash() else None
        except (OSError, ValueError, AttributeError):
            tok = None
        if tok and (netio.jwt_expiry(tok) or 0) > (netio.jwt_expiry(self._token) or 0):
            self._token = tok

    def _client_hash(self) -> str:
        return hashlib.sha256(self.client_id.encode()).hexdigest()[:16]

    def _save_session(self, token: str) -> None:
        with _SESSION_LOCK:
            tmp = self.session_file.with_suffix(".tmp")
            fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
            with os.fdopen(fd, "w") as f:
                json.dump({"client_id_hash": self._client_hash(), "access_token": token, "saved_at": time.time(),
                           "expires": netio.jwt_expiry(token)}, f)
            os.replace(tmp, self.session_file)

    def token_expiry(self) -> Optional[float]:
        return netio.jwt_expiry(self._token)

    def _headers(self) -> Dict[str, str]:
        return {"access-token": self._token, "client-id": self.client_id}

    def _ensure_token(self, force: bool = False) -> None:
        """Renew a token that expires within the hour (RenewToken), or make a new one with PIN + TOTP when set."""
        with self._lock:
            self._load_session()
            exp = self.token_expiry()
            if not force and (exp is None or exp - time.time() > 3600):
                return
            if exp and exp > time.time() + 60:
                try:
                    d = netio.request("DHAN", "GET", API + "/RenewToken", lane="auth", priority="auth",
                                      endpoint="/v2/RenewToken", headers={"access-token": self._token,
                                                                          "dhanClientId": self.client_id},
                                      secrets=self.secrets(), runtime=self.runtime)
                    tok = (d or {}).get("accessToken") or (d or {}).get("token") or ((d or {}).get("data") or {}).get("accessToken")
                    if tok:
                        self._token = str(tok)
                        self._save_session(self._token)
                        return
                except netio.DataError:
                    pass
            if self._pin and self._totp:
                from .angel import totp
                q = urlencode({"dhanClientId": self.client_id, "pin": self._pin, "totp": totp(self._totp)})
                d = netio.request("DHAN", "POST", f"{AUTH}/app/generateAccessToken?{q}", lane="auth", priority="auth",
                                  endpoint="/app/generateAccessToken", secrets=self.secrets(), runtime=self.runtime)
                tok = (d or {}).get("accessToken") or ((d or {}).get("data") or {}).get("accessToken")
                if tok:
                    self._token = str(tok)
                    self._save_session(self._token)
                    return
            if exp is not None and exp <= time.time():
                raise netio.DataError("DHAN", "auth_required", "Dhan access token expired: paste a new one into .env "
                                      "(web.dhan.co -> My Profile -> Access DhanHQ APIs) or set DHAN_PIN + DHAN_TOTP_SECRET")

    def _call(self, method: str, path: str, body: Any = None, *, lane: str, priority: str = "general",
              endpoint: Optional[str] = None) -> Any:
        self._ensure_token()
        for attempt in (0, 1):
            try:
                return netio.request("DHAN", method, API + path, lane=lane, priority=priority, endpoint=endpoint or "/v2" + path,
                                     headers=self._headers(), body=body, secrets=self.secrets(), runtime=self.runtime)
            except netio.DataError as exc:
                if exc.kind == "auth_required" and attempt == 0 and (self._pin and self._totp):
                    self._ensure_token(force=True)
                    continue
                raise

    def priority(self) -> str:
        return md.current_use()

    # ---------------------------------------------------------------------------------- instruments
    def instruments(self) -> Dict[str, dict]:
        if self._ids:
            return self._ids
        with self._lock:
            if self._ids:
                return self._ids
            out = {}
            for seg in ("NSE_EQ", "IDX_I"):
                path = self.runtime / f"dhan_instruments_{seg}.csv"
                raw = cached_file(path, 86400, lambda seg=seg: netio.request(
                    "DHAN", "GET", f"{API}/instrument/{seg}", lane="auth", priority="general",
                    endpoint=f"/v2/instrument/{seg}", raw=True, runtime=self.runtime))
                parsed, digest = parse_master(raw.decode("utf-8", "replace"))
                out.update(parsed)
                self.master_digest = (self.master_digest or "") + digest[:8]
            self._ids = out
            self._by_id = {v["id"]: k for k, v in out.items()}
            return out

    def security(self, kind: str, symbol: str) -> Tuple[str, str, dict]:
        """(exchangeSegment, securityId, master row) for an instrument."""
        ids = self.instruments()
        if kind == "INDEX":
            for alias in INDEX_ALIASES.get(symbol, (symbol,)):
                row = ids.get("INDEX:" + alias)
                if row:
                    return "IDX_I", row["id"], row
            if symbol in INDEX_FALLBACK:
                return "IDX_I", INDEX_FALLBACK[symbol], {"id": INDEX_FALLBACK[symbol], "tick": 0.05}
            raise ProviderError(f"{symbol} is not in Dhan's index list")
        row = ids.get("EQ:" + symbol)
        if not row:
            raise ProviderError(f"{symbol} is not in Dhan's NSE equity list")
        return "NSE_EQ", row["id"], row

    # ---------------------------------------------------------------------------------- quotes and books
    def snapshot(self, tickers: List[str], priority: Optional[str] = None) -> Dict[str, dict]:
        """One /marketfeed/quote request per 1,000 instruments -> {ticker: book observation} (quote fields + 5 levels)."""
        want: Dict[Tuple[str, str], str] = {}
        segs: Dict[str, List[int]] = {}
        meta: Dict[str, dict] = {}
        for t in dict.fromkeys(tickers):
            kind, sym = split(t)
            try:
                seg, sid, row = self.security(kind, sym)
            except ProviderError:
                continue
            want[(seg, sid)] = ticker(kind, sym)
            meta[sid] = row
            segs.setdefault(seg, []).append(int(sid))
        out: Dict[str, dict] = {}
        flat = [(seg, sid) for seg, ids in segs.items() for sid in ids]
        for i in range(0, len(flat), 1000):
            part: Dict[str, List[int]] = {}
            for seg, sid in flat[i:i + 1000]:
                part.setdefault(seg, []).append(sid)
            d = self._call("POST", "/marketfeed/quote", part, lane="quote", priority=priority or self.priority(),
                           endpoint="/v2/marketfeed/quote")
            received = time.time()
            data = (d or {}).get("data") or {}
            for seg, rows in data.items():
                for sid, r in (rows or {}).items():
                    t = want.get((seg, str(sid)))
                    if not t or not isinstance(r, dict):
                        continue
                    out[t] = self._observation(t, r, received, meta.get(str(sid)) or {})
        return out

    def _observation(self, t: str, r: dict, received: float, row: dict) -> dict:
        ohlc = r.get("ohlc") or {}
        prev = md.num(ohlc.get("close"))
        ltp = md.num(r.get("last_price"))
        lower, upper = md.num(r.get("lower_circuit_limit")), md.num(r.get("upper_circuit_limit"))
        depth = r.get("depth") or {}
        bids = [(x.get("price"), x.get("quantity")) for x in depth.get("buy") or [] if (md.num(x.get("price")) or 0) > 0]
        asks = [(x.get("price"), x.get("quantity")) for x in depth.get("sell") or [] if (md.num(x.get("price")) or 0) > 0]
        q = md.quote("DHAN", "/v2/marketfeed/quote", t, ltp=ltp, received_at=received,
                     exchange_trade_at=parse_trade_time(r.get("last_trade_time")), cumulative_volume=r.get("volume"),
                     lower=lower if lower and lower > 0 else None, upper=upper if upper and upper > 0 else None,
                     tick=row.get("tick"), change_pct=((ltp / prev - 1) * 100) if ltp and prev else None,
                     provider_meta={"security_id": row.get("id"), "average_price": r.get("average_price"),
                                    "buy_quantity": r.get("buy_quantity"), "sell_quantity": r.get("sell_quantity")})
        return md.book(q, bids, asks)

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        got = self.snapshot([ticker(k, s) for k, s in pairs])
        return {split(t): md.to_legacy(o) for t, o in got.items() if o.get("ltp")}

    def quotes(self, tickers):
        tickers = list(dict.fromkeys(tickers))
        return {t: md.to_legacy(o) for t, o in self.snapshot(tickers).items() if o.get("ltp")}

    def depth(self, tick: str) -> Dict[str, Any]:
        o = self.snapshot([tick]).get(ticker(*split(tick)))
        if not o:
            raise ProviderError("Dhan returned no depth")
        return md.to_depth(o)

    # ---------------------------------------------------------------------------------- history
    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        seg, sid, _ = self.security(kind, symbol)
        instrument = "INDEX" if seg == "IDX_I" else "EQUITY"
        prio = self.priority()
        rows: List[Dict[str, Any]] = []
        if tf >= 1440:
            d = self._call("POST", "/charts/historical", {"securityId": str(sid), "exchangeSegment": seg,
                                                          "instrument": instrument, "expiryCode": 0, "oi": False,
                                                          "fromDate": start.date().isoformat(),
                                                          "toDate": (end.date() + timedelta(days=1)).isoformat()},
                           lane="history", priority=prio, endpoint="/v2/charts/historical")
            for t, o, h, l, c, v in self._arrays(d):
                rows.append({"t": daily_stamp(datetime.fromtimestamp(t, IST).date()), "o": o, "h": h, "l": l, "c": c,
                             "v": float(v or 0)})
            return rows
        if tf not in INTRADAY:
            raise ProviderError(f"Dhan has no {tf}-minute candles (1, 5, 15, 25 or 60)")
        cursor = start
        while cursor < end:
            chunk_end = min(end, cursor + timedelta(days=CHUNK_DAYS))
            d = self._call("POST", "/charts/intraday", {"securityId": str(sid), "exchangeSegment": seg,
                                                        "instrument": instrument, "interval": INTRADAY[tf], "oi": False,
                                                        "fromDate": cursor.strftime("%Y-%m-%d %H:%M:%S"),
                                                        "toDate": chunk_end.strftime("%Y-%m-%d %H:%M:%S")},
                           lane="history", priority=prio, endpoint="/v2/charts/intraday")
            for t, o, h, l, c, v in self._arrays(d):
                rows.append({"t": int(t), "o": o, "h": h, "l": l, "c": c, "v": float(v or 0)})
            cursor = chunk_end
        return align_intraday(rows, tf)

    @staticmethod
    def _arrays(d) -> List[tuple]:
        d = (d or {}).get("data") if isinstance((d or {}).get("data"), dict) else d
        try:
            cols = [d[k] for k in ("timestamp", "open", "high", "low", "close", "volume")]
        except (KeyError, TypeError):
            return []
        out = []
        for row in zip(*cols):
            if all(md.num(x) is not None for x in row[:5]):
                out.append(tuple(float(x) if x is not None else 0.0 for x in row))
        return out

    def history(self, symbol: str, tf: int, days: int, fresh: bool = False) -> List[Dict[str, Any]]:
        return ranked_history(self, symbol, tf, days)

    # ---------------------------------------------------------------------------------- account
    def profile(self) -> Dict[str, Any]:
        """Token validity and the Data API plan, without any secret (the entitlement check)."""
        d = self._call("GET", "/profile", lane="auth", priority="auth", endpoint="/v2/profile") or {}
        plan = str(d.get("dataPlan") or "").strip()
        return {"token_validity": d.get("tokenValidity"), "data_plan": plan or None, "data_validity": d.get("dataValidity"),
                "entitled": data_plan_active(plan, d.get("dataValidity"))}

    def status(self) -> Dict[str, Any]:
        p = self.profile()
        return {"valid": True, "realtime": True, "provider": self.name, "expires": self.token_expiry(),
                "entitled": p.get("entitled"), "data_plan": p.get("data_plan")}


def data_plan_active(plan: str, validity: Any = None, today=None) -> bool:
    """Is Dhan's Data API plan (quotes, candles, live feed) active on the account? The profile's dataPlan decides:
    "Active" yes; "Deactive" / inactive / expired no, whatever dataValidity says (2 Dec 2026: a free-plan account
    reported dataPlan "Deactive" with a dataValidity date and was wrongly counted as entitled). Only when dataPlan is
    blank does a dataValidity date in the future count."""
    low = str(plan or "").strip().lower()
    if low in ("active", "subscribed", "true", "yes"):
        return True
    if low:
        return False
    try:
        until = datetime.fromisoformat(str(validity).strip()[:10]).date()
    except (TypeError, ValueError):
        return False
    return until >= (today or datetime.now(IST).date())


def align_intraday(rows: List[Dict[str, Any]], tf: int) -> List[Dict[str, Any]]:
    """Intraday bars must start on the session grid (09:15 IST + k x interval). A source whose times are IST wall-clock
    written as epoch lands 5:30 h off the grid: detected on the whole reply and corrected (flagged per bar)."""
    if not rows:
        return rows

    def on_grid(t):
        # 5:30 h is a whole number of 1/5/15-minute steps, so the session window (09:15-15:30 IST) is what tells the
        # two readings apart; an ambiguous reply (every bar fits both) is left as the provider sent it.
        dt = datetime.fromtimestamp(t, IST)
        minutes = dt.hour * 60 + dt.minute - (9 * 60 + 15)
        return dt.second == 0 and 0 <= minutes < 6 * 60 + 15 and minutes % tf == 0
    ok = sum(on_grid(r["t"]) for r in rows)
    shifted = sum(on_grid(r["t"] - md.IST_SHIFT) for r in rows)
    if shifted > ok and shifted >= 0.8 * len(rows):
        for r in rows:
            r["t"] = int(r["t"] - md.IST_SHIFT)
            r["clock_basis"] = "ist_wallclock"
    return rows


def ranked_history(p: Provider, symbol: str, tf: int, days: int) -> List[Dict[str, Any]]:
    """History for a secondary broker: closed, valid candles are stored per source (obsstore.source_bars, with
    revisions) and projected into the candle archive only where no broker candle exists yet (obsstore.publish)."""
    from ..obsstore import store
    kind, sym = split(symbol)
    now = datetime.now(IST)
    rows = [b for b in p._history(kind, sym, int(tf), now - timedelta(days=int(days)), now) if valid_bar(b)]
    rows.sort(key=lambda b: b["t"])
    st = store(p.runtime)
    tk = ticker(kind, sym)
    closed = []
    known = time.time()
    for b in rows:
        dt = datetime.fromtimestamp(b["t"], IST)
        end = dt.replace(hour=15, minute=35) if tf >= 1440 else dt + timedelta(minutes=tf)
        b["closed"] = end <= now
        if not b["closed"]:
            continue
        closed.append(b)
        bar = md.bar(p.source, tk, tf, b["t"], b["o"], b["h"], b["l"], b["c"], b["v"], known_at=known,
                     flags=["clock_corrected"] if b.get("clock_basis") else ())
        try:
            st.record_bar(bar)
            st.publish(bar, p.archive)
        except Exception:
            pass
    if closed and tf < 1440:
        days_seen: Dict[str, int] = {}
        for b in closed:
            days_seen[md.session_id(b["t"])] = days_seen.get(md.session_id(b["t"]), 0) + 1
        expected = int(375 // tf) + (1 if 375 % tf else 0)        # 09:15-15:30 IST
        today = now.date().isoformat()
        for day, n in days_seen.items():
            if day >= today:
                continue                                         # today's session is still forming
            try:
                st.record_coverage(md.instrument_id(tk), tf, day, p.source, n, expected)
            except Exception:
                pass
    return closed
