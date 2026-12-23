"""
MarketScope Real Intraday Candlestick Archive
Stores verified closed exchange candles in SQLite with upsert semantics.
Never archives ungrounded or stale-reused data.
"""

from __future__ import annotations
import os
import math
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

DEFAULT_CANDLES_DB = os.environ.get(
    "MS_CANDLES_DB_PATH",
    str(Path(os.environ.get("INDIA_RUNTIME") or Path(__file__).parent.parent / "work" / "runtime") / "candles.db"),
)


class CandleArchive:
    def __init__(self, db_path: Optional[str] = None):
        self.db_path = db_path or DEFAULT_CANDLES_DB
        self._init_db()

    def _get_connection(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode = WAL;")
        return conn

    def _init_db(self) -> None:
        os.makedirs(os.path.dirname(os.path.abspath(self.db_path)), exist_ok=True)
        with closing(self._get_connection()) as conn:
            with conn:
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS candles (
                        symbol TEXT NOT NULL,
                        timeframe INTEGER NOT NULL,
                        ts INTEGER NOT NULL,
                        o REAL NOT NULL,
                        h REAL NOT NULL,
                        l REAL NOT NULL,
                        c REAL NOT NULL,
                        v REAL NOT NULL,
                        source TEXT NOT NULL,
                        PRIMARY KEY (symbol, timeframe, ts)
                    );
                """)
                conn.execute("""
                    CREATE INDEX IF NOT EXISTS idx_candles_symbol_tf_ts 
                    ON candles (symbol, timeframe, ts);
                """)

    def archive_closed_candles(
        self,
        symbol: str,
        timeframe: int,
        candles: List[Dict[str, Any]],
        source: str = "exchange",
    ) -> int:
        """
        Upserts verified closed candles.
        Silently skips open/forming candles (closed == False).
        """
        if not candles or not symbol:
            return 0

        rows = []
        for c in candles:
            if not c.get("closed", False):
                continue
            ts = c.get("t") or c.get("time")
            if ts is None:
                continue
            try:
                ts_int = int(ts)
            except (ValueError, TypeError):
                continue
            if ts_int <= 0:
                continue

            try:
                raw = [c.get(k, c.get(alias)) for k,alias in [('o','open'),('h','high'),('l','low'),('c','close'),('v','volume')]]
                if any(isinstance(value,bool) for value in raw): continue
                o,h,l,close_val,v = map(float,raw)
                if not all(math.isfinite(value) for value in (o,h,l,close_val,v)): continue
                if min(o,h,l,close_val)<=0 or v<0 or not l<=min(o,close_val)<=max(o,close_val)<=h: continue
            except (ValueError,TypeError,OverflowError):
                continue

            rows.append((symbol.upper(), int(timeframe), ts_int, o, h, l, close_val, v, source))

        if not rows:
            return 0

        with closing(self._get_connection()) as conn:
            with conn:
                conn.executemany("""
                    INSERT INTO candles (symbol, timeframe, ts, o, h, l, c, v, source)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(symbol, timeframe, ts) DO UPDATE SET
                        o = excluded.o,
                        h = excluded.h,
                        l = excluded.l,
                        c = excluded.c,
                        v = excluded.v,
                        source = excluded.source
                    WHERE excluded.source NOT LIKE 'Yahoo%' OR candles.source LIKE 'Yahoo%';
                """, rows)
            return conn.total_changes
