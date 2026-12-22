"""Avyakta <-> QuantConnect LEAN cross-check.

The ZILLERS Lab decides WHEN to enter (one strategy's signals on one NSE stock) and each trade's bracket. LEAN, an
independent open-source engine (github.com/QuantConnect/Lean, Apache-2.0) built locally and run in WSL (Windows Smart
App Control blocks unsigned locally built DLLs, so it runs in Linux), executes those entries with its own fills,
Zerodha fee model and portfolio accounting. The two trade lists are compared trade by trade: large gaps mean a cost,
fill or bookkeeping assumption in one of the engines needs a look. Paper research only.
"""
import json
import math
import os
import shutil
import subprocess
import threading
import time
import zipfile
from datetime import datetime
from pathlib import Path

import numpy as np

from . import india_rules, lab, service
from .indicators import atr
from .market import CONFIG, IST, ROOT

DISTRO = "Ubuntu"
HERE = Path(__file__).resolve().parent / "lean"
RUN = ROOT / "work" / "lean-run"
# Windows: LEAN lives in WSL (~/lean). macOS/Linux: it runs natively from the user's own ~/lean.
NATIVE = os.name != "nt"
LEAN_DATA = Path.home() if NATIVE else Path("//wsl.localhost") / DISTRO / "home"   # its NSE calendar data is copied once
WSL_LEAN_DATA = "lean/Data"
NOTIONAL = 100000.0
MAX_SESSIONS = 5
STATE = {"running": False, "job": None, "error": None, "log": []}
LOCK = threading.Lock()


def wsl(path):
    """Windows path -> WSL path (/mnt/c/...); unchanged on macOS/Linux."""
    p = Path(path).resolve()
    if NATIVE:
        return str(p)
    return "/mnt/" + p.drive[0].lower() + p.as_posix()[2:]


def _day(t):
    return datetime.fromtimestamp(t, IST).strftime("%Y%m%d")


def prepare_data():
    """LEAN data folder with NSE market hours/symbol properties (from the LEAN clone) and our exported bars."""
    data = RUN / "data"
    for sub in ("market-hours", "symbol-properties", "alternative/interest-rate/usa"):
        if not (data / sub).exists():
            homes = [LEAN_DATA] if NATIVE else (list(LEAN_DATA.iterdir()) if LEAN_DATA.exists() else [])
            src = next((h / WSL_LEAN_DATA / sub for h in homes if (h / WSL_LEAN_DATA / sub).exists()), None)
            if src is None:
                raise ValueError("LEAN is not installed (~/lean"+("" if NATIVE else " in WSL")+"). Install it once in Terminal: "
                                 "~/ZillersIndia/mac/zillers.sh lean" if NATIVE else "LEAN is not installed (~/lean in WSL). See docs/ZILLERS_INDIA_LEAN.md")
            shutil.copytree(src, data / sub)
    (data / "equity" / "usa" / "map_files").mkdir(parents=True, exist_ok=True)   # LEAN probes it at start-up
    return data


def export_bars(symbol, bars, data):
    """Daily NSE bars in LEAN's equity format: prices x 10,000, one zip per symbol, plus map and factor files.
    Raw prices are used (no adjustment), the same series the ZILLERS Lab tested."""
    sym = symbol.lower()
    root = data / "equity" / "india"
    for sub in ("daily", "map_files", "factor_files"):
        (root / sub).mkdir(parents=True, exist_ok=True)
    lines = [f"{_day(b['t'])} 00:00,{round(b['o']*10000)},{round(b['h']*10000)},{round(b['l']*10000)},{round(b['c']*10000)},{int(b['v'])}"
             for b in bars]
    with zipfile.ZipFile(root / "daily" / f"{sym}.zip", "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr(f"{sym}.csv", "\n".join(lines) + "\n")
    first = _day(bars[0]["t"])
    (root / "map_files" / f"{sym}.csv").write_text(f"{first},{sym}\n20501231,{sym}\n")
    (root / "factor_files" / f"{sym}.csv").write_text(f"{first},1,1,{bars[0]['c']}\n20501231,1,1,0\n")


def plan(symbol, key, bars=None):
    """The ZILLERS Lab's own trades for one strategy (same code path as lab.run, CNC, Rs 1 lakh per trade)."""
    bars = bars or service.records(symbol, "1d")
    if len(bars) < 400:
        raise ValueError(f"Need 400 daily bars for {symbol}; have {len(bars)} (run REFRESH + BACKFILL)")
    positions, _ = lab.signals(bars, "1d", india_rules.context(symbol))
    if key not in positions:
        raise ValueError("Unknown strategy for this stock")
    name, pos = positions[key]
    opp = lab.opportunities(bars, "1d", "CNC", NOTIONAL)
    flips = np.flatnonzero(np.diff(np.asarray(pos, dtype=int), prepend=0) > 0)
    taken = lab.trades(flips[flips >= 252], opp, len(bars))
    a = atr(bars)
    zillers, entries = [], []
    for i, out in taken:
        stop, target = lab.brackets(bars[i]["c"], a[i], "CNC")
        entries.append({"signal": _day(bars[i]["t"]), "stop": round(stop, 6), "target": round(target, 6)})
        zillers.append({"signal": _day(bars[i]["t"]), "entry_date": _day(bars[i + 1]["t"]), "exit_date": _day(bars[out.exit_bar]["t"]),
                        "net": out.net, "fees": out.fees, "qty": out.quantity})
    return {"name": name, "bars": bars, "entries": entries, "zillers": zillers}


def compare(zillers, lean_trades):
    """Trade-by-trade comparison keyed by the signal session."""
    by_signal = {t["signal"]: t for t in lean_trades}
    pairs, gaps = [], []
    for z in zillers:
        l = by_signal.get(z["signal"])
        pairs.append({"signal": z["signal"], "zillers_net": z["net"], "lean_net": l and float(l["net"]),
                      "zillers_exit": z["exit_date"], "lean_exit": l and l["exit_date"], "lean_reason": l and l["reason"],
                      "zillers_fees": z["fees"], "lean_fees": l and float(l["fees"])})
        if l:
            gaps.append(float(l["net"]) - z["net"])

    def total(xs):
        return math.prod(1 + x for x in xs) - 1 if xs else 0.0
    matched = [p for p in pairs if p["lean_net"] is not None]
    return {
        "trades": {"zillers": len(zillers), "lean": len(lean_trades), "matched": len(matched)},
        "return": {"zillers": total([z["net"] for z in zillers]), "lean": total([float(t["net"]) for t in lean_trades])},
        "fees": {"zillers": sum(z["fees"] for z in zillers), "lean": sum(float(t["fees"]) for t in lean_trades),
                 "lean_zerodha_model": sum(float(t.get("lean_zerodha_fees", 0)) for t in lean_trades)},
        "win_rate": {"zillers": sum(z["net"] > 0 for z in zillers) / len(zillers) if zillers else None,
                     "lean": sum(float(t["net"]) > 0 for t in lean_trades) / len(lean_trades) if lean_trades else None},
        "same_exit_day": sum(1 for p in matched if p["lean_exit"] == p["zillers_exit"]) / len(matched) if matched else None,
        "mean_gap": float(np.mean(gaps)) if gaps else None,
        "max_gap": float(np.max(np.abs(gaps))) if gaps else None,
        "pairs": pairs[-60:],
    }


def statistics(text):
    """LEAN's STATISTICS:: lines -> dict."""
    out = {}
    for line in text.splitlines():
        name, _, value = line.strip().rpartition(" ")     # "Compounding Annual Return 12.3%"
        if name:
            out[name] = value
    return out


def run(symbol, key, runner=None):
    """Plan with ZILLERS, execute with LEAN, compare. `runner` replaces the WSL call in tests."""
    p = plan(symbol, key)
    if not p["entries"]:
        raise ValueError("This strategy takes no trades on this stock")
    stamp = time.strftime("%Y%m%d-%H%M%S")
    job_dir = RUN / "jobs" / f"{symbol}-{key}-{stamp}"
    job_dir.mkdir(parents=True, exist_ok=True)
    data = prepare_data()
    export_bars(symbol, p["bars"], data)
    output = job_dir / "lean-trades.json"
    f = CONFIG["fees"]
    fees = {**{k: f["CNC"][k] for k in ("brokerage", "stt_buy", "stt_sell", "stamp")},
            **{k: f[k] for k in ("brokerage_cap", "dp", "exchange", "sebi", "ipft", "gst")}}
    job = {"symbol": symbol, "start": _day(p["bars"][0]["t"]), "end": _day(p["bars"][-1]["t"]), "notional": NOTIONAL,
           "max_sessions": MAX_SESSIONS, "output": wsl(output), "fees": fees, "trades": p["entries"]}
    (job_dir / "job.json").write_text(json.dumps(job))
    started = time.time()
    if runner:
        stats_text = runner(job_dir, job)
    else:
        cmd = (["bash"] if NATIVE else ["wsl.exe", "-d", DISTRO, "--", "bash"]) + [
            wsl(HERE / "run_lean.sh"), wsl(job_dir / "job.json"), wsl(data), wsl(job_dir / "results")]
        done = subprocess.run(cmd, capture_output=True, text=True, timeout=900,
                              creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        if done.returncode != 0 or not output.exists():
            tail = (done.stderr or done.stdout or "").strip().splitlines()[-3:]
            raise ValueError("LEAN run failed: " + (" | ".join(tail) or f"exit {done.returncode}")[:300])
        stats_text = done.stdout
    lean = json.loads(output.read_text())
    result = {"symbol": symbol, "strategy": key, "name": p["name"], "at": time.time(), "seconds": round(time.time() - started, 1),
              "period": [job["start"], job["end"]], "engine": "QuantConnect LEAN (local" + ("" if NATIVE else ", WSL") + ")",
              "lean_statistics": statistics(stats_text), "comparison": compare(p["zillers"], lean["trades"]),
              "open_trade": lean.get("open_trade")}
    (job_dir / "result.json").write_text(json.dumps(result, indent=1))
    history = service.read("lean_runs.json", [])
    service.write("lean_runs.json", ([{k: v for k, v in result.items() if k != "comparison"} | {"comparison": {
        k: v for k, v in result["comparison"].items() if k != "pairs"}}] + history)[:20])
    service.write("lean_last.json", result)
    return result


def start(symbol, key):
    """Background run for the dashboard (one at a time)."""
    with LOCK:
        if STATE["running"]:
            raise ValueError("A LEAN cross-check is already running")
        STATE.update(running=True, job={"symbol": symbol, "strategy": key, "started": time.time()}, error=None)

    def work():
        try:
            run(symbol, key)
        except Exception as exc:                      # surfaced on the Lab page, never secrets (no keys involved)
            STATE["error"] = str(exc)[:300] if isinstance(exc, (ValueError, OSError, subprocess.TimeoutExpired)) else type(exc).__name__
        finally:
            STATE["running"] = False
    threading.Thread(target=work, name="lean-cross-check", daemon=True).start()


def status():
    return {"running": STATE["running"], "job": STATE["job"], "error": STATE["error"],
            "last": service.read("lean_last.json", None), "history": service.read("lean_runs.json", []),
            "available": ((Path.home() / "lean/Launcher/bin/Release/QuantConnect.Lean.Launcher.dll").exists() if NATIVE
                          else (RUN / "data" / "market-hours").exists() or LEAN_DATA.exists())}
