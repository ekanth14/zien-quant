"""HftBacktest (github.com/nkaz001/hftbacktest) running the Avellaneda-Stoikov market maker (the model used by
github.com/rodlaf/KalshiMarketMaker) on Level-2 order-book ticks.

HftBacktest replays full depth and trade events with feed and order latency and models where our passive orders sit
in the queue, so fills are realistic for a market maker. The quoting model:
    reservation price  r = mid - q * gamma * sigma^2 * tau
    total spread       delta = gamma * sigma^2 * tau + (2 / gamma) * ln(1 + gamma / kappa)
    quotes             bid = r - delta / 2, ask = r + delta / 2   (post-only, rounded to the tick, never crossing)
    inventory          no new bids at +max_position, no new asks at -max_position
sigma is estimated online from mid-price changes. Requires real tick data in hftbacktest's .npz event format under
work/hft-data/<SYMBOL>/; ZILLERS' archive holds bars only, so without those files the worker reports what is missing
instead of inventing ticks. `--selftest` runs the engine on a small fixture to confirm the install (never shown as a
result). Run with work/hft-venv.
"""
import math
import sys

import numpy as np

import engine_io


def strategy(gamma, kappa, tau, order_qty, max_position, step_ns):
    from numba import njit
    from hftbacktest import BUY, GTX, LIMIT, SELL  # noqa: F401

    @njit
    def run(hbt, out):
        tick = hbt.depth(0).tick_size
        var, last_mid, n, oid = 0.0, np.nan, 0, 1
        peak, mdd, quotes = 0.0, 0.0, 0
        while hbt.elapse(step_ns) == 0:
            hbt.clear_inactive_orders(0)
            depth = hbt.depth(0)
            bb, ba = depth.best_bid, depth.best_ask
            if not (np.isfinite(bb) and np.isfinite(ba)) or ba <= bb:
                continue
            mid = (bb + ba) / 2.0
            if np.isfinite(last_mid):
                d = mid - last_mid
                var = d * d if n == 0 else 0.97 * var + 0.03 * d * d
                n += 1
            last_mid = mid
            if n < 20:
                continue
            q = hbt.position(0)
            r = mid - q * gamma * var * tau
            delta = gamma * var * tau + (2.0 / gamma) * math.log(1.0 + gamma / kappa)
            bid = min(np.floor((r - delta / 2.0) / tick) * tick, bb)
            ask = max(np.ceil((r + delta / 2.0) / tick) * tick, ba)
            orders = hbt.orders(0)
            values = orders.values()
            while values.has_next():
                o = values.get()
                if o.cancellable:
                    hbt.cancel(0, o.order_id, False)
            if q < max_position:
                hbt.submit_buy_order(0, oid, bid, order_qty, GTX, LIMIT, False)
                oid += 1
            if q > -max_position:
                hbt.submit_sell_order(0, oid, ask, order_qty, GTX, LIMIT, False)
                oid += 1
            quotes += 1
            sv = hbt.state_values(0)
            equity = sv.balance + sv.position * mid - sv.fee
            peak = max(peak, equity)
            mdd = min(mdd, equity - peak)
        sv = hbt.state_values(0)
        out[0] = sv.balance + sv.position * last_mid - sv.fee
        out[1] = sv.position
        out[2] = sv.fee
        out[3] = sv.num_trades
        out[4] = sv.trading_value
        out[5] = mdd
        out[6] = quotes
        out[7] = math.sqrt(var) if n else np.nan
        return True

    return run


def backtest(data, tick_size, fee_rate, params):
    from hftbacktest import BacktestAsset, HashMapMarketDepthBacktest
    latency_ns = int(params.get("latency_ms", 5) * 1_000_000)
    asset = (BacktestAsset().data(data).linear_asset(1.0).constant_order_latency(latency_ns, latency_ns)
             .risk_adverse_queue_model().no_partial_fill_exchange()
             .trading_value_fee_model(fee_rate, fee_rate).tick_size(tick_size).lot_size(1.0))
    hbt = HashMapMarketDepthBacktest([asset])
    out = np.zeros(8)
    run = strategy(float(params.get("gamma", 0.1)), float(params.get("kappa", 100.0)), float(params.get("tau", 50.0)),
                   float(params.get("order_qty", 1)), float(params.get("max_position", 10)),
                   int(params.get("step_ms", 100) * 1_000_000))
    run(hbt, out)
    hbt.close()
    keys = ("pnl_inr", "final_position", "fees_inr", "fills", "traded_value_inr", "max_drawdown_inr", "quote_updates",
            "sigma_per_step")
    return dict(zip(keys, (float(x) for x in out)))


def run(job):
    files = job.get("tick_files") or []
    if not files:
        return {"engine": "HftBacktest", "status": "NEEDS_TICK_DATA", "symbol": job["symbol"],
                "message": ("HftBacktest needs Level-2 order-book ticks (every depth update and trade, with exchange and "
                            "local timestamps). ZILLERS archives bars only, so nothing was simulated. Put hftbacktest "
                            f".npz event files in work/hft-data/{job['symbol']}/ and run again."),
                "data_format": "numpy structured array, dtype hftbacktest.event_dtype: ev, exch_ts, local_ts, px, qty, order_id, ival, fval"}
    data = [np.load(f)["data"] for f in files]
    stats = backtest(data, float(job.get("tick_size", 0.05)), float(job["fee_per_side"]), job.get("params", {}))
    return {"engine": "HftBacktest", "status": "OK", "symbol": job["symbol"], "files": [f.split("/")[-1].split("\\")[-1] for f in files],
            "model": "Avellaneda-Stoikov market maker", "params": job.get("params", {}), **stats}


def fixture(n=4000, seed=7):
    """Small deterministic order book for --selftest only (checks the engine runs; never presented as data)."""
    from hftbacktest import BUY_EVENT, DEPTH_EVENT, EXCH_EVENT, LOCAL_EVENT, SELL_EVENT, TRADE_EVENT, event_dtype
    rng = np.random.default_rng(seed)
    rows, mid, t, old = [], 1000.0, 1_000_000_000, None
    depth = DEPTH_EVENT | EXCH_EVENT | LOCAL_EVENT
    for _ in range(n):
        t += 50_000_000
        mid = round(mid + rng.choice([-0.05, 0.0, 0.05]), 2)
        bid, ask = round(mid - 0.05, 2), round(mid + 0.05, 2)
        if old and old != (bid, ask):          # clear the previous best levels so the book never crosses
            rows.append((depth | BUY_EVENT, t, t + 1_000_000, old[0], 0.0, 0, 0, 0.0))
            rows.append((depth | SELL_EVENT, t, t + 1_000_000, old[1], 0.0, 0, 0, 0.0))
        rows.append((depth | BUY_EVENT, t, t + 1_000_000, bid, 20.0, 0, 0, 0.0))
        rows.append((depth | SELL_EVENT, t, t + 1_000_000, ask, 20.0, 0, 0, 0.0))
        old = (bid, ask)
        side = BUY_EVENT if rng.random() < 0.5 else SELL_EVENT
        size = 60.0 if rng.random() < 0.2 else float(rng.integers(1, 5))   # some trades clear the whole queue
        rows.append((TRADE_EVENT | EXCH_EVENT | LOCAL_EVENT | side, t + 10, t + 1_000_010, ask if side == BUY_EVENT else bid,
                     size, 0, 0, 0.0))
    return np.array(rows, dtype=event_dtype)


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--selftest":
        print(backtest([fixture()], 0.05, 0.0003, {"step_ms": 100}))
    else:
        engine_io.main(run)
