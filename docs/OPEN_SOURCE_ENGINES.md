# Open-source engines in the ZILLERS Lab

The five frameworks from the *Algorithmic Trading & Backtesting Repositories Setup Guide* are integrated as the
**OPEN-SOURCE ENGINES** panel on the Lab page (http://127.0.0.1:8900/lab). Everything is paper research on the
archived NSE bars; no engine talks to a broker.

| Engine | Repository | What it does in ZILLERS |
|---|---|---|
| VectorBT | github.com/polakowo/vectorbt | Tests all 55 fast/slow EMA-crossover pairs at once; picks the best on the first 70 % of bars and scores it on the last 30 % |
| NautilusTrader | github.com/nautechsystems/nautilus_trader | Event-driven backtest: NSE equity, INR cash account, 0.05 tick, long-only EMA cross on Nautilus' own indicators and fills |
| TensorTrade + Stable-Baselines3 | github.com/tensortrade-org/tensortrade | Trains a PPO agent (buy/sell/hold) on the first 70 %, trades the unseen last 30 % against buy-and-hold |
| HftBacktest | github.com/nkaz001/hftbacktest | Avellaneda-Stoikov market maker with queue-position and latency simulation, on Level-2 tick files |
| KalshiMarketMaker | github.com/rodlaf/KalshiMarketMaker | Not installed: it trades Kalshi, a US prediction-market exchange. Its Avellaneda-Stoikov quoting model runs inside the HftBacktest engine above |

Common rules: decisions on a closed bar, fills on the next bar; the NSE delivery (CNC) charge rate for a ₹1 lakh
round trip at the latest price is charged on both sides (`engines_bridge.fee_per_side`).

## Why three separate environments

The libraries cannot share one Python environment: vectorbt needs numpy ≥ 2.4.6, hftbacktest pins numpy < 2.3, and
TensorTrade pins numpy 1.26 and pandas 2.3 plus TensorFlow. ZILLERS' own `work/india-venv` (numpy 2.5, pandas 3.1)
is left untouched. Each engine runs as a separate process from `india_terminal/engines/*_worker.py`, gets a
`job.json` (bars + parameters + charge rate) and writes `result.json`. Broker and Telegram keys are removed from the
worker's environment. Runs are kept in `work/engine-runs/`.

| Environment | Packages |
|---|---|
| `work/frameworks-venv` | vectorbt, nautilus_trader |
| `work/hft-venv` | hftbacktest |
| `work/rl-venv` | tensortrade (GitHub), stable-baselines3, gymnasium, torch (CPU) |

Rebuild (Windows; use `bin/python` on macOS/Linux):

```powershell
python -m venv work\frameworks-venv; work\frameworks-venv\Scripts\python -m pip install vectorbt nautilus_trader
python -m venv work\hft-venv;        work\hft-venv\Scripts\python -m pip install hftbacktest
python -m venv work\rl-venv;         work\rl-venv\Scripts\python -m pip install torch --index-url https://download.pytorch.org/whl/cpu
work\rl-venv\Scripts\python -m pip install "git+https://github.com/tensortrade-org/tensortrade.git" stable-baselines3 gymnasium
```

The packages' compiled parts (numba/LLVM, Nautilus' Rust core, PyTorch) load under Windows Smart App Control on
this machine; no WSL is needed.

## HftBacktest tick data

ZILLERS archives bars only, so the HftBacktest engine reports **NEEDS_TICK_DATA** until real Level-2 files exist.
Put files in `work/hft-data/<SYMBOL>/*.npz`, each holding an array named `data` with dtype
`hftbacktest.event_dtype` (`ev, exch_ts, local_ts, px, qty, order_id, ival, fval`): every depth update and trade with
exchange and local nanosecond timestamps. Model parameters on the Lab page: risk aversion γ, order-arrival intensity κ
(per rupee; about 100 suits a ₹0.05-tick book), maximum inventory and order latency. `hft_worker.py --selftest`
checks the engine on a small built-in fixture; that output is never shown as a result.

## Tests

```bash
python -m unittest india_terminal.test_engines
```

Set `ZILLERS_SLOW_TESTS=1` to include the VectorBT grid run (numba compiles on first use).
