"""Stock workstation strategy positions, evaluated at the close."""
from __future__ import annotations
import math
from typing import Callable, List
from .indicators import atr, ema, macd, rsi, sma, stdev

def _gt(a, b) -> bool:
    return a is not None and b is not None and a > b


def _hold(n: int, enter: Callable[[int], bool], exit_: Callable[[int, int], bool]) -> List[int]:
    """Stateful position builder: exit_(i, bars_held)."""
    pos, held, inside = [0] * n, 0, False
    for i in range(n):
        if inside:
            held += 1
            if exit_(i, held):
                inside = False
        elif enter(i):
            inside, held = True, 0
        pos[i] = 1 if inside else 0
    return pos


def _highest(values, n, i):
    return max(values[i - n:i]) if i >= n else None


def _lowest(values, n, i):
    return min(values[i - n:i]) if i >= n else None


def s_ema_cross(c, C, H, L):
    a, b = ema(C, 12), ema(C, 26)
    return [1 if _gt(a[i], b[i]) else 0 for i in range(len(C))]


def s_macd_trend(c, C, H, L):
    line, sig, _ = macd(C)
    e100 = ema(C, 100)
    return [1 if _gt(line[i], sig[i]) and _gt(C[i], e100[i]) else 0 for i in range(len(C))]


def s_supertrend(c, C, H, L, n=10, mult=3.0):
    a = atr(c, n, wilder=True)
    pos = [0] * len(C)
    upper = lower = None
    trend = 0
    for i in range(len(C)):
        if a[i] is None:
            continue
        mid = (H[i] + L[i]) / 2
        bu, bl = mid + mult * a[i], mid - mult * a[i]
        if upper is None:
            upper, lower, trend = bu, bl, 1 if C[i] > mid else -1
        else:
            upper = bu if bu < upper or C[i - 1] > upper else upper
            lower = bl if bl > lower or C[i - 1] < lower else lower
            if trend == -1 and C[i] > upper:
                trend = 1
            elif trend == 1 and C[i] < lower:
                trend = -1
        pos[i] = 1 if trend == 1 else 0
    return pos


def s_ichimoku(c, C, H, L):
    n = len(C)

    def mid(p, i):
        return (max(H[i - p + 1:i + 1]) + min(L[i - p + 1:i + 1])) / 2 if i >= p - 1 else None

    tenkan = [mid(9, i) for i in range(n)]
    kijun = [mid(26, i) for i in range(n)]
    span_a = [None if tenkan[i] is None or kijun[i] is None else (tenkan[i] + kijun[i]) / 2 for i in range(n)]
    span_b = [mid(52, i) for i in range(n)]
    pos = [0] * n
    for i in range(26, n):
        a, b = span_a[i - 26], span_b[i - 26]
        if a is None or b is None:
            continue
        pos[i] = 1 if C[i] > max(a, b) and _gt(tenkan[i], kijun[i]) else 0
    return pos


def s_heikin_ashi(c, C, H, L):
    n = len(C)
    ha_c = [(x["o"] + x["h"] + x["l"] + x["c"]) / 4 for x in c]
    ha_o = [0.0] * n
    ha_o[0] = (c[0]["o"] + c[0]["c"]) / 2
    for i in range(1, n):
        ha_o[i] = (ha_o[i - 1] + ha_c[i - 1]) / 2
    bull = [ha_c[i] > ha_o[i] for i in range(n)]
    return _hold(n, lambda i: i >= 1 and bull[i] and bull[i - 1], lambda i, h: not bull[i])


def s_psar(c, C, H, L, step=0.02, cap=0.2):
    n = len(C)
    pos = [0] * n
    if n < 3:
        return pos
    up = C[1] >= C[0]
    sar = L[0] if up else H[0]
    ep = H[1] if up else L[1]
    af = step
    for i in range(2, n):
        sar = sar + af * (ep - sar)
        if up:
            sar = min(sar, L[i - 1], L[i - 2])
            if L[i] < sar:
                up, sar, ep, af = False, ep, L[i], step
            elif H[i] > ep:
                ep, af = H[i], min(cap, af + step)
        else:
            sar = max(sar, H[i - 1], H[i - 2])
            if H[i] > sar:
                up, sar, ep, af = True, ep, H[i], step
            elif L[i] < ep:
                ep, af = L[i], min(cap, af + step)
        pos[i] = 1 if up else 0
    return pos


def s_golden_cross(c, C, H, L):
    a, b = sma(C, 50), sma(C, 200)
    return [1 if _gt(a[i], b[i]) else 0 for i in range(len(C))]


def s_donchian(c, C, H, L):
    return _hold(len(C), lambda i: _gt(C[i], _highest(H, 20, i)),
                 lambda i, h: (lo := _lowest(L, 10, i)) is not None and C[i] < lo)


def s_keltner(c, C, H, L):
    e, a = ema(C, 20), atr(c, 20)
    return _hold(len(C), lambda i: e[i] is not None and a[i] is not None and C[i] > e[i] + 2 * a[i],
                 lambda i, h: e[i] is not None and C[i] < e[i])


def s_williams(c, C, H, L):
    s10 = sma(C, 10)
    return _hold(len(C), lambda i: i >= 1 and C[i] > c[i]["o"] + 0.5 * (H[i - 1] - L[i - 1]),
                 lambda i, h: h >= 3 or (s10[i] is not None and C[i] < s10[i]))


def s_bollinger(c, C, H, L):
    m, sd = sma(C, 20), stdev(C, 20)
    return _hold(len(C), lambda i: m[i] is not None and C[i] < m[i] - 2 * sd[i],
                 lambda i, h: m[i] is not None and C[i] >= m[i])


def s_rsi2(c, C, H, L):
    r2, s100, s5 = rsi(C, 2), sma(C, 100), sma(C, 5)
    return _hold(len(C), lambda i: r2[i] is not None and r2[i] < 10 and _gt(C[i], s100[i]),
                 lambda i, h: (r2[i] is not None and r2[i] > 70) or _gt(C[i], s5[i]))


def s_tsmom(c, C, H, L):
    s50 = sma(C, 50)
    return [1 if i >= 30 and C[i] / C[i - 30] - 1 > 0 and _gt(C[i], s50[i]) else 0 for i in range(len(C))]


def _adx_series(c, n=14):
    """Wilder ADX, +DI, -DI per bar (None until warm)."""
    size = len(c)
    adx_, pdi_, mdi_ = [None] * size, [None] * size, [None] * size
    if size < 2 * n + 2:
        return adx_, pdi_, mdi_
    tr, pdm, mdm = [0.0], [0.0], [0.0]
    for i in range(1, size):
        up, dn = c[i]["h"] - c[i - 1]["h"], c[i - 1]["l"] - c[i]["l"]
        pdm.append(up if up > dn and up > 0 else 0.0)
        mdm.append(dn if dn > up and dn > 0 else 0.0)
        tr.append(max(c[i]["h"] - c[i]["l"], abs(c[i]["h"] - c[i - 1]["c"]), abs(c[i]["l"] - c[i - 1]["c"])))
    a, p, m = sum(tr[1:n + 1]), sum(pdm[1:n + 1]), sum(mdm[1:n + 1])
    dxs, adx_val = [], None
    for i in range(n + 1, size):
        a, p, m = a - a / n + tr[i], p - p / n + pdm[i], m - m / n + mdm[i]
        pdi, mdi = (100 * p / a, 100 * m / a) if a else (0.0, 0.0)
        pdi_[i], mdi_[i] = pdi, mdi
        dx = 100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0.0
        dxs.append(dx)
        if len(dxs) == n:
            adx_val = sum(dxs) / n
        elif len(dxs) > n:
            adx_val = (adx_val * (n - 1) + dx) / n
        adx_[i] = adx_val
    return adx_, pdi_, mdi_


def s_high52(c, C, H, L):
    s50 = sma(C, 50)
    return [1 if i >= 252 and C[i] >= 0.9 * max(H[i - 252:i]) and _gt(C[i], s50[i]) else 0 for i in range(len(C))]


def s_dual_momentum(c, C, H, L):
    s200 = sma(C, 200)
    return [1 if i >= 252 and C[i - 21] / C[i - 252] - 1 > 0 and _gt(C[i], s200[i]) else 0 for i in range(len(C))]


def s_adx_trend(c, C, H, L):
    a, p, m = _adx_series(c)
    return [1 if a[i] is not None and a[i] > 25 and p[i] > m[i] else 0 for i in range(len(C))]


def s_triple_ema(c, C, H, L):
    e10, e20, e50 = ema(C, 10), ema(C, 20), ema(C, 50)
    return [1 if _gt(e10[i], e20[i]) and _gt(e20[i], e50[i]) else 0 for i in range(len(C))]


def s_chandelier(c, C, H, L):
    a = atr(c, 22, wilder=True)
    return _hold(len(C), lambda i: _gt(C[i], _highest(H, 22, i)),
                 lambda i, h: a[i] is not None and C[i] < max(H[i - 21:i + 1]) - 3 * a[i])


def s_turtle55(c, C, H, L):
    def leave(i, h):
        lo = _lowest(L, 20, i)
        return lo is not None and C[i] < lo
    return _hold(len(C), lambda i: _gt(C[i], _highest(H, 55, i)), leave)


def s_nr7(c, C, H, L):
    rng = [h - l for h, l in zip(H, L)]
    return _hold(len(C), lambda i: i >= 8 and rng[i - 1] == min(rng[i - 7:i]) and C[i] > H[i - 1],
                 lambda i, h: h >= 5)


def s_inside_bar(c, C, H, L):
    s20 = sma(C, 20)
    return _hold(len(C), lambda i: i >= 2 and H[i - 1] < H[i - 2] and L[i - 1] > L[i - 2] and C[i] > H[i - 1],
                 lambda i, h: h >= 5 or (s20[i] is not None and C[i] < s20[i]))


def s_squeeze(c, C, H, L):
    m, sd, e, a = sma(C, 20), stdev(C, 20), ema(C, 20), atr(c, 20)
    on = [m[i] is not None and e[i] is not None and a[i] is not None and
          m[i] + 2 * sd[i] < e[i] + 1.5 * a[i] and m[i] - 2 * sd[i] > e[i] - 1.5 * a[i] for i in range(len(C))]
    return _hold(len(C), lambda i: i >= 5 and any(on[i - 5:i]) and not on[i] and m[i] is not None and C[i] > m[i] + 2 * sd[i],
                 lambda i, h: m[i] is not None and C[i] < m[i])


def s_zscore(c, C, H, L):
    m, sd, s200 = sma(C, 20), stdev(C, 20), sma(C, 200)
    z = [None if m[i] is None or not sd[i] else (C[i] - m[i]) / sd[i] for i in range(len(C))]
    return _hold(len(C), lambda i: z[i] is not None and z[i] < -2 and _gt(C[i], s200[i]),
                 lambda i, h: z[i] is not None and z[i] > 0)


def s_stochastic(c, C, H, L):
    k = [None] * len(C)
    for i in range(13, len(C)):
        hh, ll = max(H[i - 13:i + 1]), min(L[i - 13:i + 1])
        k[i] = 100 * (C[i] - ll) / (hh - ll) if hh > ll else 50.0
    d = [None if i < 15 or k[i - 2] is None else (k[i] + k[i - 1] + k[i - 2]) / 3 for i in range(len(C))]
    s200 = sma(C, 200)
    return _hold(len(C), lambda i: i >= 16 and d[i - 1] is not None and d[i] is not None and k[i - 1] <= d[i - 1]
                 and k[i] > d[i] and k[i] < 20 and _gt(C[i], s200[i]),
                 lambda i, h: k[i] is not None and k[i] > 80)


def s_ibs(c, C, H, L):
    ibs = [(C[i] - L[i]) / (H[i] - L[i]) if H[i] > L[i] else 0.5 for i in range(len(C))]
    s200 = sma(C, 200)
    return _hold(len(C), lambda i: ibs[i] < 0.2 and _gt(C[i], s200[i]), lambda i, h: ibs[i] > 0.8 or h >= 5)


STRATEGIES = [
    ("ema_cross", "EMA cross", "Trend", "Long while EMA12 > EMA26", s_ema_cross),
    ("macd_trend", "MACD + trend", "Trend", "MACD(12,26) > signal(9) and close > EMA100", s_macd_trend),
    ("supertrend", "Supertrend", "Trend", "ATR(10) x 3 trailing band; long above it", s_supertrend),
    ("ichimoku", "Ichimoku", "Trend", "Close above cloud (displaced 26) and Tenkan(9) > Kijun(26)", s_ichimoku),
    ("heikin_ashi", "Heikin-Ashi", "Trend", "Enter after 2 bullish HA candles; exit on first bearish", s_heikin_ashi),
    ("psar", "Parabolic SAR", "Trend", "SAR(0.02, 0.2); long while SAR below price", s_psar),
    ("golden_cross", "Golden cross", "Trend", "Long while SMA50 > SMA200", s_golden_cross),
    ("donchian", "Donchian / Turtle", "Breakout", "Enter close > prior 20-bar high; exit close < prior 10-bar low", s_donchian),
    ("keltner", "Keltner", "Breakout", "Enter close > EMA20 + 2 ATR(20); exit close < EMA20", s_keltner),
    ("williams", "Williams volatility breakout", "Breakout", "Enter close > open + 0.5 x previous range; exit after 3 bars or close < SMA10", s_williams),
    ("bollinger", "Bollinger reversion", "Mean reversion", "Enter close < SMA20 - 2 sigma; exit close >= SMA20", s_bollinger),
    ("rsi2", "RSI-2 (Connors)", "Mean reversion", "Enter RSI(2) < 10 and close > SMA100; exit RSI(2) > 70 or close > SMA5", s_rsi2),
    ("tsmom", "Time-series momentum", "Momentum", "30-bar ROC > 0 and close > SMA50", s_tsmom),
    ("high52", "52-week-high momentum", "Momentum", "Close within 10% of the prior 252-bar high and above SMA50", s_high52),
    ("dual_momentum", "Absolute 12-1 momentum", "Momentum", "Return from t-252 to t-21 > 0 and close > SMA200", s_dual_momentum),
    ("adx_trend", "ADX trend", "Trend", "ADX(14) > 25 and +DI > -DI", s_adx_trend),
    ("triple_ema", "Triple EMA stack", "Trend", "EMA10 > EMA20 > EMA50", s_triple_ema),
    ("chandelier", "Chandelier trend", "Trend", "Enter close > prior 22-bar high; exit close < 22-bar high - 3 ATR(22)", s_chandelier),
    ("turtle55", "Turtle 55/20", "Breakout", "Enter close > prior 55-bar high; exit close < prior 20-bar low", s_turtle55),
    ("nr7", "NR7 breakout", "Breakout", "Prior bar has the narrowest range of 7 and close > its high; exit after 5 bars", s_nr7),
    ("inside_bar", "Inside-bar breakout", "Breakout", "Prior bar inside its predecessor and close > its high; exit after 5 bars or close < SMA20", s_inside_bar),
    ("squeeze", "Bollinger-Keltner squeeze", "Breakout", "Squeeze (BB inside KC 1.5 ATR) in last 5 bars, then close > upper BB; exit close < SMA20", s_squeeze),
    ("zscore", "Z-score reversion", "Mean reversion", "Enter z(20) < -2 above SMA200; exit z > 0", s_zscore),
    ("stochastic", "Stochastic oversold cross", "Mean reversion", "%K(14) crosses above %D(3) below 20, above SMA200; exit %K > 80", s_stochastic),
    ("ibs", "Internal bar strength", "Mean reversion", "Enter IBS < 0.2 above SMA200; exit IBS > 0.8 or after 5 bars", s_ibs),
]
