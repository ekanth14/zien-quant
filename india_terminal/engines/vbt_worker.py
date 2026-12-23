"""VectorBT (github.com/polakowo/vectorbt): vectorised parameter-grid backtest of an EMA crossover on NSE bars.

Every fast/slow window pair is tested at once. Decisions use the close of bar t and fill at the open of bar t+1 with
the NSE delivery charge rate on both sides. The grid is chosen on the first 70 % of bars (in-sample) and the winner
is then scored on the last 30 % (out-of-sample), so the page shows how much of the best result was luck.
Run with work/frameworks-venv.
"""
import numpy as np

import engine_io

WINDOWS = [5, 10, 15, 20, 30, 40, 50, 75, 100, 150, 200]


def run(job):
    import vectorbt as vbt

    df = engine_io.frame(job)
    close, open_ = df["close"], df["open"]
    fee = float(job["fee_per_side"])
    split = int(len(df) * 0.7)
    fast, slow = vbt.MA.run_combs(close, window=WINDOWS, r=2, short_names=["fast", "slow"], ewm=True)
    entries = fast.ma_crossed_above(slow)
    exits = fast.ma_crossed_below(slow)
    # Decide at the close of t, fill at the open of t+1 (no lookahead).
    entries, exits = entries.vbt.fshift(1).fillna(False).astype(bool), exits.vbt.fshift(1).fillna(False).astype(bool)

    def portfolio(sl):
        return vbt.Portfolio.from_signals(close.iloc[sl], entries.iloc[sl], exits.iloc[sl], price=open_.iloc[sl],
                                          fees=fee, init_cash=100000.0, freq="1D", direction="longonly")

    full, ins, oos = portfolio(slice(None)), portfolio(slice(0, split)), portfolio(slice(split, None))
    cols = full.wrapper.columns
    pairs = list(zip((int(x) for x in cols.get_level_values("fast_window")),
                     (int(x) for x in cols.get_level_values("slow_window"))))
    tot, sh, dd, nt = (full.total_return().values, full.sharpe_ratio().values, full.max_drawdown().values,
                       full.trades.count().values)
    is_sh, oos_sh, oos_ret = ins.sharpe_ratio().values, oos.sharpe_ratio().values, oos.total_return().values
    best = int(np.nanargmax(np.where(np.isfinite(is_sh), is_sh, -np.inf)))
    ok = np.isfinite(is_sh) & np.isfinite(oos_sh)
    rank_corr = None
    if ok.sum() > 3:
        a, b = is_sh[ok].argsort().argsort(), oos_sh[ok].argsort().argsort()
        rank_corr = float(np.corrcoef(a, b)[0, 1])
    bh = float(close.iloc[-1] / open_.iloc[1] - 1)
    bh_oos = float(close.iloc[-1] / open_.iloc[split] - 1)
    grid = [{"fast": f, "slow": s, "total_return": tot[i], "sharpe": sh[i], "max_dd": -abs(dd[i]), "trades": nt[i],
             "is_sharpe": is_sh[i], "oos_sharpe": oos_sh[i], "oos_return": oos_ret[i]} for i, (f, s) in enumerate(pairs)]
    return {
        "engine": "VectorBT", "version": vbt.__version__, "strategy": "EMA crossover grid (long-only)",
        "symbol": job["symbol"], "bars": len(df), "split_index": split,
        "from": int(df.index[0].timestamp()), "split_at": int(df.index[split].timestamp()), "to": int(df.index[-1].timestamp()),
        "windows": WINDOWS, "combinations": len(pairs), "fee_per_side": fee,
        "grid": grid,
        "best_in_sample": grid[best],
        "buy_hold": bh, "buy_hold_oos": bh_oos,
        "is_oos_rank_correlation": rank_corr,
        "beats_buy_hold_count": int(np.sum(tot > bh)),
    }


if __name__ == "__main__":
    engine_io.main(run)
