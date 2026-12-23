"""Portfolio statistics with QuantConnect LEAN's definitions (Common/Statistics/PortfolioStatistics.cs), for INR
daily equity curves and a NIFTY 50 benchmark. Risk-free rate: config risk.risk_free (default 6.5 %, roughly the
Indian T-bill yield). Probabilistic Sharpe Ratio as in Bailey & Lopez de Prado (2012), as LEAN computes it."""
import math
from statistics import NormalDist
from typing import Dict, List, Optional, Sequence

import numpy as np

DAYS = 252


def _annual(r: np.ndarray) -> float:
    """LEAN 'annual performance': compounded mean daily return."""
    return float((1 + r.mean()) ** DAYS - 1) if len(r) else 0.0


def probabilistic_sharpe(r: np.ndarray, benchmark_sr: float = 0.0) -> Optional[float]:
    if len(r) < 3 or r.std(ddof=1) == 0:
        return None
    sr = r.mean() / r.std(ddof=1)                                  # per-period (not annualised), as LEAN does
    d = r - r.mean()
    skew = float((d ** 3).mean() / r.std() ** 3)
    kurt = float((d ** 4).mean() / r.std() ** 4)                   # Pearson (non-excess) kurtosis
    denom = 1 - skew * sr + (kurt - 1) / 4 * sr ** 2
    if denom <= 0:
        return None
    return NormalDist().cdf((sr - benchmark_sr) * math.sqrt(len(r) - 1) / math.sqrt(denom))


def drawdown_stats(equity: np.ndarray):
    peak = np.maximum.accumulate(equity)
    dd = equity / peak - 1
    trough = int(np.argmin(dd))
    start = int(np.argmax(equity[:trough + 1])) if trough else 0
    after = np.flatnonzero(equity[trough:] >= equity[start])
    recovery = int(after[0]) if len(after) else None              # sessions from the trough back to the old peak
    return float(dd.min()), recovery


def statistics(equity: Sequence[float], benchmark: Sequence[float], trades: Sequence[float] = (),
               fees: float = 0.0, traded_value: float = 0.0, risk_free: float = 0.065) -> Dict[str, Optional[float]]:
    """`equity` and `benchmark` are aligned daily closing values; `trades` are closed-trade returns."""
    eq, bm = np.asarray(equity, float), np.asarray(benchmark, float)
    r, b = np.diff(eq) / eq[:-1], np.diff(bm) / bm[:-1]
    years = len(r) / DAYS
    annual_r, annual_b = _annual(r), _annual(b)
    std = float(r.std(ddof=1) * math.sqrt(DAYS)) if len(r) > 1 else None
    downside = r[r < 0]
    down_std = float(downside.std(ddof=1) * math.sqrt(DAYS)) if len(downside) > 1 else None
    beta = float(np.cov(r, b)[0, 1] / b.var(ddof=1)) if len(r) > 2 and b.var() > 0 else None
    te = float((r - b).std(ddof=1) * math.sqrt(DAYS)) if len(r) > 2 else None
    mdd, recovery = drawdown_stats(eq)
    wins = [t for t in trades if t > 0]
    losses = [t for t in trades if t <= 0]
    avg_win = float(np.mean(wins)) if wins else 0.0
    avg_loss = float(np.mean(losses)) if losses else 0.0
    win_rate = len(wins) / len(trades) if trades else None
    pl_ratio = avg_win / abs(avg_loss) if avg_loss else None
    return {
        "total_return": float(eq[-1] / eq[0] - 1),
        "cagr": float((eq[-1] / eq[0]) ** (1 / years) - 1) if years > 0 and eq[-1] > 0 else None,
        "annual_return": annual_r,
        "annual_std": std,
        "annual_variance": std ** 2 if std is not None else None,
        "sharpe": (annual_r - risk_free) / std if std else None,
        "sortino": (annual_r - risk_free) / down_std if down_std else None,
        "probabilistic_sharpe": probabilistic_sharpe(r),
        "max_drawdown": mdd,
        "drawdown_recovery_days": recovery,
        "beta": beta,
        "alpha": annual_r - (risk_free + beta * (annual_b - risk_free)) if beta is not None else None,
        "treynor": (annual_r - risk_free) / beta if beta else None,
        "tracking_error": te,
        "information_ratio": (annual_r - annual_b) / te if te else None,
        "benchmark_return": float(bm[-1] / bm[0] - 1),
        "trades": len(trades),
        "win_rate": win_rate,
        "loss_rate": 1 - win_rate if win_rate is not None else None,
        "average_win": avg_win,
        "average_loss": avg_loss,
        "profit_loss_ratio": pl_ratio,
        # LEAN: expectancy = win rate x (profit/loss ratio) - loss rate
        "expectancy": win_rate * pl_ratio - (1 - win_rate) if win_rate is not None and pl_ratio is not None else None,
        "total_fees": fees,
        "turnover": traded_value / float(eq.mean()) / max(years, 1e-9) if len(eq) else None,   # annual, x NAV
    }
