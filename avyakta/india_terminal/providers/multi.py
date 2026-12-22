"""Multi-provider market data (plan section 3): FYERS stays the primary; Angel One and Dhan join route by route.

MultiProvider answers the same calls every caller already makes (quotes, depth, history, halted, status), so the
fleet, the market sweep, the chart feed and the backfills keep their code and response shapes. What a request is for
comes from marketdata.USE (exit / book / mark / entry / scanner / chart / backfill); the route and the quota priority
follow from it:

  use                  route     order
  mark, exit, entry    marks     live-feed cache (data worker) -> lead (Upstox) -> primary -> active failovers
  book (depth reads)   books     lead (Upstox) -> primary -> active failovers; one complete book from ONE source per fill
  scanner, chart       scanner   live-feed cache -> active scanner providers (Upstox: 500 a request, first) -> primary
  backfill, history    history   active history providers (Upstox first, mdconfig.PREFERRED) -> primary
  decision bars        history   lead (Upstox) when it already holds the newest closed bar -> primary

Shadow routes never change an answer: after the primary replied, a background worker asks each shadow provider for
the same instruments (own quota, priority "shadow"), stores both observations and the comparison, and marks an
instrument whose prices keep disagreeing (entry_ok() then refuses new entries in it until a fresh check agrees).
Every returned quote / depth carries its provider, receipt and exchange clocks and an observation id.
"""
from __future__ import annotations

import collections
import random
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .. import fyers_limits, mdconfig, quota
from .. import marketdata as md
from ..market import RUNTIME
from .base import Provider, ProviderError, split, ticker

ROUTE_OF = {"mark": "marks", "exit": "marks", "entry": "marks", "general": "marks", "book": "books",
            "scanner": "scanner", "chart": "scanner", "backfill": "history", "shadow": "marks"}
PRIMARY_FAILURES = (fyers_limits.FyersDataBusy, ValueError, OSError, RuntimeError)


class Coalescer:
    """Identical in-flight requests in this process share one reply (counted as 'coalesced')."""

    def __init__(self, runtime=None):
        self.runtime = runtime
        self.lock = threading.Lock()
        self.flight: Dict[Any, Tuple[threading.Event, dict]] = {}

    def run(self, key, fn: Callable, provider: str, endpoint: str, wait: float = 15.0):
        with self.lock:
            hit = self.flight.get(key)
            if hit is None:
                hit = (threading.Event(), {})
                self.flight[key] = hit
                owner = True
            else:
                owner = False
        ev, box = hit
        if not owner:
            if ev.wait(wait) and "value" in box:
                quota.count(provider, endpoint, "coalesced", runtime=self.runtime)
                return box["value"]
            if "error" in box:
                raise box["error"]
            return fn()
        try:
            box["value"] = fn()
            return box["value"]
        except BaseException as exc:
            box["error"] = exc
            raise
        finally:
            ev.set()
            with self.lock:
                self.flight.pop(key, None)


class ShadowWorker(threading.Thread):
    """Background comparisons for shadow routes. A bounded queue (oldest dropped) so a broad sweep can never starve the
    held stocks; a task older than max_task_age_s is skipped instead of producing non-comparable noise."""

    def __init__(self, owner: "MultiProvider"):
        super().__init__(name="market-data-shadow", daemon=True)
        self.owner = owner
        s = owner.settings()
        self.queue: collections.deque = collections.deque(maxlen=int(s["shadow"].get("queue", 64)))
        self.ready = threading.Event()
        self.stats = collections.Counter()

    def submit(self, task: dict) -> None:
        if len(self.queue) == self.queue.maxlen:
            self.stats["dropped"] += 1
        self.queue.append(task)
        self.ready.set()

    def run(self) -> None:
        while True:
            self.ready.wait(5)
            self.ready.clear()
            while self.queue:
                try:
                    self.owner._shadow_task(self.queue.popleft(), self.stats)
                except Exception:
                    self.stats["errors"] += 1


class MultiProvider(Provider):
    def __init__(self, primary: Provider, secondaries: Dict[str, Provider], runtime=RUNTIME,
                 settings: Optional[Callable[[], dict]] = None, store=None, start_worker: bool = True):
        self.primary = primary
        self.secondaries = dict(secondaries)
        self.runtime = runtime
        self.name, self.source, self.realtime = primary.name, primary.source, primary.realtime
        self.archive = primary.archive
        self.settings = settings or mdconfig.settings
        if store is None:
            from ..obsstore import store as default_store
            store = default_store(runtime)
        self.store = store
        self.coalescer = Coalescer(runtime)
        self.selector = md.Selector([primary.name, "UPSTOX", "DHAN", "ANGEL"], float(self.settings().get("hysteresis_s", 30)))
        self.shadow = ShadowWorker(self)
        self.started = False
        if start_worker:
            self._start()
        self.last_route: Dict[str, str] = {}

    def _start(self) -> None:
        if not self.started:
            self.shadow.start()
            self.started = True

    # ---------------------------------------------------------------------------------- routing helpers
    def _route(self) -> Tuple[str, str]:
        use = md.current_use()
        return use, ROUTE_OF.get(use, "marks")

    def _states(self, route: str) -> Tuple[List[str], List[str]]:
        s = self.settings()
        active = [p for p in mdconfig.providers_for(route, "active", s) if p in self.secondaries]
        shadow = [p for p in mdconfig.providers_for(route, "shadow", s) if p in self.secondaries]
        return active, shadow

    def _stream_cache(self, tickers: List[str], use: str) -> Dict[str, dict]:
        """Fresh observations the data worker's live feeds published (stream route active), no request spent."""
        active = [p for p in mdconfig.providers_for("stream", "active", self.settings()) if p in self.secondaries]
        if not active or not tickers:
            return {}
        try:
            latest = self.store.latest([md.instrument_id(t) for t in tickers], "quote", active)
        except Exception:
            return {}
        out, now = {}, time.time()
        for t in tickers:
            best, _ = self.selector.choose(md.instrument_id(t), latest.get(md.instrument_id(t), []), use, now)
            if best is not None:
                out[t] = best
        if out:
            for p in {o["source"] for o in out.values()}:
                quota.count(p, "stream", "cached", sum(1 for o in out.values() if o["source"] == p), runtime=self.runtime)
        return out

    def _secondary_snapshot(self, name: str, tickers: List[str], priority: str) -> Dict[str, dict]:
        p = self.secondaries[name]
        key = (name, "snapshot", frozenset(tickers))
        return self.coalescer.run(key, lambda: p.snapshot(tickers, priority=priority), name, "snapshot")

    # ---------------------------------------------------------------------------------- quotes
    def quotes(self, tickers):
        tickers = list(dict.fromkeys(tickers))
        use, route = self._route()
        active, shadow = self._states(route)
        out: Dict[str, dict] = {}
        used: Dict[str, str] = {}
        for t, o in self._stream_cache(tickers, use).items():
            out[t], used[t] = md.to_legacy(o), o["source"]
        missing = [t for t in tickers if t not in out]
        if route == "scanner":
            for name in active:
                if not missing:
                    break
                try:
                    got = self._secondary_snapshot(name, missing, use)
                except PRIMARY_FAILURES:
                    continue
                for t, o in got.items():
                    ok, _, _ = md.validate(o, time.time(), use)
                    if ok:
                        out[t], used[t] = md.to_legacy(o), name
                missing = [t for t in tickers if t not in out]
        if route == "marks" and missing:
            # lead providers (mdconfig "lead", Upstox) answer before FYERS: FYERS becomes the backup
            for name in [n for n in mdconfig.lead_for("marks", self.settings()) if n in self.secondaries]:
                try:
                    got = self._secondary_snapshot(name, missing, use)
                except PRIMARY_FAILURES:
                    continue
                for t, o in got.items():
                    ok, _, _ = md.validate(o, time.time(), use)
                    if ok and t not in out:
                        out[t], used[t] = md.to_legacy(o), name
                missing = [t for t in tickers if t not in out]
                if not missing:
                    break
        primary_obs: Dict[str, dict] = {}
        error = None
        if missing:
            try:
                got = self.primary.quotes(missing)
                for t, q in got.items():
                    out[t], used[t] = {**q, "provider": self.primary.name, "source": q.get("source") or self.primary.name}, self.primary.name
                    primary_obs[t] = md.from_legacy(self.primary.name, "quotes", t, q,
                                                    stamp_is="receipt" if self.primary.name == "FYERS" else "feed")
            except PRIMARY_FAILURES as exc:
                error = exc
            missing = [t for t in tickers if t not in out]
        if missing and route in ("marks", "scanner"):
            for name in active if route == "marks" else []:
                try:
                    got = self._secondary_snapshot(name, missing, use)
                except PRIMARY_FAILURES:
                    continue
                for t, o in got.items():
                    ok, _, _ = md.validate(o, time.time(), use)
                    if ok and t not in out:
                        out[t], used[t] = md.to_legacy(o), name
                missing = [t for t in tickers if t not in out]
                if not missing:
                    break
        if error is not None and not out:
            raise error
        for t in out:
            self.last_route[t] = used.get(t, "?")
        if primary_obs and (shadow or active):
            self.shadow.submit({"kind": "quote", "use": use, "route": route, "providers": shadow,
                                "primary": primary_obs, "at": time.time()})
        elif primary_obs and self.settings()["mode"] == "multi":
            self.shadow.submit({"kind": "record", "primary": primary_obs, "use": use, "at": time.time()})
        return out

    def _quotes(self, pairs):
        return {split(t): q for t, q in self.quotes([ticker(k, s) for k, s in pairs]).items()}

    # ---------------------------------------------------------------------------------- books
    def depth(self, tick: str) -> Dict[str, Any]:
        use = md.current_use()
        use = use if use in ("exit", "book", "entry") else "book"
        active, shadow = self._states("books")
        error = None
        for name in [n for n in mdconfig.lead_for("books", self.settings()) if n in self.secondaries]:
            try:
                o = self._secondary_snapshot(name, [tick], use).get(ticker(*split(tick)))
            except PRIMARY_FAILURES:
                continue
            if o is not None and md.validate(o, time.time(), "book")[0]:
                try:
                    self.store.record(o, use)
                except Exception:
                    pass
                return md.to_depth(o)
        try:
            d = self.primary.depth(tick)
            d = {**d, "provider": d.get("provider") or self.primary.name}
            d.setdefault("source_label", f"{md.SOURCE_LABEL.get(self.primary.name, self.primary.name)} depth")
            obs = depth_observation(self.primary.name, tick, d)
            d["observation_id"] = md.observation_id(obs)
            obs["observation_id"] = d["observation_id"]
            if shadow or active or self.settings()["mode"] == "multi":
                self.shadow.submit({"kind": "book", "use": use, "route": "books", "providers": shadow,
                                    "primary": {ticker(*split(tick)): obs}, "at": time.time()})
            return d
        except PRIMARY_FAILURES as exc:
            error = exc
        for name in active:
            try:
                o = self._secondary_snapshot(name, [tick], use).get(ticker(*split(tick)))
            except PRIMARY_FAILURES:
                continue
            if o is None:
                continue
            ok, _, why = md.validate(o, time.time(), "book")
            if not ok:
                continue
            try:
                self.store.record(o, use)
            except Exception:
                pass
            return md.to_depth(o)
        raise error

    # ---------------------------------------------------------------------------------- history
    def history(self, symbol, tf, days, fresh=False):
        use, _ = self._route()
        active, shadow = self._states("history")
        bulk = use in ("backfill", "chart", "general")
        lead = mdconfig.lead_for("history", self.settings())
        for name in (active if bulk else [n for n in active if n in lead]):
            try:
                rows = self.secondaries[name].history(symbol, tf, days)
            except PRIMARY_FAILURES:
                continue
            if rows and (bulk or has_latest_bar(rows, tf)):
                return rows
        rows = self.primary.history(symbol, tf, days, fresh=fresh)
        if shadow and rows and use in ("backfill", "chart", "general", "entry"):
            self.shadow.submit({"kind": "history", "symbol": symbol, "tf": int(tf), "days": min(int(days), 5),
                                "providers": shadow, "primary_rows": rows[-30:], "at": time.time()})
        return rows

    # ---------------------------------------------------------------------------------- the rest
    def halted(self):
        return self.primary.halted()

    def status(self):
        st = dict(self.primary.status())
        st["multi"] = {"secondaries": sorted(self.secondaries), "mode": self.settings()["mode"]}
        return st

    def call(self, path, query=None):
        return self.primary.call(path, query)

    def entry_ok(self, symbol: str) -> Tuple[bool, Optional[str]]:
        """False while the instrument's prices from two providers keep disagreeing (shadow or active comparisons)."""
        try:
            sus = self.store.suspended(md.instrument_id(symbol))
        except Exception:
            return True, None
        if not sus:
            return True, None
        return False, (f"DATA_DISAGREEMENT: {sus.get('a_source')} {sus.get('a')} vs {sus.get('b_source')} {sus.get('b')} "
                       f"({sus.get('count')} checks)")

    def data_health(self) -> Dict[str, Any]:
        return {"mode": self.settings()["mode"], "secondaries": sorted(self.secondaries),
                "shadow_queue": len(self.shadow.queue), "shadow": dict(self.shadow.stats)}

    # ---------------------------------------------------------------------------------- shadow worker
    def _shadow_task(self, task: dict, stats: collections.Counter) -> None:
        if task["kind"] == "record":
            self.store.record_many(list(task["primary"].values()), task.get("use"))
            stats["recorded"] += len(task["primary"])
            return
        if task["kind"] == "history":
            return self._shadow_history(task, stats)
        prim = task["primary"]
        self.store.record_many(list(prim.values()), task.get("use"))
        stats["recorded"] += len(prim)
        if time.time() - task["at"] > float(self.settings()["shadow"].get("max_task_age_s", 1.5)):
            stats["skipped_late"] += 1
            return
        for name in task.get("providers") or []:
            p = self.secondaries.get(name)
            if p is None:
                continue
            batch = getattr(p, "quote_batch", 50)
            tickers = sample(list(prim), min(batch, int(self.settings()["shadow"].get("symbols", 30)) if batch < 100 else batch))
            token = fyers_limits.MAX_WAIT.set(2.0)
            try:
                with md.using("shadow"):
                    got = p.snapshot(tickers, priority="shadow")
            except (quota.QuotaBusy, fyers_limits.FyersDataBusy):
                stats["deferred"] += 1
                continue
            except (ProviderError, ValueError, OSError, RuntimeError):
                stats["provider_errors"] += 1
                continue
            finally:
                fyers_limits.MAX_WAIT.reset(token)
            self.store.record_many(list(got.values()), "shadow")
            for t, o in got.items():
                a = prim.get(t)
                if a is None:
                    continue
                fields = ("bid", "ask") if task["kind"] == "book" else ("ltp",)
                for f in fields:
                    cmp = md.compare(a, o, f)
                    sus = self.store.record_comparison(cmp, a.get("observation_id"), o.get("observation_id"), task.get("use"))
                    stats["compared"] += 1
                    if sus:
                        stats["disagreements"] += 1

    def _shadow_history(self, task: dict, stats: collections.Counter) -> None:
        prim = {int(b["t"]): b for b in task["primary_rows"]}
        tk = ticker(*split(task["symbol"]))
        for name in task.get("providers") or []:
            p = self.secondaries.get(name)
            token = fyers_limits.MAX_WAIT.set(5.0)
            try:
                with md.using("shadow"):
                    rows = p.history(task["symbol"], task["tf"], task["days"])
            except (quota.QuotaBusy, fyers_limits.FyersDataBusy, ProviderError, ValueError, OSError, RuntimeError):
                stats["deferred"] += 1
                continue
            finally:
                fyers_limits.MAX_WAIT.reset(token)
            for b in rows:
                a = prim.get(int(b["t"]))
                if a is None:
                    continue
                ba = md.bar(self.primary.name, tk, task["tf"], a["t"], a["o"], a["h"], a["l"], a["c"], a["v"])
                bb = md.bar(name, tk, task["tf"], b["t"], b["o"], b["h"], b["l"], b["c"], b["v"])
                cmp = md.compare_bars(ba, bb)
                if cmp.get("comparable"):
                    self.store.record_comparison({"instrument_id": ba["instrument_id"], "field": f"bar{task['tf']}m",
                                                  "a_source": self.primary.name, "b_source": name, "basis": "bar_boundary",
                                                  "dt": 0, "a": a["c"], "b": b["c"], "diff": abs(a["c"] - b["c"]),
                                                  "diff_ticks": max(cmp["ohlc_ticks"].values()), "threshold": 0.5,
                                                  "agree": cmp["exact"], "comparable": True,
                                                  "why": f"volume gap {cmp['volume_gap']:.1%}"}, use="shadow", track=False)
                    stats["bars_compared"] += 1


def has_latest_bar(rows, tf: int, now: Optional[float] = None) -> bool:
    """For a decision (signals, stops): does a secondary's reply already hold the newest completed bar? If the provider
    has not published it yet, FYERS answers instead, so a late bar never feeds a decision."""
    if not rows or int(tf) >= 1440:
        return bool(rows)
    now = time.time() if now is None else now
    from ..market import IST, session
    from datetime import datetime
    if session(datetime.fromtimestamp(now, IST)).get("status") != "Open":
        return True
    span = int(tf) * 60
    newest_start = int(now // span) * span - span           # the bar that closed at the last boundary
    return int(rows[-1]["t"]) >= newest_start


def depth_observation(source: str, tick: str, d: Dict[str, Any]) -> Dict[str, Any]:
    """A provider depth reply (FYERS shape) as a book observation, keeping its clocks."""
    q = md.quote(source, "depth", tick, received_at=d.get("received_at") or time.time(),
                 exchange_trade_at=d.get("exchange_trade_at"), exchange_feed_at=d.get("exchange_feed_at"),
                 lower=d.get("lower") or None, upper=d.get("upper") if d.get("upper") and d.get("upper") < 1e11 else None)
    bids = d.get("bids") or ([(d.get("bid"), None)] if d.get("bid") else [])
    asks = d.get("asks") or ([(d.get("ask"), None)] if d.get("ask") else [])
    return md.book(q, bids, asks)


def sample(tickers: List[str], n: int, seed: Optional[int] = None) -> List[str]:
    """Up to n instruments: the first ones given (held stocks and the most liquid come first in every caller's list),
    the tail end (illiquid names) and a random middle, so the shadow set mixes large-cap and illiquid cases."""
    if len(tickers) <= n:
        return list(tickers)
    head = tickers[: n // 3]
    tail = tickers[-(n // 3):]
    middle = [t for t in tickers if t not in head and t not in tail]
    rnd = random.Random(seed)
    return head + rnd.sample(middle, n - len(head) - len(tail)) + tail
