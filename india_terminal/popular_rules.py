"""Popular Indian retail strategies (Nov 2026 web survey: broker blogs, Zerodha Streak/Varsity, TradingView India,
AlgoTest; see docs/INDIA_ALGOS_RESEARCH.md section 9). Evidence is mostly practitioner, not academic, so each rule is
only a Lab candidate behind the same gate. Rules decide at a bar's close from that bar and earlier ones only.

Daily (CNC swing)
  trend_template  Minervini trend template: close > SMA50 > SMA150 > SMA200, SMA200 rising for a month,
                  close >= 1.3 x 52-week low and >= 0.75 x 52-week high. Enter when the template turns true.
  vcp_breakout    Template + volatility contraction (10-day range < 60 % of the prior 30-day range) + close above the
                  20-day high on >= 1.5 x average volume (Minervini VCP; India: Manas Arora's adaptation).
  stage2          Weinstein stage 2: 150-day (~30-week) SMA rising and a close above the 6-month high on >= 2 x volume.
  darvas          Darvas box: after a 52-week high, a box forms when no higher high prints for 3 sessions; buy a close
                  above the box top on rising volume, exit below the box bottom.
  ema20_pullback  Uptrend pullback: EMA20 > EMA50 > EMA200, the low touches EMA20 and the bar closes green above it.
  elder_impulse   Elder impulse system: EMA13 and the MACD histogram both rising (green bar) above EMA65 (weekly trend).
  double7         Connors Double 7s: above the 200-day SMA, close at a 7-day low; exit at a 7-day high close.
  bull_engulf     Bullish engulfing candle near a 20-day low inside an uptrend (close > SMA200).
  fib_pullback    Uptrend retracement into the 50-61.8 % Fibonacci zone of the last 60-day swing, then a green close.
  renko_trend     ATR(14) Renko bricks from closes: long after two consecutive up bricks, flat on a down brick.
Intraday (15m, MIS; flat before the square-off)
  cpr_breakout    Narrow Central Pivot Range (width < 0.25 % of the pivot: P=(H+L+C)/3, BC=(H+L)/2, TC=2P-BC) and a
                  15-minute close above the top of the CPR and the session VWAP, until 13:30.
  cam_h4          Camarilla breakout: close above H4 = C + 1.1(H-L)/2 of the previous session, until 13:30.
  cam_l3          Camarilla reversal: the bar's low reaches L3 = C - 1.1(H-L)/4 and it closes back above it.
  open_low        Open = Low: the first 15-minute bar opens at its low (within 0.05 %) and closes green.
  pivot_s1        Classic pivot bounce: the low tags S1 = 2P - H and the bar closes back above it.
"""
import math
from datetime import datetime
from typing import Dict, List, Optional, Sequence

from .india_rules import _hold
from .indicators import atr, ema, macd, sma
from .market import CONFIG, IST

NAMES = {"trend_template": "Minervini trend template", "vcp_breakout": "VCP breakout (Minervini)",
         "stage2": "Weinstein stage-2 breakout", "darvas": "Darvas box breakout", "ema20_pullback": "EMA-20 pullback in uptrend",
         "elder_impulse": "Elder impulse system", "double7": "Connors Double 7s", "bull_engulf": "Bullish engulfing at support",
         "fib_pullback": "Fibonacci 50-61.8 % pullback", "renko_trend": "Renko trend (ATR bricks)",
         "cpr_breakout": "Narrow CPR breakout", "cam_h4": "Camarilla H4 breakout", "cam_l3": "Camarilla L3 reversal",
         "open_low": "Open = Low (first bar)", "pivot_s1": "Pivot S1 bounce"}


def _ok(*xs):
    return all(x is not None for x in xs)


# ------------------------------------------------------------------------------------------------ daily
def trend_template_flags(close, high, low):
    n = len(close)
    s50, s150, s200 = sma(close, 50), sma(close, 150), sma(close, 200)
    out = [False] * n
    for i in range(252, n):
        if not _ok(s50[i], s150[i], s200[i], s200[i - 21]):
            continue
        hi52, lo52 = max(high[i - 251:i + 1]), min(low[i - 251:i + 1])
        out[i] = (close[i] > s50[i] > s150[i] > s200[i] and s200[i] > s200[i - 21]
                  and close[i] >= 1.3 * lo52 and close[i] >= .75 * hi52)
    return out


def trend_template(close, high, low):
    tt = trend_template_flags(close, high, low)
    s50 = sma(close, 50)
    return _hold(len(close), lambda i: tt[i] and not tt[i - 1], lambda i, h: not tt[i] or (s50[i] is not None and close[i] < s50[i]))


def vcp_breakout(close, high, low, vol):
    n = len(close)
    tt = trend_template_flags(close, high, low)
    av = sma(vol, 50)
    s50 = sma(close, 50)

    def enter(i):
        if i < 41 or not tt[i] or av[i - 1] is None:
            return False
        recent = max(high[i - 10:i]) - min(low[i - 10:i])
        prior = max(high[i - 40:i - 10]) - min(low[i - 40:i - 10])
        return prior > 0 and recent < .6 * prior and close[i] > max(high[i - 20:i]) and vol[i] >= 1.5 * av[i - 1]
    return _hold(n, enter, lambda i, h: s50[i] is None or close[i] < s50[i])


def stage2(close, high, vol):
    n = len(close)
    s150 = sma(close, 150)
    av = sma(vol, 50)

    def enter(i):
        return (i >= 127 and _ok(s150[i], s150[i - 21], av[i - 1]) and s150[i] > s150[i - 21] and close[i] > s150[i]
                and close[i] > max(high[i - 126:i]) and vol[i] >= 2 * av[i - 1])
    return _hold(n, enter, lambda i, h: s150[i] is None or close[i] < s150[i])


def darvas(close, high, low, vol):
    """Classic Darvas: a new 52-week high starts a box; the top is confirmed after 3 sessions without a higher
    high, the bottom after 3 sessions without a lower low; a close above the top (on volume above its 20-day
    average) is the buy; a close below the bottom ends the trade."""
    n = len(close)
    av = sma(vol, 20)
    pos = [0] * n
    top = bottom = None
    top_age = bottom_age = 0
    cur, stop = 0, None
    for i in range(252, n):
        if cur and close[i] < stop:
            cur = 0
        # The breakout is judged against the box confirmed on EARLIER bars (a breakout is itself a new high,
        # so updating the box first would erase the very box it breaks out of).
        if (not cur and top is not None and bottom is not None and top_age >= 3 and bottom_age >= 3
                and close[i] > top and av[i - 1] is not None and vol[i] > av[i - 1]):
            cur, stop = 1, bottom
            top = bottom = None
        if high[i] >= max(high[i - 251:i + 1]):                   # new 52-week high: start a new box
            top, top_age, bottom, bottom_age = high[i], 0, None, 0
        elif top is not None:
            if high[i] > top:
                top, top_age = high[i], 0
            else:
                top_age += 1
            if top_age >= 3:
                if bottom is None or low[i] < bottom:
                    bottom, bottom_age = low[i], 0
                else:
                    bottom_age += 1
        pos[i] = cur
    return pos


def ema20_pullback(o, close, low):
    n = len(close)
    e20, e50, e200 = ema(close, 20), ema(close, 50), ema(close, 200)
    return _hold(n, lambda i: i > 0 and _ok(e20[i], e50[i], e200[i]) and e20[i] > e50[i] > e200[i] and low[i] <= e20[i] < close[i]
                 and close[i] > o[i], lambda i, h: h >= 10 or e50[i] is None or close[i] < e50[i])


def elder_impulse(close):
    n = len(close)
    e13, e65 = ema(close, 13), ema(close, 65)
    _, _, hist = macd(close)

    def color(i):
        if i < 1 or not _ok(e13[i], e13[i - 1], hist[i], hist[i - 1]):
            return 0
        up, down = e13[i] > e13[i - 1] and hist[i] > hist[i - 1], e13[i] < e13[i - 1] and hist[i] < hist[i - 1]
        return 1 if up else -1 if down else 0
    return _hold(n, lambda i: color(i) == 1 and color(i - 1) != 1 and e65[i] is not None and close[i] > e65[i],
                 lambda i, h: color(i) == -1)


def double7(close):
    n = len(close)
    s200 = sma(close, 200)
    return _hold(n, lambda i: i >= 7 and s200[i] is not None and close[i] > s200[i] and close[i] <= min(close[i - 6:i + 1]),
                 lambda i, h: close[i] >= max(close[i - 6:i + 1]))


def bull_engulf(o, close, low):
    n = len(close)
    s200 = sma(close, 200)

    def enter(i):
        if i < 20 or s200[i] is None or close[i] <= s200[i]:
            return False
        prev_red, now_green = close[i - 1] < o[i - 1], close[i] > o[i]
        engulf = now_green and prev_red and o[i] <= close[i - 1] and close[i] >= o[i - 1]
        return engulf and min(low[i - 1], low[i]) <= min(low[i - 20:i + 1]) * 1.02
    return _hold(n, enter, lambda i, h: h >= 5)


def fib_pullback(o, close, high, low):
    n = len(close)
    s200 = sma(close, 200)

    def enter(i):
        if i < 61 or s200[i] is None or close[i] <= s200[i] or close[i] <= o[i] or close[i] <= close[i - 1]:
            return False
        w = range(i - 60, i)
        top = max(w, key=lambda j: high[j])
        bot = min(range(i - 60, top + 1), key=lambda j: low[j])
        h, l = high[top], low[bot]
        if h <= l or top - bot < 5:
            return False
        r50, r618 = h - .5 * (h - l), h - .618 * (h - l)
        return r618 <= low[i] <= r50 * 1.005
    return _hold(n, enter, lambda i, h: h >= 15 or (i >= 60 and close[i] >= max(high[i - 60:i])))


def renko_trend(bars):
    n = len(bars)
    close = [b["c"] for b in bars]
    a = atr(bars, 14)
    pos = [0] * n
    level = brick = None
    dirs: List[int] = []
    for i in range(n):
        if a[i] is None:
            continue
        if level is None:
            level, brick = close[i], a[i]                        # brick size fixed at the first ATR (classic Renko)
            if brick <= 0:                                       # no range yet: a brick of zero height never ends
                level = None
            continue
        while close[i] >= level + brick:
            level += brick
            dirs.append(1)
        while close[i] <= level - brick:
            level -= brick
            dirs.append(-1)
        pos[i] = int(len(dirs) >= 2 and dirs[-1] == 1 and dirs[-2] == 1)
    return pos


# ------------------------------------------------------------------------------------------------ intraday
def _sessions(bars):
    """Per bar: the previous session's (high, low, close), and the bar's IST minute-of-day."""
    prev, cur, out = None, None, []
    day = None
    for b in bars:
        dt = datetime.fromtimestamp(b["t"], IST)
        if dt.date() != day:
            if cur:
                prev = cur
            day, cur = dt.date(), [b["h"], b["l"], b["c"]]
        else:
            cur = [max(cur[0], b["h"]), min(cur[1], b["l"]), b["c"]]
        out.append((prev, dt.hour * 60 + dt.minute))
    return out


def intraday(bars: Sequence[dict], interval_minutes: int = 15) -> Dict[str, List[int]]:
    flat_h, flat_m = map(int, CONFIG["calendar"].get("mis_flat", "15:00").split(":"))
    cutoff, last_entry = flat_h * 60 + flat_m, 13 * 60 + 30
    keys = ("cpr_breakout", "cam_h4", "cam_l3", "open_low", "pivot_s1")
    out = {k: [0] * len(bars) for k in keys}
    held = dict.fromkeys(keys, 0)
    fired = dict.fromkeys(keys, False)
    info = _sessions(bars)
    day, pv, vv, first = None, 0.0, 0.0, None
    for i, b in enumerate(bars):
        prev, minute = info[i]
        d = datetime.fromtimestamp(b["t"], IST).date()
        if d != day:
            day, pv, vv, first = d, 0.0, 0.0, b
            held = dict.fromkeys(keys, 0)
            fired = dict.fromkeys(keys, False)
        pv += (b["h"] + b["l"] + b["c"]) / 3 * b["v"]
        vv += b["v"]
        vwap = pv / vv if vv else b["c"]
        if prev and minute < last_entry:
            H, L, C = prev
            P = (H + L + C) / 3
            BC = (H + L) / 2
            TC = 2 * P - BC
            top = max(TC, BC)
            R = 1.1 * (H - L)
            H4, L3 = C + R / 2, C - R / 4
            S1 = 2 * P - H
            signals = {
                "cpr_breakout": P > 0 and abs(TC - BC) / P < .0025 and b["c"] > top and b["c"] > vwap,
                "cam_h4": b["c"] > H4,
                "cam_l3": b["l"] <= L3 < b["c"],
                "open_low": b is first and b["o"] <= b["l"] * 1.0005 and b["c"] > b["o"],
                "pivot_s1": b["l"] <= S1 < b["c"],
            }
            for k, hit in signals.items():
                if hit and not fired[k]:
                    held[k], fired[k] = 1, True                 # one entry per rule per session
        if minute + 2 * interval_minutes > cutoff:              # flat before the MIS square-off
            held = dict.fromkeys(keys, 0)
        for k in keys:
            out[k][i] = held[k]
    return out


def positions(bars: Sequence[dict], interval: str, context: Optional[dict] = None) -> Dict[str, tuple]:
    if interval == "1d":
        o, c, h, l, v = ([b[k] for b in bars] for k in ("o", "c", "h", "l", "v"))
        got = {"trend_template": trend_template(c, h, l), "vcp_breakout": vcp_breakout(c, h, l, v), "stage2": stage2(c, h, v),
               "darvas": darvas(c, h, l, v), "ema20_pullback": ema20_pullback(o, c, l), "elder_impulse": elder_impulse(c),
               "double7": double7(c), "bull_engulf": bull_engulf(o, c, l), "fib_pullback": fib_pullback(o, c, h, l),
               "renko_trend": renko_trend(bars)}
    elif interval == "15m":
        got = intraday(bars, 15)
    else:
        return {}
    return {k: (NAMES[k], v) for k, v in got.items()}
