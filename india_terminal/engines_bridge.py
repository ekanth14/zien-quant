"""ZILLERS India <-> open-source trading engines (Lab page, paper research only).

Four libraries from docs/OPEN_SOURCE_ENGINES.md run on the archived NSE bars, each in its own virtual environment
because their numpy / pandas / TensorFlow requirements conflict with each other and with ZILLERS:

  vectorbt     VectorBT parameter-grid backtest (work/frameworks-venv)
  nautilus     NautilusTrader event-driven backtest (work/frameworks-venv)
  tensortrade  TensorTrade environment + Stable-Baselines3 PPO agent (work/rl-venv)
  hftbacktest  HftBacktest Avellaneda-Stoikov market maker on Level-2 tick data (work/hft-venv)

ZILLERS writes job.json (bars, parameters, the NSE delivery charge rate), runs the engine's worker script with that
environment's Python, and reads result.json back. Workers never import ZILLERS and never reach a broker.
"""
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from . import service
from .market import ROOT, charges_inr

HERE = Path(__file__).resolve().parent / "engines"
RUN = ROOT / "work" / "engine-runs"
HFT_DATA = ROOT / "work" / "hft-data"
NOTIONAL = 100000.0
MIN_BARS = 300
ENGINES = {
    "vectorbt": {"venv": "frameworks-venv", "package": "vectorbt", "worker": "vbt_worker.py", "timeout": 600,
                 "label": "VectorBT · EMA-cross parameter grid", "repo": "github.com/polakowo/vectorbt"},
    "nautilus": {"venv": "frameworks-venv", "package": "nautilus_trader", "worker": "nautilus_worker.py", "timeout": 600,
                 "label": "NautilusTrader · event-driven EMA cross", "repo": "github.com/nautechsystems/nautilus_trader"},
    "tensortrade": {"venv": "rl-venv", "package": "tensortrade", "worker": "rl_worker.py", "timeout": 1800,
                    "label": "TensorTrade + PPO · reinforcement-learning agent", "repo": "github.com/tensortrade-org/tensortrade"},
    "hftbacktest": {"venv": "hft-venv", "package": "hftbacktest", "worker": "hft_worker.py", "timeout": 900,
                    "label": "HftBacktest · Avellaneda-Stoikov market maker (tick data)", "repo": "github.com/nkaz001/hftbacktest"},
}
STATE = {"running": False, "job": None, "error": None}
LOCK = threading.Lock()


def python(engine):
    venv = ROOT / "work" / ENGINES[engine]["venv"]
    return venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def installed(engine):
    """Fast check without importing the (slow) library: the venv's interpreter and the package folder exist."""
    venv = ROOT / "work" / ENGINES[engine]["venv"]
    site = venv / "Lib" / "site-packages" if os.name == "nt" else next(iter((venv / "lib").glob("python*/site-packages")), venv)
    return python(engine).exists() and (site / ENGINES[engine]["package"]).exists()


def fee_per_side(price):
    """NSE delivery (CNC) charges for a ₹1 lakh round trip at `price`, as a fraction of value per side."""
    qty = max(1, int(NOTIONAL // price))
    value = price * qty
    total = float(charges_inr("CNC", "BUY", price, qty)["total"]) + float(charges_inr("CNC", "SELL", price, qty)["total"])
    return total / (2 * value)


def hft_files(symbol):
    folder = HFT_DATA / symbol
    return sorted(str(p) for p in folder.glob("*.npz")) if folder.exists() else []


def build_job(engine, symbol, params, interval="1d"):
    if engine not in ENGINES:
        raise ValueError("Unknown engine")
    if not re.fullmatch(r"[A-Z0-9&-]{1,24}", symbol):
        raise ValueError("Choose an NSE stock")
    bars = service.records(symbol, interval)
    if engine != "hftbacktest" and len(bars) < MIN_BARS:
        raise ValueError(f"{symbol} has {len(bars)} archived {interval} bars; the engines need at least {MIN_BARS}")
    price = bars[-1]["c"] if bars else 100.0
    job = {"engine": engine, "symbol": symbol, "interval": interval, "params": params,
           "fee_per_side": fee_per_side(price), "notional": NOTIONAL,
           "bars": [{k: b[k] for k in ("t", "o", "h", "l", "c", "v")} for b in bars]}
    if engine == "hftbacktest":
        job["tick_files"] = hft_files(symbol)
        job["tick_size"] = 0.05 if price >= 1 else 0.01
        job["bars"] = job["bars"][-30:]          # only for the volatility estimate shown beside the quotes
    return job


def run(engine, symbol, params=None, runner=None):
    """Run one engine synchronously. `runner(cmd, job_dir)` replaces the subprocess in tests."""
    params = dict(params or {})
    if not installed(engine) and runner is None:
        raise ValueError(f"{ENGINES[engine]['label']} is not installed (see docs/OPEN_SOURCE_ENGINES.md)")
    job = build_job(engine, symbol, params)
    stamp = time.strftime("%Y%m%d-%H%M%S")
    job_dir = RUN / f"{engine}-{symbol}-{stamp}"
    job_dir.mkdir(parents=True, exist_ok=True)
    out = job_dir / "result.json"
    job["output"] = str(out)
    (job_dir / "job.json").write_text(json.dumps(job), encoding="utf-8")
    cmd = [str(python(engine)), str(HERE / ENGINES[engine]["worker"]), str(job_dir / "job.json")]
    if runner:
        runner(cmd, job_dir)
    else:
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1", "PYTHONPATH": str(HERE)}
        for secret in [k for k in env if k.startswith(("INDIA_", "FYERS", "TELEGRAM", "ZILLERS_SIDECAR"))]:
            env.pop(secret)                       # workers get market bars only, never broker or bot keys
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=ENGINES[engine]["timeout"], env=env,
                              cwd=str(HERE), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        (job_dir / "worker.log").write_text((done.stdout or "") + "\n--- stderr ---\n" + (done.stderr or ""), encoding="utf-8")
        if not out.exists():
            tail = (done.stderr or done.stdout or "").strip().splitlines()[-2:]
            raise ValueError(f"{engine} worker failed: " + (" | ".join(tail) or f"exit {done.returncode}")[:300])
    result = json.loads(out.read_text(encoding="utf-8"))
    if result.get("error"):
        raise ValueError(result["error"][:300])
    result.update({"engine_key": engine, "label": ENGINES[engine]["label"], "repo": ENGINES[engine]["repo"], "at": time.time()})
    last = service.read("engines_last.json", {})
    last[engine] = result
    service.write("engines_last.json", last)
    return result


def start(engine, symbol, params=None):
    """Background run for the Lab page (one engine job at a time)."""
    with LOCK:
        if STATE["running"]:
            raise ValueError("An engine run is already in progress")
        if engine not in ENGINES:
            raise ValueError("Unknown engine")
        STATE.update(running=True, job={"engine": engine, "symbol": symbol, "started": time.time()}, error=None)

    def work():
        try:
            run(engine, symbol, params)
        except Exception as exc:
            STATE["error"] = (str(exc)[:300] if isinstance(exc, (ValueError, OSError, subprocess.TimeoutExpired))
                              else type(exc).__name__)
        finally:
            STATE["running"] = False
    threading.Thread(target=work, name="engine-run", daemon=True).start()


def status():
    return {"running": STATE["running"], "job": STATE["job"], "error": STATE["error"],
            "engines": {k: {"label": v["label"], "repo": v["repo"], "installed": installed(k)} for k, v in ENGINES.items()},
            "hft_data_symbols": sorted(p.name for p in HFT_DATA.iterdir() if p.is_dir() and any(p.glob("*.npz")))
            if HFT_DATA.exists() else [],
            "last": service.read("engines_last.json", {})}
