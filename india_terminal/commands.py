"""Operator commands from the dashboard to the paper-fleet worker (separate processes), with an audit log.

The dashboard writes a row only after an administrator session AND the password typed again. The worker
claims a command once (PENDING -> RUNNING, so a slow command is never executed twice), runs it through
the paper ledger's own checks, and writes the outcome back. Unclaimed commands expire after 2 minutes so
a stale click never fires later.

Kinds: MANUAL_BUY {symbol, inr, stop_pct, target_pct, product}, CLOSE {symbol},
INTRADAY {symbol, side, inr, stop_pct, target_pct} for the intraday book.
"""
from __future__ import annotations

import json
import sqlite3
import time
from contextlib import closing
from pathlib import Path
from typing import Any, Dict, List, Optional

KINDS = {"MANUAL_BUY", "CLOSE", "INTRADAY"}


def _path() -> Path:
    from .market import RUNTIME
    return RUNTIME / "india" / "commands.db"


class CommandQueue:
    def __init__(self, path: Optional[Path] = None):
        self.path = Path(path or _path())
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._conn()) as c, c:
            c.execute("CREATE TABLE IF NOT EXISTS commands(id INTEGER PRIMARY KEY AUTOINCREMENT, created_at REAL, kind TEXT,"
                      " payload TEXT, actor TEXT, status TEXT DEFAULT 'PENDING', result TEXT, done_at REAL)")

    def _conn(self):
        return sqlite3.connect(str(self.path), timeout=10)

    def submit(self, kind: str, payload: Dict[str, Any], actor: str) -> int:
        if kind not in KINDS:
            raise ValueError(f"unknown command {kind}")
        with closing(self._conn()) as c, c:
            return int(c.execute("INSERT INTO commands(created_at,kind,payload,actor) VALUES(?,?,?,?)",
                                 (time.time(), kind, json.dumps(payload), actor)).lastrowid)

    def pending(self, max_age: float = 120.0) -> List[Dict[str, Any]]:
        now = time.time()
        with closing(self._conn()) as c, c:
            c.execute("UPDATE commands SET status='EXPIRED', result='not picked up in time (fleet not running?)', done_at=?"
                      " WHERE status='PENDING' AND created_at<?", (now, now - max_age))
            rows = c.execute("SELECT id,created_at,kind,payload,actor FROM commands WHERE status='PENDING' ORDER BY id").fetchall()
        return [{"id": r[0], "created_at": r[1], "kind": r[2], "payload": json.loads(r[3]), "actor": r[4]} for r in rows]

    def claim(self, cid: int) -> bool:
        with closing(self._conn()) as c, c:
            return c.execute("UPDATE commands SET status='RUNNING' WHERE id=? AND status='PENDING'", (cid,)).rowcount == 1

    def mark(self, cid: int, status: str, result: str) -> None:
        with closing(self._conn()) as c, c:
            c.execute("UPDATE commands SET status=?, result=?, done_at=? WHERE id=?", (status, str(result)[:500], time.time(), cid))

    def get(self, cid: int) -> Optional[Dict[str, Any]]:
        with closing(self._conn()) as c:
            r = c.execute("SELECT id,created_at,kind,payload,actor,status,result,done_at FROM commands WHERE id=?", (cid,)).fetchone()
        return None if not r else {"id": r[0], "created_at": r[1], "kind": r[2], "payload": json.loads(r[3]), "actor": r[4],
                                   "status": r[5], "result": r[6], "done_at": r[7]}

    def recent(self, limit: int = 20) -> List[Dict[str, Any]]:
        with closing(self._conn()) as c:
            ids = [r[0] for r in c.execute("SELECT id FROM commands ORDER BY id DESC LIMIT ?", (limit,))]
        return [self.get(i) for i in ids]
