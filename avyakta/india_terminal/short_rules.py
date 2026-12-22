"""Morning short-only setups for NSE cash equities (intraday, MIS), from the research dossier
~/Documents/finance/NSE_SHORT_STRATEGY_RESEARCH.json (as of 1 Dec 2026).

The dossier's priority candidates, adapted to the 15-minute bars the fleet already reads (no extra FYERS data):

  Short ORB 15m        orb5:        a red, high-volume opening bar (volume >= the mean of the 14 previous sessions'
                                    opening bars), then the first completed close below its low. Stop: entry + 0.1 x
                                    daily ATR14 (the paper's rule); target 2R below.
  Short gap fade       gap_fade:    a gap up of 0.3-2 % over the previous close, a red opening bar, then the first close
                                    below its low. Stop: opening high + one tick; target: the previous close.
  Short failed rally   failed_rally: from 09:45, a close more than 1 % above the session VWAP arms it; within the next
                                    two bars a close below the previous bar's low triggers. Stop: the highest high since
                                    it armed + one tick; target: the VWAP when it triggered.
  Short failed high    failed_high: a 15-minute high above the highest high of the 20 previous sessions, then a
                                    close back below that level. Stop: the highest high since the breakout + one tick;
                                    target 2R below.

Each rule is "paper" (trades on paper), "shadow" (recorded as a ShadowCandidate and evaluated against the archive,
never traded, no AI debate, no order book) or false (off) in config/india.json (short_rules.rules). The two kept rules
(orb5, failed_rally) ran in shadow from 1 Dec 2026 (audit PAPER-09) and trade on paper since 2 Dec 2026 (owner's
decision); like every automatic short they need BOT SHORTS on (entries.json). Paper-mode setups are
never copied by the real-money mirror unless live_trading.json sets "copy_short_setups": true.

All of them: only on normal sessions (not special/Muhurat ones), only on bars that closed by 10:45 IST, one trade per
rule per stock per day (the first trigger only), covered by 11:00 IST at the latest (time exit), never a target at or
above the entry. Stops are never tighter than the app's minimum stop (risk.stop_floor). The trade still passes the AI
debate and every risk check (short permission, price bands, caps, stop guard ...) like any other entry.

The dossier is explicit that none of these has a verified NSE short-only net edge yet: these are paper experiments.
Each has its own strategy name so its results can be compared with the existing EMA 9/21 and volatility-breakout
shorts (the controls), which are unchanged.
"""
from __future__ import annotations

import math
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Sequence

from .market import CONFIG, IST

RULE_VERSION = "short-rules-1 (dossier 2026-12-01)"
TICK = 0.05                       # one NSE tick at any price level (coarse enough to be valid everywhere)
BAR = 900

DEFAULTS = {
    "enabled": True,
    "last_bar_end": "10:45",       # signals only from bars that closed by then ...
    "cover_by": "11:00",           # ... and every position is covered by then (time exit)
    "orb_rvol_sessions": 14,
    "orb_min_rvol": 1.0,
    "orb_atr_stop": 0.1,
    "reward_risk": 2.0,
    "gap_min": 0.003,
    "gap_max": 0.02,
    "rally_wait_minutes": 30,
    "rally_deviation": 0.01,
    "rally_confirm_bars": 2,
    "high_sessions": 20,
    "watch_when_risk_off": 5,
    "sector_rank_watch": 0,        # while BOT SHORTS is on: this many weakest-vs-sector stocks watched for shorts
    "rules": {"gap_fade": True, "orb5": True, "failed_rally": True, "failed_high": True},
}


def settings() -> dict:
    return {**DEFAULTS, **(CONFIG.get("short_rules") or {})}


def _hm(text: str) -> tuple:
    hour, minute = map(int, text.split(":"))
    return hour, minute


def _at(day, text: str) -> float:
    hour, minute = _hm(text)
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST).timestamp()


def _day(bar) -> object:
    return datetime.fromtimestamp(bar["t"], IST).date()


def today_bars(bars: Sequence[dict], day, open_hm: str) -> List[dict]:
    """Today's completed bars, only when they start exactly at the open and follow each other without a gap."""
    out = [b for b in bars if _day(b) == day]
    if not out or out[0]["t"] != _at(day, open_hm):
        return []
    for prev, cur in zip(out, out[1:]):
        if cur["t"] - prev["t"] != BAR:
            return []
    if any(not all(isinstance(b.get(k), (int, float)) and b[k] > 0 for k in "ohlc") for b in out):
        return []
    return out


def vwap(bars: Sequence[dict]) -> List[Optional[float]]:
    """Session-to-date VWAP from bars: sum(((H+L+C)/3) x V) / sum(V); None while there is no volume."""
    num = den = 0.0
    out = []
    for b in bars:
        v = float(b.get("v") or 0)
        num += (b["h"] + b["l"] + b["c"]) / 3 * v
        den += v
        out.append(num / den if den > 0 else None)
    return out


def wilder_atr(daily: Sequence[dict], n: int = 14) -> Optional[float]:
    if len(daily) < n + 1:
        return None
    tr = [max(b["h"] - b["l"], abs(b["h"] - p["c"]), abs(b["l"] - p["c"])) for p, b in zip(daily, daily[1:])]
    value = sum(tr[:n]) / n
    for x in tr[n:]:
        value = (value * (n - 1) + x) / n
    return value


def first_break(today: Sequence[dict], level: float, start: int = 1) -> Optional[int]:
    """Index of the first bar (from `start`) that closed below `level`."""
    for i in range(start, len(today)):
        if today[i]["c"] < level:
            return i
    return None


def orb(today, opening_volumes, daily, cfg) -> Optional[dict]:
    first = today[0]
    if not first["c"] < first["o"]:
        return None
    need = int(cfg["orb_rvol_sessions"])
    if len(opening_volumes) < need:
        return None
    mean = sum(opening_volumes[-need:]) / need
    rvol = first.get("v", 0) / mean if mean > 0 else None
    if rvol is None or rvol < cfg["orb_min_rvol"]:
        return None
    if first_break(today, first["l"]) != len(today) - 1:
        return None
    atr = wilder_atr(daily)
    if not atr:
        return None
    return {"rule": "orb5", "strategy": "Short ORB 15m", "stop_offset": cfg["orb_atr_stop"] * atr,
            "reward_risk": cfg["reward_risk"],
            "evidence": {"opening_low": first["l"], "opening_high": first["h"], "opening_rvol": round(rvol, 2),
                         "daily_atr14": round(atr, 2)}}


def gap_fade(today, prev_close, cfg) -> Optional[dict]:
    first = today[0]
    if not prev_close or not first["c"] < first["o"]:
        return None
    gap = first["o"] / prev_close - 1
    if not cfg["gap_min"] < gap < cfg["gap_max"]:
        return None
    if first_break(today, first["l"]) != len(today) - 1:
        return None
    return {"rule": "gap_fade", "strategy": "Short gap fade", "stop_level": first["h"] + TICK, "target_level": prev_close,
            "evidence": {"previous_close": prev_close, "gap_pct": round(100 * gap, 2), "opening_low": first["l"],
                         "opening_high": first["h"]}}


def failed_rally(today, cfg) -> Optional[dict]:
    """Armed by a close more than rally_deviation above VWAP (after the wait); triggered by a close below the previous
    bar's low within rally_confirm_bars bars. Only the day's first trigger counts."""
    vw = vwap(today)
    wait = max(1, int(cfg["rally_wait_minutes"]) * 60 // BAR)
    armed = None
    for j in range(max(1, wait - 1), len(today)):                     # the bar that closes 30 min after the open
        if armed is not None and j - armed <= cfg["rally_confirm_bars"] and today[j]["c"] < today[j - 1]["l"]:
            if j != len(today) - 1:
                return None                                            # it already triggered earlier today
            if vw[j] is None:
                return None
            high = max(b["h"] for b in today[armed:j + 1])
            return {"rule": "failed_rally", "strategy": "Short failed rally", "stop_level": high + TICK,
                    "target_level": vw[j],
                    "evidence": {"armed_bar": datetime.fromtimestamp(today[armed]["t"] + BAR, IST).strftime("%H:%M"),
                                 "deviation_pct": round(100 * (today[armed]["c"] / vw[armed] - 1), 2),
                                 "vwap": round(vw[j], 2), "high_since_armed": high}}
        if armed is not None and j - armed > cfg["rally_confirm_bars"]:
            armed = None                                               # not confirmed in time: may arm again
        if armed is None and vw[j] and today[j]["c"] / vw[j] - 1 > cfg["rally_deviation"]:
            armed = j
    return None


def failed_high(today, daily, cfg) -> Optional[dict]:
    n = int(cfg["high_sessions"])
    if len(daily) < n:
        return None
    h20 = max(b["h"] for b in daily[-n:])
    breakout = next((i for i, b in enumerate(today) if b["h"] > h20), None)
    if breakout is None:
        return None
    back = next((i for i in range(breakout + 1, len(today)) if today[i]["c"] < h20), None)     # a later close
    if back != len(today) - 1:
        return None
    high = max(b["h"] for b in today[breakout:])
    return {"rule": "failed_high", "strategy": "Short failed high", "stop_level": high + TICK,
            "reward_risk": cfg["reward_risk"],
            "evidence": {"high_20_sessions": h20, "breakout_bar": datetime.fromtimestamp(today[breakout]["t"], IST).strftime("%H:%M"),
                         "high_since_breakout": high}}


MODES = ("paper", "shadow", "off")


def rule_mode(cfg: dict, name: str) -> str:
    """How a rule runs: 'paper' (it trades on paper, true in older configs), 'shadow' (recorded and evaluated, never
    traded, no AI debate, no order book) or 'off' (false)."""
    value = {**DEFAULTS["rules"], **(cfg.get("rules") or {})}.get(name, True)
    if value is True or value == "paper":
        return "paper"
    if value == "shadow":
        return "shadow"
    return "off"


def evaluate(symbol: str, bars: Sequence[dict], now: datetime, session_open: str, archive_15m: Sequence[dict],
             daily: Sequence[dict], actions: Sequence[dict] = (), cfg: Optional[dict] = None) -> Optional[dict]:
    """The first PAPER-mode setup for the latest completed bar, or None (shadow-mode rules never trade)."""
    return next((x for x in evaluate_all(symbol, bars, now, session_open, archive_15m, daily, actions, cfg)
                 if x["mode"] == "paper"), None)


def evaluate_all(symbol: str, bars: Sequence[dict], now: datetime, session_open: str, archive_15m: Sequence[dict],
                 daily: Sequence[dict], actions: Sequence[dict] = (), cfg: Optional[dict] = None) -> List[dict]:
    """Every setup (paper or shadow mode) the latest completed bar gives, in priority order. `archive_15m` (older
    15-minute bars) and `daily` (daily bars) come from the local candle archive; only bars before today are used."""
    cfg = cfg or settings()
    if not cfg.get("enabled", True):
        return []
    now = now.astimezone(IST)
    day = now.date()
    if day.isoformat() in CONFIG["calendar"].get("special", {}) or session_open != CONFIG["calendar"]["regular"][1]:
        return []                                      # special sessions keep their own schedule: not traded here
    today = today_bars(bars, day, session_open)
    if len(today) < 2:
        return []
    if today[-1]["t"] + BAR > _at(day, cfg["last_bar_end"]):
        return []
    past = [b for b in daily if _day(b) < day]
    if any(a.get("date") == day.isoformat() for a in actions) or today[0].get("dividend_ex"):
        prev_close = None                              # an ex-date today: yesterday's close is not comparable
    else:
        earlier = [b for b in bars if _day(b) < day]
        prev_close = earlier[-1]["c"] if earlier else None
    openings: Dict[object, float] = {}
    for b in list(archive_15m) + list(bars):
        d = _day(b)
        if d < day and datetime.fromtimestamp(b["t"], IST).strftime("%H:%M") == session_open and b.get("v"):
            openings[d] = float(b["v"])
    opening_volumes = [openings[d] for d in sorted(openings)]
    checks = (("gap_fade", lambda: gap_fade(today, prev_close, cfg)), ("orb5", lambda: orb(today, opening_volumes, past, cfg)),
              ("failed_rally", lambda: failed_rally(today, cfg)), ("failed_high", lambda: failed_high(today, past, cfg)))
    out = []
    for name, check in checks:
        mode = rule_mode(cfg, name)
        if mode == "off":
            continue
        found = check()
        if found:
            found.update(symbol=symbol, rule_version=RULE_VERSION, signal_bar=today[-1]["t"], mode=mode,
                         cover_by=datetime.fromtimestamp(_at(day, cfg["cover_by"]), IST).isoformat())
            out.append(found)
    return out


def in_window(bar_start: float, now: datetime, cfg: Optional[dict] = None) -> bool:
    """Could a bar that started at `bar_start` (epoch seconds) still give a setup today? A cheap check before any
    archive read: only today's bars that closed by last_bar_end."""
    cfg = cfg or settings()
    day = now.astimezone(IST).date()
    return bool(cfg.get("enabled", True)) and _day({"t": bar_start}) == day and bar_start + BAR <= _at(day, cfg["last_bar_end"])


def bracket(setup: dict, price: float, stop_floor: float) -> Optional[tuple]:
    """(stop, target) for a short sold at `price`, or None when the setup is no longer valid at that price."""
    if not price or not math.isfinite(price) or price <= 0:
        return None
    if "stop_offset" in setup:
        stop = price + setup["stop_offset"]
    else:
        stop = setup["stop_level"]
    stop = max(stop, price * (1 + stop_floor))         # never tighter than the app's minimum stop
    if stop <= price:
        return None
    target = setup["target_level"] if "target_level" in setup else price - setup["reward_risk"] * (stop - price)
    if not (0 < target < price):
        return None
    return stop, target


def risk_off_watch(rows: Sequence[dict], taken, limit: int, allowed) -> List[dict]:
    """In a risk-off market the scanner sets aside every intraday (non-TREND) stock for longs. Shorts are what that
    market is for, so up to `limit` of the best-ranked of them are watched for SHORT signals only."""
    out = []
    for r in rows:
        if len(out) >= limit:
            break
        if r.get("reasons") != ["risk_off"] or r.get("tier") == "TREND" or r["symbol"] in taken:
            continue
        if not allowed(r["symbol"]):
            continue
        out.append({**r, "reasons": [], "short_only": True, "why": "short watch (risk-off market)"})
    return out


def sector_watch(rows: Sequence[dict], allowed, exclude, top: int) -> List[dict]:
    """The stocks to watch for shorts from the sector-relative ranking (downside_rank; used to choose since 2 Dec 2026
    while BOT SHORTS is on and sector_rank_watch > 0): scanner rows marked short-only (no long entry in them), weakest
    against their sector first, skipping `exclude` (held or already chosen)."""
    by = {r["symbol"]: r for r in rows}
    out: List[dict] = []
    for x in downside_rank(rows, allowed, top=top + len(exclude)):
        if x["symbol"] in exclude or x["symbol"] not in by:
            continue
        out.append({**by[x["symbol"]], "reasons": [], "short_only": True,
                    "why": f"short watch (weakest against {x['sector']} this week: {x['relative']:+.1%})"})
        if len(out) >= top:
            break
    return out


def downside_rank(rows: Sequence[dict], allowed, top: int = 10) -> List[dict]:
    """Audit PAPER-09: the weakest stocks relative to their own sector over the past week, among those that pass every
    hard eligibility check (or are only set aside by the risk-off regime) and are verified shortable. Logged beside
    each stock choice; since 2 Dec 2026 also used to choose short-watch stocks (sector_watch)."""
    by_sector: Dict[str, List[float]] = {}
    for r in rows:
        if isinstance(r.get("week"), (int, float)) and r.get("sector"):
            by_sector.setdefault(r["sector"], []).append(r["week"])
    med = {k: sorted(v)[len(v) // 2] for k, v in by_sector.items() if len(v) >= 3}
    out = []
    for r in rows:
        if set(r.get("reasons") or []) - {"risk_off"} or r.get("sector") not in med or not isinstance(r.get("week"), (int, float)):
            continue
        rel = r["week"] - med[r["sector"]]
        if rel < 0 and r["week"] < 0 and allowed(r["symbol"]):
            out.append({"symbol": r["symbol"], "sector": r["sector"], "week": round(r["week"], 4), "relative": round(rel, 4)})
    return sorted(out, key=lambda x: x["relative"])[:top]

