"""Peak watch for the big-player radar: NOTIFICATION ONLY (owner, 8 Dec 2026: a notify-only peak watch on the
radar cards). The paper fleet, the ledger and every order path never import
this module (tests/test_bigplayer.py and tests/test_peakwatch.py check that); nothing here places, sizes or vetoes
a trade, and the short-direction trading rules are untouched.

The owner's idea: a big participant buys, the price spikes; ordinary traders then sell into it, so after the TOP the
price falls back. The hard part is knowing the top. This module watches each spike minute by minute and says when the
top has most likely been made -- never AT the top (no one can know that in real time), but once the stock has shown
that it is failing.

One spike ("episode"), on 1-minute bars (t, o, h, l, c, v):
* starts when a close is >= SPIKE (3 %) above the lowest low of the previous RUN_MINUTES (60) minutes;
  base = that low, top = the highest high since the base;
* every new high moves the top up ("still rising"); a new high after a peak signal cancels it ("new high: the peak
  call was wrong") and the watch starts over from the new top;
* the PEAK signal fires at a minute's close when, together:
    - the stock has given back at least GIVEBACK of the rise (top - base),
    - at least MIN_MINUTES have passed since the top without a new high,
    - the last 5 minutes' volume is at most VOL_FADE of the busiest 5 minutes of the run (the buying has dried up),
    - and it is not too late: less than MAX_GIVEBACK given back, before LAST_SIGNAL;
* the spike is over when the price is back at the base, or at the end of the session;
* a card with no new high and no new call for an hour shows as paused (QUIET_MINUTES); a new high or call reopens it.

The thresholds come from the study in docs/PEAK_WATCH_RESEARCH.md: 1-minute bars of 3,400+ spike days across 300+
NSE stocks, Dec 2025 - Dec 2026, chosen on the first months and checked on the later ones. STATS carries what the
chosen rule did in that history, shown on the card so the owner can weigh every call.

Live, the 1-minute bars come from the radar's own Upstox snapshots (radar_live.db, every 30 s): open/close are the
first/last snapshot of the minute, high/low the snapshot extremes widened by the day's high/low when those moved,
volume the change in cumulative volume.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence

from .market import IST

DEFAULTS: Dict[str, Any] = {
    "spike": 0.03,            # close >= 3 % above the lowest low of the previous hour
    "run_minutes": 60,
    "giveback": 0.33,         # share of the rise given back before a peak call
    "max_giveback": 0.75,     # later than this the fall is mostly done: no call
    "min_minutes": 3,         # minutes since the top with no new high
    "vol_fade": 0.6,          # last-5-minute volume <= this x the busiest 5 minutes of the run (None: not required)
    "vol_min": None,          # last-5-minute volume >= this x the busiest 5 minutes (selling still active)
    "max_since": None,        # at most this many minutes since the top (a slow drift down is not a top)
    "max_run": None,          # at most this many minutes from the base to the top (fast spikes only)
    "below_vwap": False,      # the close must be below the day's VWAP
    "lower_high": None,       # a failed bounce after the pullback of at least this share of the rise
    "start": "09:20",         # no spike counted from the opening auction minute
    "last_signal": "14:30",
    "session_end": "15:30",
}

# PEAK CONFIRMED (owner, 8 Dec 2026: a more accurate call): the same spike, judged by a stricter
# rule. The early call above was right 58 % of the time; a study of what the wrong calls had in common found three
# things that separate them, and together they were right 79 % of the time over the year (670 calls; 79.5 % Dec-Jun,
# 79.1 % Jul-Dec, every month 69-91 %). They come later and on fewer spikes (about 1 in 3):
#   - the close is below the day's VWAP (the buyers of the day are now under water),
#   - the stock has tried to bounce by >= 20 % of the rise after its pullback and failed (a lower high),
#   - the call is made before 12:30 (afternoon calls were right less than half the time);
# the volume fade is not required (heavy selling after the top made the call MORE likely right, not less).
CONFIRM: Dict[str, Any] = {"vol_fade": None, "below_vwap": True, "lower_high": 0.2, "last_signal": "12:30"}

# A card with nothing new for an hour pauses (owner, 9 Dec 2026, on DMART and SAMMAANCAP: stop watching a share
# that has fallen after its peak). Nothing new = no new high and no new peak call for
# QUIET_MINUTES. It pauses rather than ends: on the study's 1-minute bars (2,337 spikes), 46 % of spikes that went an
# hour without a new high still made one later the same day, and about a third of the confirmed calls came more than
# an hour after the top. A new high or a new call reopens the card. Display only: the spikes, the calls and the study
# figures are unchanged.
QUIET_MINUTES = 60


# What the rule did in the study (docs/PEAK_WATCH_RESEARCH.md), shown on every card: peakwatch_stats.json next to
# this file, regenerated by the study script when the research is repeated.
def _load_stats() -> Dict[str, Any]:
    try:
        return json.loads((Path(__file__).with_name("peakwatch_stats.json")).read_text())
    except (OSError, ValueError):
        return {}


STATS: Dict[str, Any] = _load_stats()


def group(base_t: float, top_t: float) -> str:
    """The calibration group of a spike: how fast it ran (base to top) and when the top was made."""
    run = (top_t - base_t) / 60.0
    speed = "fast" if run <= 20 else "steady" if run <= 60 else "slow"
    clock = hm(top_t)
    when = "morning" if clock < "10:30" else "midday" if clock < "12:30" else "afternoon"
    return f"{speed}/{when}"


def confirmed_history(key: str) -> Optional[Dict[str, Any]]:
    """What PEAK CONFIRMED calls did in the study: the spike's own group when it had >= 30 calls, else all of them."""
    c = (STATS or {}).get("confirmed") or {}
    if not c:
        return None
    g = (c.get("groups") or {}).get(key)
    src = g or c
    return {"group": key if g else "all", "n": src.get("n"), "held_share": src.get("held_share"),
            "held_first_half": src.get("held_first_half", (c.get("first_half") or {}).get("held_share")),
            "held_second_half": src.get("held_second_half", (c.get("second_half") or {}).get("held_share")),
            "median_drop_pct": src.get("median_drop_pct"), "dip": src.get("dip"),
            "overall_held_share": c.get("held_share"), "overall_calls": c.get("calls")}


def history_for(view: Dict[str, Any]) -> Optional[Dict[str, Any]]:
    """What calls on spikes like this one did in the study (STATS), or None before it is filled in."""
    if not STATS:
        return None
    key = group(view["base_t"], view["top_t"])
    g = (STATS.get("groups") or {}).get(key) or {}
    held = g.get("held_share")
    confidence = None if held is None else "HIGH" if held >= 0.65 else "MEDIUM" if held >= 0.55 else "LOW"
    return {"group": key, **g, "confidence": confidence, "overall_held_share": STATS.get("held_share"),
            "overall_calls": STATS.get("calls"), "from": STATS.get("from"), "to": STATS.get("to")}


def hm(ts: float) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%H:%M")


def minute_bars(ticks: Sequence[tuple]) -> List[tuple]:
    """1-minute bars from 30-second snapshots [(t, ltp, cumulative volume, day_high, day_low), ...] in time order."""
    out: List[list] = []
    prev_vol: Optional[float] = None
    prev_hi: Optional[float] = None
    prev_lo: Optional[float] = None
    for t, p, vol, dhi, dlo in ticks:
        if not p or p <= 0:
            continue
        m = int(t // 60) * 60
        dv = 0.0 if prev_vol is None or vol is None else max(0.0, float(vol) - prev_vol)
        hi, lo = p, p
        if dhi and prev_hi and dhi > prev_hi:          # the day's high moved between snapshots: it happened here
            hi = max(hi, dhi)
        if dlo and prev_lo and dlo < prev_lo:
            lo = min(lo, dlo)
        if out and out[-1][0] == m:
            b = out[-1]
            b[2], b[3], b[4], b[5] = max(b[2], hi), min(b[3], lo), p, b[5] + dv
        else:
            out.append([m, p, hi, lo, p, dv])
        if vol is not None:
            prev_vol = float(vol)
        prev_hi = dhi if dhi else prev_hi
        prev_lo = dlo if dlo else prev_lo
    return [tuple(b) for b in out]


def episodes(bars: Sequence[tuple], params: Optional[Dict[str, Any]] = None) -> List[Dict[str, Any]]:
    """Every spike of the day and its peak calls, judged minute by minute with only what was known at each close.

    Returns [{"start", "base", "base_t", "top", "top_t", "state", "calls": [...], "last": {...}}]; each call is
    {"at", "price", "top", "top_t", "base", "giveback", "minutes_since_top", "vol_fade", "outcome"} where outcome is
    "held" (the price later reached halfway back to the base before a new high), "new high" (cancelled) or None
    (still open)."""
    p = {**DEFAULTS, **(params or {})}
    out: List[Dict[str, Any]] = []
    ep: Optional[Dict[str, Any]] = None
    n = len(bars)
    v5 = [sum(b[5] for b in bars[max(0, i - 4):i + 1]) for i in range(n)]
    vwap, pv, vv = [], 0.0, 0.0
    for b in bars:
        pv += (b[2] + b[3] + b[4]) / 3 * b[5]
        vv += b[5]
        vwap.append(pv / vv if vv > 0 else b[4])
    for i, (t, o, h, l, c, v) in enumerate(bars):
        clock = hm(t)
        if ep is None:
            if clock < p["start"] or clock >= p["last_signal"]:
                continue
            lo_i = min(range(max(0, i - p["run_minutes"]), i + 1), key=lambda j: (bars[j][3], -j))   # the LAST minute at the low: where the run starts
            base = bars[lo_i][3]
            if base > 0 and c >= base * (1 + p["spike"]):
                top_i = max(range(lo_i, i + 1), key=lambda j: bars[j][2])
                ep = {"start": t, "base": base, "base_t": bars[lo_i][0], "top": bars[top_i][2], "top_t": bars[top_i][0],
                      "top_i": top_i, "run_from": lo_i, "state": "rising", "calls": []}
                out.append(ep)
            continue
        # inside a spike
        if h > ep["top"]:
            if ep["calls"] and ep["calls"][-1]["outcome"] is None:
                ep["calls"][-1]["outcome"] = "new high"
                ep["calls"][-1]["cancelled_at"] = t
            ep.update(top=h, top_t=t, top_i=i, state="rising")
        rise = ep["top"] - ep["base"]
        give = (ep["top"] - c) / rise if rise > 0 else 0.0
        call = ep["calls"][-1] if ep["calls"] else None
        if call and call["outcome"] is None and c <= ep["base"] + 0.5 * rise:
            call["outcome"] = "held"
            call["held_at"] = t
        busiest = max(v5[ep["run_from"]:ep["top_i"] + 1] or [0.0])
        fade = v5[i] / busiest if busiest > 0 else None
        since = int((t - ep["top_t"]) // 60)
        ep["last"] = {"t": t, "price": c, "giveback": round(give, 3), "minutes_since_top": since,
                      "vol_fade": None if fade is None else round(fade, 2)}
        if c <= ep["base"] or clock >= p["session_end"]:
            ep["state"] = "back at base" if c <= ep["base"] else "session ended"
            ep = None
            continue
        # failed bounce since the top: the lowest low after the top, then the highest high after that low
        seg = bars[ep["top_i"] + 1:i + 1]
        bounce = 0.0
        if len(seg) >= 3 and rise > 0:
            j = min(range(len(seg)), key=lambda x: seg[x][3])
            if j < len(seg) - 1:
                bounce = (max(b[2] for b in seg[j + 1:]) - seg[j][3]) / rise
        run = (ep["top_t"] - ep["base_t"]) / 60.0
        open_call = call is not None and call["outcome"] is None
        if (not open_call and ep["state"] == "rising" and clock < p["last_signal"] and p["giveback"] <= give < p["max_giveback"]
                and since >= p["min_minutes"] and (p["vol_fade"] is None or (fade is not None and fade <= p["vol_fade"]))
                and (p["vol_min"] is None or (fade is not None and fade >= p["vol_min"]))
                and (p["max_since"] is None or since <= p["max_since"])
                and (p["max_run"] is None or run <= p["max_run"])
                and (not p["below_vwap"] or c < vwap[i])
                and (p["lower_high"] is None or bounce >= p["lower_high"])):
            ep["calls"].append({"at": t, "price": c, "top": ep["top"], "top_t": ep["top_t"], "base": ep["base"],
                                "giveback": round(give, 3), "minutes_since_top": since,
                                "vol_fade": None if fade is None else round(fade, 2), "outcome": None})
            ep["state"] = "peak likely"
        elif open_call:
            ep["state"] = "peak likely"
    for e in out:
        e.pop("top_i", None)
        e.pop("run_from", None)
    return out


def watch(bars: Sequence[tuple]) -> Optional[Dict[str, Any]]:
    """The card view of a day's 1-minute bars: the early call and the stricter PEAK CONFIRMED on the same spike."""
    return card_view(episodes(bars), confirmed=episodes(bars, CONFIRM))


def card_view(eps: List[Dict[str, Any]], now_price: Optional[float] = None,
              confirmed: Optional[List[Dict[str, Any]]] = None) -> Optional[Dict[str, Any]]:
    """The latest spike as the radar card shows it, or None when the stock has had no spike today. `confirmed` is the
    same day's episodes under CONFIRM; the spikes are the same (only the calls differ), matched by their start."""
    if not eps:
        return None
    e = eps[-1]
    call = e["calls"][-1] if e["calls"] else None
    last = e.get("last") or {}
    view = {"state": e["state"], "base": e["base"], "base_t": e["base_t"], "top": e["top"], "top_t": e["top_t"],
            "rise_pct": round((e["top"] / e["base"] - 1) * 100, 2) if e["base"] else None,
            "giveback": last.get("giveback"), "minutes_since_top": last.get("minutes_since_top"),
            "vol_fade": last.get("vol_fade"), "price": last.get("price", now_price), "spikes_today": len(eps),
            "calls_today": sum(len(x["calls"]) for x in eps),
            "wrong_calls_today": sum(1 for x in eps for c in x["calls"] if c["outcome"] == "new high")}
    view["group"] = group(e["base_t"], e["top_t"])
    view["history"] = history_for(view)
    if call:
        view["call"] = {k: call.get(k) for k in ("at", "price", "top", "giveback", "minutes_since_top", "vol_fade",
                                                 "outcome", "held_at", "cancelled_at")}
        view["call"]["below_top_pct"] = round((call["top"] - call["price"]) / call["top"] * 100, 2)
        view["call"]["halfway"] = round(call["base"] + 0.5 * (call["top"] - call["base"]), 2)
    strict = next((x for x in (confirmed or []) if x["start"] == e["start"]), None)
    sc = strict["calls"][-1] if strict and strict["calls"] else None
    if sc:
        view["confirmed"] = {k: sc.get(k) for k in ("at", "price", "top", "giveback", "minutes_since_top", "outcome",
                                                    "held_at", "cancelled_at")}
        view["confirmed"]["below_top_pct"] = round((sc["top"] - sc["price"]) / sc["top"] * 100, 2)
        view["confirmed"]["halfway"] = round(sc["base"] + 0.5 * (sc["top"] - sc["base"]), 2)
        view["confirmed"]["history"] = confirmed_history(view["group"])
        if sc["outcome"] is None and strict["state"] == "peak likely":
            view["state"] = "peak confirmed"            # with or without the early call (no volume rule here)
    view["confirmed_today"] = sum(len(x["calls"]) for x in (confirmed or []))
    # The second step, buying back lower: the pullback after the top, from the call down to 60 % back,
    # with the spike's start as the line that must hold. From the early call, or the confirmed one when it came alone.
    # Notification only.
    dc = next((c for c in (call, sc) if c and c["outcome"] != "new high"), None)
    if dc is not None and view["price"] is not None:
        rise = dc["top"] - dc["base"]
        low_edge = dc["base"] + 0.4 * rise
        px = view["price"]
        view["dip"] = {"from": round(dc["price"], 2), "to": round(low_edge, 2), "stop_ref": round(dc["base"] * 0.998, 2),
                       "in_zone": low_edge <= px <= dc["price"], "below_zone": dc["base"] < px < low_edge,
                       "failed": px <= dc["base"],
                       "history": (view.get("history") or {}).get("dip") or (STATS.get("dip") if STATS else None)}
    # Nothing new for QUIET_MINUTES (no new high, no new call): the card pauses until a new high or a new call.
    newest = max([e["top_t"]] + [x["at"] for x in (call, sc) if x])
    t_last = last.get("t")
    if view["state"] in ("rising", "peak likely", "peak confirmed") and t_last is not None \
            and t_last - newest >= QUIET_MINUTES * 60:
        view["paused"] = {"at": newest + QUIET_MINUTES * 60, "was": view["state"],
                          "quiet_minutes": int((t_last - newest) // 60)}
        view["state"] = "paused"
    return view
