"""The OCaml second opinion on paper orders and trade plans (ocaml/risk_gate).

``check_order`` tests a paper order that the Rust gate has approved and sized. It
can block the order, never approve one or change its size. ``evaluate`` and
``shadow`` are the older gate for long-only trade plans: Python decides, and
``shadow`` reports whether OCaml agrees. Research and paper simulation only.
"""
from __future__ import annotations

import math
import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

ROOT = Path(__file__).resolve().parents[1]
OCAML_DIR = ROOT / "ocaml" / "risk_gate"
EXE = "risk_gate.exe" if sys.platform == "win32" else "risk_gate"

DEFAULTS: Dict[str, float] = {
    "capital": 0.0, "risk_pct": 0.005, "entry": 0.0, "stop": 0.0, "target": 0.0, "atr": 0.0,
    "adv_value": 0.0, "max_position_pct": 0.15, "max_participation": 0.01, "open_positions": 0,
    "max_open": 5, "daily_loss_pct": 0.0, "daily_loss_limit": 0.03, "fee_per_side": 0.001, "min_rr": 1.5,
}
INT_KEYS = {"open_positions", "max_open"}
MAX_INT = 2 ** 62 - 1  # OCaml max_int on 64-bit


def _floor_qty(x: float) -> int:
    return int(math.floor(x)) if math.isfinite(x) and x > 0 else 0


def evaluate(plan: Dict[str, Any]) -> Dict[str, Any]:
    """Must stay rule-for-rule identical to ocaml/risk_gate/risk_gate.ml."""
    i = {**DEFAULTS, **plan}
    for k in DEFAULTS:
        i[k] = int(i[k]) if k in INT_KEYS else float(i[k])
    reasons: List[str] = []
    warnings: List[str] = []
    if i["capital"] <= 0:
        reasons.append("CAPITAL_NOT_POSITIVE")
    if i["entry"] <= 0:
        reasons.append("ENTRY_NOT_POSITIVE")
    if i["stop"] >= i["entry"]:
        reasons.append("STOP_NOT_BELOW_ENTRY")
    if i["target"] <= i["entry"]:
        reasons.append("TARGET_NOT_ABOVE_ENTRY")
    risk_ps = i["entry"] - i["stop"]
    fees_ps = i["entry"] * i["fee_per_side"] * 2.0
    per_share = risk_ps + fees_ps
    if i["entry"] > 0 and i["stop"] < i["entry"]:
        stop_pct = risk_ps / i["entry"]
        if stop_pct < 0.005:
            reasons.append("STOP_TOO_TIGHT")
        if stop_pct > 0.20:
            reasons.append("STOP_TOO_WIDE")
    rr = (i["target"] - i["entry"] - fees_ps) / per_share if per_share > 0 else 0.0
    if rr < i["min_rr"]:
        reasons.append("REWARD_RISK_BELOW_MIN")
    if i["open_positions"] >= i["max_open"]:
        reasons.append("MAX_OPEN_POSITIONS")
    if i["daily_loss_pct"] >= i["daily_loss_limit"]:
        reasons.append("DAILY_LOSS_LIMIT")
    if i["atr"] > 0 and risk_ps > 0 and risk_ps < 0.5 * i["atr"]:
        warnings.append("STOP_INSIDE_HALF_ATR")
    if i["adv_value"] <= 0:
        warnings.append("NO_LIQUIDITY_DATA")
    q_risk = _floor_qty(i["capital"] * i["risk_pct"] / per_share) if per_share > 0 else 0
    q_cap = _floor_qty(i["capital"] * i["max_position_pct"] / i["entry"]) if i["entry"] > 0 else 0
    q_liq = (_floor_qty(i["adv_value"] * i["max_participation"] / i["entry"])
             if i["adv_value"] > 0 and i["entry"] > 0 else MAX_INT)
    qty, binding = q_risk, "risk"
    for q, name in ((q_cap, "position_cap"), (q_liq, "liquidity")):
        if q < qty:
            qty, binding = q, name
    if qty < 1 and not reasons:
        reasons.append("QUANTITY_BELOW_ONE")
    approved = not reasons
    qty = qty if approved else 0
    return {
        "decision": "APPROVE" if approved else "REJECT", "qty": qty,
        "notional": float(qty) * i["entry"], "risk_amount": float(qty) * per_share, "rr": rr,
        "binding": binding if approved else "none", "reasons": reasons, "warnings": warnings,
        "limits": {"by_risk": q_risk, "by_position_cap": q_cap, "by_liquidity": None if q_liq == MAX_INT else q_liq},
    }


def encode(plan: Dict[str, Any]) -> str:
    out = []
    for k in DEFAULTS:
        if k in plan:
            v = plan[k]
            out.append(f"{k}={int(v)}" if k in INT_KEYS else f"{k}={float(v)!r}")
    return " ".join(out)


def parse_output(line: str) -> Dict[str, Any]:
    fields = dict(kv.split("=", 1) for kv in line.split() if "=" in kv)
    if "error" in fields:
        return {"error": fields["error"]}
    codes = lambda s: [] if s == "-" else s.split(",")
    return {"decision": fields["decision"], "qty": int(fields["qty"]), "notional": float(fields["notional"]),
            "risk_amount": float(fields["risk_amount"]), "rr": float(fields["rr"]), "binding": fields["binding"],
            "reasons": codes(fields["reasons"]), "warnings": codes(fields["warnings"])}


def binary() -> Optional[Path]:
    env = os.environ.get("ZIEN_RISK_GATE")
    candidates = [Path(env)] if env else []
    candidates += [OCAML_DIR / EXE, OCAML_DIR / "_build" / "default" / "risk_gate.exe"]
    if sys.platform == "win32":
        # A Linux build (e.g. compiled inside WSL) is run through wsl.exe.
        candidates.append(OCAML_DIR / "risk_gate")
    for c in candidates:
        if c.exists():
            return c
    found = shutil.which("zien-risk-gate")
    return Path(found) if found else None


def _is_elf(path: Path) -> bool:
    try:
        with open(path, "rb") as fh:
            return fh.read(4) == b"\x7fELF"
    except OSError:
        return False


def command(exe: Path) -> List[str]:
    """How to launch the gate. Linux builds on Windows go through WSL (distro: ZIEN_WSL_DISTRO, default Ubuntu)."""
    if sys.platform == "win32" and _is_elf(exe):
        wsl = shutil.which("wsl.exe") or r"C:\Windows\System32\wsl.exe"
        return [wsl, "-d", os.environ.get("ZIEN_WSL_DISTRO", "Ubuntu"), "--cd", str(exe.parent), "--", f"./{exe.name}"]
    return [str(exe)]


def ask(exe: Path, lines: Sequence[str], timeout: float) -> List[str]:
    proc = subprocess.run(command(exe), input="\n".join(lines) + "\n", capture_output=True, text=True, timeout=timeout)
    if proc.returncode != 0:
        raise RuntimeError(proc.stderr.strip()[:200] or f"exit {proc.returncode}")
    return [line for line in proc.stdout.splitlines() if line.strip()]


def run_ocaml(plans: Sequence[Dict[str, Any]], timeout: float = 15.0) -> Optional[List[Dict[str, Any]]]:
    exe = binary()
    return [parse_output(line) for line in ask(exe, [encode(p) for p in plans], timeout)] if exe else None


ORDER_KEYS = ("entry", "stop", "target", "qty", "nav", "cash", "adv", "open")
LIMIT_KEYS = ("risk_fraction", "position_cap", "participation", "open_cap", "stop_floor")


def check_orders(orders: Sequence[Dict[str, Any]], limits: Dict[str, Any], timeout: float = 5.0) -> List[Dict[str, Any]]:
    """One {"status", "qty", "detail"} for each approved order: "agree", "blocked" (detail: the broken limits), or
    "unavailable" when OCaml gave no answer. Only "blocked" stops an order."""
    def line(order: Dict[str, Any]) -> str:
        values = [(k, order[k]) for k in ORDER_KEYS] + [(k, limits[k]) for k in LIMIT_KEYS]
        return "order " + " ".join(f"{k}={float(v)!r}" for k, v in values)

    def verdict(order: Dict[str, Any], text: str) -> Dict[str, Any]:
        status = {"verdict=ALLOW": "agree", "verdict=BLOCK": "blocked"}.get(text.split(" ")[0], "unavailable")
        return {"status": status, "qty": order["qty"], "detail": text.split("reasons=")[-1][:120]}

    try:
        exe = binary()
        answers = ask(exe, [line(o) for o in orders], timeout) if exe else ["not built"] * len(orders)
        if len(answers) != len(orders):
            raise RuntimeError("answers are missing")
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        answers = [str(exc) or type(exc).__name__] * len(orders)
    return [verdict(order, text) for order, text in zip(orders, answers)]


def compare(py: Dict[str, Any], ml: Dict[str, Any]) -> List[str]:
    diffs = []
    for k in ("decision", "qty", "binding", "reasons", "warnings"):
        if py[k] != ml.get(k):
            diffs.append(k)
    for k in ("notional", "risk_amount", "rr"):
        if not math.isclose(py[k], ml.get(k, math.nan), rel_tol=1e-12, abs_tol=1e-9):
            diffs.append(k)
    return diffs


def shadow(plan: Dict[str, Any]) -> Dict[str, Any]:
    py = evaluate(plan)
    try:
        out = run_ocaml([plan])
    except (OSError, subprocess.SubprocessError, RuntimeError) as exc:
        return {"status": "error", "detail": str(exc)[:200]}
    if out is None:
        return {"status": "not_built", "detail": "Build with: cd ocaml/risk_gate && ocamlopt -O2 -o risk_gate risk_gate.ml (or dune build)"}
    ml = out[0]
    if "error" in ml:
        return {"status": "error", "detail": ml["error"]}
    diffs = compare(py, ml)
    return {"status": "diverge" if diffs else "agree", "fields": diffs}


def kelly(trades: Sequence[float], min_trades: int = 30, cap: float = 0.25) -> Dict[str, Any]:
    """Discrete Kelly from realised trade returns; reported at half-Kelly and capped."""
    wins, losses = [t for t in trades if t > 0], [t for t in trades if t <= 0]
    if len(trades) < min_trades or not wins or not losses:
        return {"status": "INSUFFICIENT_TRADES", "trades": len(trades), "min_trades": min_trades}
    p = len(wins) / len(trades)
    b = (sum(wins) / len(wins)) / abs(sum(losses) / len(losses))
    f = p - (1 - p) / b
    return {"status": "OK", "trades": len(trades), "win_rate": p, "payoff": b, "full_kelly": f,
            "half_kelly_capped": max(0.0, min(cap, f / 2)), "edge_positive": f > 0}
