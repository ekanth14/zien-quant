"""Study mode of the Big Player Paper Bot: what past alerts would have done, computed from data the site already keeps.

Read only and offline: it opens candles.db, radar_live.db, nse_daily.db and the bot's own recorder file, asks no provider
for anything and trades nothing. `python -m india_terminal bigbot-study` writes work/runtime/bigbot_study.json for the panel.

Separate questions, never mixed together:
  1. study()    every BIG alert scored on its own from 30-second prices, before costs, with the fixed rules of the original
                research. Samples are reported apart: the original one, the days before it, the days after it, and the days
                on which the recorder proved the tier at detection.
  2. history()  a year of 15-minute bars. The research rules were chosen on the first period only, then checked on the
                next two. A bar that reaches stop and target is counted as a stop, and such bars are counted.
  3. replay()   the real engine, with its money, limits and costs, fed with recorded snapshots. The recorder did not exist
                on those days, so the order book is an estimate around the last price and every result says so.
  4. bigbot_ideas.py: the same rules on one-minute candles, which clues tell a move that carries on from one that turns
                back, and other ideas that were tried. None of it changes a rule.

Costs in 1 and 2 are one plain figure per round trip: the installed MIS charges for Rs 1 lakh, a 5 bp spread (the median
measured in the hour after BIG alerts) and 2 bp slippage a side.
"""
from __future__ import annotations

import json
import math
import os
import sqlite3
import tempfile
import time
from bisect import bisect_right
from collections import Counter, defaultdict
from contextlib import closing
from datetime import datetime
from decimal import Decimal
from pathlib import Path
from statistics import median
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from . import bigbot_rules as R
from . import bigbot_tap as tap
from .market import IST, RUNTIME

D = Decimal
SPREAD_BPS, SLIP_BPS, ORDER = 5.0, 2.0, 100_000
ORIGINAL_FROM, ORIGINAL_UNTIL = "2026-12-17", "2026-12-21T12:14:00"      # the sample of the original research
TIMING_FAULT = {"2026-12-16": "the radar saw alerts up to 14 minutes late that day"}
SQUARE_OFF = "15:00:00"
PERIODS = (("chosen on", "", "2026-09-01"), ("checked on", "2026-09-01", "2026-12-01"), ("final check", "2026-12-01", "9999"))
Path_ = List[Tuple[float, Decimal]]


def study_file(runtime=None) -> Path:
    return Path(runtime or RUNTIME) / "bigbot_study.json"


def _ro(runtime, name: str) -> sqlite3.Connection:
    db = sqlite3.connect(f"file:{Path(runtime or RUNTIME) / name}?mode=ro", uri=True, timeout=10)
    db.row_factory = sqlite3.Row
    return db


def _ts(text: str) -> float:
    return datetime.fromisoformat(text).replace(tzinfo=IST).timestamp()


def _day(ts: float) -> str:
    return datetime.fromtimestamp(ts, IST).date().isoformat()


def fees_bps(order: float = ORDER) -> float:
    """The installed intraday charges of one round trip, in basis points of the entry value."""
    from .market import charges_inr
    return float(sum(charges_inr("MIS", side, D(100), int(order / 100))["total"] for side in ("BUY", "SELL"))) / order * 1e4


def cost_bps(order: float = ORDER, spread: float = SPREAD_BPS, slip: float = SLIP_BPS) -> float:
    """One round trip in basis points of the entry value: installed charges, the spread once, slippage twice."""
    return fees_bps(order) + spread + 2 * slip


# ---------------------------------------------------------------------------------------------- results in one line
def stats(moves: Sequence[float], days: Sequence[str], cost: float, stops: Optional[Sequence[float]] = None) -> Dict[str, Any]:
    """moves: % in the trade's direction before costs, in time order. cost: bp a round trip. t treats a whole day as one
    observation, because alerts of one day move together."""
    n = len(moves)
    if not n:
        return {"n": 0}
    net = [m * 100 - cost for m in moves]
    mean, groups = sum(net) / n, defaultdict(float)
    for x, d in zip(net, days):
        groups[d] += x - mean
    se = math.sqrt(sum(v * v for v in groups.values())) / n
    s = R.summary([D(repr(round(x, 6))) for x in net])
    by_day, best = defaultdict(float), sorted(net, reverse=True)[:3]
    for x, d in zip(net, days):
        by_day[d] += x
    top = max(by_day, key=by_day.get)
    rest = [x for x, d in zip(net, days) if d != top]
    out = {"n": n, "days": len(groups), "gross_bps": round(sum(moves) / n * 100, 2), "net_bps": round(mean, 2), "median_net_bps": round(float(s["median"]), 2),
           "win_pct": round(100 * s["wins"] / n, 1), "profit_factor": round(float(s["profit_factor"]), 2) if s["profit_factor"] is not None else None,
           "drawdown_bps": round(float(s["drawdown"]), 1), "largest_loss_bps": round(float(s["largest_loss"]), 1),
           "t": round(mean / se, 2) if se and len(groups) >= 5 else None, "net_double_cost_bps": round(mean - cost, 2),
           "without_best_day_bps": round(sum(rest) / len(rest), 2) if rest else None,
           "without_best_3_bps": round((sum(net) - sum(best)) / (n - 3), 2) if n > 3 else None}
    if stops:
        out["net_r"] = round(sum(x / (100 * s_) for x, s_ in zip(net, stops)) / n, 3)      # equal risk: result per unit of stop distance
    return out


# ---------------------------------------------------------------------------------------------- 1. every alert on its own
class Case:
    """One BIG alert with its clues and the 30-second prices after it. proven: the strength was written down at detection.
    doubt: it was rebuilt from rounded numbers and one of them sits exactly on its limit. overlap: an earlier BIG alert of
    the same stock was still inside its hour, so both share the same prices. no_bids, no_asks: the seconds at which nobody
    was waiting to buy, or to sell (a stock locked at its price limit)."""
    __slots__ = ("event_id", "symbol", "day", "direction", "first_seen", "bar_end", "clues", "proven", "doubt", "nth", "overlap", "path", "slot", "inputs",
                 "no_bids", "no_asks")

    def __init__(self, **kw):
        self.no_bids = self.no_asks = frozenset()
        for k, v in kw.items():
            setattr(self, k, v)


def reference(path: Path_, first_seen: float) -> Optional[int]:
    """Index of the first scheduled positive price strictly later than first seen and at most 45 s after it."""
    i = bisect_right([t for t, _ in path], first_seen)
    return i if i < len(path) and path[i][0] - first_seen <= R.ENTRY_WINDOW else None


def outcome(case: Case, strat: R.Strategy, delay: int = 0, every: int = 1) -> Tuple[Optional[R.Outcome], str]:
    """(the first touch, '') or (None, why this alert cannot be scored or is not taken by this rule). delay: snapshots the
    entry comes later than the reference. every: 2 looks at every other price only, as if half the snapshots were missing."""
    if strat.only and strat.only != case.direction:
        return None, "not its side"
    if strat.in_atr and not case.clues.get("atr"):
        return None, "daily range unknown"
    if strat.clue:
        value = strat.clue.value(case.direction, case.clues)
        if value is None:
            return None, "clue unknown"
        if not strat.clue.passes(value):
            return None, "clue not met"
    i = reference(case.path, case.first_seen)
    if i is None or i + delay >= len(case.path):
        return None, "no price within 45 s"
    t0, entry = case.path[i + delay]
    if strat.hold:
        end = t0 + strat.hold
        if end > _ts(case.day + "T15:30:00"):
            return None, "less than an hour before the close"
    else:
        square = _ts(f"{case.day}T{SQUARE_OFF}")
        end = next((t for t, _ in case.path[i:] if t >= square), None)
        if end is None:
            return None, "prices stop before the square-off"
        if t0 > square - R.HOLD:
            return None, "less than an hour before the square-off"
    samples = [(t - t0, p) for t, p in case.path[i + delay:] if t <= end]
    samples = samples[::every] + (samples[-1:] if (len(samples) - 1) % every else [])
    if not R.complete([s for s, _ in samples], int(end - t0)):
        return None, "prices missing in the hold"
    return R.first_touch(samples, strat.side(case.direction), entry, strat.fitted(case.clues.get("atr")).stop, strat.target, int(end - t0)), ""


def nobody(case: Case, strat: R.Strategy, o: R.Outcome) -> Optional[str]:
    """'entry' or 'exit' when the visible order book had nobody on the side this trade needed there, so the bot would have
    got no fill. A target is a resting order of its own: whoever traded through it was the other side."""
    t0, buys = case.path[reference(case.path, case.first_seen)][0], strat.side(case.direction) > 0
    if t0 in (case.no_asks if buys else case.no_bids):
        return "entry"
    return "exit" if o.exit != "target" and t0 + o.seconds in (case.no_bids if buys else case.no_asks) else None


def _clues(candles, symbol: str, bar_start: int, spare: Callable[[], Sequence[tuple]] = tuple) -> Dict[str, Any]:
    """The clues of an alert from before the recorder: the day's average price from 15-minute bars (typical price times
    volume) up to the alert, and the usual daily range from daily bars before the day. spare: the radar's own bars of the
    day, for a day the archive has not received yet."""
    midnight = _ts(_day(bar_start) + "T00:00:00")
    bars = candles.execute("SELECT ts, o, h, l, c, v FROM candles WHERE symbol=? AND timeframe=15 AND ts>=? AND ts<=? AND v>0 ORDER BY ts",
                           (symbol, midnight, bar_start)).fetchall()
    if not bars or bars[-1]["ts"] != bar_start:
        bars = [dict(zip(("ts", "o", "h", "l", "c", "v"), b)) for b in spare() if b[0] <= bar_start]
    days = candles.execute("SELECT h, l, c FROM candles WHERE symbol=? AND timeframe=1440 AND ts<? ORDER BY ts DESC LIMIT 15", (symbol, midnight)).fetchall()
    atr = R.average_range([tuple(d) for d in days[::-1]]) if days else None
    if not bars or bars[-1]["ts"] != bar_start:
        return {"atr": atr}
    volume = sum(b["v"] for b in bars)
    return {"open": bars[-1]["o"], "close": bars[-1]["c"], "atr": atr, "vwap": sum((b["h"] + b["l"] + b["c"]) / 3 * b["v"] for b in bars) / volume}


def cases(runtime=None) -> Tuple[List[Case], Dict[str, Any]]:
    """Every timely BIG alert the site has recorded, oldest first. An alert that the recorder copied in time counts with the
    strength written down then. For any other one (the recorder was off, or copied it late) the strength is rebuilt from the
    numbers the radar saved with the alert at first sight."""
    found: Dict[str, dict] = {}
    if tap.path(runtime).exists():
        with closing(_ro(runtime, "bigbot_stream.db")) as db:
            for r in db.execute("SELECT * FROM events WHERE captured_at-first_seen<=?", (R.FIRST_SEEN_MAX,)):
                found[r["event_id"]] = {**dict(r), "proven": True, "clues": json.loads(r["clues"] or "{}")}
    with closing(_ro(runtime, "nse_daily.db")) as db:
        for r in db.execute("SELECT * FROM bigplayer_alerts"):
            if r["event_id"] in found:
                continue
            x, sign = json.loads(r["data"] or "{}"), 1 if r["direction"] == "UP" else -1
            size, z, volume = abs(x.get("residual_bps") or 0), sign * (x.get("z") or 0), x.get("rvol") or 0
            big = size >= 100 and z >= 8 and volume >= 6
            found[r["event_id"]] = {"event_id": r["event_id"], "day": r["day"], "symbol": r["symbol"], "direction": r["direction"], "bar_start": r["bar_start"],
                                    "bar_end": r["bar_start"] + 900, "first_seen": r["first_seen"], "tier": "big" if big else "watch", "proven": False, "doubt": big and (size == 100 or z == 8 or volume == 6),
                                    **{k: x.get(k) for k in ("residual_bps", "z", "rvol")}}
    from . import bigplayer as bp
    out, left, nth, before, built = [], Counter(), Counter(), {}, {}

    def own_bars(day: str, symbol: str) -> Sequence[tuple]:
        if day not in built:
            built[day] = bp.live_bars(Path(runtime or RUNTIME), _ts(day + "T15:31:00"))
        return built[day].get(symbol) or ()
    with closing(_ro(runtime, "radar_live.db")) as ticks, closing(_ro(runtime, "candles.db")) as candles:
        paths: Dict[Tuple[str, str], Tuple[Path_, frozenset, frozenset]] = {}
        for e in sorted(found.values(), key=lambda e: (e["first_seen"], e["event_id"])):
            if e["tier"] != "big":
                continue
            if e["day"] in TIMING_FAULT:
                left["on a day with a timing fault"] += 1
                continue
            if not 0 <= e["first_seen"] - e["bar_end"] <= R.FIRST_SEEN_MAX:
                left["seen too late"] += 1
                continue
            key = (e["symbol"], e["day"])
            nth[key] += 1
            overlap = key in before and e["first_seen"] - before[key] < R.HOLD
            before[key] = e["first_seen"]
            if key not in paths:
                start = _ts(e["day"] + "T00:00:00")
                rows = ticks.execute("SELECT t, ltp, b5, a5 FROM ticks WHERE symbol=? AND t>=? AND t<? AND ltp>0 ORDER BY t", (e["symbol"], start, start + 86400)).fetchall()
                paths[key] = [(r[0], D(str(r[1]))) for r in rows], frozenset(r[0] for r in rows if r[2] == 0), frozenset(r[0] for r in rows if r[3] == 0)
            clock = datetime.fromtimestamp(e["bar_end"], IST)
            clues = e.get("clues") or {**_clues(candles, e["symbol"], int(e["bar_start"]), lambda e=e: own_bars(e["day"], e["symbol"])),
                                       **tap.inside(ticks, e["symbol"], int(e["bar_start"]))}
            out.append(Case(event_id=e["event_id"], symbol=e["symbol"], day=e["day"], direction=e["direction"], first_seen=e["first_seen"], bar_end=e["bar_end"],
                            clues=clues, inputs={k: e.get(k) for k in ("residual_bps", "z", "rvol")}, proven=e["proven"], doubt=bool(e.get("doubt")), nth=nth[key], overlap=overlap,
                            path=paths[key][0], no_bids=paths[key][1], no_asks=paths[key][2], slot=clock.hour * 60 + clock.minute))
        last = ticks.execute("SELECT max(t) FROM ticks").fetchone()[0]
    return out, {"left_out": dict(left), "last_price_at": last, "strength_in_doubt": sum(c.doubt for c in out)}


def sample_of(case: Case) -> str:
    """Which separately reported sample an alert belongs to. The original one ends when its last full hour ended."""
    if case.proven:
        return "recorded"
    if case.day < ORIGINAL_FROM:
        return "earlier"
    i = reference(case.path, case.first_seen)
    return "original" if (case.path[i][0] if i is not None else case.first_seen) + R.HOLD <= _ts(ORIGINAL_UNTIL) else "later"


SAMPLES = {"original": "Original research sample", "earlier": "Earlier days (recording had gaps)", "later": "Newer days, after the original sample",
           "recorded": "Recorded with the strength they had when seen"}
PARTS = (("BIG UP", lambda c: c.direction == "UP"), ("BIG DOWN", lambda c: c.direction == "DOWN"), ("before 11:00", lambda c: c.slot < 660),
         ("11:00 to 13:00", lambda c: 660 <= c.slot < 780), ("after 13:00", lambda c: c.slot >= 780), ("first alert of the day", lambda c: c.nth == 1),
         ("repeated alert", lambda c: c.nth > 1), ("no overlap with an earlier alert", lambda c: not c.overlap))


def score(group: Sequence[Case], strat: R.Strategy, cost: float, delay: int = 0, every: int = 1) -> Tuple[Dict[str, Any], List[Tuple[Case, R.Outcome]]]:
    done, missed = [], Counter()
    for c in group:
        o, why = outcome(c, strat, delay, every)
        if o:
            done.append((c, o))
        else:
            missed[why] += 1
    kinds, seconds = Counter(o.exit for _, o in done), sorted(o.seconds for _, o in done)
    stops = [float(strat.fitted(c.clues.get("atr")).stop) * 100 for c, _ in done]
    row = {"stop": kinds["stop"], "target": kinds["target"], "time": kinds["time"], "time_gain": sum(o.exit == "time" and o.move > 0 for _, o in done),
           "time_loss": sum(o.exit == "time" and o.move < 0 for _, o in done), "not_scored": dict(missed),
           "median_minutes": round(median(seconds) / 60, 1) if seconds else None, "stocks": len({c.symbol for c, _ in done}),
           **stats([float(o.move) for _, o in done], [c.day for c, _ in done], cost, stops)}
    return row, done


def study(runtime=None, known: Optional[Tuple[List[Case], Dict[str, Any]]] = None) -> Dict[str, Any]:
    every, meta = known or cases(runtime)
    cost, groups, single = cost_bps(), defaultdict(list), []
    for c in every:
        groups[sample_of(c)].append(c)
    out = []
    for key, label in SAMPLES.items():
        group = groups.get(key) or []
        if not group:
            continue
        rows, detail = [], []
        for k, strat in R.STRATEGIES.items():
            row, done = score(group, strat, cost)
            late = {str(30 * d): score(group, strat, cost, d)[0].get("net_bps") for d in (1, 2)}
            thin, seen = score(group, strat, cost, 0, 2)
            ids, alone = {c.event_id for c, _ in seen}, {c.event_id for c, o in done if nobody(c, strat, o)}

            def split(pick: Callable[[Case], Any]) -> Dict[str, Any]:
                some = [(c, o) for c, o in done if pick(c)]
                s = stats([float(o.move) for _, o in some], [c.day for c, _ in some], cost)
                return {"n": s["n"], "net_bps": s.get("net_bps")}
            by_symbol = {x: split(lambda c: c.symbol == x) for x in sorted({c.symbol for c, _ in done})}
            best = max(by_symbol, key=lambda x: by_symbol[x]["n"] * by_symbol[x]["net_bps"], default=None)
            rows.append({"rule": k, "research": strat.research, **row, "entry_later": late,
                         "half_the_prices": {"n": thin["n"], "net_bps": thin.get("net_bps"), "all_prices_bps": split(lambda c: c.event_id in ids)["net_bps"]},
                         "nobody": {"n": len(alone), "net_bps": split(lambda c: c.event_id not in alone)["net_bps"]},
                         "parts": {name: split(pick) for name, pick in PARTS}, "by_day": {d: split(lambda c: c.day == d) for d in sorted({c.day for c, _ in done})},
                         "by_symbol": by_symbol, "without_best_stock_bps": split(lambda c: c.symbol != best)["net_bps"]})
            single += [_single(key, c, strat, cost) for c in group]
            if not strat.research:
                detail.append({c.event_id: o for c, o in done})
        whipsaw = {}
        for name, a, b in (("0.3 %", 0, 2), ("0.6 %", 1, 3)):                 # both sides stopped inside one hour: no direction would have worked
            both = [i for i in detail[a] if i in detail[b]]
            whipsaw[name] = {"alerts": len(both), "stopped_both_ways": sum(detail[a][i].exit == detail[b][i].exit == "stop" for i in both)}
        out.append({"key": key, "label": label, "from": min(c.day for c in group), "to": max(c.day for c in group), "alerts": len(group),
                    "up": sum(c.direction == "UP" for c in group), "down": sum(c.direction == "DOWN" for c in group), "stocks": len({c.symbol for c in group}),
                    "proven": key == "recorded", "rows": rows, "whipsaw": whipsaw})
    return {"samples": out, "scored": single, "cost_bps": round(cost, 2), "fees_bps": round(fees_bps(), 2), **meta}


def _single(sample: str, c: Case, strat: R.Strategy, cost: float) -> Dict[str, Any]:
    """One alert under one rule, as it goes into the CSV."""
    o, why = outcome(c, strat)
    i = reference(c.path, c.first_seen)
    t0, entry = c.path[i] if i is not None else (None, None)
    return {"sample": sample, "event_id": c.event_id, "symbol": c.symbol, "direction": c.direction, "first_seen": c.first_seen, **c.inputs,
            "strength": "as seen" if c.proven else "rebuilt, on a limit: unverified" if c.doubt else "rebuilt",
            "rule": strat.key, "side": strat.side(c.direction), "reference_at": t0, "reference_price": str(entry) if entry is not None else None,
            "result": o.exit if o else None, "result_at": t0 + o.seconds if o else None, "result_price": str(o.price) if o else None,
            "move_pct": round(float(o.move), 4) if o else None, "after_costs_bps": round(float(o.move) * 100 - cost, 2) if o else None,
            "nobody_on_the_other_side": nobody(c, strat, o) if o else None, "not_scored": why or None}


# ---------------------------------------------------------------------------------------------- 2. a year of 15-minute bars
def bars_trade(after: Sequence[tuple], bar_start: int, d: int, strat: R.Strategy, atr: float, square: float, step: int = 900, wait: int = 0,
               slack: int = 0, trail: Optional[float] = None) -> Optional[Tuple[float, str, bool]]:
    """One trade on candles: in at the open of the candle that starts `wait` seconds after the alert's bar closed, out at the
    first candle that reaches a level, else at the close of the last candle of the hold. (move %, how it ended, was the candle
    ambiguous) or None when candles are missing or less than an hour is left. A candle that reaches both levels counts as a
    stop. after: (ts, o, h, l, c, v). step: seconds per candle. slack: the largest hole allowed between two of them. trail
    (an idea in bigbot_ideas.py, used by no rule): the stop follows the best price of the finished candles at this distance."""
    path, t = [], bar_start + 900 + wait
    for b in after:
        if b[0] < t:
            continue
        if b[0] - t > slack or b[0] >= square:
            break
        path.append(b)
        t = b[0] + step
    if not path or t + slack < square or square - path[0][0] < R.HOLD:
        return None
    entry, stop, target = path[0][1], float(strat.fitted(atr).stop), None if strat.target is None else float(strat.target)
    low, high, best = entry * (1 - d * stop), None if target is None else entry * (1 + d * target), entry
    end = path[0][0] + strat.hold if strat.hold else square

    def result(price: float) -> float:
        return 100 * d * (price / entry - 1)
    for b in path:
        if b[0] >= end:
            break
        if d * (b[1] - low) <= 0:
            return result(b[1]), "stop", False
        if high is not None and d * (b[1] - high) >= 0:
            return result(high), "target", False
        worst, top = (b[3], b[2]) if d > 0 else (b[2], b[3])
        hit_stop, hit_target = d * (worst - low) <= 0, high is not None and d * (top - high) >= 0
        if hit_stop:
            return result(low), "stop", hit_target
        if hit_target:
            return result(high), "target", False
        if trail:
            best = d * max(d * best, d * top)
            low = d * max(d * low, d * best * (1 - d * trail))
        last = b
    return result(last[4]), "time", False


def archive_items(runtime=None) -> List[Dict[str, Any]]:
    """Every BIG alert the site's own scanner finds in the 15-minute archive, oldest first, with what was known then and the
    candles after it. The scanner is run on the archive as it is today, so its strength is a reconstruction, not what was
    seen on the day."""
    from . import bigplayer as bp
    with closing(_ro(runtime, "candles.db")) as db:
        bars: Dict[str, List[tuple]] = defaultdict(list)
        for r in db.execute("SELECT symbol, ts, o, h, l, c, v FROM candles WHERE timeframe=15 AND symbol NOT LIKE 'NSE:%' ORDER BY symbol, ts"):
            if bp.FIRST_SLOT <= bp.ist_slot(r[1]) <= bp.LAST_SLOT and r[2] > 0 and r[5] > 0 and r[6] > 0:
                bars[r[0]].append(tuple(r[1:]))
        found = sorted((s for s in bp.scan(bars)["shocks"] if s["strength"] == "big"), key=lambda s: (s["bar_start"], s["symbol"]))
        index = {sym: {b[0]: i for i, b in enumerate(rows)} for sym, rows in bars.items()}
        out, nth = [], Counter()
        for s in found:
            sym, start = s["symbol"], s["bar_start"]
            nth[sym, s["day"]] += 1
            i = index[sym][start]
            out.append({"symbol": sym, "day": s["day"], "direction": "UP" if s["sign"] > 0 else "DOWN", "bar_start": start, "nth": nth[sym, s["day"]],
                        "clues": {**_clues(db, sym, start), "rvol": s["rvol"], "z": s["z"], "high": s["high"], "low": s["low"]},
                        "after": bars[sym][i + 1:i + 30], "how": {}})
    return out


def takes(item: Dict[str, Any], strat: R.Strategy) -> bool:
    """Would this rule trade the alert? One whose usual daily range is unknown is left out for every rule, so that all rules
    are compared on the same alerts."""
    if (strat.only and strat.only != item["direction"]) or not item["clues"].get("atr"):
        return False
    if strat.clue is None:
        return True
    value = strat.clue.value(item["direction"], item["clues"])
    return value is not None and strat.clue.passes(value)


def by_period(items: Sequence[Dict[str, Any]], trade: Callable[[Dict[str, Any]], Optional[tuple]], periods: Sequence[tuple], cost: float,
              stop: Optional[Callable[[Dict[str, Any]], float]] = None) -> List[Dict[str, Any]]:
    """One line of results per period. trade(item): (move %, how it ended, ambiguous) or None. stop(item): the stop in %."""
    out = []
    for name, start, until in periods:
        done = [(x, r) for x in items if start <= x["day"] < until for r in [trade(x)] if r]
        kinds, days = Counter(r[1] for _, r in done), [x["day"] for x, _ in done]
        out.append({"period": name, "from": min(days) if days else None, "to": max(days) if days else None, "stop": kinds["stop"], "target": kinds["target"],
                    "time": kinds["time"], "ambiguous": sum(r[2] for _, r in done), **stats([r[0] for _, r in done], days, cost, [stop(x) for x, _ in done] if stop else None)})
    return out


def item_trade(x: Dict[str, Any], strat: R.Strategy, **kw) -> Optional[Tuple[float, str, bool]]:
    return bars_trade(x["after"], x["bar_start"], strat.side(x["direction"]), strat, x["clues"]["atr"], _ts(f"{x['day']}T{SQUARE_OFF}"), **x["how"], **kw)


def rules_table(items: Sequence[Dict[str, Any]], periods: Sequence[tuple], cost: float) -> List[Dict[str, Any]]:
    return [{"rule": k, "research": s.research, "periods": by_period(items, lambda x: item_trade(x, s) if takes(x, s) else None, periods, cost,
                                                                    lambda x: float(s.fitted(x["clues"]["atr"]).stop) * 100)} for k, s in R.STRATEGIES.items()]


def history(items: Sequence[Dict[str, Any]]) -> Optional[Dict[str, Any]]:
    """All rules on the year of 15-minute candles. Smooth run needs one-minute prices, so it has no line here."""
    if not items:
        return None
    cost = cost_bps()
    return {"alerts": len(items), "from": items[0]["day"], "to": items[-1]["day"], "cost_bps": round(cost, 2), "rows": rules_table(items, PERIODS, cost)}


# ---------------------------------------------------------------------------------------------- 3. the engine on recorded days
class _Open:
    """Replay checks: the site's own control files describe today, not a past day, so they cannot be asked."""

    def market(self, now):
        return None

    def symbol(self, symbol, now):
        return None


def replay(day: str, settings: Dict[str, Any], group: Sequence[Case], runtime=None, spread: float = SPREAD_BPS, keep: Optional[Path] = None,
           until: Optional[float] = None) -> Dict[str, Any]:
    """One recorded day through the real engine on a throw-away database. The book is built around the last price: half
    the stated spread each way (at least one tick), with the five-level quantities the feed had stored. until: stop there and leave the session open (tests, previews)."""
    from . import bigbot as B
    start, wanted = _ts(day + "T00:00:00"), sorted({c.symbol for c in group})
    with closing(_ro(runtime, "radar_live.db")) as db:
        rows = db.execute("SELECT t, symbol, ltp, vol, b5, a5 FROM ticks WHERE t>=? AND t<? AND ltp>0 ORDER BY t", (start, start + 86400)).fetchall()
    snaps: List[B.Snap] = []
    volume: Dict[str, float] = {}
    traded: Dict[str, float] = {}
    for r in rows:
        if not snaps or snaps[-1].t != r["t"]:
            snaps.append(B.Snap(r["t"], r["t"] + 2, 0, 0))
        sn, sym = snaps[-1], r["symbol"]
        if r["vol"] != volume.get(sym):
            volume[sym], traded[sym] = r["vol"], r["t"] + 1
        sn.got += 1
        sn.active += sn.received_at - traded[sym] <= tap.ACTIVE_WITHIN
        if sym in wanted:
            ltp = D(str(r["ltp"]))
            tick = R.fallback_tick(ltp)
            half = max(tick, ltp * D(str(spread)) / 20000)
            bid, ask = R.to_grid(ltp - half / 2, tick, False), R.to_grid(ltp + half / 2, tick, True)
            sn.quotes[sym] = B.Quote(sym, sn.received_at, ltp, [(bid, int(r["b5"] or 0))] if r["b5"] else [], [(ask, int(r["a5"] or 0))] if r["a5"] else [],
                                     traded[sym], None, None, tick, "estimated from the last price", True)
    with tempfile.TemporaryDirectory() as folder:
        store = B.Store((keep or Path(folder)) / f"replay-{day}.db", fast=True)
        engine = B.Engine(store, _Open(), estimates=True)
        sid = store.start(settings, start + 9 * 3600)
        events = [(c.first_seen + .5, 0, {"event_id": c.event_id, "seq": i, "symbol": c.symbol, "direction": c.direction, "tier": "big", "bar_start": c.bar_end - 900,
                                          "bar_end": c.bar_end, "first_seen": c.first_seen, "captured_at": c.first_seen, **c.inputs, "close": c.clues.get("close"), "clues": json.dumps(c.clues, default=str)}) for i, c in enumerate(group, 1)]
        for at, kind, item in sorted(events + [(s.received_at, 1, s) for s in snaps], key=lambda x: x[:2]):
            if until and at > until:
                break
            (engine.on_snapshot if kind else engine.on_event)(sid, item, at)
            engine.tick(at)
        if not until:
            engine.tick(start + 16 * 3600)
        with store.reading() as db:
            trades = [dict(r) for r in db.execute("SELECT * FROM positions WHERE session_id=? ORDER BY entry_at, id", (sid,))]
            skips = Counter((r["experiment"], r["code"]) for r in db.execute("SELECT * FROM decisions WHERE session_id=? AND decision='SKIP'", (sid,)))
            low = {r[0]: r[1] for r in db.execute("SELECT experiment, min(cast(equity AS REAL)) FROM equity WHERE session_id=? GROUP BY experiment", (sid,))}
    return {"day": day, "trades": trades, "skips": {f"{a}:{b}": n for (a, b), n in skips.items()}, "lowest_equity": low}


def replays(settings: Dict[str, Any], runtime=None, spread: float = SPREAD_BPS, every: Optional[Sequence[Case]] = None) -> Dict[str, Any]:
    """Each complete recorded day replayed alone, starting with the same balance, then added up per rule."""
    every = cases(runtime)[0] if every is None else every
    by_day: Dict[str, List[Case]] = defaultdict(list)
    for c in every:
        by_day[c.day].append(c)
    whole, partly = [], []
    with closing(_ro(runtime, "radar_live.db")) as db:
        for day in sorted(by_day):
            a, b = _ts(day + "T09:30:00"), _ts(day + "T15:01:00")
            times = [r[0] for r in db.execute("SELECT DISTINCT t FROM ticks WHERE t>=? AND t<=? ORDER BY t", (a, b))]
            holes = [y - x for x, y in zip([a, *times], [*times, b])]
            (whole if times and max(holes) <= 120 else partly).append(day)
    days = [replay(d, settings, by_day[d], runtime, spread) for d in whole]
    rows = []
    for key, strat in R.STRATEGIES.items():
        mine = [t for d in days for t in d["trades"] if t["experiment"] == key]
        done = [t for t in mine if t["status"] == "closed"]
        nets, worth = [D(t["net"]) for t in done], [t["qty"] * D(t["entry"]) for t in done]
        s = R.summary(nets)
        skipped = Counter()
        for d in days:
            for k, n in d["skips"].items():
                if k.startswith(key + ":"):
                    skipped[k.split(":")[1]] += n
        rows.append({"rule": key, "research": strat.research, "trades": len(done), "unresolved": len(mine) - len(done), "wins": s.get("wins", 0), "losses": s.get("losses", 0),
                     "net": str(s.get("total", D(0))), "gross": str(sum((D(t["gross"]) for t in done), D(0))),
                     "charges": str(sum((D(json.loads(t["charges"])["total"]) for t in done), D(0))), "median": str(R.paise(s["median"])) if done else None,
                     "profit_factor": round(float(s["profit_factor"]), 2) if s.get("profit_factor") is not None else None, "largest_loss": str(s.get("largest_loss", D(0))),
                     "drawdown": str(s.get("drawdown", D(0))), "net_bps_of_turnover": round(float(sum(nets, D(0)) / sum(worth) * 10000), 1) if done else None,
                     "by_day": {d["day"]: str(sum((D(t["net"]) for t in d["trades"] if t["experiment"] == key and t["status"] == "closed"), D(0))) for d in days},
                     "skipped": dict(skipped), "exits": dict(Counter(t["trigger_kind"] for t in done))})
    return {"days": whole, "days_with_gaps": partly, "spread_bps": spread, "settings": settings, "rows": rows}


# ---------------------------------------------------------------------------------------------- the file the panel shows
def example_settings() -> Dict[str, Any]:
    """A stated example for the replays only (Rs 5 lakh, suggested limits). The owner's own numbers are never assumed."""
    from . import bigbot as B
    return {**B.suggested(), "rule": "follow_a", "opening_balance": "500000"}


def reading(doc: Dict[str, Any]) -> List[str]:
    """The study in a few plain sentences, worked out from its own numbers. bp are shown as % of the trade value."""
    def share(bp: float) -> str:
        return f"{'+' if bp > 0 else '−' if bp < 0 else ''}{abs(bp) / 100:.2f} %"

    def names(keys: Sequence[str]) -> str:
        words = [R.STRATEGIES[k].name for k in keys]
        return " and ".join([", ".join(words[:-1]), words[-1]] if len(words) > 1 else words)
    from . import bigbot_ideas
    from .bigbot import inr
    lines, h = [], doc.get("history")
    rows = {r["rule"]: [p for p in r["periods"] if p["n"]] for r in h["rows"]} if h else {}
    losers = [k for k in R.BASELINE if rows.get(k) and all(p["net_bps"] < 0 for p in rows[k])]
    if losers:
        seen = [p["net_bps"] for k in losers for p in rows[k]]
        sure = all(p["t"] is not None and p["t"] <= -2 for k in losers for p in rows[k])
        lines.append(f"{names(losers)} lost money after costs in every period of the past year: between {share(max(seen))} and {share(min(seen))} of the trade value per trade."
                     + (" That is more than bad luck." if sure else ""))
    for k in R.RESEARCH:
        periods = rows.get(k)
        if not periods:
            continue
        nets, ts = ", ".join(share(p["net_bps"]) for p in periods), [p["t"] for p in periods if p["t"] is not None]
        if all(p["net_bps"] > 0 for p in periods):
            weak, risk = [], [p.get("net_r") for p in periods]
            if any((p["without_best_3_bps"] or 0) < 0 for p in periods):
                weak.append("without its three best trades it loses in at least one period")
            if None not in risk and min(risk) <= 0:
                weak.append("with the same risk on every trade it made " + ", ".join(f"{'+' if r > 0 else ''}{inr(r)}" for r in risk) + " per ₹1 risked")
            lines.append(f"{names([k])} stayed above zero after costs in all {len(periods)} periods ({nets} per trade)" + ("" if ts and min(ts) >= 2 else ", but that can be luck")
                         + (": " + ", and ".join(weak) if weak else "") + ".")
        else:
            bad = [p["period"] for p in periods if p["net_bps"] <= 0]
            lines.append(f"{names([k])} did not hold up: {nets} per trade, with a loss in the period it was \"{bad[0]}\". It is compared here but not offered as the main rule.")
    lines += bigbot_ideas.reading(doc, share)
    sim = doc.get("replay")
    if sim and sim["days"]:
        ends, trades = [D(r["net"]) for r in sim["rows"]], [r["trades"] for r in sim["rows"]]
        lines.append(f"On {len(sim['days'])} recorded days through the bot's own engine, with limits, costs and a {inr(sim['settings']['opening_balance'], 0)} example balance, the rules ended between "
                     f"{inr(min(ends), 0)} and {'+' if max(ends) > 0 else ''}{inr(max(ends), 0)}. With {min(trades)} to {max(trades)} trades per rule that proves nothing yet.")
    lines.append("Past alerts are not a forecast. No rule here has earned real money.")
    return lines


def write(runtime=None, with_history: bool = True, clock: Callable[[], float] = time.time) -> Dict[str, Any]:
    from . import bigbot_ideas
    began, known = clock(), cases(runtime)
    year, every = archive_items(runtime) if with_history else [], known[0]
    doc = {"made_at": began, "engine": R.ENGINE_VERSION, **study(runtime, known), "history": history(year),
           "replay": replays(example_settings(), runtime, every=every), "replay_wide": replays(example_settings(), runtime, 2 * SPREAD_BPS, every),
           **bigbot_ideas.run(year, bigbot_ideas.minute_items(every, runtime))}
    doc["reading"] = reading(doc)
    doc["seconds"] = round(clock() - began, 1)
    target = study_file(runtime)
    part = target.with_suffix(f".{os.getpid()}.part")
    part.write_text(json.dumps(doc, default=str), encoding="utf8")
    os.replace(part, target)
    return doc


def main(runtime=None) -> None:
    from .datafeed import single_instance
    lock = single_instance(Path(runtime or RUNTIME) / "bigbot_study.lock")
    if lock is None:
        print("A study is already running", flush=True)
        return
    try:
        doc = write(runtime)
    finally:
        lock.close()
    for s in doc["samples"]:
        print(f"{s['label']}: {s['from']} to {s['to']}, {s['alerts']} BIG alerts")
        for r in s["rows"]:
            print(f"  {R.STRATEGIES[r['rule']].name:13s} scored {r['n']:3d}  stop {r['stop']:3d}  target {r['target']:3d}  time {r['time']:3d}  after costs {r.get('net_bps')} bp a trade")
    print(f"Written to {study_file(runtime)} in {doc['seconds']} s")
