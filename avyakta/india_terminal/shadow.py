"""Shadow evaluation of the gates on the recorded candidate stream (audit PAPER-08 / PAPER-09 / PAPER-10).

For every proposal the fleet made (TradeIntent), what would the same bracket have done, whether or not it was
entered? The path comes from the local 15-minute candle archive with the shared bar-proxy model
(execution.bar_path: bars that START after the decision, stop first when one bar touches both, gaps at the open),
so every number here carries BAR_PROXY evidence and never mixes with forward-paper fills.

Compared, on identical candidates and an identical exit model:
  * the deterministic gate (every risk check except the AI debate / meta label) versus the AI debate gate;
  * what was actually taken;
  * long versus short, and each strategy (EMA 9/21 and volatility-breakout shorts are the controls for the
    morning short setups).
Groups below MIN_N candidates or MIN_DATES independent dates are INSUFFICIENT_EVIDENCE: nothing here is a
promotion decision, and nothing is tuned on it.
"""
from __future__ import annotations

import json
import sqlite3
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from statistics import mean, median

from . import brackets, execution
from .market import CONFIG, IST, RUNTIME, charges_inr

MIN_N, MIN_DATES = 30, 10
BASIS_TOLERANCE = 0.2          # first archived open this far from the recorded entry: different price basis, excluded
MODEL_GATES = ("DEBATE", "META_LABEL_SKIP")
STRESS = (5, 10, 15)


def _ro(path: Path):
    db = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=8)
    db.row_factory = sqlite3.Row
    return db


def round_trip_bps(product: str, price: float = 1000.0, qty: int = 100) -> float:
    """Booked charges for one buy and one sell of Rs 1 lakh in this product, in basis points of the notional."""
    try:
        total = charges_inr(product, "BUY", price, qty)["total"] + charges_inr(product, "SELL", price, qty, dp_due=False)["total"]
    except (ValueError, KeyError):
        return 0.0
    return 1e4 * total / (price * qty)


def pair(events):
    """TradeIntent -> its risk decision. New records join on proposal_id; older ones on the nearest following
    unpaired RiskDecision / DecisionAudit of the same stock (labelled pairing=nearest_following)."""
    open_by_symbol, by_id, out = defaultdict(list), {}, []
    for ev in events:
        d = ev["detail"]
        if ev["kind"] == "TradeIntent":
            row = {"proposal": d, "intent_at": ev["stamp"], "symbol": ev["symbol"], "decision": None, "decided_at": None,
                   "pairing": "proposal_id" if d.get("proposal_id") else "nearest_following"}
            out.append(row)
            if d.get("proposal_id"):
                by_id[d["proposal_id"]] = row
            else:
                open_by_symbol[ev["symbol"]].append(row)
        elif ev["kind"] in ("RiskDecision", "DecisionAudit"):
            row = by_id.get(d.get("proposal_id"))
            if row is None and not d.get("proposal_id") and open_by_symbol.get(ev["symbol"]):
                row = open_by_symbol[ev["symbol"]].pop(0)
            if row is None or row["decision"] is not None:
                continue
            if ev["kind"] == "RiskDecision":
                row["decision"], row["decided_at"] = {"vetoes": d.get("vetoes") or []}, ev["stamp"]
            elif d.get("decision") in ("CANDIDATE_EXPIRED", "DATA_PAUSED"):
                row["decision"], row["decided_at"] = {"vetoes": [d["decision"]]}, ev["stamp"]
    return out


def classify(row) -> dict:
    vetoes = (row["decision"] or {}).get("vetoes")
    if vetoes is None:
        return {"gate": "UNDECIDED"}
    other = [v for v in vetoes if v not in MODEL_GATES]
    return {"gate": "DECIDED", "taken": not vetoes, "deterministic_ok": not other,
            "llm": "REJECT" if any(v in MODEL_GATES for v in vetoes) else "APPROVE", "vetoes": vetoes}


def summarise(rows) -> dict:
    done = [r for r in rows if r["path"].get("net_bps") is not None]
    dates = {r["date"] for r in done}
    out = {"n": len(rows), "with_path": len(done), "missing": len(rows) - len(done), "dates": len(dates),
           "basis_mismatch": sum(r["path"].get("outcome") == "PRICE_BASIS_MISMATCH" for r in rows)}
    if done:
        nets = [r["path"]["net_bps"] for r in done]
        out.update(mean_net_bps=round(mean(nets), 2), median_net_bps=round(median(nets), 2),
                   target_first=sum(r["path"]["outcome"] == "target" for r in done) / len(done),
                   win_rate=sum(x > 0 for x in nets) / len(done),
                   ambiguous=sum(bool(r["path"].get("ambiguous")) for r in done),
                   stress={f"+{b}bps/leg": round(mean(nets) - 2 * b, 2) for b in STRESS})
    out["evidence"] = "INSUFFICIENT_EVIDENCE" if len(done) < MIN_N or len(dates) < MIN_DATES else "BAR_PROXY"
    return out


def evaluate(ledger_path: Path = None, candles_path: Path = None) -> dict:
    ledger_path = ledger_path or RUNTIME / "india_terminal.db"
    candles_path = candles_path or RUNTIME / "candles.db"
    with _ro(ledger_path) as db:
        events = [{"stamp": r[0], "kind": r[1], "symbol": r[2], "detail": json.loads(r[3] or "{}")}
                  for r in db.execute("SELECT stamp,kind,symbol,detail FROM events WHERE kind IN "
                                      "('TradeIntent','RiskDecision','DecisionAudit','ShadowCandidate') ORDER BY id")]
    shadow_events = [e for e in events if e["kind"] == "ShadowCandidate"]
    rows = pair([e for e in events if e["kind"] != "ShadowCandidate"])
    bcfg = brackets.settings()
    bars_cache = {}
    try:
        cdb = _ro(candles_path)
    except sqlite3.Error:
        cdb = None
    evaluated = []
    for r in rows:
        p, c = r["proposal"], classify(r)
        if c["gate"] != "DECIDED":
            continue
        try:
            start = datetime.fromisoformat(r["decided_at"]).timestamp()
            end = datetime.fromisoformat(p["expires"]).timestamp()
            entry, stop, target = float(p["entry"]), float(p["stop"]), float(p["target"])
        except (KeyError, TypeError, ValueError):
            continue
        sym = r["symbol"]
        if sym not in bars_cache:
            bars_cache[sym] = [] if cdb is None else [
                {"t": t, "o": o, "h": h, "l": l, "c": cl} for t, o, h, l, cl in cdb.execute(
                    "SELECT ts,o,h,l,c FROM candles WHERE symbol=? AND timeframe=15 ORDER BY ts", (sym,))]
        direction, product = p.get("direction") or "LONG", p.get("product") or "MIS"
        cost = round_trip_bps(product, entry, 100)
        path = execution.bar_path(direction, entry, stop, target, bars_cache[sym], start, end, cost)
        first = next((b for b in bars_cache[sym] if start <= b["t"] < end), None)
        mismatch = bool(first and abs(first["o"] / entry - 1) > BASIS_TOLERANCE)
        if mismatch:
            # The archive's price basis differs from the recorded entry (a split / bonus adjustment): not scored.
            path = {"outcome": "PRICE_BASIS_MISMATCH", "evidence": execution.BAR_PROXY, "first_open": first["o"]}
        policies = {} if mismatch else bracket_policies(direction, product, entry, stop, target, p, bars_cache[sym],
                                                        start, end, cost, path, bcfg)
        evaluated.append({**c, "symbol": sym, "date": r["decided_at"][:10], "direction": direction,
                          "strategy": p.get("strategy"), "product": product, "path": path, "pairing": r["pairing"],
                          "policies": policies})
    shadow_rows = []
    for ev in shadow_events:                       # shadow-only rules (short_rules mode "shadow"): never traded
        p = ev["detail"]
        sym = ev["symbol"]
        row = {"symbol": sym, "date": ev["stamp"][:10], "strategy": p.get("strategy"), "rule": p.get("rule"),
               "blocked": bool(p.get("would_be_vetoes")), "vetoes": p.get("would_be_vetoes") or []}
        try:
            start = datetime.fromisoformat(ev["stamp"]).timestamp()
            end = datetime.fromisoformat(p["expires"]).timestamp()
            entry, stop, target = float(p["entry"]), float(p["stop"]), float(p["target"])
        except (KeyError, TypeError, ValueError):
            shadow_rows.append({**row, "path": {"outcome": "BRACKET_INVALID"}})
            continue
        if sym not in bars_cache:
            bars_cache[sym] = [] if cdb is None else [
                {"t": t, "o": o, "h": h, "l": l, "c": cl} for t, o, h, l, cl in cdb.execute(
                    "SELECT ts,o,h,l,c FROM candles WHERE symbol=? AND timeframe=15 ORDER BY ts", (sym,))]
        path = execution.bar_path("SHORT", entry, stop, target, bars_cache[sym], start, end, round_trip_bps("MIS", entry, 100))
        shadow_rows.append({**row, "path": path})
    if cdb is not None:
        cdb.close()
    det = [x for x in evaluated if x["deterministic_ok"]]
    groups = {
        "all_decided": summarise(evaluated),
        "deterministic_gate_passed": summarise(det),
        "deterministic_passed_llm_approved": summarise([x for x in det if x["llm"] == "APPROVE"]),
        "deterministic_passed_llm_rejected": summarise([x for x in det if x["llm"] == "REJECT"]),
        "taken": summarise([x for x in evaluated if x["taken"]]),
    }
    rejected = [x for x in det if x["llm"] == "REJECT" and x["path"].get("outcome") in ("target", "stop", "time")]
    by_direction = {d: summarise([x for x in evaluated if x["direction"] == d]) for d in ("LONG", "SHORT")}
    by_strategy = defaultdict(list)
    for x in evaluated:
        by_strategy[f"{x['strategy']} · {x['direction']}"].append(x)
    return {"as_of": datetime.now(IST).isoformat(timespec="seconds"), "evidence": execution.BAR_PROXY,
            "model": "execution.bar_path on archived 15-minute bars after the decision; stop first on ambiguous bars; "
                     "booked round-trip charges subtracted; no spread, partial fill or queue modelled",
            "candidates": len(rows), "decided": len(evaluated),
            "pairing": {k: sum(x["pairing"] == k for x in evaluated) for k in ("proposal_id", "nearest_following")},
            "gates": groups,
            "llm_take_rate": (sum(x["llm"] == "APPROVE" for x in det) / len(det)) if det else None,
            "llm_rejected_valid_move_rate": (sum(x["path"]["outcome"] == "target" for x in rejected) / len(rejected)) if rejected else None,
            "by_direction": by_direction, "by_strategy": {k: summarise(v) for k, v in sorted(by_strategy.items())},
            "bracket_policies": policy_report(evaluated, bcfg),
            "shadow_rules": {"candidates": len(shadow_rows),
                             "by_rule": {k: summarise([x for x in shadow_rows if x["strategy"] == k])
                                         for k in sorted({x["strategy"] for x in shadow_rows if x["strategy"]})},
                             "would_have_been_blocked": sum(x["blocked"] for x in shadow_rows),
                             "not_blocked": summarise([x for x in shadow_rows if not x["blocked"]]),
                             "note": "Morning short rules in shadow mode: each is recorded once per stock and day with the "
                                     "bracket it would have used (sold at the bid, covered by 11:00) and scored on the same "
                                     "bar-proxy model as the EMA 9/21 and volatility-breakout short controls above."},
            "note": f"Groups under {MIN_N} candidates or {MIN_DATES} dates are INSUFFICIENT_EVIDENCE. Use for review only: "
                    "promote nothing before a frozen, held-out forward test."}


# ---------------------------------------------------------------------------------------------- bracket policies
POLICIES = {"current": "Recorded bracket (what the fleet proposed)",
            "current_trail": "Recorded bracket + Chandelier trail after 1R",
            "adaptive": "Adaptive bracket: Wilder ATR + swing structure + spread, 2R target",
            "adaptive_trail": "Adaptive bracket + Chandelier trail after 1R"}


def bracket_policies(direction, product, entry, stop, target, proposal, bars, start, end, cost, path, cfg) -> dict:
    """The same candidate under each stop / target policy (brackets.py), on bars that start after the decision."""
    pre = [b for b in bars if b["t"] + 900 <= start][-80:]          # completed before the decision only
    spread = proposal.get("spread")
    spread_inr = float(spread) * entry if isinstance(spread, (int, float)) else None
    out = {"current": path,
           "current_trail": brackets.trail_path(direction, entry, stop, target, pre, bars, start, end, cost, cfg)}
    qty = max(1, int(CONFIG["risk"]["position_cap"] * CONFIG["risk"]["initial_nav"] // entry))
    out["current_net_r"] = brackets.economics(direction, product, entry, stop, target, qty, cfg).get("net_r")
    a = brackets.adaptive(direction, entry, pre, spread_inr, cfg)
    if a is None:
        out["adaptive"] = out["adaptive_trail"] = {"outcome": "ATR_OR_STRUCTURE_WARMUP", "evidence": execution.BAR_PROXY}
        return out
    out["adaptive"] = execution.bar_path(direction, entry, a["stop"], a["target"], bars, start, end, cost)
    out["adaptive_trail"] = brackets.trail_path(direction, entry, a["stop"], a["target"], pre, bars, start, end, cost, cfg)
    out["adaptive_levels"] = {"stop": a["stop"], "target": a["target"], "structure_wider": a["structure_wider"]}
    out["adaptive_net_r"] = brackets.economics(direction, product, entry, a["stop"], a["target"], qty, cfg).get("net_r")
    return out


def policy_report(evaluated, cfg) -> dict:
    """Each policy on identical candidates, plus the minimum net reward/risk gate split for the current and the
    adaptive bracket (planned at a full company-size position, path-specific charges, stressed stop)."""
    scored = [x for x in evaluated if x.get("policies")]
    view = lambda rows, k: [{**x, "path": x["policies"][k]} for x in rows if isinstance(x["policies"].get(k), dict)]
    gate = float(cfg["min_net_r"])
    out = {"policies": {k: {"label": v, **summarise(view(scored, k))} for k, v in POLICIES.items()},
           "taken_only": {k: summarise(view([x for x in scored if x["taken"]], k)) for k in ("current", "adaptive")},
           "min_net_r": gate}
    for side in ("current", "adaptive"):
        rs = [x for x in scored if x["policies"].get(side + "_net_r") is not None]
        nets = sorted(x["policies"][side + "_net_r"] for x in rs)
        out[side + "_net_r"] = {"n": len(nets), "median": nets[len(nets) // 2] if nets else None,
                                "under_1": sum(r < 1 for r in nets), f"under_{gate:g}": sum(r < gate for r in nets),
                                "gate_kept": summarise(view([x for x in rs if x["policies"][side + "_net_r"] >= gate], side)),
                                "gate_rejected": summarise(view([x for x in rs if x["policies"][side + "_net_r"] < gate], side))}
    out["note"] = ("Same candidates, same bar-proxy exits, booked round-trip charges. Live since 2 Dec 2026: the recorded "
                   "(strategy) bracket, the net reward/risk gate and the Chandelier trail; the adaptive bracket was "
                   "switched off after it scored worst with the gate. Spread is unknown for candidates recorded before "
                   "1 Dec 2026 (taken as 0 in the adaptive distance).")
    return out

