"""Shared provider plumbing: the broker interface the worker uses, ticker parsing, rate limits, archiving.

Every provider answers the same calls the fleet, controls and startup checks already make:
  quotes(tickers)        {ticker: {"price", "stamp", "change" (percent), "volume"}}
  history(symbol, tf, n) closed candles of the last n days (also written to the candle archive)
  depth(ticker)          best bid/ask, spread, depth within +/-0.2%, imbalance, circuit limits
  halted()               True / False / None (unknown) for the NSE cash market
  status()               {"valid", "realtime", "provider", "expires"}
Tickers use the FYERS form the code base already speaks: "NSE:RELIANCE-EQ", "NSE:NIFTY50-INDEX".

Secrets: credentials are read from the environment by the worker process only. Error messages never
contain request headers, tokens or URLs with credentials.
"""
from __future__ import annotations

import gzip
import json
import math
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from ..candle_archive import CandleArchive
from ..market import IST, RUNTIME, session

GZIP_MAGIC = bytes((0x1F, 0x8B))
INDICES = ("NIFTY50", "INDIAVIX", "NIFTYBANK", "NIFTYIT", "NIFTYPHARMA", "NIFTYAUTO", "NIFTYFMCG", "NIFTYMETAL",
           "NIFTYREALTY", "NIFTYENERGY", "NIFTYPSUBANK", "NIFTYFINSERVICE", "NIFTYMEDIA")


class ProviderError(ValueError):
    """A provider call that failed; the message is safe to show (no secrets)."""


class SignedOut(ProviderError):
    """The broker's login has ended: every further call fails the same way until you sign in again."""


def split(ticker: str) -> tuple:
    """("EQ", "RELIANCE") for "NSE:RELIANCE-EQ" or "RELIANCE"; ("INDEX", "NIFTY50") for "NSE:NIFTY50-INDEX"."""
    t = str(ticker).strip().upper()
    if t.startswith("NSE:"):
        t = t[4:]
    if t.endswith("-INDEX"):
        return "INDEX", t[:-6]
    if t.endswith("-EQ"):
        return "EQ", t[:-3]
    return ("INDEX", t) if t in INDICES else ("EQ", t)


def ticker(kind: str, symbol: str) -> str:
    return f"NSE:{symbol}-{'INDEX' if kind == 'INDEX' else 'EQ'}"


class Limiter:
    """At most `rate` calls per second across threads."""

    def __init__(self, rate: float):
        self.gap, self.next, self.lock = 1.0 / rate, 0.0, threading.Lock()

    def wait(self) -> None:
        with self.lock:
            now = time.monotonic()
            delay = self.next - now
            self.next = max(now, self.next) + self.gap
        if delay > 0:
            time.sleep(delay)


def shared_pace(con, kind: str, gap: float) -> float:
    """Take the next free slot for a `kind` of call, `gap` seconds after the last one, and return the seconds to wait for
    it. Every process that opens the same SQLite file (autocommit) shares the slots."""
    con.execute("CREATE TABLE IF NOT EXISTS pace(kind TEXT PRIMARY KEY, next REAL)")
    con.execute("BEGIN IMMEDIATE")
    row = con.execute("SELECT next FROM pace WHERE kind=?", (kind,)).fetchone()
    now = time.time()
    start = max(now, row[0] if row else 0.0)
    con.execute("INSERT OR REPLACE INTO pace VALUES(?,?)", (kind, start + gap))
    con.execute("COMMIT")
    return start - now


def http_json(name: str, url: str, *, method: str = "GET", headers: Optional[Dict[str, str]] = None,
              body: Any = None, timeout: float = 15.0, limit: int = 20_000_000) -> Any:
    data = json.dumps(body).encode() if body is not None else None
    hdrs = {"Accept": "application/json", "User-Agent": "Mozilla/5.0 (ZILLERS India research terminal)", **(headers or {})}
    if data is not None:
        hdrs["Content-Type"] = "application/json"
    try:
        with urlopen(Request(url, data=data, headers=hdrs, method=method), timeout=timeout) as r:  # noqa: S310
            raw = r.read(limit + 1)
            if r.headers.get("Content-Encoding") == "gzip" or raw[:2] == b"\x1f\x8b":
                raw = gzip.decompress(raw)
    except HTTPError as exc:
        raise ProviderError(f"{name} rejected the request (HTTP {exc.code})") from None
    except Exception as exc:
        raise ProviderError(f"{name} connection failed ({type(exc).__name__})") from None
    if len(raw) > limit:
        raise ProviderError(f"{name} response too large")
    try:
        return json.loads(raw)
    except ValueError:
        raise ProviderError(f"{name} returned an unreadable response") from None


def download(url: str, limit: int = 200_000_000, timeout: float = 60.0) -> bytes:
    """Public files (instrument masters, exchange reports); no credentials are ever sent."""
    try:
        with urlopen(Request(url, headers={"User-Agent": "Mozilla/5.0 (ZILLERS India research terminal)"}), timeout=timeout) as r:  # noqa: S310
            raw = r.read(limit + 1)
    except Exception as exc:
        raise ProviderError(f"Download failed ({type(exc).__name__})") from None
    if len(raw) > limit:
        raise ProviderError("Download too large")
    return gzip.decompress(raw) if raw[:2] == GZIP_MAGIC else raw


def cached_file(path: Path, max_age: float, fetch: Callable[[], bytes]) -> bytes:
    """Instrument masters: refreshed at most once per `max_age` seconds, old copy kept if the download fails."""
    try:
        if time.time() - path.stat().st_mtime < max_age:
            return path.read_bytes()
    except OSError:
        pass
    try:
        raw = fetch()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_bytes(raw)
        tmp.replace(path)
        return raw
    except Exception:
        if path.exists():
            return path.read_bytes()
        raise


def daily_stamp(day) -> int:
    """Daily bars are keyed at 09:15 IST of their session date (the archive's existing convention)."""
    return int(datetime(day.year, day.month, day.day, 9, 15, tzinfo=IST).timestamp())


def valid_bar(b: Dict[str, Any]) -> bool:
    try:
        o, h, l, c, v = (float(b[k]) for k in ("o", "h", "l", "c", "v"))
    except (KeyError, TypeError, ValueError):
        return False
    return all(math.isfinite(x) for x in (o, h, l, c, v)) and 0 < l <= min(o, c) <= max(o, c) <= h and v >= 0


class Provider:
    name = "BASE"
    source = "BASE"
    realtime = False
    history_rate = 2.0
    quote_batch = 50
    prompt_bars = False             # whether a finished candle can be read at once; the bots then ask right after a quarter hour
    ticks = None                    # a provider that sends every tick has a method here (kite.py), for the fast desk

    def __init__(self, runtime: Path = RUNTIME):
        self.runtime = Path(runtime)
        self.archive = CandleArchive(str(self.runtime / "candles.db"))
        self.limiter = Limiter(self.history_rate)

    # ---- implemented per provider
    def _history(self, kind: str, symbol: str, tf: int, start: datetime, end: datetime) -> List[Dict[str, Any]]:
        raise NotImplementedError

    def _quotes(self, pairs: List[tuple]) -> Dict[tuple, Dict[str, Any]]:
        raise NotImplementedError

    def depth(self, tick: str) -> Dict[str, Any]:
        raise ProviderError(f"{self.name} does not provide market depth")

    def status(self) -> Dict[str, Any]:
        return {"valid": True, "realtime": self.realtime, "provider": self.name, "expires": None}

    # ---- shared
    def quotes(self, tickers: Iterable[str]) -> Dict[str, Dict[str, Any]]:
        tickers = list(dict.fromkeys(tickers))
        out: Dict[str, Dict[str, Any]] = {}
        for i in range(0, len(tickers), self.quote_batch):
            chunk = tickers[i:i + self.quote_batch]
            got = self._quotes([split(t) for t in chunk])
            for t in chunk:
                q = got.get(split(t))
                if q and isinstance(q.get("price"), (int, float)) and q["price"] > 0 and math.isfinite(q["price"]):
                    out[t] = {"price": float(q["price"]), "stamp": q.get("stamp"), "change": q.get("change"),
                              "volume": q.get("volume")}
        return out

    def history(self, symbol: str, tf: int, days: int) -> List[Dict[str, Any]]:
        kind, sym = split(symbol)
        now = datetime.now(IST)
        rows = self._rows(kind, sym, int(tf), now - timedelta(days=int(days)), now)
        for b in rows:
            dt = datetime.fromtimestamp(b["t"], IST)
            end = dt.replace(hour=15, minute=35) if tf >= 1440 else dt + timedelta(minutes=tf)
            b["closed"] = end <= now
        closed = [b for b in rows if b["closed"]]
        archive_symbol = sym if kind == "EQ" else ticker("INDEX", sym)
        if closed:
            self.archive.archive_closed_candles(archive_symbol, tf, closed, source=self.source)
        return closed

    def _rows(self, kind, sym, tf, start, now) -> List[Dict[str, Any]]:
        return sorted((b for b in self._history(kind, sym, tf, start, now) if valid_bar(b)), key=lambda b: b["t"])

    def forming(self, symbol: str, tf: int) -> Optional[Dict[str, Any]]:
        """The candle that is still being built. Never archived, and no order is based on it alone."""
        now = datetime.now(IST)
        opened = now.replace(hour=9, minute=15, second=0, microsecond=0)
        if now <= opened:
            return None
        rows = self._rows(*split(symbol), int(tf), opened, now)      # from the open: Kite counts today's candles from the second it is asked for
        return rows[-1] if rows and rows[-1]["t"] + 60 * int(tf) > now.timestamp() else None

    def halted(self) -> Optional[bool]:
        """Trading-activity proxy for providers without a market-status call: during the session the
        market counts as running only while NIFTY 50 keeps printing (last tick under 2 minutes old)."""
        if session(datetime.now(IST))["status"] != "Open":
            return True
        return self._stopped(self.quotes([ticker("INDEX", "NIFTY50")]).get(ticker("INDEX", "NIFTY50")))

    @staticmethod
    def _stopped(index: Optional[Dict[str, Any]]) -> Optional[bool]:
        if not index or not index.get("stamp"):
            return None
        return not (0 <= time.time() - index["stamp"] <= 120)

    def call(self, path: str, query=None):
        raise ProviderError(f"{self.name} has no raw '{path}' call")

    def stream(self, tickers: List[str], on_tick: Callable[[Dict[str, Dict[str, Any]]], None],
               stop: threading.Event, every: float = 2.0) -> None:
        """Live prices by polling quotes (works the same for every provider; WebSocket feeds can replace it)."""
        while not stop.is_set():
            try:
                on_tick(self.quotes(tickers))
            except ProviderError:
                pass
            stop.wait(every)


class FullQuotes:
    """Money-flow rows for providers whose full quote (_full) carries the day's OHLC and average price."""

    def ohlc_rows(self, tickers: List[str]) -> Dict[str, list]:
        """{ticker: [price, open, high, low, prev_close, avg price, cumulative volume]}."""
        return {t: self._ohlc(r) for t, r in self._full_rows(tickers)}

    def rows_and_books(self, tickers: List[str]) -> Tuple[Dict[str, list], Dict[str, Dict[str, Any]]]:
        """ohlc_rows, and the order books that came in the same answers. Most providers would need more calls for those: none."""
        return self.ohlc_rows(tickers), {}

    def _full_rows(self, tickers: List[str]):
        tickers = list(dict.fromkeys(tickers))
        for i in range(0, len(tickers), self.quote_batch):
            chunk = tickers[i:i + self.quote_batch]
            got = self._full([split(t) for t in chunk])
            for t in chunk:
                r = got.get(split(t))
                if r and isinstance(r.get("last_price"), (int, float)) and r["last_price"] > 0:
                    yield t, r

    def _ohlc(self, r: Dict[str, Any]) -> list:
        o = r.get("ohlc") or {}
        return [float(r["last_price"]), o.get("open") or None, o.get("high") or None, o.get("low") or None,
                self._prev_close(r), r.get("average_price") or None, r.get("volume")]
