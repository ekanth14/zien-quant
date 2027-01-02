"""Zerodha Kite: real-time NSE data through Zerodha's own Kite CLI (github.com/zerodha/kite-cli) and your Kite login.

There is no API plan and nothing goes in .env. Sign in once a day with `kite auth login` in your own terminal. The CLI
keeps the session in its own file, which ZILLERS never opens, and Kite ends every session around 06:00 IST.

Read only: the CLI can also place real orders, so _run() starts nothing but the commands in READS. The CLI gets no
broker keys either: it is started with the few environment variables in ENVIRONMENT.

Limits (Kite): one quote call a second with up to 500 instruments, three candle calls a second. Every ZILLERS process
shares one pace through runtime/kite.db. Quotes carry the day's OHLC, average price, circuit limits and 5-level depth.
Candles are asked for by instrument number, from Kite's public list (cached daily as a small NSE map).
"""
from __future__ import annotations

import csv
import io
import json
import os
import sqlite3
import subprocess
import time
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

from ..market import IST, session
from .angel import book
from .base import FullQuotes, Provider, ProviderError, SignedOut, cached_file, daily_stamp, download, shared_pace, split, ticker

MASTER_URL = "https://api.kite.trade/instruments/NSE"
READS = {("market", "quote"), ("historical", "candles"), ("doctor", "--no-live"), ("stream", "ticks")}
ENVIRONMENT = ("SYSTEMROOT", "SYSTEMDRIVE", "APPDATA", "LOCALAPPDATA", "USERPROFILE", "HOME", "TEMP", "TMP", "TMPDIR",
               "XDG_CONFIG_HOME", "XDG_CACHE_HOME", "KITE_CONFIG", "HTTPS_PROXY", "https_proxy", "SSL_CERT_FILE")
INDEX_NAMES = {"NIFTY50": "NIFTY 50", "NIFTYBANK": "NIFTY BANK", "INDIAVIX": "INDIA VIX", "NIFTYIT": "NIFTY IT",
               "NIFTYPHARMA": "NIFTY PHARMA", "NIFTYAUTO": "NIFTY AUTO", "NIFTYFMCG": "NIFTY FMCG",
               "NIFTYMETAL": "NIFTY METAL", "NIFTYREALTY": "NIFTY REALTY", "NIFTYENERGY": "NIFTY ENERGY",
               "NIFTYPSUBANK": "NIFTY PSU BANK", "NIFTYFINSERVICE": "NIFTY FIN SERVICE", "NIFTYMEDIA": "NIFTY MEDIA",
               "NIFTY500": "NIFTY 500"}
INTERVAL = {1: ("minute", 60), 5: ("5minute", 100), 15: ("15minute", 200), 60: ("60minute", 400),
            1440: ("day", 2000)}                         # (Kite's name, days it serves in one request)
QUOTE_GAP, CANDLE_GAP = 1.05, 0.36                       # seconds between calls, across every ZILLERS process
CLOCK_SLACK = 5                                          # seconds this PC's clock may run behind Kite's
TIMEOUT = 40                                             # seconds; the CLI gives up on Kite before this
SIGN_IN = "run `kite auth login` in your own terminal"


def find() -> Optional[str]:
    """The Kite CLI's full path, or None. Never looked up in the current folder."""
    name = "kite.exe" if os.name == "nt" else "kite"
    folders = [os.path.join(os.path.expanduser("~"), ".local", "bin"),
               os.path.join(os.environ.get("LOCALAPPDATA", ""), "Programs", "kite"),
               *os.environ.get("PATH", "").split(os.pathsep)]
    return next((p for p in (os.path.join(f, name) for f in folders if os.path.isabs(f)) if os.path.isfile(p)), None)


def parse_master(text: str) -> Dict[str, Tuple[str, int]]:
    """{ZILLERS symbol: (Kite's name, instrument number)} for NSE shares (EQ outranks BE / BZ) and "INDEX:<name>"."""
    out: Dict[str, Tuple[str, int]] = {}
    for r in csv.DictReader(io.StringIO(text)):
        name = (r.get("tradingsymbol") or "").strip()
        try:
            token = int(r["instrument_token"])
        except (KeyError, TypeError, ValueError):
            continue
        if r.get("segment") == "INDICES":
            out["INDEX:" + name] = (name, token)
        elif r.get("segment") == "NSE" and name:
            symbol, _, series = name.rpartition("-")
            if symbol and series in ("BE", "BZ"):
                out.setdefault(symbol, (name, token))
            elif not symbol or len(series) != 2:         # "-SG", "-N0", "-SM" ... are bonds and other series
                out[name] = (name, token)
    return out


def parse_time(value: Any) -> Optional[float]:
    """Kite's "2026-12-22 15:29:58" (IST) or "2026-12-22T09:15:00+0530" -> epoch; None if empty or before 2001."""
    try:
        dt = datetime.fromisoformat(str(value))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.replace(tzinfo=IST)).timestamp() if dt.year > 2000 else None


def last_reset(now: datetime) -> datetime:
    """The latest 06:00 IST: a session from before it has ended."""
    six = now.astimezone(IST).replace(hour=6, minute=0, second=0, microsecond=0)
    return six if now >= six else six - timedelta(days=1)


def not_ahead(stamp: float, now: float) -> float:
    """Kite's stamp, or this moment when the PC's clock runs slightly behind Kite's: a price from the "future" is refused as stale. A millisecond
    early, because a datetime taken in the same instant is cut to microseconds and so may come before `now`."""
    return now - .001 if 0 < stamp - now <= CLOCK_SLACK else stamp


class Kite(FullQuotes, Provider):
    name = "KITE"
    source = "KITE"
    realtime = True
    quote_batch = 500
    prompt_bars = True                   # final 0.2 s after the quarter hour (measured on 24 December 2026)

    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self._names: Dict[str, Tuple[str, int]] = {}
        self.exe = find()
        if not self.exe:
            raise ProviderError("Kite CLI is not installed (see docs/KITE_CONNECTION.md)")
        setup = self._run("doctor", "--no-live")
        if not ((setup.get("auth") or {}).get("access_token") or {}).get("present"):
            raise SignedOut("Kite is not signed in: " + SIGN_IN)
        try:
            signed_in = os.stat((setup.get("config") or {}).get("path") or "").st_mtime
        except OSError:
            return
        if signed_in < last_reset(datetime.now(IST)).timestamp():
            raise SignedOut("Kite's daily session has ended: " + SIGN_IN)

    # ------------------------------------------------------------------------------------------ calls
    def _run(self, group: str, command: str, *args: str) -> Any:
        """One read-only Kite CLI command and its JSON answer."""
        try:
            done = subprocess.run(self._command(group, command, *args), capture_output=True, timeout=TIMEOUT, **self._quiet())
        except subprocess.TimeoutExpired:
            raise ProviderError("Kite did not answer in time") from None
        except OSError as exc:
            raise ProviderError(f"Kite CLI could not start ({type(exc).__name__})") from None
        try:
            reply = json.loads(done.stdout)
        except ValueError:
            raise ProviderError(f"Kite CLI returned an unreadable response (exit {done.returncode})") from None
        self._refusal(reply)
        return reply

    def _command(self, group: str, command: str, *args: str) -> List[str]:
        if (group, command) not in READS:
            raise ProviderError("ZILLERS only reads market data from Kite")
        return [self.exe, "--json", group, command, *args]

    @staticmethod
    def _quiet() -> Dict[str, Any]:
        return dict(text=True, encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL,
                    env={k: os.environ[k] for k in ENVIRONMENT if k in os.environ},
                    creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))

    @staticmethod
    def _refusal(reply: Any) -> None:
        error = reply.get("error") if isinstance(reply, dict) and reply.get("ok") is False else None
        if error:
            kind, message = str(error.get("type")), str(error.get("message"))
            if kind in ("MissingSession", "TokenException") or "TokenException" in message or "session expired" in message:
                raise SignedOut("Kite is signed out: " + SIGN_IN)
            raise ProviderError("Kite: " + message[:100])

    def ticks(self, symbols: List[str], seconds: int = 7200) -> "Ticks":
        """The live ticks of these stocks for `seconds`, so that nothing runs on for long if ZILLERS is ended by force. "NIFTY50" and the other names in INDEX_NAMES are indices."""
        names = {}
        for symbol in symbols:
            try:
                names[self.instrument("INDEX" if symbol in INDEX_NAMES else "EQ", symbol)[1]] = symbol
            except ProviderError:
                continue
        if not names:
            raise ProviderError("Kite knows none of these stocks")
        return Ticks(self, names, self._command("stream", "ticks", "--mode", "full", "--limit", "0", "--timeout-seconds",
                                                str(int(seconds)), "--tokens", *map(str, names)))

    @staticmethod
    def _tick(r: Dict[str, Any]) -> Dict[str, Any]:
        bids, asks = ([[float(x["price"]), int(x["quantity"])] for x in (r.get("depth") or {}).get(side) or []
                       if (x.get("price") or 0) > 0] for side in ("buy", "sell"))
        stamp = not_ahead(r.get("exchange_time") or r.get("last_trade_time") or 0, time.time())
        return {"price": float(r["last_price"]), "stamp": float(stamp), "volume": float(r.get("volume") or 0),
                "bids": bids, "asks": asks}

    def _call(self, kind: str, group: str, command: str, *args: str) -> Any:
        return self._paced(kind, lambda: self._run(group, command, *args))

    def _paced(self, kind: str, ask: Callable[[], Any]) -> Any:
        """The answer in its turn; a rate-limit refusal (your own Kite windows share the limit) is tried twice more."""
        for attempt in range(3):
            self.runtime.mkdir(parents=True, exist_ok=True)
            with closing(sqlite3.connect(self.runtime / "kite.db", timeout=30, isolation_level=None)) as con:
                wait = shared_pace(con, kind, QUOTE_GAP if kind == "quote" else CANDLE_GAP)
            time.sleep(wait)
            try:
                return ask()
            except ProviderError as exc:
                if attempt == 2 or not ("HTTP 429" in str(exc) or "too many requests" in str(exc).lower()):
                    raise
                time.sleep(1 + attempt)

    # ------------------------------------------------------------------------------------ instruments
    def instrument(self, kind: str, symbol: str) -> Tuple[str, int]:
        """(Kite's name, instrument number) for a ZILLERS ticker part."""
        if kind == "INDEX" and symbol not in INDEX_NAMES:
            raise ProviderError(f"Kite has no mapping for index {symbol}")
        if not self._names:
            raw = cached_file(self.runtime / "kite_nse.json", 86400, lambda: json.dumps(
                parse_master(download(MASTER_URL).decode("utf-8", "replace"))).encode())
            self._names = {k: (v[0], v[1]) for k, v in json.loads(raw).items()}
        key = "INDEX:" + INDEX_NAMES[symbol] if kind == "INDEX" else symbol
        if key not in self._names:
            raise ProviderError(f"{symbol} is not in Kite's NSE list")
        return self._names[key]

    # ----------------------------------------------------------------------------------------- quotes
    def _full(self, pairs: List[tuple]) -> Dict[tuple, Dict[str, Any]]:
        """Full quote rows keyed by (kind, symbol)."""
        names = {}
        for kind, symbol in pairs:
            try:
                names["NSE:" + self.instrument(kind, symbol)[0]] = (kind, symbol)
            except ProviderError:
                continue
        if not names:
            return {}
        reply = self._quote_rows(list(names))
        return {names[k]: r for k, r in reply.items() if k in names and isinstance(r, dict)}

    def _quote_rows(self, names: List[str]) -> Dict[str, Any]:
        return self._call("quote", "market", "quote", *names)

    @staticmethod
    def _prev_close(r: Dict[str, Any]) -> Optional[float]:
        close = (r.get("ohlc") or {}).get("close")       # Kite leaves net_change at 0 in some quotes
        return float(close) if isinstance(close, (int, float)) and close > 0 else None

    def _quotes(self, pairs) -> Dict[tuple, Dict[str, Any]]:
        return self._read(self._full(pairs), time.time())

    def _read(self, rows, received) -> Dict[tuple, Dict[str, Any]]:
        out = {}
        for key, r in rows.items():
            price, prev = r.get("last_price"), self._prev_close(r)
            stamp = parse_time(r.get("last_trade_time")) or parse_time(r.get("timestamp"))
            out[key] = {"price": price, "stamp": stamp and not_ahead(stamp, received),
                        "change": (price / prev - 1) * 100 if isinstance(price, (int, float)) and prev else None,
                        "volume": r.get("volume")}
        return out

    def depth(self, tick: str) -> Dict[str, Any]:
        r = self._full([split(tick)]).get(split(tick))
        if not r:
            raise ProviderError("Kite returned no depth")
        return self._book(r)

    def order_facts(self, tick: str) -> Tuple[Dict[str, Any], Dict[str, Any], Optional[bool]]:
        """(order book, quote, whether trading has stopped) in one call. depth(), quotes() and halted() would wait their turn for one each."""
        stock, index = split(tick), split(ticker("INDEX", "NIFTY50"))
        rows, received = self._full([stock, index]), time.time()
        if stock not in rows:
            raise ProviderError("Kite returned no depth")
        quotes = self._read(rows, received)
        stopped = self._stopped(quotes.get(index)) if session(datetime.now(IST))["status"] == "Open" else True
        return self._book(rows[stock]), quotes[stock], stopped

    def depths(self, tickers: List[str]) -> Dict[str, Dict[str, Any]]:
        """Many order books, 500 in one call. A stock without buyers or sellers is left out."""
        out = {}
        for i in range(0, len(tickers), self.quote_batch):
            chunk = tickers[i:i + self.quote_batch]
            rows = self._full([split(t) for t in chunk])
            for t in chunk:
                try:
                    out[t] = self._book(rows[split(t)])
                except (KeyError, ProviderError):
                    continue
        return out

    def rows_and_books(self, tickers: List[str]) -> Tuple[Dict[str, list], Dict[str, Dict[str, Any]]]:
        rows, books = {}, {}
        for t, r in self._full_rows(tickers):
            rows[t] = self._ohlc(r)
            try:
                books[t] = self._book(r)
            except ProviderError:                            # nobody is buying or nobody is selling
                continue
        return rows, books

    @staticmethod
    def _book(r: Dict[str, Any]) -> Dict[str, Any]:
        bids, asks = ([(float(x["price"]), int(x["quantity"])) for x in (r.get("depth") or {}).get(side) or []
                       if (x.get("price") or 0) > 0] for side in ("buy", "sell"))
        return book(bids, asks, r.get("lower_circuit_limit"), r.get("upper_circuit_limit"), "Kite")

    # ---------------------------------------------------------------------------------------- history
    def _history(self, kind, symbol, tf, start, end) -> List[Dict[str, Any]]:
        if tf not in INTERVAL:
            raise ProviderError(f"Kite has no {tf}-minute candles")
        interval, span = INTERVAL[tf]
        token = self.instrument(kind, symbol)[1]
        cursor = start.replace(hour=0, minute=0, second=0, microsecond=0) if tf >= 1440 else start
        rows: List[Dict[str, Any]] = []
        while cursor < end:
            until = min(end, cursor + timedelta(days=span))
            rows += self._parse(self._candle_rows(token, interval, *(t.strftime("%Y-%m-%d %H:%M:%S") for t in (cursor, until))), tf)
            cursor = until + timedelta(seconds=1)
        return rows

    def _candle_rows(self, token: int, interval: str, since: str, until: str) -> List[list]:
        return self._call("candles", "historical", "candles", "--instrument-token", str(token), "--interval", interval,
                          "--from", since, "--to", until).get("candles") or []

    @staticmethod
    def _parse(candles: List[list], tf: int) -> List[Dict[str, Any]]:
        out = []
        for c in candles:
            stamp = parse_time(c[0]) if len(c) >= 6 else None
            if stamp is None:
                continue
            t = daily_stamp(datetime.fromtimestamp(stamp, IST).date()) if tf >= 1440 else int(stamp)
            out.append({"t": t, "o": c[1], "h": c[2], "l": c[3], "c": c[4], "v": float(c[5] or 0)})
        return out

    # ----------------------------------------------------------------------------------------- status
    def status(self) -> Dict[str, Any]:
        if not self.quotes(["NSE:NIFTY50-INDEX"]):
            raise ProviderError("Kite returned no NIFTY 50 price")
        ends = last_reset(datetime.now(IST)) + timedelta(days=1)
        return {"valid": True, "realtime": True, "provider": self.name, "expires": ends.timestamp()}


class Ticks:
    """(symbol, tick) as Kite sends them, about one a second for a busy stock, with the five best buyers and sellers. `close` ends it from
    any thread."""

    def __init__(self, kite: Kite, names: Dict[int, str], command: List[str]):
        self.kite, self.names = kite, names
        try:
            self.feed = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, **kite._quiet())
        except OSError as exc:
            raise ProviderError(f"Kite CLI could not start ({type(exc).__name__})") from None

    def __iter__(self) -> Iterator[Tuple[str, Dict[str, Any]]]:
        for line in self.feed.stdout:
            try:
                reply = json.loads(line)
            except ValueError:
                continue
            self.kite._refusal(reply)
            for r in reply if isinstance(reply, list) else [reply]:
                if isinstance(r, dict) and r.get("instrument_token") in self.names and (r.get("last_price") or 0) > 0:
                    yield self.names[r["instrument_token"]], self.kite._tick(r)

    def close(self) -> None:
        self.feed.kill()
        self.feed.wait()
