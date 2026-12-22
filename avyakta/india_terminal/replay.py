"""Historical replay and legacy import in their own paper ledgers (audit PAPER-01 / PAPER-10).

  import_legacy(src, dest)   copies a paper ledger read-only into a separate ledger labelled LEGACY_IMPORTED,
                             keeping every recorded price, quantity, charge and time; the source is opened
                             immutable and never written.
  run_replay(fixture, dest)  replays recorded entries and quote / order-book observations through the same ledger
                             and execution model as forward paper, in HISTORICAL_REPLAY mode. It refuses to start
                             with any order-capable component or an attached / armed live mirror.

    python -m india_terminal.replay import-legacy SRC.db DEST.db
"""
from __future__ import annotations

import json
import sqlite3
import sys
from datetime import datetime
from pathlib import Path

from . import execution, paper_context
from .ledger import Ledger

TABLES = ("positions", "closed", "fills", "equity", "events", "controls", "seen")


def import_legacy(src: Path, dest: Path) -> dict:
    src, dest = Path(src), Path(dest)
    if dest.exists():
        raise FileExistsError(f"{dest} exists: a legacy import always goes into a new ledger")
    with sqlite3.connect(f"file:{src}?mode=ro&immutable=1", uri=True) as s:
        rows = {t: s.execute(f"SELECT * FROM {t}").fetchall() for t in TABLES
                if s.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (t,)).fetchone()}
    ledger = Ledger(dest)
    label = lambda d: {**d, "run_mode": d.get("run_mode") or "LEGACY_IMPORTED",
                       "provenance": d.get("provenance") or execution.LEGACY_PROVENANCE}
    with ledger.tx() as db:
        db.execute("DELETE FROM controls")
        db.executemany("INSERT INTO controls VALUES(?,?,?,?,?,?)", rows.get("controls", []))
        db.execute("UPDATE controls SET running=0")
        for sym, data in rows.get("positions", []):
            db.execute("INSERT INTO positions VALUES(?,?)", (sym, json.dumps(label(json.loads(data)))))
        for table in ("closed", "fills"):
            for _id, data in rows.get(table, []):
                db.execute(f"INSERT INTO {table}(id,data) VALUES(?,?)", (_id, json.dumps(label(json.loads(data)))))
        db.executemany("INSERT INTO equity VALUES(?,?,?,?,?)", rows.get("equity", []))
        db.executemany("INSERT INTO events(id,stamp,kind,symbol,detail) VALUES(?,?,?,?,?)", rows.get("events", []))
        db.executemany("INSERT OR IGNORE INTO seen VALUES(?)", rows.get("seen", []))
    rep = ledger.report()
    return {"closed": len(rep["trades"]), "open": len(rep["positions"]), "fills": len(rep["fills"]),
            "realised": execution.paise(rep["realised"]), "nav": execution.paise(rep["nav"]), "dest": str(dest)}


def run_replay(fixture: dict, dest: Path, *, provider=None, mirror=None, live_settings=None) -> dict:
    """fixture = {"entries": [{"at": iso, "proposal": {...}, "decision": {...}, "market": {..., "book": {...}}}],
                  "observations": [{"at": iso, "symbol": str, "quote": {...}, "book": {...}|None, "lower": x, "upper": y}]}"""
    paper_context.assert_paper_only(*(c for c in (provider,) if c is not None), mirror=mirror, live_settings=live_settings)
    ledger = Ledger(Path(dest))
    first = min([datetime.fromisoformat(x["at"]) for x in fixture.get("entries", []) + fixture.get("observations", [])])
    ledger.control("start", first)
    results = []
    steps = [("entry", x) for x in fixture.get("entries", [])] + [("obs", x) for x in fixture.get("observations", [])]
    steps.sort(key=lambda s: s[1]["at"])
    for kind, x in steps:
        now = datetime.fromisoformat(x["at"])
        if kind == "entry":
            market = {**x["market"], "run_mode": "HISTORICAL_REPLAY"}
            if market.get("book"):
                market["book"] = execution.book(market["book"], received_at=now.timestamp(), source="replay fixture")
            results.append(("entry", x["proposal"]["symbol"], ledger.entry(dict(x["proposal"]), x["decision"], market, now)))
        else:
            action = ledger.observe(x["symbol"], {**x["quote"], "stamp": now.timestamp(), "source": "replay fixture"}, now,
                                    lower=x.get("lower", 0), upper=x.get("upper", float("inf")))
            if action:
                bk = execution.book(x["book"], received_at=now.timestamp(), source="replay fixture") if x.get("book") else None
                sim = ledger.exit_fill(x["symbol"], bk, now)
                results.append(("exit", x["symbol"], sim["status"], sim.get("qty"), sim.get("price"), sim.get("reason")))
    rep = ledger.report()
    return {"results": results, "closed": rep["trades"], "open": rep["positions"], "nav": rep["nav"]}


if __name__ == "__main__":
    if len(sys.argv) == 4 and sys.argv[1] == "import-legacy":
        print(json.dumps(import_legacy(Path(sys.argv[2]), Path(sys.argv[3])), indent=2))
    else:
        print(__doc__)
