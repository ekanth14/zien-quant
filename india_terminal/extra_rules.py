"""Additional candidates from the reference Strategy Lab. See REFERENCE_LICENSE.txt."""
from __future__ import annotations
import math
import warnings
from typing import Callable, List

def sma(x, n):
    out, s = [None] * len(x), 0.0
    for i, v in enumerate(x):
        s += v
        if i >= n:
            s -= x[i - n]
        if i >= n - 1:
            out[i] = s / n
    return out


def ema(x, n):
    k, out = 2 / (n + 1), []
    for i, v in enumerate(x):
        out.append(v if i == 0 else k * v + (1 - k) * out[-1])
    return out


def stdev(x, n):
    out = [None] * len(x)
    for i in range(n - 1, len(x)):
        w = x[i - n + 1:i + 1]
        m = sum(w) / n
        out[i] = math.sqrt(sum((v - m) ** 2 for v in w) / n)
    return out


def atr(c: Candles, n):
    tr = [c[0]["high"] - c[0]["low"]] + [max(c[i]["high"] - c[i]["low"], abs(c[i]["high"] - c[i - 1]["close"]),
                                              abs(c[i]["low"] - c[i - 1]["close"])) for i in range(1, len(c))]
    out, a = [None] * len(c), None
    for i, v in enumerate(tr):  # Wilder smoothing
        if i == n - 1:
            a = sum(tr[:n]) / n
        elif i >= n:
            a = (a * (n - 1) + v) / n
        out[i] = a
    return out


def _hold(enter: Callable[[int], bool], exit_: Callable[[int], bool], n: int, start: int) -> List[int]:
    pos, cur = [0] * n, 0
    for i in range(start, n):
        if cur == 0 and enter(i):
            cur = 1
        elif cur == 1 and exit_(i):
            cur = 0
        pos[i] = cur
    return pos


def s_vol_tsmom(c, look=30, vol_n=30, enter_z=1.0):
    """Time-series momentum scaled by volatility: the lookback return in units of its own noise."""
    cl = [b["close"] for b in c]
    lr = [0.0] + [math.log(cl[i] / cl[i - 1]) for i in range(1, len(cl))]
    sd = stdev(lr, vol_n)

    def z(i):
        return math.log(cl[i] / cl[i - look]) / (sd[i] * math.sqrt(look)) if sd[i] else 0.0
    return _hold(lambda i: z(i) > enter_z, lambda i: z(i) < 0, len(c), max(look, vol_n) + 1)


def s_keltner_squeeze(c):
    cl = [b["close"] for b in c]
    m, sd, e, a = sma(cl, 20), stdev(cl, 20), ema(cl, 20), atr(c, 20)

    def squeeze(i):
        return m[i] + 2 * sd[i] < e[i] + 1.5 * a[i] and m[i] - 2 * sd[i] > e[i] - 1.5 * a[i]
    return _hold(lambda i: squeeze(i - 1) and not squeeze(i) and cl[i] > m[i] and cl[i] > cl[i - 1],
                 lambda i: cl[i] < e[i], len(c), 21)


def s_vwap_revert(c, n=20, k=2.0):
    cl = [b["close"] for b in c]
    pv = [(b["high"] + b["low"] + b["close"]) / 3 * b["volume"] for b in c]
    vol = [b["volume"] for b in c]
    vw = [None] * len(c)
    for i in range(n - 1, len(c)):
        v = sum(vol[i - n + 1:i + 1])
        vw[i] = sum(pv[i - n + 1:i + 1]) / v if v > 0 else cl[i]
    dev = [cl[i] - vw[i] if vw[i] is not None else 0.0 for i in range(len(c))]
    sd = stdev(dev, n)
    return _hold(lambda i: bool(sd[i]) and dev[i] < -k * sd[i], lambda i: cl[i] >= vw[i], len(c), 2 * n)


def _ta(c, name, **kw):
    """One pandas-ta-classic indicator (from the catalog) as row tuples; NaN becomes None."""
    from .indicator_catalog import candles_frame
    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        out = getattr(candles_frame(c).ta, name)(**kw)
    if not hasattr(out, "columns"):
        out = out.to_frame()
    return [tuple(None if v != v else float(v) for v in row) for row in out.itertuples(index=False)]


def _ok(*vals):
    return all(v is not None for v in vals)


def s_aroon(c):
    x = _ta(c, "aroon", length=14)  # down, up, oscillator
    return [1 if _ok(*x[i]) and x[i][1] > 70 and x[i][1] > x[i][0] else 0 for i in range(len(c))]


def s_stochrsi(c):
    x = _ta(c, "stochrsi")  # %K, %D
    return _hold(lambda i: _ok(*x[i], *x[i - 1]) and x[i - 1][0] <= x[i - 1][1] and x[i][0] > x[i][1] and x[i][0] < 20,
                 lambda i: _ok(x[i][0]) and x[i][0] > 80, len(c), 1)


def s_cci_revert(c):
    x = [r[0] for r in _ta(c, "cci", length=14)]
    return _hold(lambda i: _ok(x[i], x[i - 1]) and x[i - 1] < -100 <= x[i], lambda i: _ok(x[i]) and x[i] > 0, len(c), 1)


def s_mfi_revert(c):
    x = [r[0] for r in _ta(c, "mfi", length=14)]
    return _hold(lambda i: _ok(x[i]) and x[i] < 20, lambda i: _ok(x[i]) and x[i] > 50, len(c), 1)


def _above_rising(c, ma):
    cl = [b["close"] for b in c]
    return [1 if i > 0 and _ok(ma[i], ma[i - 1]) and cl[i] > ma[i] > ma[i - 1] else 0 for i in range(len(c))]


def s_hma_trend(c):
    return _above_rising(c, [r[0] for r in _ta(c, "hma", length=55)])


def s_kama_trend(c):
    return _above_rising(c, [r[0] for r in _ta(c, "kama", length=10, fast=2, slow=30)])


def s_vortex(c):
    x = _ta(c, "vortex", length=14)  # VI+, VI-
    return [1 if _ok(*x[i]) and x[i][0] > x[i][1] else 0 for i in range(len(c))]
