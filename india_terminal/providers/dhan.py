"""Dhan (DhanHQ v2): real-time NSE data with your own Dhan account and the Data API plan (Rs 499 + GST a month).

.env (worker only):
  DHAN_CLIENT_ID      your Dhan client ID
  then either
  DHAN_PIN + DHAN_TOTP_SECRET   automatic daily login: POST auth.dhan.co/app/generateAccessToken with a TOTP code
                                (TOTP must be enabled on the Dhan account; the secret is the authenticator key)
  or
  DHAN_ACCESS_TOKEN             a 24-hour token from web.dhan.co -> Profile -> Trading & Data APIs (renew daily)
Read only: no order API is ever called, so the SEBI static-IP rule for order placement does not apply.

Limits (DhanHQ): market quote 1 request a second with up to 1,000 instruments; data APIs 5 a second, 100,000 a day.
Every ZILLERS process shares one pace and one login through runtime/dhan.db (SQLite write lock), so the fleet, the
chart feed and a startup check never exceed the limits together or knock each other's token out.

Quotes: /marketfeed/quote (last price, OHLC, volume, average price, net change, last trade time, circuit limits,
5-level depth). History: /charts/historical (daily, from listing) and /charts/intraday (1/5/15/25/60 minutes,
90 days a request). Security IDs come from Dhan's public scrip master (cached daily as a small NSE map).
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlencode

from ..market import IST, session
from .angel import book, totp
from .base import Provider, ProviderError, daily_stamp, download, http_json, split

API = "https://api.dhan.co/v2"
AUTH = "https://auth.dhan.co/app/generateAccessToken"
MASTER_URL = "https://images.dhan.co/api-data/api-scrip-master.csv"
# Dhan index security IDs (segment IDX_I), from the scrip master: ZILLERS name -> id.
INDEX_IDS = {"NIFTY50": 13, "INDIAVIX": 21, "NIFTYBANK": 25, "NIFTYAUTO": 14, "NIFTYIT": 29, "NIFTYPHARMA": 32,
             "NIFTYFMCG": 28, "NIFTYMETAL": 31, "NIFTYREALTY": 34, "NIFTYENERGY": 42, "NIFTYPSUBANK": 33,
             "NIFTYFINSERVICE": 27, "NIFTYMEDIA": 30, "NIFTY500": 19}
INTRADAY = {1: "1", 5: "5", 15: "15", 25: "25", 60: "60"}
QUOTE_GAP, DATA_GAP = 1.05, 0.22          # seconds between calls, across every ZILLERS process
TOKEN_MARGIN = 1800                       # renew 30 minutes before the token expires


def parse_master(text: str) -> Dict[str, int]:
    """{NSE symbol: security id} for NSE cash equities (EQ outranks BE / BZ)."""
    out: Dict[str, Tuple[int, str]] = {}
    for r in csv.DictReader(io.StringIO(text)):
        if r.get("SEM_EXM_EXCH_ID") != "NSE" or r.get("SEM_SEGMENT") != "E" or r.get("SEM_SERIES") not in ("EQ", "BE", "BZ"):
            continue
        sym = (r.get("SEM_TRADING_SYMBOL") or "").strip().upper()
        try:
            sid = int(r["SEM_SMST_SECURITY_ID"])
        except (KeyError, ValueError):
            continue
        if sym and (sym not in out or (r["SEM_SERIES"] == "EQ" and out[sym][1] != "EQ")):
            out[sym] = (sid, r["SEM_SERIES"])
    return {s: v[0] for s, v in out.items()}


def parse_time(value: Any) -> Optional[float]:
    """Dhan's last_trade_time ("dd/mm/yyyy HH:MM:SS" IST, or epoch seconds) -> epoch; None for empty / 1980 dates."""
    if value in (None, "", 0):
        return None
    if isinstance(value, (int, float)) or str(value).isdigit():
        v = float(value)
        return v if v > 1e9 else None
    for fmt in ("%d/%m/%Y %H:%M:%S", "%d/%m/%Y %H:%M", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M:%S.%f", "%d-%m-%Y %H:%M:%S"):
        try:
            dt = datetime.strptime(str(value), fmt).replace(tzinfo=IST)
            return dt.timestamp() if dt.year > 2000 else None
        except ValueError:
            continue
    return None


class Dhan(Provider):
    name = "DHAN"
    source = "DHAN"
    realtime = True
    history_rate = 4.0
    quote_batch = 1000

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        if not os.environ.get("DHAN_CLIENT_ID"):
            raise ProviderError("Dhan keys missing in .env: DHAN_CLIENT_ID")
        if not (os.environ.get("DHAN_ACCESS_TOKEN") or (os.environ.get("DHAN_PIN") and os.environ.get("DHAN_TOTP_SECRET"))):
            raise ProviderError("Dhan keys missing in .env: DHAN_ACCESS_TOKEN, or DHAN_PIN and DHAN_TOTP_SECRET")
        self.db_path = self.runtime / "dhan.db"
        self._ids: Dict[str, int] = {}

    # ------------------------------------------------------------------------------------ shared state
    def _db(self):
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        con = sqlite3.connect(self.db_path, timeout=30, isolation_level=None)
        con.execute("CREATE TABLE IF NOT EXISTS pace(kind TEXT PRIMARY KEY, next REAL)")
        con.execute("CREATE TABLE IF NOT EXISTS login(k TEXT PRIMARY KEY, v TEXT)")
        return con

    def _pace(self, kind: str) -> None:
        """Wait for this call's slot: QUOTE_GAP between quote calls, DATA_GAP between data calls, all processes."""
        gap = QUOTE_GAP if kind == "quote" else DATA_GAP
        with closing(self._db()) as con:
            con.execute("BEGIN IMMEDIATE")
            row = con.execute("SELECT next FROM pace WHERE kind=?", (kind,)).fetchone()
            now = time.time()
            start = max(now, row[0] if row else 0.0)
            con.execute("INSERT OR REPLACE INTO pace VALUES(?,?)", (kind, start + gap))
            con.execute("COMMIT")
        if start > now:
            time.sleep(start - now)

    def _token(self, force: bool = False) -> str:
        """The access token: the shared automatic login (PIN + TOTP), else DHAN_ACCESS_TOKEN from .env."""
        manual = os.environ.get("DHAN_ACCESS_TOKEN")
        if not (os.environ.get("DHAN_PIN") and os.environ.get("DHAN_TOTP_SECRET")):
            if not manual:
                raise ProviderError("Dhan access token missing")
            return manual
        with closing(self._db()) as con:
            con.execute("BEGIN IMMEDIATE")
            try:
                saved = dict(con.execute("SELECT k, v FROM login").fetchall())
                if (not force and saved.get("client") == os.environ["DHAN_CLIENT_ID"] and saved.get("token")
                        and float(saved.get("expires") or 0) - time.time() > TOKEN_MARGIN):
                    con.execute("COMMIT")
                    return saved["token"]
                query = urlencode({"dhanClientId": os.environ["DHAN_CLIENT_ID"], "pin": os.environ["DHAN_PIN"],
                                   "totp": totp(os.environ["DHAN_TOTP_SECRET"])})
                d = http_json("Dhan login", AUTH + "?" + query, method="POST")
                token = (d or {}).get("accessToken")
                if not token:
                    raise ProviderError("Dhan login failed: " + str((d or {}).get("message") or (d or {}).get("errorMessage")
                                                                    or "check client ID, PIN and TOTP")[:80])
                expires = parse_time((d or {}).get("expiryTime")) or (time.time() + 23 * 3600)
                for k, v in (("client", os.environ["DHAN_CLIENT_ID"]), ("token", token), ("expires", str(expires))):
                    con.execute("INSERT OR REPLACE INTO login VALUES(?,?)", (k, v))
                con.execute("COMMIT")
                return token
            except BaseException:
                if con.in_transaction:
                    con.execute("ROLLBACK")
                raise

    def _call(self, path: str, body: Any = None, kind: str = "data", method: str = "POST") -> Any:
        relogin = False
        for attempt in range(3):
            self._pace(kind)
            headers = {"access-token": self._token(force=relogin), "client-id": os.environ["DHAN_CLIENT_ID"]}
            relogin = False
            try:
                return http_json("Dhan", API + path, method=method, headers=headers, body=body)
            except ProviderError as exc:
                text = str(exc)
                if "HTTP 401" in text or "HTTP 403" in text:
                    if attempt == 0 and os.environ.get("DHAN_PIN") and os.environ.get("DHAN_TOTP_SECRET"):
                        relogin = True                    # a rejected shared token: log in again once
                        continue
                    raise ProviderError("Dhan rejected the token or the Data API plan is inactive "
                                        "(web.dhan.co -> Profile -> Trading & Data APIs)") from None
                if "HTTP 429" in text and attempt < 2:
                    time.sleep(3 * (attempt + 1))
                    continue
                raise
        raise ProviderError("Dhan request failed")

    # ----------------------------------------------------------------------------------- instruments
    def security(self, kind: str, symbol: str) -> Tuple[str, int]:
        """(exchange segment, security id) for a ZILLERS ticker part."""
        if kind == "INDEX":
            if symbol not in INDEX_IDS:
                raise ProviderError(f"Dhan has no mapping for index {symbol}")
            return "IDX_I", INDEX_IDS[symbol]
        if not self._ids:
            path = self.runtime / "dhan_nse.json"
            try:
                fresh = time.time() - path.stat().st_mtime < 86400
            except OSError:
                fresh = False
            if fresh:
                self._ids = json.loads(path.read_text(encoding="utf-8"))
            else:
                try:
                    self._ids = parse_master(download(MASTER_URL).decode("utf-8", "replace"))
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text(json.dumps(self._ids), encoding="utf-8")
                except ProviderError:
                    if not path.exists():
                        raise
                    self._ids = json.loads(path.read_text(encoding="utf-8"))
        if symbol not in self._ids:
            raise ProviderError(f"{symbol} is not in Dhan's NSE equity list")
        return "NSE_EQ", self._ids[symbol]

    # ---------------------------------------------------------------------------------------- quotes
    def _full(self, pairs: List[tuple]) -> Dict[tuple, Dict[str, Any]]:
        """Raw /marketfeed/quote rows keyed by (kind, symbol)."""
        body: Dict[str, List[int]] = {}
        back: Dict[Tuple[str, str], tuple] = {}
        for kind, sym in pairs:
            try:
                seg, sid = self.security(kind, sym)
            except ProviderError:
                continue
            body.setdefault(seg, []).append(sid)
            back[(seg, str(sid))] = (kind, sym)
        if not body:
            return {}
        d = self._call("/marketfeed/quote", body, kind="quote") or {}
        if str(d.get("status", "success")).lower() not in ("success", "ok"):
            raise ProviderError("Dhan: " + str(d.get("remarks") or d.get("errorMessage") or "quote refused")[:80])
        out = {}
        for seg, rows in (d.get("data") or {}).items():
            for sid, r in (rows or {}).items():
                key = back.get((seg, str(sid)))
                if key and isinstance(r, dict):
                    out[key] = r
        return out

    @staticmethod
    def _prev_close(r: Dict[str, Any]) -> Optional[float]:
        price, change = r.get("last_price"), r.get("net_change")
        if isinstance(price, (int, float)) and isinstance(change, (int, float)) and price - change > 0:
            return price - change
        close = (r.get("ohlc") or {}).get("close")
        return float(close) if isinstance(close, (int, float)) and close > 0 else None

    def _stamp(self, r: Dict[str, Any], received: float) -> Optional[float]:
        stamp = parse_time(r.get("last_trade_time"))
        if stamp is None and session(datetime.fromtimestamp(received, IST))["status"] == "Open" and r.get("volume"):
            stamp = received                              # live snapshot without a trade time: stamped on receipt
        return stamp

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        received = time.time()
        out = {}
        for key, r in self._full(pairs).items():
            price = r.get("last_price")
            prev = self._prev_close(r)
            out[key] = {"price": price, "stamp": self._stamp(r, received),
                        "change": (price / prev - 1) * 100 if isinstance(price, (int, float)) and prev else None,
                        "volume": r.get("volume")}
        return out

    def ohlc_rows(self, tickers: List[str]) -> Dict[str, list]:
        """Money-flow snapshot rows: {ticker: [price, open, high, low, prev_close, avg price, cumulative volume]}."""
        tickers = list(dict.fromkeys(tickers))
        out: Dict[str, list] = {}
        for i in range(0, len(tickers), self.quote_batch):
            chunk = tickers[i:i + self.quote_batch]
            got = self._full([split(t) for t in chunk])
            for t in chunk:
                r = got.get(split(t))
                if not r or not isinstance(r.get("last_price"), (int, float)) or r["last_price"] <= 0:
                    continue
                o = r.get("ohlc") or {}
                out[t] = [float(r["last_price"]), o.get("open") or None, o.get("high") or None, o.get("low") or None,
                          self._prev_close(r), r.get("average_price") or None, r.get("volume")]
        return out

    def depth(self, tick: str) -> Dict[str, Any]:
        r = self._full([split(tick)]).get(split(tick))
        if not r:
            raise ProviderError("Dhan returned no depth")
        d = r.get("depth") or {}
        bids = [(float(x["price"]), int(x["quantity"])) for x in d.get("buy", []) if (x.get("price") or 0) > 0]
        asks = [(float(x["price"]), int(x["quantity"])) for x in d.get("sell", []) if (x.get("price") or 0) > 0]
        return book(bids, asks, r.get("lower_circuit_limit"), r.get("upper_circuit_limit"), "Dhan")

    # --------------------------------------------------------------------------------------- history
    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        seg, sid = self.security(kind, symbol)
        instrument = "INDEX" if kind == "INDEX" else "EQUITY"
        rows: List[Dict[str, Any]] = []
        if tf >= 1440:
            cursor = start.date()
            while cursor <= end.date():
                chunk_end = min(end.date() + timedelta(days=1), cursor + timedelta(days=365))   # toDate is exclusive
                d = self._call("/charts/historical", {"securityId": str(sid), "exchangeSegment": seg,
                                                       "instrument": instrument, "expiryCode": 0, "oi": False,
                                                       "fromDate": cursor.isoformat(), "toDate": chunk_end.isoformat()})
                rows += self._parse(d, daily=True)
                cursor = chunk_end
            return rows
        if tf not in INTRADAY:
            raise ProviderError(f"Dhan has no {tf}-minute candles")
        cursor = start
        while cursor < end:
            chunk_end = min(end, cursor + timedelta(days=89))
            d = self._call("/charts/intraday", {"securityId": str(sid), "exchangeSegment": seg, "instrument": instrument,
                                                 "interval": INTRADAY[tf], "oi": False,
                                                 "fromDate": cursor.strftime("%Y-%m-%d %H:%M:%S"),
                                                 "toDate": chunk_end.strftime("%Y-%m-%d %H:%M:%S")})
            rows += self._parse(d, daily=False)
            cursor = chunk_end
        return rows

    @staticmethod
    def _parse(d: Any, daily: bool) -> List[Dict[str, Any]]:
        d = d or {}
        stamps = d.get("timestamp") or []
        cols = [d.get(k) or [] for k in ("open", "high", "low", "close", "volume")]
        out = []
        for i, ts in enumerate(stamps):
            try:
                o, h, l, c, v = (float(col[i]) for col in cols)
            except (IndexError, TypeError, ValueError):
                continue
            t = daily_stamp(datetime.fromtimestamp(float(ts), IST).date()) if daily else int(float(ts))
            out.append({"t": t, "o": o, "h": h, "l": l, "c": c, "v": v})
        return out

    # ---------------------------------------------------------------------------------------- status
    def status(self) -> Dict[str, Any]:
        """Token and Data API plan, from /profile (a non-trading call)."""
        d = self._call("/profile", kind="data", method="GET") or {}
        plan = str(d.get("dataPlan") or "").lower()
        if plan and plan not in ("active", "true"):
            raise ProviderError("Dhan Data API plan is not active (web.dhan.co -> Profile -> Trading & Data APIs)")
        expires = parse_time(d.get("tokenValidity"))
        return {"valid": True, "realtime": True, "provider": self.name, "expires": expires,
                "data_plan": d.get("dataPlan"), "data_valid_until": d.get("dataValidity")}
