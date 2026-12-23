"""ctypes bridge to native/quant_kernels.cpp with pure-Python fallbacks.

Three layers per kernel:
* native  - the C++ library when it is built and the OS allows loading it;
* fallback - fast standard-library Python used when native is unavailable
  (statistically equivalent; random kernels use ``random.Random``);
* ref_*   - exact pure-Python mirrors of the C++ code, including its splitmix64
  generator. Slow; used by tests to prove the native results are identical.

Set ZIEN_NATIVE=0 to force the fallback.
"""
from __future__ import annotations

import ctypes
import math
import operator
import os
import random
import sys
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import numpy as np

ROOT = Path(__file__).resolve().parents[1]
_NAMES = {"win32": "zien_quant.dll", "darwin": "libzien_quant.dylib"}
LIB_PATH = ROOT / "native" / "build" / _NAMES.get(sys.platform, "libzien_quant.so")
EXPECTED_VERSION = 4
MASK = (1 << 64) - 1

_lib = None
_status = "not loaded"


def _load():
    global _lib, _status
    if os.environ.get("ZIEN_NATIVE", "1") == "0":
        _status = "disabled by ZIEN_NATIVE=0"
        return None
    if not LIB_PATH.exists():
        _status = "not built (python scripts/build_native.py)"
        return None
    try:
        lib = ctypes.CDLL(str(LIB_PATH))
        if lib.zq_version() != EXPECTED_VERSION:
            _status = "stale build (rebuild native kernels)"
            return None
        D, I, U = ctypes.c_double, ctypes.c_int, ctypes.c_uint64
        P = ctypes.POINTER(ctypes.c_double)
        lib.zq_perm_edge.argtypes = [P, P, I, I, U, D]
        lib.zq_perm_edge.restype = I
        lib.zq_random_timing.argtypes = [P, I, I, I, U, D]
        lib.zq_random_timing.restype = I
        lib.zq_bootstrap.argtypes = [P, I, I, I, U, P, P]
        lib.zq_bootstrap.restype = None
        lib.zq_trade_shuffle_mdd.argtypes = [P, I, I, U, P]
        lib.zq_trade_shuffle_mdd.restype = None
        lib.zq_nav_paths.argtypes = [P, I, I, I, D, D, D, D, D, I, P, P, P]
        lib.zq_nav_paths.restype = None
        lib.zq_hurst_rs.argtypes = [P, I]
        lib.zq_hurst_rs.restype = D
        lib.zq_garch11_nll.argtypes = [P, I, D, D, D]
        lib.zq_garch11_nll.restype = D
        _lib, _status = lib, "native C++"
    except OSError as exc:  # e.g. Windows Application Control blocks unsigned DLLs
        _status = f"blocked or unloadable ({exc.__class__.__name__})"
    return _lib


_load()


def backend() -> str:
    return "native" if _lib else "python"


def status() -> str:
    return _status


def _arr(values: Sequence[float]):
    return (ctypes.c_double * len(values))(*values)


# ---------------------------------------------------------------- reference RNG
class SplitMix64:
    def __init__(self, seed: int):
        self.s = seed & MASK

    def next(self) -> int:
        self.s = (self.s + 0x9E3779B97F4A7C15) & MASK
        z = self.s
        z = ((z ^ (z >> 30)) * 0xBF58476D1CE4E5B9) & MASK
        z = ((z ^ (z >> 27)) * 0x94D049BB133111EB) & MASK
        return z ^ (z >> 31)

    def below(self, bound: int) -> int:
        return self.next() % bound


# ---------------------------------------------------------------- kernels
def perm_edge(votes: Sequence[float], fwd: Sequence[float], trials: int, seed: int, real_sum: float) -> int:
    """Number of vote shuffles whose summed vote*return is >= real_sum."""
    if _lib:
        return _lib.zq_perm_edge(_arr(votes), _arr(fwd), len(votes), trials, seed, real_sum)
    rng, pool, mul, beat = random.Random(seed), list(votes), operator.mul, 0
    for _ in range(trials):
        rng.shuffle(pool)
        beat += sum(map(mul, pool, fwd)) >= real_sum - 1e-12
    return beat


def ref_perm_edge(votes, fwd, trials, seed, real_sum) -> int:
    rng, pool, beat = SplitMix64(seed), list(votes), 0
    for _ in range(trials):
        for i in range(len(pool) - 1, 0, -1):
            j = rng.below(i + 1)
            pool[i], pool[j] = pool[j], pool[i]
        beat += sum(p * f for p, f in zip(pool, fwd)) >= real_sum - 1e-12
    return beat


def random_timing(lr: Sequence[float], k: int, trials: int, seed: int, real_sum: float) -> int:
    """Number of random k-bar exposures whose summed return is >= real_sum."""
    if _lib:
        return _lib.zq_random_timing(_arr(lr), len(lr), k, trials, seed, real_sum)
    rng, beat = random.Random(seed), 0
    for _ in range(trials):
        beat += sum(rng.sample(lr, k)) >= real_sum - 1e-12
    return beat


def ref_random_timing(lr, k, trials, seed, real_sum) -> int:
    rng, pool, n, beat = SplitMix64(seed), list(lr), len(lr), 0
    for _ in range(trials):
        s = 0.0
        for i in range(k):
            j = i + rng.below(n - i)
            pool[i], pool[j] = pool[j], pool[i]
            s += pool[i]
        beat += s >= real_sum - 1e-12
    return beat


def _path_stats(steps) -> Tuple[float, float]:
    eq = peak = 1.0
    mdd = 0.0
    for r in steps:
        eq *= 1 + r
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
    return eq - 1, mdd


def bootstrap(r: Sequence[float], horizon: int, paths: int, seed: int) -> Tuple[List[float], List[float]]:
    """IID bootstrap of returns: final return and max drawdown of each path."""
    if _lib:
        out_r, out_d = (ctypes.c_double * paths)(), (ctypes.c_double * paths)()
        _lib.zq_bootstrap(_arr(r), len(r), horizon, paths, seed, out_r, out_d)
        return list(out_r), list(out_d)
    rng, rets, dds = random.Random(seed), [], []
    for _ in range(paths):
        a, b = _path_stats(rng.choices(r, k=horizon))
        rets.append(a)
        dds.append(b)
    return rets, dds


def ref_bootstrap(r, horizon, paths, seed):
    rng, rets, dds = SplitMix64(seed), [], []
    for _ in range(paths):
        a, b = _path_stats([r[rng.below(len(r))] for _ in range(horizon)])
        rets.append(a)
        dds.append(b)
    return rets, dds


def trade_shuffle_mdd(trades: Sequence[float], paths: int, seed: int) -> List[float]:
    if not trades:
        return []
    if _lib:
        out = (ctypes.c_double * paths)()
        _lib.zq_trade_shuffle_mdd(_arr(trades), len(trades), paths, seed, out)
        return list(out)
    rng, pool, out = random.Random(seed), list(trades), []
    for _ in range(paths):
        rng.shuffle(pool)
        out.append(_path_stats(pool)[1])
    return out


def ref_trade_shuffle_mdd(trades, paths, seed):
    rng, pool, out = SplitMix64(seed), list(trades), []
    for _ in range(paths):
        for i in range(len(pool) - 1, 0, -1):
            j = rng.below(i + 1)
            pool[i], pool[j] = pool[j], pool[i]
        out.append(_path_stats(pool)[1])
    return out


def nav_paths(daily: np.ndarray, managed: bool, rf: float, start: float, end: float, floor: float, crisis: float,
              every: int) -> Tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Portfolio paths from daily returns (days x paths): final value and worst drawdown of each path, and the 5th, 50th
    and 95th percentile value on day 0 and every `every`-th day. A managed portfolio cuts exposure as it draws down."""
    if not _lib:
        return ref_nav_paths(daily, managed, rf, start, end, floor, crisis, every)
    daily = np.ascontiguousarray(daily, dtype=float)
    days, paths = daily.shape
    out = np.empty(paths), np.empty(paths), np.empty((days // every + 1, 3))
    ptr = lambda a: a.ctypes.data_as(ctypes.POINTER(ctypes.c_double))
    _lib.zq_nav_paths(ptr(daily), days, paths, managed, rf, start, end, floor, crisis, every, *map(ptr, out))
    return out


def ref_nav_paths(daily, managed, rf, start, end, floor, crisis, every):
    days, paths = daily.shape
    nav, peak, worst, fan = np.ones(paths), np.ones(paths), np.zeros(paths), [np.ones(3)]
    for d in range(1, days + 1):
        ret = daily[d - 1]
        if managed:
            dd = nav / peak - 1
            expo = np.where(dd > start, 1.0, np.where(dd >= end, 1.0 - (1.0 - floor) * (dd - start) / (end - start), crisis))
            ret = expo * ret + (1 - expo) * rf
        nav = nav * (1 + ret)
        peak = np.maximum(peak, nav)
        worst = np.minimum(worst, nav / peak - 1)
        if d % every == 0:
            fan.append(np.percentile(nav, [5, 50, 95]))
    return nav, worst, np.array(fan)


def hurst_rs(x: Sequence[float]) -> Optional[float]:
    v = _lib.zq_hurst_rs(_arr(x), len(x)) if _lib else ref_hurst_rs(x)
    return None if v is None or math.isnan(v) else v


def ref_hurst_rs(x) -> float:
    n = len(x)
    if n < 32:
        return math.nan
    lx, ly, w = [], [], 8
    while w <= n // 2:
        rs_sum, count = 0.0, 0
        for start in range(0, n - w + 1, w):
            seg = x[start:start + w]
            mean = sum(seg) / w
            cum = lo = hi = ss = 0.0
            for v in seg:
                d = v - mean
                cum += d
                lo, hi = min(lo, cum), max(hi, cum)
                ss += d * d
            sd = math.sqrt(ss / w)
            if sd > 0:
                rs_sum += (hi - lo) / sd
                count += 1
        if count:
            lx.append(math.log(w))
            ly.append(math.log(rs_sum / count))
        w *= 2
    if len(lx) < 2:
        return math.nan
    mx, my = sum(lx) / len(lx), sum(ly) / len(ly)
    sxx = sum((a - mx) ** 2 for a in lx)
    return sum((a - mx) * (b - my) for a, b in zip(lx, ly)) / sxx if sxx else math.nan


def garch11_nll(r: Sequence[float], omega: float, alpha: float, beta: float, _buf=None) -> float:
    if _lib:
        return _lib.zq_garch11_nll(_buf if _buf is not None else _arr(r), len(r), omega, alpha, beta)
    return ref_garch11_nll(r, omega, alpha, beta)


def ref_garch11_nll(r, omega, alpha, beta) -> float:
    n = len(r)
    if n < 2 or omega <= 0 or alpha < 0 or beta < 0 or alpha + beta >= 1:
        return math.inf
    mean = sum(r) / n
    h = sum((x - mean) ** 2 for x in r) / n
    nll, c = 0.0, math.log(2 * math.pi)
    for x in r:
        e = x - mean
        nll += 0.5 * (c + math.log(h) + e * e / h)
        h = omega + alpha * e * e + beta * h
    return nll


def buffer(values: Sequence[float]):
    """Pre-marshalled array for repeated native calls (e.g. inside an optimiser)."""
    return _arr(values) if _lib else None
