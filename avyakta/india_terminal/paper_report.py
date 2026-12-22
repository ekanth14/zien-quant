"""What worked in paper trading (audit PAPER-05 / PAPER-06 / PAPER-07 / PAPER-10): cohorts with their denominators,
chronological drawdown, evidence labels for every trade, cost stress, candidate lineage and CSV exports.

Read-only over the paper ledger. Trades written before the execution model (execution.py) are kept exactly as
recorded and labelled LEGACY_LTP_OR_UNKNOWN; nothing here restates them.
"""
from __future__ import annotations

import csv
import io
import json
import math
from collections import defaultdict
from datetime import datetime

from . import books, brackets, directions, execution
from .market import CONFIG, IST, charges_inr

MIN_TRADES, MIN_DATES = 20, 5          # below either, a cohort is shown as INSUFFICIENT_EVIDENCE
DIMENSIONS = ("strategy", "direction", "product", "holding", "close_date", "actor", "evidence", "rule_version", "run_mode",
              "reason", "tier", "net_r_bucket", "book")
STRESS_BPS = (0, 5, 10, 15, 20)


# ---------------------------------------------------------------------------------------------- trade view
def evidence_of(t) -> str:
    ev = t.get("exit_evidence")
    if isinstance(ev, dict) and ev.get("evidence"):
        return ev["evidence"]
    return execution.LEGACY_PROVENANCE


def planned_net_r(t):
    """Planned net reward/risk of a trade at its entry: recorded since 1 Dec 2026 (brackets.economics), otherwise worked
    out from its recorded entry, initial stop / target and quantity with path-specific charges and a stressed stop."""
    planned = t.get("planned") if isinstance(t.get("planned"), dict) else None
    if planned and planned.get("net_r") is not None:
        return planned["net_r"]
    try:
        return brackets.economics(directions.direction_of(t), t.get("product") or "MIS", float(t["entry"]),
                                  float(t.get("initial_stop") or t["stop"]), float(t.get("initial_target") or t["target"]),
                                  int(t.get("initial_qty") or t["qty"])).get("net_r")
    except (KeyError, TypeError, ValueError):
        return None


def r_bucket(r) -> str:
    gate = float(brackets.settings()["min_net_r"])
    if r is None:
        return "unknown"
    return "net R < 1.0" if r < 1 else f"net R 1.0-{gate:g}" if r < gate else f"net R >= {gate:g}"


def book_tag(t):
    """The book a closed trade counts in, or "before the books" when it closed before they started (the single pot)."""
    start = books.since() if books.settings().get("enabled") else None
    return books.book_of(t) if books.counts(t, start) else "before the books"


def trade_view(t) -> dict:
    t = directions.normalise_trade(t)
    net_r = planned_net_r(t)
    opened, closed = t.get("opened"), t.get("closed")
    try:
        o, c = datetime.fromisoformat(opened), datetime.fromisoformat(closed)
        minutes = round((c - o).total_seconds() / 60, 1)
        holding = "overnight" if o.astimezone(IST).date() != c.astimezone(IST).date() else "same_day"
    except (TypeError, ValueError):
        minutes, holding = None, "unknown"
    ev = t.get("exit_evidence") if isinstance(t.get("exit_evidence"), dict) else {}
    trig = t.get("trigger") if isinstance(t.get("trigger"), dict) else {}
    return {**t, "book": book_tag(t), "evidence": evidence_of(t), "holding": holding, "duration_min": minutes,
            "trigger_source": trig.get("source") or ("manual" if t.get("reason") == "manual_close" else None),
            "fill_source": ev.get("quote_source"), "fill_observation": ev.get("observation_id"),
            "close_date": (closed or "")[:10], "actor": "manual" if t.get("strategy") == "manual" or t.get("reason") == "manual_close" else "bot",
            "rule_version": t.get("strategy_version") or "before lineage (1 Dec 2026)",
            "run_mode": t.get("run_mode") or "FORWARD_PAPER (legacy fill model)",
            "slippage": ev.get("estimated_slippage"), "position_id": t.get("position_id"),
            "planned_net_r": net_r, "net_r_bucket": r_bucket(net_r),
            "fee_drag": (t["charges"] / abs(t["gross"])) if t.get("gross") else None}


def cohort_stats(rows) -> dict:
    out = execution.stats([r["net"] for r in rows])
    dates = {r["close_date"] for r in rows}
    gross = sum(r["gross"] for r in rows)
    fees = sum(r["charges"] for r in rows)
    durations = [r["duration_min"] for r in rows if r.get("duration_min") is not None]
    out.update(gross=execution.paise(gross), fees=execution.paise(fees), dates=len(dates),
               fee_drag=(fees / abs(gross)) if gross else None,
               median_minutes=sorted(durations)[len(durations) // 2] if durations else None,
               evidence=("INSUFFICIENT_EVIDENCE" if out["n"] < MIN_TRADES or len(dates) < MIN_DATES else "OK"))
    return out


def matches(row, filters) -> bool:
    for k, v in (filters or {}).items():
        if v in (None, "", "ALL"):
            continue
        if k == "from":
            if row["close_date"] < v:
                return False
        elif k == "to":
            if row["close_date"] > v:
                return False
        elif str(row.get(k)) != str(v):
            return False
    return True


def cohorts(trades, filters=None) -> dict:
    rows = [trade_view(t) for t in trades]
    rows = [r for r in rows if matches(r, filters)]
    by = {}
    for dim in DIMENSIONS:
        groups = defaultdict(list)
        for r in rows:
            groups[str(r.get(dim))].append(r)
        by[dim] = {k: cohort_stats(v) for k, v in sorted(groups.items())}
    options = {dim: sorted({str(trade_view(t).get(dim)) for t in trades}) for dim in DIMENSIONS}
    return {"filters": filters or {}, "denominator": {"trades": len(rows), "of_all": len(trades),
            "dates": len({r["close_date"] for r in rows}), "positions": len({r["position_id"] or id(r) for r in rows})},
            "total": cohort_stats(rows), "by": by, "options": options,
            "stress": stress(rows), "note": "Legacy rows keep their recorded prices and charges; their evidence is "
            "LEGACY_LTP_OR_UNKNOWN (no executable quote was stored). Historical replay and forward paper are never pooled: "
            "filter by run_mode."}


def stress(rows) -> dict:
    """Closed net under extra adverse friction per leg (size and booked charges unchanged): a sensitivity, not a replay."""
    out = {str(b): execution.paise(sum(execution.stressed_net(r, b) for r in rows)) for b in STRESS_BPS}
    notional = sum(abs(r["entry"] * r["qty"]) + abs(r["exit"] * r["qty"]) for r in rows)
    net = sum(r["net"] for r in rows)
    out["break_even_bps_per_leg"] = round(net / notional * 1e4, 2) if notional else None
    spread = [r for r in rows if isinstance(r.get("exit_evidence"), dict) and r["exit_evidence"].get("best_ask")]
    if spread:                                       # quote-evidenced trades: a doubled spread costs one more half-spread per leg
        extra = 0.0
        for r in spread:
            ev = r["exit_evidence"]
            half = (ev["best_ask"] - ev["best_bid"]) / 2
            extra += half * r["qty"] * 2
        out["doubled_spread_quote_trades"] = {"trades": len(spread), "net_after": execution.paise(sum(r["net"] for r in spread) - extra)}
    return out


# ---------------------------------------------------------------------------------------------- drawdown
def drawdowns(equity_days, nav_marks, trades, start=None) -> dict:
    """Three labelled measures, never mixed: chronological NAV marks (intraday, since the marks began), close-to-close
    from the daily equity rows (what history allows before marks), and realised-only."""
    out = {}
    if len(nav_marks) >= 2:
        series = [m["nav"] for m in nav_marks]
        dd = execution.drawdown(series)
        out["chronological"] = {**dd, "since": datetime.fromtimestamp(nav_marks[0]["at"], IST).isoformat(timespec="minutes"),
                                "label": "Peak-to-trough of timestamped NAV marks (at most one a minute and at every fill)"}
    start = CONFIG["risk"]["initial_nav"] if start is None else start      # the books: their fresh capital
    closes = [start] + [d["last"] for d in equity_days]
    out["close_to_close"] = {**execution.drawdown(closes), "days": len(equity_days),
                             "label": "Close-to-close: the last NAV of each session day (no intraday path is reconstructed)"}
    realised, path = start, [start]
    for t in sorted(trades, key=lambda x: x.get("closed") or ""):
        realised += t["net"]
        path.append(realised)
    out["realised_only"] = {**execution.drawdown(path), "label": "Realised P&L only, in order of closing"}
    return out


# ---------------------------------------------------------------------------------------------- open positions
def position_view(p, now_ts, running) -> dict:
    p = directions.normalise_position(p)
    d = p["direction"]
    mark = p["mark"]
    try:
        exit_fees = charges_inr(p["product"], p["exit_side"], float(mark), int(p["qty"]))["total"]
    except (ValueError, KeyError, TypeError):
        exit_fees = None
    liquidation = (p["gross_unrealised"] - p["entry_fee"] - exit_fees) if exit_fees is not None else None
    pct = lambda a, b: (a / b - 1) if a and b else None
    mark_at = p.get("mark_at") or p.get("last_bar")
    pending = p.get("pending_exit") or {}
    from .ledger import open_stressed_loss
    net_r = planned_net_r(p)
    from . import cnc
    lock = cnc.sellable(p, datetime.fromtimestamp(now_ts, IST))
    extra = {"cnc_lock": {k: lock[k] for k in ("sellable", "locked", "release_date", "reason")} if lock["lots"] else None,
             "lock_text": cnc.lock_text(lock) or None, "deferred_exit": bool(pending.get("deferred")),
             "trailing": p.get("trail"), "revisions": len(p.get("target_revisions") or [])}
    return {**p, **extra, "book": books.book_of(p), "mark_age_s": round(now_ts - float(mark_at), 1) if mark_at else None,
            "planned_net_r": net_r, "stressed_loss": open_stressed_loss(p),
            "estimated_exit_charges": exit_fees, "estimated_liquidation_net": liquidation,
            "stop_from_entry": pct(p["stop"], p["entry"]), "stop_from_mark": pct(p["stop"], mark),
            "target_from_entry": pct(p["target"], p["entry"]), "target_from_mark": pct(p["target"], mark),
            "monitored": bool(running), "pending_reason": pending.get("reason"),
            "why_open": None if p.get("status", "OPEN") == "OPEN" else
            (f"protective stop deferred (CNC holding rule): sells from {pending.get('deferred_until')} against a fresh book"
             if pending.get("deferred") and lock["locked"] else
             f"{pending.get('reason', 'exit')} pending: {p.get('last_exit_problem') or 'waiting for a fresh executable book'}"),
            "entry_evidence_label": (p.get("entry_evidence") or {}).get("evidence") or execution.LEGACY_PROVENANCE}


# ---------------------------------------------------------------------------------------------- lineage
TERMINAL = ("EntryBlocked", "CandidateArbitrated", "CandidateExpired", "ShortSetupInvalid", "EntryPaused", "DecisionAudit")


def candidates(events) -> list:
    """One row per signal: its proposal, terminal outcome (named primary reason + secondary tags), timings and the
    position it opened. Signals from before lineage existed are LEGACY_UNKNOWN."""
    by_signal, by_proposal, rows = {}, {}, []
    for ev in events:
        d = ev["detail"]
        if ev["kind"] == "Signal":
            row = {"signal_id": d.get("signal_id"), "time": ev["stamp"], "symbol": ev["symbol"], "strategy": d.get("strategy"),
                   "direction": d.get("direction") or "LONG", "run_id": d.get("run_id"), "strategy_version": d.get("strategy_version"),
                   "proposal_id": None, "outcome": "LEGACY_UNKNOWN" if not d.get("signal_id") else "OPEN_OR_UNRECORDED",
                   "primary": None, "secondary": [], "timings": None, "position_id": None}
            rows.append(row)
            if d.get("signal_id"):
                by_signal[d["signal_id"]] = row
        elif ev["kind"] == "TradeIntent" and d.get("signal_id") in by_signal:
            by_signal[d["signal_id"]]["proposal_id"] = d.get("proposal_id")
            by_proposal[d.get("proposal_id")] = by_signal[d["signal_id"]]
        elif ev["kind"] in TERMINAL:
            row = by_proposal.get(d.get("proposal_id")) or by_signal.get(d.get("signal_id"))
            if row is None:
                continue
            if ev["kind"] == "DecisionAudit":
                row["outcome"] = "APPROVED" if d.get("decision") == "APPROVED" else "REJECTED"
                row["primary"], row["secondary"] = d.get("primary"), d.get("secondary") or []
                row["timings"] = d.get("timings")
            else:
                row["outcome"] = {"EntryBlocked": "PRE_VETO", "CandidateArbitrated": "SAME_BAR_ARBITRATION",
                                  "CandidateExpired": "EXPIRED", "ShortSetupInvalid": "SETUP_INVALID",
                                  "EntryPaused": "PAUSED"}[ev["kind"]]
                row["primary"] = d.get("primary") or d.get("reason") or row["outcome"]
                row["secondary"] = (d.get("vetoes") or [])[1:]
        elif ev["kind"] == "OrderRequest" and d.get("proposal_id") in by_proposal and d.get("position_id"):
            by_proposal[d["proposal_id"]]["position_id"] = d["position_id"]
    return rows


def to_csv(rows, columns) -> str:
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(columns)
    for r in rows:
        w.writerow([json.dumps(r.get(c), default=str) if isinstance(r.get(c), (dict, list)) else r.get(c) for c in columns])
    return buf.getvalue()


TRADE_COLUMNS = ("position_id", "order_id", "fill_id", "proposal_id", "signal_id", "run_id", "run_mode", "symbol", "direction",
                 "product", "strategy", "rule_version", "opened", "closed", "qty", "entry", "exit", "stop", "target",
                 "initial_stop", "initial_risk_inr", "reason", "gross", "charges", "entry_fee", "exit_fee", "net", "evidence",
                 "slippage", "holding", "duration_min", "planned_net_r", "config_digest", "fill_model_version", "fee_version",
                 "status", "trigger_source", "fill_source", "fill_observation", "book")
CANDIDATE_COLUMNS = ("signal_id", "proposal_id", "position_id", "run_id", "time", "symbol", "strategy", "strategy_version",
                     "direction", "outcome", "primary", "secondary", "timings")


def load_events(db) -> list:
    return [{"stamp": r[0], "kind": r[1], "symbol": r[2], "detail": json.loads(r[3] or "{}")}
            for r in db.execute("SELECT stamp,kind,symbol,detail FROM events ORDER BY id")]
