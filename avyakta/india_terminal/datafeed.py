"""The data worker: `python -m india_terminal datafeed` (multi-provider plan, "single Avyakta data worker").

The one owner of live-feed connections (Dhan allows 5 per user, Angel One 3 per client code: one each here). It runs
only while the owner has switched the multi-provider mode on with a provider's "stream" route in shadow or active,
and only during NSE trading hours. The web server starts and stops it (__main__.datafeed_supervisor).

  * Monitored set (open paper positions, the fleet's chosen stocks, the Desk's charts, at most 50): full packets with
    the five-level book; a stored observation at most every 5 s per stock plus the latest view.
  * Broad set (Dhan only: the universe, up to market_data.stream.max_instruments): quote packets into the latest view
    only, for the scanner and the market overview.
  * Shadow comparisons: every 5 s each monitored stock's newest feed price is compared with the newest FYERS
    observation received within 2 s of it (comparisons table; repeated disagreement suspends new entries).
  * Status for System -> Data providers: datafeed.json (connections, subscriptions, last message, recovering
    instruments, the detected clock basis), never a credential.
In "active" the router (providers/multi.py) serves fresh feed observations to marks, entries and the scanner before
it spends a REST request; in "shadow" they are only stored and compared.
"""
from __future__ import annotations

import threading
import time
from typing import Dict, List

from . import marketdata as md
from . import mdconfig, service
from .fyers_limits import trading_hours

MONITORED_MAX = 50
OBS_EVERY = 5.0


def watch_sets(max_broad: int) -> tuple:
    held = []
    try:
        from .ledger import Ledger
        held = [p["symbol"] for p in Ledger().positions()]
    except Exception:
        pass
    fleet = (service.read("fleet.json", {}) or {}).get("symbols") or []
    charts = [r.get("symbol") for r in (service.read("chart_watch.json", {}) or {}).values() if isinstance(r, dict)]
    monitored = [f"NSE:{s}-EQ" for s in dict.fromkeys([*held, *fleet, *[c for c in charts if c]])][:MONITORED_MAX]
    broad = [f"NSE:{u['symbol']}-EQ" for u in (service.universe().get("symbols") or [])[:max_broad]]
    return monitored, ["NSE:NIFTY50-INDEX", "NSE:INDIAVIX-INDEX", *broad]


class Publisher:
    """Collects feed observations and writes them in batches (one transaction a second)."""

    def __init__(self, store):
        self.store = store
        self.lock = threading.Lock()
        self.latest: Dict[str, dict] = {}
        self.rows: List[dict] = []
        self.last_row: Dict[tuple, float] = {}
        self.monitored: set = set()

    def __call__(self, obs: dict) -> None:
        with self.lock:
            key = (obs["instrument_id"], obs["source"])
            self.latest[f"{key}"] = obs
            if obs["ticker"] in self.monitored and obs["received_at"] - self.last_row.get(key, 0) >= OBS_EVERY:
                self.rows.append(obs)
                self.last_row[key] = obs["received_at"]

    def flush(self) -> None:
        with self.lock:
            latest, rows = list(self.latest.values()), self.rows
            self.latest, self.rows = {}, []
        if rows:
            self.store.record_many(rows, "stream")
        if latest:
            self.store.publish_latest(latest)


def compare_with_primary(store, tickers: List[str], providers: List[str], primary: str = "FYERS") -> int:
    """Feed price vs the primary's newest observation when both arrived within 2 s (like-with-like by receipt time,
    since FYERS REST quotes carry no exchange event time)."""
    n = 0
    latest = store.latest([md.instrument_id(t) for t in tickers], "quote", [primary, *providers])
    now = time.time()
    for iid, rows in latest.items():
        a = next((r for r in rows if r["source"] == primary), None)
        if a is None or now - (a.get("received_at") or 0) > 10:
            continue
        for b in rows:
            if b["source"] == primary:
                continue
            cmp = md.compare(a, b, "ltp")
            if cmp.get("comparable"):
                store.record_comparison(cmp, a.get("observation_id"), b.get("observation_id"), "stream")
                n += 1
    return n


def single_instance(path):
    """An exclusive lock for the one data worker (Dhan allows 5 feed connections per user, Angel One 3 per client
    code): a second copy, e.g. started by a restarted web server while the first still runs, exits at once."""
    import fcntl
    path.parent.mkdir(parents=True, exist_ok=True)
    handle = open(path, "a+")
    try:
        fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        handle.close()
        return None
    return handle


def main() -> None:
    from . import providers
    from .env_loader import load_dotenv
    from .market import ROOT, RUNTIME
    from .obsstore import store as get_store
    lock = single_instance(RUNTIME / "datafeed.lock")
    if lock is None:
        print("Another data worker is already running", flush=True)
        return
    load_dotenv(ROOT / ".env")
    st = get_store()
    pub = Publisher(st)
    streams: Dict[str, object] = {}
    threads: Dict[str, threading.Thread] = {}
    last_watch = last_cmp = last_status = 0.0
    errors: Dict[str, str] = {}
    idle_since = None
    print("Avyakta data worker", flush=True)
    while True:
        s = mdconfig.settings()
        want = {p: mdconfig.route_state(p, "stream", s) for p in mdconfig.STREAMING}   # providers with a feed client
        want = {p: v for p, v in want.items() if v != "off"}
        if not want:
            # switched off (or orphaned by a stopped web server): leave after two minutes instead of lingering
            idle_since = idle_since or time.time()
            if time.time() - idle_since > 120:
                for stream in streams.values():
                    stream.stop.set()
                service.write("datafeed.json", {"pid": None, "stamp": time.time(), "stopped": "no live-feed route on"})
                return
        else:
            idle_since = None
        open_now = trading_hours()
        for p in list(streams):
            if p not in want or not open_now:
                streams[p].stop.set()
                streams.pop(p)
                threads.pop(p, None)
        if want and open_now:
            for p in want:
                if p in streams or errors.get(p, "").startswith("keys"):
                    continue
                try:
                    prov = providers._make(p)
                except Exception as exc:
                    errors[p] = "keys missing or provider unavailable: " + type(exc).__name__
                    continue
                from .feeds import AngelStream, DhanStream
                streams[p] = (DhanStream if p == "DHAN" else AngelStream)(prov, pub)
                threads[p] = threading.Thread(target=streams[p].run, name=f"feed-{p}", daemon=True)
                last_watch = 0.0
            now = time.time()
            if now - last_watch >= 30:
                monitored, broad = watch_sets(int(s["stream"].get("max_instruments", 1500)))
                pub.monitored = set(monitored)
                for p, stream in streams.items():
                    cap = int(s["stream"].get("angel_max", 50)) if p == "ANGEL" else int(s["stream"].get("max_instruments", 1500))
                    stream.want((monitored + ([] if p == "ANGEL" else broad))[:cap])
                    if not threads[p].is_alive() and not stream.stats.get("fatal"):
                        threads[p] = threading.Thread(target=stream.run, name=f"feed-{p}", daemon=True)
                        threads[p].start()
                last_watch = now
            try:
                pub.flush()
            except Exception as exc:
                errors["store"] = type(exc).__name__
            if now - last_cmp >= 5 and pub.monitored:
                try:
                    compare_with_primary(st, sorted(pub.monitored), list(streams))
                except Exception as exc:
                    errors["compare"] = type(exc).__name__
                last_cmp = now
        if time.time() - last_status >= 5:
            service.write("datafeed.json", {
                "pid": __import__("os").getpid(), "stamp": time.time(), "session_open": open_now, "wanted": want,
                "streams": {p: {**stream.stats, "clock_basis": stream.clock.basis,
                                "subscribed_now": len(stream.subscribed)} for p, stream in streams.items()},
                "errors": errors})
            last_status = time.time()
        time.sleep(1.0 if streams else 15.0)
