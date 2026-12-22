"""Optional research beside the rules of the Big Player Paper Bot. bigbot_research.py runs it and the panel shows it under
Past alerts. Read only and offline; no rule reads a result from here and nothing here can change one.

  minutes()     all rules again on one-minute candles: the company-days kept for the practice Desk (1 September to
                30 November 2026: the first four companies with an alert each day, picked without looking at what followed)
                and the feed's own 30-second prices of December gathered into minutes. A candle holds the highest and lowest
                price of its minute, so a stop or target touched between two snapshots is not missed.
  clue_table()  which clues, known when the alert appears, tell a move that carries on from one that turns back? Each clue
                is cut at its middle value of the first period; the later periods only check it.
  idea_table()  ideas from the papers and from the owner's list: a 1.5 % target, trailing stops, a confirmed reversal, the
                radar's PEAK calls, volume and buying pressure.

Every number is an average per alert, before costs in the clue table and after costs elsewhere. t treats a whole day as one
observation. With this many looks some lines must look good by luck: only a sign that holds in every period means anything.
"""
from __future__ import annotations

import json
import math
from collections import defaultdict
from contextlib import closing
from dataclasses import replace
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import bigbot_research as S
from . import bigbot_rules as R
from .market import RUNTIME

D = Decimal
PERIODS = (("chosen on", "", "2026-11-01"), ("checked on", "2026-11-01", "2026-12-01"), ("final check", "2026-12-01", "9999"))
MINUTE = {"step": 60, "wait": 60, "slack": 120}      # in one minute after the alert's bar closed; two missing minutes are allowed
PEAK_WITHIN = 7200                                   # seconds after the alert in which a PEAK call still belongs to it
FEW = 10                                             # alerts in one half of a period below which it proves nothing
LUCK = .25                                           # chance that a worthless clue shows the same sign in all three periods
Item = Dict[str, Any]


# ---------------------------------------------------------------------------------------------- one-minute candles
def _item(day: str, symbol: str, direction: str, bar_start: int, nth: int, bars: List[tuple], clues: Dict[str, Any]) -> Item:
    return {"symbol": symbol, "day": day, "direction": direction, "bar_start": bar_start, "nth": nth, "clues": clues, "how": MINUTE,
            "after": [b for b in bars if b[0] >= bar_start + 900], "bars": bars}


def _practice(runtime) -> List[Item]:
    if not (Path(runtime or RUNTIME) / "practice.db").exists():
        return []
    out = []
    with closing(S._ro(runtime, "practice.db")) as db, closing(S._ro(runtime, "candles.db")) as candles:
        for day, symbol in db.execute("SELECT day, symbol FROM stocks WHERE interval=60 ORDER BY day, symbol").fetchall():
            bars = [tuple(r) for r in db.execute("SELECT t, o, h, l, c, v FROM bars WHERE day=? AND symbol=? ORDER BY t", (day, symbol))]
            alerts = [json.loads(r[0]) for r in db.execute("SELECT data FROM alerts WHERE day=? AND symbol=? ORDER BY at", (day, symbol))]
            for nth, a in enumerate((a for a in alerts if a["kind"] == "shock" and a["tier"] == "BIG"), 1):
                start = a["bar_start"]
                before = [b[4] for b in bars if b[0] < start]
                inside = [b for b in bars if start <= b[0] < start + 900]
                if not inside:
                    continue
                clues = {**S._clues(candles, symbol, start), "rvol": a["rvol"], "z": a["z"],
                         **R.inside_bar([(b[4], b[5]) for b in inside], before[-1] if before else inside[0][1])}
                out.append(_item(day, symbol, "UP" if a["sign"] > 0 else "DOWN", start, nth, bars, clues))
    return out


def _recorded(cases: Sequence[S.Case], runtime) -> List[Item]:
    """The alerts of the radar's own recorded days. Their minute candles are built the way the radar's peak watch builds
    them: the day's high and low, when they move between two snapshots, widen the minute."""
    from . import peakwatch
    out, built = [], {}
    with closing(S._ro(runtime, "radar_live.db")) as db:
        for c in cases:
            key, start = (c.symbol, c.day), S._ts(c.day + "T00:00:00")
            if key not in built:
                built[key] = db.execute("SELECT t, ltp, vol, day_high, day_low, b5, a5 FROM ticks WHERE symbol=? AND t>=? AND t<? AND ltp>0 ORDER BY t",
                                        (c.symbol, start, start + 86400)).fetchall()
            rows, first = built[key], int(c.bar_end) - 900
            leans = [(r["b5"] - r["a5"]) / (r["b5"] + r["a5"]) for r in rows if first <= r["t"] < c.bar_end and r["b5"] and r["a5"]]
            clues = {**c.clues, "rvol": c.inputs["rvol"], "z": c.inputs["z"], "lean": sum(leans) / len(leans) if len(leans) >= 10 else None}
            out.append(_item(c.day, c.symbol, c.direction, first, c.nth, [tuple(b) for b in peakwatch.minute_bars([tuple(r)[:5] for r in rows])], clues))
    return out


def minute_items(cases: Sequence[S.Case], runtime=None) -> List[Item]:
    return sorted(_practice(runtime) + _recorded(cases, runtime), key=lambda x: (x["bar_start"], x["symbol"]))


def minutes(items: Sequence[Item]) -> Optional[Dict[str, Any]]:
    if not items:
        return None
    return {"alerts": len(items), "company_days": len({(x["symbol"], x["day"]) for x in items}), "from": items[0]["day"], "to": items[-1]["day"],
            "rows": S.rules_table(items, PERIODS, S.cost_bps())}


# ---------------------------------------------------------------------------------------------- continuation or reversal?
_HOLD_ON = R.Strategy("carry", "carry", True, D("0.99"), None)              # no stop, no target: the plain move of the next hour


def _clue(name: str) -> Callable[[Item], Optional[float]]:
    def value(x: Item) -> Optional[float]:
        v = R.Clue(name).value(x["direction"], x["clues"])
        return None if v is None else float(v)
    return value


def _along(name: str) -> Callable[[Item], Optional[float]]:
    def value(x: Item) -> Optional[float]:
        v = x["clues"].get(name)
        return None if v is None else v if x["direction"] == "UP" else -v
    return value


def _near_end(x: Item) -> Optional[float]:
    c = x["clues"]
    if not c.get("high") or c["high"] <= c["low"] or not c.get("close"):
        return None
    up = (float(c["close"]) - c["low"]) / (c["high"] - c["low"])
    return up if x["direction"] == "UP" else 1 - up


# (name, what the upper half has more of, value, a fixed cut or None for the middle value of the first period)
CLUES = (("Relative volume", "more volume than usual for the time of day", lambda x: x["clues"]["rvol"], None),
         ("Strength (Z)", "a move further outside the stock's usual moves", lambda x: abs(x["clues"]["z"]), None),
         ("Size of the candle", "a candle that is large for the stock", _clue("move_atr"), None),
         ("Distance from the average price", "a price far from the day's average", _clue("vwap_atr"), None),
         ("Close at the extreme", "a close nearer to the candle's high (UP) or low (DOWN)", _near_end, None),
         ("Repeated alert", "a second or later BIG alert of the stock that day", lambda x: x["nth"], 2))
MINUTE_CLUES = (("Steady move", "a steady way up or down inside the candle", _clue("smooth"), None),
                ("Buying or selling pressure", "more of the candle's volume in minutes that moved the alert's way", _along("buying"), None),
                ("Order book", "more shares waiting on the alert's side of the visible book", _along("lean"), 0.0))


def _split(rows: Sequence[Tuple[str, float, float]], cut: float) -> Dict[str, Any]:
    """rows: (day, clue, move in bp). The two halves, their difference and its t."""
    low, high = [(d, m) for d, v, m in rows if v < cut], [(d, m) for d, v, m in rows if v >= cut]
    out: Dict[str, Any] = {"low_n": len(low), "high_n": len(high), "low_bps": None, "high_bps": None, "difference_bps": None, "t": None}
    if not low or not high:
        return out
    a, b = (sum(m for _, m in half) / len(half) for half in (low, high))
    by_day: Dict[str, float] = defaultdict(float)
    for half, mean, sign in ((low, a, -1), (high, b, 1)):
        for d, m in half:
            by_day[d] += sign * (m - mean) / len(half)
    se = math.sqrt(sum(v * v for v in by_day.values()))
    return {**out, "low_bps": round(a, 1), "high_bps": round(b, 1), "difference_bps": round(b - a, 1), "t": round((b - a) / se, 2) if se and len(by_day) >= 5 else None}


def clue_rows(items: Sequence[Item], clues: Sequence[tuple], periods: Sequence[tuple], data: str) -> List[Dict[str, Any]]:
    moves = [(x, S.item_trade(x, _HOLD_ON)) for x in items if x["clues"].get("atr")]
    out = []
    for name, more, value, cut in clues:
        rows = [(x["day"], v, 100 * r[0]) for x, r in moves if r for v in [value(x)] if v is not None]
        first = [v for d, v, _ in rows if periods[0][1] <= d < periods[0][2]]
        at = cut if cut is not None else median(first) if first else None
        if at is None:
            continue
        per = [{"period": p, **_split([r for r in rows if a <= r[0] < b], at)} for p, a, b in periods]
        enough = [p for p in per if p["difference_bps"] is not None and min(p["low_n"], p["high_n"]) >= FEW]
        same = len({p["difference_bps"] > 0 for p in enough}) == 1
        out.append({"clue": name, "more": more, "data": data, "cut": round(at, 3), "periods": per, "all": _split(rows, at),
                    "held": same if len(enough) == len(periods) else None})
    return out


def clue_table(archive: Sequence[Item], minute: Sequence[Item]) -> List[Dict[str, Any]]:
    return clue_rows(archive, CLUES, S.PERIODS, "15-minute candles") + clue_rows(minute, MINUTE_CLUES, PERIODS, "one-minute candles")


# ---------------------------------------------------------------------------------------------- other ideas
def _variant(follow: bool = True, stop: str = "0.006", target: Optional[str] = None, hold: Optional[int] = R.HOLD, in_atr: bool = False) -> R.Strategy:
    return replace(R.STRATEGIES["follow_b"], key="idea", name="idea", follow=follow, stop=D(stop), target=D(target) if target else None, hold=hold, research=True, in_atr=in_atr)


HALF_RANGE = _variant(stop="0.5", hold=None, in_atr=True)
HALF_RANGE_HOUR = _variant(stop="0.5", in_atr=True)


def confirmed_reversal(x: Item) -> Optional[tuple]:
    """Against the alert, but only once a later candle of the next hour has closed beyond the middle of the alert candle."""
    c, d = x["clues"], 1 if x["direction"] == "UP" else -1
    if not c.get("open") or not c.get("close"):
        return None
    middle = (float(c["open"]) + float(c["close"])) / 2
    for b in x["after"][:4]:
        if d * (b[4] - middle) < 0:
            return S.bars_trade(x["after"], b[0], -d, HALF_RANGE_HOUR, c["atr"], S._ts(f"{x['day']}T{S.SQUARE_OFF}"))
    return None


def peak_short(strict: bool) -> Callable[[Item], Optional[tuple]]:
    """Short after a BIG UP once the radar's peak watch calls the top: in at the first price after the minute of the call."""
    from . import peakwatch
    calls: Dict[Tuple[str, str], List[float]] = {}

    def trade(x: Item) -> Optional[tuple]:
        if x["direction"] != "UP":
            return None
        key = (x["symbol"], x["day"])
        if key not in calls:
            calls[key] = [c["at"] for e in peakwatch.episodes(x["bars"], peakwatch.CONFIRM if strict else None) for c in e["calls"]]
        seen = x["bar_start"] + 900
        at = next((t for t in calls[key] if seen <= t < seen + PEAK_WITHIN), None)
        if at is None:
            return None
        return S.bars_trade(x["bars"], int(at) + 60 - 900, -1, HALF_RANGE_HOUR, x["clues"]["atr"], S._ts(f"{x['day']}T{S.SQUARE_OFF}"), step=60, slack=120)
    return trade


def _only_upper(items: Sequence[Item], value: Callable[[Item], Optional[float]], until: str, trade: Callable[[Item], Optional[tuple]]) -> Callable[[Item], Optional[tuple]]:
    """The trade, taken only on the half of the alerts that scores highest; the cut comes from the days before `until`."""
    early = [v for x in items if x["day"] < until for v in [value(x)] if v is not None]
    cut = median(early) if early else math.inf

    def chosen(x: Item) -> Optional[tuple]:
        v = value(x)
        return trade(x) if v is not None and v >= cut else None
    return chosen


def idea_table(archive: Sequence[Item], minute: Sequence[Item]) -> List[Dict[str, Any]]:
    cost, plain = S.cost_bps(), S.item_trade
    archive, minute = ([x for x in items if x["clues"].get("atr")] for items in (archive, minute))
    follow_b = R.STRATEGIES["follow_b"]
    rows = [
        ("Target 1.5 %, stop 0.3 %", "With the alert, out after 60 minutes.", archive, lambda x: plain(x, _variant(stop="0.003", target="0.015"))),
        ("Target 1.5 %, stop 0.6 %", "With the alert, out after 60 minutes.", archive, lambda x: plain(x, _variant(target="0.015"))),
        ("Target 1.5 %, stop 0.6 %, reversed", "Against the alert, out after 60 minutes.", archive, lambda x: plain(x, _variant(False, target="0.015"))),
        ("Trailing stop 0.6 %", "With the alert. The stop follows the best price; no target, out at the square-off.", archive,
         lambda x: plain(x, _variant(hold=None), trail=.006)),
        ("Trailing stop, half the daily range", "With the alert. The stop follows the best price; no target, out at the square-off.", archive,
         lambda x: plain(x, HALF_RANGE, trail=.5 * float(x["clues"]["atr"]))),
        ("Confirmed reversal", "Against the alert once half its candle is given back within an hour. Stop half the daily range, out after 60 minutes.", archive, confirmed_reversal),
        ("Follow B, high volume only", "The half of the alerts with the highest relative volume.", archive,
         _only_upper(archive, lambda x: x["clues"]["rvol"], S.PERIODS[0][2], lambda x: plain(x, follow_b))),
        ("PEAK LIKELY", "Short after the radar's first peak call within two hours of a BIG UP. Stop half the daily range, out after 60 minutes.", minute, peak_short(False)),
        ("PEAK CONFIRMED", "The same with the radar's stricter call.", minute, peak_short(True)),
        ("Buying or selling pressure", "With the alert, on the half with the most volume in minutes that moved its way. Stop half the daily range, out at the square-off.", minute,
         _only_upper(minute, _along("buying"), PERIODS[0][2], lambda x: plain(x, HALF_RANGE)))]
    out = []
    for name, words, items, trade in rows:
        if items:
            periods, data = (S.PERIODS, "15-minute candles") if items is archive else (PERIODS, "one-minute candles")
            out.append({"idea": name, "words": words, "data": data, "periods": S.by_period(items, trade, periods, cost)})
    return out


# ---------------------------------------------------------------------------------------------- in words
def reading(doc: Dict[str, Any], share: Callable[[float], str]) -> List[str]:
    """Plain sentences worked out from the numbers. share(bp) writes a result as % of the trade value."""
    lines, rows = [], {r["rule"]: [p for p in r["periods"] if p["n"]] for r in (doc.get("minutes") or {}).get("rows", [])}
    for rule, start in (("fresh_run", "On one-minute candles, a second and smaller test, Fresh run made"), ("smooth_run", "Smooth run needs one-minute candles, so it was tested on fewer alerts:")):
        periods = rows.get(rule) or []
        if periods:
            good = all(p["net_bps"] > 0 for p in periods)
            lines.append(f"{start} {', '.join(share(p['net_bps']) for p in periods)} per trade ({sum(p['n'] for p in periods)} trades). "
                         + ("Above zero in every period, but far too few to trust." if good else "So it did not hold in every period there."))
    clues = [c for c in doc.get("clues") or [] if c["held"] is not None]
    if clues:
        held = [f"{c['more']} ({'carried on' if c['all']['difference_bps'] > 0 else 'turned back'} more)" for c in clues if c["held"]]
        lines.append(f"Does a move carry on or turn back? {len(clues)} clues were tested and {len(held) or 'none'} pointed the same way in every period"
                     + (": " + ", ".join(held) if held else "") + f". By luck alone about {max(1, round(len(clues) * LUCK))} would.")
    ideas = [i for i in doc.get("ideas") or [] if any(p["n"] for p in i["periods"])]
    if ideas:
        good = [i["idea"] for i in ideas if all(p["n"] >= FEW and p["net_bps"] > 0 for p in i["periods"])]
        lines.append(f"{len(ideas)} other ideas (a 1.5 % target, trailing stops, a confirmed reversal, PEAK calls and others) were tried. " + (
            f"Above zero after costs in every period: {', '.join(good)}." if good else "None made money after costs in every period."))
    return lines


def run(archive: Sequence[Item], minute: Sequence[Item]) -> Dict[str, Any]:
    return {"minutes": minutes(minute), "clues": clue_table(archive, minute), "ideas": idea_table(archive, minute)}
