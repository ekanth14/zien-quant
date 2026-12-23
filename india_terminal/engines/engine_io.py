"""Job I/O shared by the open-source engine workers.

Each worker runs in its own virtual environment (the libraries need incompatible numpy / pandas versions) and never
imports india_terminal. ZILLERS writes job.json (real archived NSE bars + parameters + the NSE charge rate) and reads
result.json back. Paper research only: no worker talks to a broker.
"""
import json
import math
import sys
import time
import traceback
from pathlib import Path


def load_job():
    if len(sys.argv) < 2:
        raise SystemExit("usage: worker.py <job.json>")
    path = Path(sys.argv[1])
    job = json.loads(path.read_text(encoding="utf-8"))
    job["_dir"] = path.parent
    return job


def clean(value):
    """JSON-safe: NaN/inf -> None, numpy scalars -> Python numbers."""
    if isinstance(value, dict):
        return {str(k): clean(v) for k, v in value.items()}
    if isinstance(value, (list, tuple)):
        return [clean(v) for v in value]
    if hasattr(value, "item") and not isinstance(value, (str, bytes)):
        try:
            value = value.item()
        except (ValueError, TypeError):
            pass
    if isinstance(value, float) and not math.isfinite(value):
        return None
    return value


def write_result(job, result):
    out = Path(job["output"])
    out.write_text(json.dumps(clean(result), indent=1), encoding="utf-8")


def main(run):
    """Run `run(job)`; on failure write {"error": ...} so ZILLERS can show it, and exit 1."""
    job = load_job()
    started = time.time()
    try:
        result = run(job)
        result["seconds"] = round(time.time() - started, 2)
        write_result(job, result)
    except Exception as exc:  # reported on the Lab page; workers handle no secrets
        write_result(job, {"error": f"{type(exc).__name__}: {exc}"[:400], "trace": traceback.format_exc()[-1500:]})
        sys.exit(1)


def frame(job):
    """Bars as a pandas DataFrame indexed by UTC timestamps (imported lazily: each venv has its own pandas)."""
    import pandas as pd
    df = pd.DataFrame(job["bars"])
    df.index = pd.to_datetime(df["t"], unit="s", utc=True)
    return df[["o", "h", "l", "c", "v"]].rename(columns={"o": "open", "h": "high", "l": "low", "c": "close", "v": "volume"})
