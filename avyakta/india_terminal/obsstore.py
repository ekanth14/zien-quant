"""Additive per-source observation store (multi-provider plan, sections 3 and 5): work/runtime/market_observations.db.

* observations  every stored quote / book with an immutable id (UPDATE is refused by a trigger). Simulated fills
                cite these ids; a pinned observation is never pruned.
* latest        the published latest view per instrument and source, monotonic: an older or repeated message never
                replaces a newer one (it can still be stored for diagnostics).
* source_bars   candles per source under (instrument, interval, bar_start, source, revision) with known_at, so a
                later correction keeps the earlier revision for as-of replay.
* comparisons   matched observations from two providers (shadow mode) and the agreement verdict.
* disagreements persistent conflicts that suspend new entries for an instrument until a fresh check agrees.
* coverage      history coverage by symbol, interval and session, with explicit missing days.
* mappings      provider instrument keys (FYERS ticker, Angel token, Dhan security id) with ISIN, tick and dates.

The existing candles.db keeps its shape: publish() projects one validated canonical candle into it, from one source
for the whole candle, and never lets a lower-ranked source overwrite a broker candle.
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from contextlib import closing, contextmanager
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional

from . import marketdata as md
from .market import RUNTIME

# Candle source ranks for the canonical projection: a source may replace an archived candle only when it ranks at
# least as high, and between two different broker sources the first complete candle stays (a second provider only
# repairs a missing candle as an entire OHLCV record).
SOURCE_RANK = {"NSE": 5, "FYERS": 4, "ANGEL": 4, "DHAN": 4, "UPSTOX": 4, "exchange": 3}
DISAGREE_AFTER = 2                 # comparable disagreements within DISAGREE_WINDOW that suspend new entries
DISAGREE_WINDOW = 600.0


def rank(source: str) -> int:
    s = str(source or "")
    if s in SOURCE_RANK:
        return SOURCE_RANK[s]
    return 1 if "Yahoo" in s or "YAHOO" in s or "live quotes" in s else 2


class Store:
    def __init__(self, runtime: Optional[Path] = None, path: Optional[Path] = None):
        self.path = Path(path) if path else Path(runtime or RUNTIME) / "market_observations.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        with self.lock, closing(sqlite3.connect(str(self.path), timeout=15)) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS observations(id INTEGER PRIMARY KEY, obs_id TEXT UNIQUE, kind TEXT,
                    instrument_id TEXT, source TEXT, endpoint TEXT, received_at REAL, exchange_trade_at REAL,
                    exchange_feed_at REAL, sequence TEXT, session_id TEXT, ltp REAL, bid REAL, ask REAL,
                    cumulative_volume REAL, quality TEXT, clock_basis TEXT, use TEXT, payload TEXT);
                CREATE INDEX IF NOT EXISTS observations_i ON observations(instrument_id, received_at);
                CREATE TRIGGER IF NOT EXISTS observations_immutable BEFORE UPDATE ON observations
                    BEGIN SELECT RAISE(ABORT, 'observations are immutable'); END;
                CREATE TABLE IF NOT EXISTS pins(obs_id TEXT PRIMARY KEY, reason TEXT, at REAL);
                CREATE TABLE IF NOT EXISTS latest(instrument_id TEXT, source TEXT, kind TEXT, obs_id TEXT,
                    event_at REAL, received_at REAL, sequence TEXT, data TEXT, PRIMARY KEY(instrument_id, source, kind));
                CREATE TABLE IF NOT EXISTS source_bars(instrument_id TEXT, interval INTEGER, bar_start INTEGER,
                    source TEXT, revision INTEGER, known_at REAL, open REAL, high REAL, low REAL, close REAL,
                    volume REAL, complete INTEGER, method TEXT, adjustment_basis TEXT, quality TEXT,
                    PRIMARY KEY(instrument_id, interval, bar_start, source, revision));
                CREATE TABLE IF NOT EXISTS comparisons(id INTEGER PRIMARY KEY, at REAL, instrument_id TEXT, field TEXT,
                    a_source TEXT, b_source TEXT, basis TEXT, dt REAL, a REAL, b REAL, diff REAL, diff_ticks REAL,
                    threshold REAL, agree INTEGER, a_obs TEXT, b_obs TEXT, use TEXT, why TEXT);
                CREATE INDEX IF NOT EXISTS comparisons_i ON comparisons(at);
                CREATE TABLE IF NOT EXISTS disagreements(instrument_id TEXT PRIMARY KEY, since REAL, last REAL,
                    count INTEGER, suspended INTEGER, resolved_at REAL, detail TEXT);
                CREATE TABLE IF NOT EXISTS coverage(instrument_id TEXT, interval INTEGER, session_id TEXT, source TEXT,
                    bars INTEGER, expected INTEGER, complete INTEGER, checked_at REAL,
                    PRIMARY KEY(instrument_id, interval, session_id, source));
                CREATE TABLE IF NOT EXISTS mappings(instrument_id TEXT, provider TEXT, provider_key TEXT, isin TEXT,
                    tick REAL, effective_from TEXT, effective_to TEXT, master_digest TEXT,
                    PRIMARY KEY(instrument_id, provider, effective_from));
            """)

    @contextmanager
    def tx(self):
        with self.lock, closing(sqlite3.connect(str(self.path), timeout=15, isolation_level=None)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA journal_mode=WAL")
            db.execute("BEGIN IMMEDIATE")
            try:
                yield db
                db.execute("COMMIT")
            except BaseException:
                db.execute("ROLLBACK")
                raise

    # ------------------------------------------------------------------------------------- observations
    def record(self, obs: Dict[str, Any], use: Optional[str] = None) -> str:
        return self.record_many([obs], use)[0]

    def record_many(self, rows: Iterable[Dict[str, Any]], use: Optional[str] = None) -> List[str]:
        ids = []
        with self.tx() as db:
            for obs in rows:
                oid = obs.get("observation_id") or md.observation_id(obs)
                obs["observation_id"] = oid
                payload = {k: obs.get(k) for k in ("bids", "asks", "evidence_kind", "lower", "upper", "tick", "bid_qty",
                                                   "ask_qty", "change_pct", "adjustment_basis", "provider_meta", "ticker")}
                db.execute("INSERT OR IGNORE INTO observations(obs_id, kind, instrument_id, source, endpoint, received_at, "
                           "exchange_trade_at, exchange_feed_at, sequence, session_id, ltp, bid, ask, cumulative_volume, "
                           "quality, clock_basis, use, payload) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (oid, obs.get("kind"), obs.get("instrument_id"), obs.get("source"), obs.get("endpoint"),
                            obs.get("received_at"), obs.get("exchange_trade_at"), obs.get("exchange_feed_at"),
                            None if obs.get("sequence") is None else str(obs.get("sequence")), obs.get("session_id"),
                            obs.get("ltp"), obs.get("bid"), obs.get("ask"), obs.get("cumulative_volume"),
                            json.dumps(obs.get("data_quality") or []), obs.get("clock_basis"), use,
                            json.dumps(payload, default=str)))
                self._latest(db, obs, oid)
                ids.append(oid)
        return ids

    def publish_latest(self, rows: Iterable[Dict[str, Any]]) -> int:
        """Update only the latest view (a broad live feed: every tick of a thousand stocks is not kept as a row)."""
        n = 0
        with self.tx() as db:
            for obs in rows:
                oid = obs.get("observation_id") or md.observation_id(obs)
                obs["observation_id"] = oid
                n += int(self._latest(db, obs, oid))
        return n

    @staticmethod
    def _event_at(obs: Dict[str, Any]) -> float:
        return float(obs.get("exchange_feed_at") or obs.get("received_at") or 0.0)

    def _latest(self, db, obs: Dict[str, Any], oid: str) -> bool:
        """Publish into the latest view only when the observation is newer: exchange feed time (else receipt time),
        then the provider's sequence number, then the receipt time."""
        kind = obs.get("kind") or "quote"
        key = (obs.get("instrument_id"), obs.get("source"), kind)
        row = db.execute("SELECT event_at, received_at, sequence FROM latest WHERE instrument_id=? AND source=? AND kind=?",
                         key).fetchone()
        ev, rec = self._event_at(obs), float(obs.get("received_at") or 0)
        if row is not None:
            seq_new, seq_old = obs.get("sequence"), row["sequence"]
            newer = (ev, rec) > (float(row["event_at"] or 0), float(row["received_at"] or 0))
            try:
                if seq_new is not None and seq_old is not None and ev == float(row["event_at"] or 0):
                    newer = int(seq_new) > int(seq_old)
            except (TypeError, ValueError):
                pass
            if not newer:
                return False
        db.execute("INSERT OR REPLACE INTO latest VALUES(?,?,?,?,?,?,?,?)",
                   (*key, oid, ev, rec, None if obs.get("sequence") is None else str(obs.get("sequence")),
                    json.dumps(obs, default=str)))
        return True

    def latest(self, iids: Iterable[str], kind: str = "quote", sources: Optional[Iterable[str]] = None) -> Dict[str, List[dict]]:
        iids = list(dict.fromkeys(iids))
        out: Dict[str, List[dict]] = {}
        if not iids:
            return out
        src = list(sources) if sources else None
        with self.tx() as db:
            for i in range(0, len(iids), 400):
                part = iids[i:i + 400]
                q = f"SELECT data FROM latest WHERE kind=? AND instrument_id IN ({','.join('?' * len(part))})"
                args: list = [kind, *part]
                if src:
                    q += f" AND source IN ({','.join('?' * len(src))})"
                    args += src
                for r in db.execute(q, args):
                    d = json.loads(r["data"])
                    out.setdefault(d["instrument_id"], []).append(d)
        return out

    def get(self, oid: str) -> Optional[dict]:
        with self.tx() as db:
            r = db.execute("SELECT * FROM observations WHERE obs_id=?", (oid,)).fetchone()
        if not r:
            return None
        d = dict(r)
        d.update(json.loads(d.pop("payload") or "{}"))
        d["data_quality"] = json.loads(d.pop("quality") or "[]")
        return d

    def pin(self, oid: str, reason: str) -> None:
        with self.tx() as db:
            db.execute("INSERT OR IGNORE INTO pins VALUES(?,?,?)", (oid, reason[:80], time.time()))

    # ------------------------------------------------------------------------------------- bars
    def record_bar(self, b: Dict[str, Any]) -> int:
        """Store a source candle. Identical to the source's latest revision: nothing new. Different: a new revision
        with its own known_at (the earlier one stays for as-of replay). Returns the revision stored or matched."""
        key = (b["instrument_id"], int(b["interval"]), int(b["bar_start"]), b["source"])
        vals = tuple(round(float(b[k]), 4) if b.get(k) is not None else None for k in ("open", "high", "low", "close", "volume"))
        with self.tx() as db:
            row = db.execute("SELECT revision, open, high, low, close, volume, complete FROM source_bars WHERE "
                             "instrument_id=? AND interval=? AND bar_start=? AND source=? ORDER BY revision DESC LIMIT 1",
                             key).fetchone()
            if row is not None:
                old = tuple(round(float(row[k]), 4) if row[k] is not None else None for k in ("open", "high", "low", "close", "volume"))
                if old == vals and bool(row["complete"]) == bool(b.get("complete", True)):
                    return int(row["revision"])
                revision = int(row["revision"]) + 1
            else:
                revision = 0
            db.execute("INSERT INTO source_bars VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (*key, revision, float(b.get("known_at") or time.time()), *vals, int(bool(b.get("complete", True))),
                        b.get("method") or "broker_history", b.get("adjustment_basis") or md.ADJ_UNADJUSTED,
                        json.dumps(b.get("quality_flags") or [])))
            return revision

    def bars_asof(self, iid: str, interval: int, source: str, as_of: Optional[float] = None) -> List[dict]:
        """The candles a replay would have seen at `as_of`: per bar the newest revision known by then."""
        as_of = time.time() if as_of is None else as_of
        with self.tx() as db:
            rows = db.execute("SELECT * FROM source_bars WHERE instrument_id=? AND interval=? AND source=? AND known_at<=? "
                              "ORDER BY bar_start, revision", (iid, int(interval), source, as_of)).fetchall()
        latest: Dict[int, dict] = {}
        for r in rows:
            latest[r["bar_start"]] = dict(r)
        return [latest[k] for k in sorted(latest)]

    def publish(self, b: Dict[str, Any], archive) -> bool:
        """Project one validated, complete candle into the existing candle archive (candles.db) for the current
        readers, from one source for the whole candle. Refused when an archived candle from a higher-ranked source, or
        from another broker of the same rank, is already there; the same source may correct its own candle."""
        if not b.get("complete") or b.get("adjustment_basis") != md.ADJ_UNADJUSTED:
            return False
        o, h, l, c, v = (b.get(k) for k in ("open", "high", "low", "close", "volume"))
        if None in (o, h, l, c) or not (0 < l <= min(o, c) <= max(o, c) <= h) or (v or 0) < 0:
            return False
        kind, sym = md.split(b["instrument_id"])
        symbol = sym if kind == "EQ" else md.ticker_of(b["instrument_id"])
        tf = int(b["interval"])
        with closing(sqlite3.connect(archive.db_path, timeout=15)) as db:
            row = db.execute("SELECT source FROM candles WHERE symbol=? AND timeframe=? AND ts=?",
                             (symbol.upper(), tf, int(b["bar_start"]))).fetchone()
        if row is not None and row[0] != b["source"] and rank(row[0]) >= rank(b["source"]):
            return False
        return archive.archive_closed_candles(symbol, tf, [{"t": int(b["bar_start"]), "o": o, "h": h, "l": l, "c": c,
                                                           "v": v or 0.0, "closed": True}], source=b["source"]) > 0

    # ------------------------------------------------------------------------------------- comparisons
    def record_comparison(self, cmp: Dict[str, Any], a_obs: Optional[str] = None, b_obs: Optional[str] = None,
                          use: str = "shadow", at: Optional[float] = None, track: bool = True) -> Optional[dict]:
        """Store a comparison and (track=True: prices, not candles) update the instrument's disagreement state.
        Returns the suspension (dict) when this comparison made or kept the instrument suspended, else None."""
        at = time.time() if at is None else at
        with self.tx() as db:
            db.execute("INSERT INTO comparisons(at, instrument_id, field, a_source, b_source, basis, dt, a, b, diff, "
                       "diff_ticks, threshold, agree, a_obs, b_obs, use, why) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (at, cmp.get("instrument_id"), cmp.get("field"), cmp.get("a_source"), cmp.get("b_source"),
                        cmp.get("basis"), cmp.get("dt"), cmp.get("a"), cmp.get("b"), cmp.get("diff"), cmp.get("diff_ticks"),
                        cmp.get("threshold"), None if cmp.get("agree") is None else int(bool(cmp["agree"])), a_obs, b_obs,
                        use, cmp.get("why")))
            if not cmp.get("comparable") or not track:
                return None
            iid = cmp["instrument_id"]
            row = db.execute("SELECT * FROM disagreements WHERE instrument_id=?", (iid,)).fetchone()
            if cmp.get("agree"):
                if row is not None and row["resolved_at"] is None:
                    db.execute("UPDATE disagreements SET resolved_at=?, suspended=0, count=0 WHERE instrument_id=?", (at, iid))
                return None
            detail = json.dumps({k: cmp.get(k) for k in ("field", "a_source", "b_source", "a", "b", "diff", "threshold", "basis")})
            if row is None or row["resolved_at"] is not None or at - float(row["last"] or 0) > DISAGREE_WINDOW:
                db.execute("INSERT OR REPLACE INTO disagreements VALUES(?,?,?,?,?,?,?)", (iid, at, at, 1, 0, None, detail))
                count = 1
            else:
                count = int(row["count"]) + 1
                db.execute("UPDATE disagreements SET last=?, count=?, detail=? WHERE instrument_id=?", (at, count, detail, iid))
            if count >= DISAGREE_AFTER:
                db.execute("UPDATE disagreements SET suspended=1 WHERE instrument_id=?", (iid,))
                return {"instrument_id": iid, "count": count, **json.loads(detail)}
        return None

    def suspended(self, iid: str) -> Optional[dict]:
        with self.tx() as db:
            r = db.execute("SELECT * FROM disagreements WHERE instrument_id=? AND suspended=1 AND resolved_at IS NULL",
                           (iid,)).fetchone()
        if not r:
            return None
        return {"since": r["since"], "count": r["count"], **json.loads(r["detail"] or "{}")}

    def agreement(self, since: Optional[float] = None) -> Dict[str, Any]:
        """Shadow summary per provider pair and field: matched count, agreement share, median / p95 difference in ticks,
        and comparisons that were not comparable (with the commonest reason)."""
        since = time.time() - 86400 if since is None else since
        with self.tx() as db:
            rows = db.execute("SELECT a_source, b_source, field, agree, diff_ticks, why, basis FROM comparisons WHERE at>=?",
                              (since,)).fetchall()
            sus = [dict(r) for r in db.execute("SELECT instrument_id, since, count, detail FROM disagreements "
                                               "WHERE suspended=1 AND resolved_at IS NULL")]
        groups: Dict[str, dict] = {}
        for r in rows:
            g = groups.setdefault(f"{r['a_source']}|{r['b_source']}|{r['field']}",
                                  {"a": r["a_source"], "b": r["b_source"], "field": r["field"], "matched": 0, "agree": 0,
                                   "ticks": [], "not_comparable": 0, "reasons": {}, "bases": {}})
            if r["agree"] is None:
                g["not_comparable"] += 1
                g["reasons"][r["why"] or "?"] = g["reasons"].get(r["why"] or "?", 0) + 1
                continue
            g["matched"] += 1
            g["agree"] += int(r["agree"])
            g["bases"][r["basis"]] = g["bases"].get(r["basis"], 0) + 1
            if r["diff_ticks"] is not None:
                g["ticks"].append(float(r["diff_ticks"]))
        out = []
        for g in groups.values():
            t = sorted(g.pop("ticks"))
            g["agree_share"] = round(g["agree"] / g["matched"], 4) if g["matched"] else None
            g["median_ticks"] = t[len(t) // 2] if t else None
            g["p95_ticks"] = t[min(len(t) - 1, int(0.95 * len(t)))] if t else None
            out.append(g)
        return {"since": since, "pairs": sorted(out, key=lambda g: (g["a"], g["b"], g["field"])), "suspended": sus}

    def shadow_sessions(self, min_comparisons: int = 50, min_span_h: float = 4.5) -> Dict[str, int]:
        """Complete NSE sessions of shadow evidence per provider: IST days with at least `min_comparisons` comparable
        price checks spread over at least `min_span_h` hours (open to close, not a burst)."""
        with self.tx() as db:
            rows = db.execute("SELECT b_source, date(at, 'unixepoch', '+330 minutes') AS day, count(*) AS n, "
                              "max(at) - min(at) AS span FROM comparisons WHERE agree IS NOT NULL AND field IN "
                              "('ltp', 'bid', 'ask') GROUP BY b_source, day").fetchall()
        out: Dict[str, int] = {}
        for r in rows:
            if r["n"] >= min_comparisons and (r["span"] or 0) >= min_span_h * 3600:
                out[r["b_source"]] = out.get(r["b_source"], 0) + 1
        return out

    # ------------------------------------------------------------------------------------- coverage, mappings
    def record_coverage(self, iid: str, interval: int, session: str, source: str, bars: int, expected: int) -> None:
        with self.tx() as db:
            db.execute("INSERT OR REPLACE INTO coverage VALUES(?,?,?,?,?,?,?,?)",
                       (iid, int(interval), session, source, int(bars), int(expected), int(bars >= expected), time.time()))

    def missing_sessions(self, iid: str, interval: int, source: str) -> List[str]:
        with self.tx() as db:
            return [r[0] for r in db.execute("SELECT session_id FROM coverage WHERE instrument_id=? AND interval=? AND "
                                             "source=? AND complete=0 ORDER BY session_id", (iid, int(interval), source))]

    def record_mapping(self, iid: str, provider: str, key: str, isin: Optional[str], tick: Optional[float],
                       effective_from: str, digest: str) -> None:
        """Versioned provider key: a changed key or ISIN closes the old row (effective_to) and opens a new one."""
        with self.tx() as db:
            cur = db.execute("SELECT * FROM mappings WHERE instrument_id=? AND provider=? AND effective_to IS NULL",
                             (iid, provider)).fetchone()
            if cur is not None and (cur["provider_key"], cur["isin"]) == (key, isin):
                if cur["tick"] != tick:
                    db.execute("UPDATE mappings SET tick=?, master_digest=? WHERE instrument_id=? AND provider=? AND "
                               "effective_from=?", (tick, digest, iid, provider, cur["effective_from"]))
                return
            if cur is not None:
                db.execute("UPDATE mappings SET effective_to=? WHERE instrument_id=? AND provider=? AND effective_from=?",
                           (effective_from, iid, provider, cur["effective_from"]))
            db.execute("INSERT OR REPLACE INTO mappings VALUES(?,?,?,?,?,?,?,?)",
                       (iid, provider, key, isin, tick, effective_from, None, digest))

    # ------------------------------------------------------------------------------------- upkeep
    def prune(self, keep_days: int = 14, keep_comparisons_days: int = 90) -> int:
        """Retention: observations older than keep_days that no fill cites are deleted (rows are never modified)."""
        now = time.time()
        with self.tx() as db:
            n = db.execute("DELETE FROM observations WHERE received_at<? AND obs_id NOT IN (SELECT obs_id FROM pins)",
                           (now - keep_days * 86400,)).rowcount
            db.execute("DELETE FROM comparisons WHERE at<?", (now - keep_comparisons_days * 86400,))
        return n

    def stats(self) -> Dict[str, Any]:
        with self.tx() as db:
            obs = db.execute("SELECT count(*), min(received_at), max(received_at) FROM observations").fetchone()
            per = {r[0]: r[1] for r in db.execute("SELECT source, count(*) FROM observations GROUP BY source")}
            bars = {r[0]: r[1] for r in db.execute("SELECT source, count(*) FROM source_bars GROUP BY source")}
            pins = db.execute("SELECT count(*) FROM pins").fetchone()[0]
            cmp = db.execute("SELECT count(*), max(at) FROM comparisons").fetchone()
        return {"observations": obs[0], "first": obs[1], "last": obs[2], "by_source": per, "source_bars": bars,
                "pinned": pins, "comparisons": cmp[0], "last_comparison": cmp[1]}


_STORE: Dict[str, Store] = {}


def store(runtime: Optional[Path] = None) -> Store:
    key = str(Path(runtime or RUNTIME))
    if key not in _STORE:
        _STORE[key] = Store(runtime)
    return _STORE[key]
