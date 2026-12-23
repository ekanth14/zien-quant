# ZILLERS India and QuantConnect LEAN

[QuantConnect LEAN](https://github.com/QuantConnect/Lean) is the open-source (Apache-2.0) engine behind QuantConnect.
ZILLERS uses it in two ways, both for paper research only.

## 1. LEAN cross-check (Lab page)

ZILLERS picks the entries; LEAN executes them independently:

- The ZILLERS Lab decides when to buy. That covers one strategy on one stock, daily bars, CNC, ₹1 lakh per trade,
  plus each trade's ATR stop, target and 5-session limit.
- LEAN executes exactly those entries on the same NSE bars, using its own order handling:
  - market-on-open entries;
  - stop-market and limit exits;
  - its own portfolio accounting.
  - The source is in `india_terminal/lean/ZillersLean/ZillersSignalAlgorithm.cs`.
- Both engines use the NSE delivery charge schedule from `config/india.json`. LEAN's built-in Zerodha fee model uses
  intraday rates (STT 0.025 % on sells only), so it's reported separately.
- The two trade lists are compared on trades, return, charges, same exit day and the per-trade gap.

The first real comparison was RELIANCE with Williams volatility breakout, from June 2021 to November 2026:

| | ZILLERS Lab | LEAN |
|---|---|---|
| Trades | 127 | 127 (all matched) |
| Same exit day | — | 97.6 % |
| Charges | ₹35,837 | ₹35,950 |
| Mean gap per trade | — | +0.11 % |

Expected differences:

- **Slippage.** ZILLERS charges volume-based slippage on every fill; LEAN fills at the exact open or stop price.
- **Calendar.** LEAN's NSE calendar skips special Saturday sessions, such as Budget Day on 1 Feb 2025 and 2 Mar 2024.

### Why WSL

Windows Smart App Control (on, on this PC) blocks unsigned DLLs built locally, and LEAN's engine is such a build. So
LEAN runs inside WSL Ubuntu, where that policy doesn't apply. No Windows security setting was changed.

### Setup (already done on this PC)

1. Clone LEAN into `work/lean` (git-ignored):
   ```bash
   git clone --depth 1 https://github.com/QuantConnect/Lean.git work/lean
   ```
2. Install the .NET 10 SDK into WSL. It installs into `~/.dotnet` with no sudo:
   ```bash
   curl -fsSL https://dot.net/v1/dotnet-install.sh | bash -s -- --channel 10.0 --install-dir ~/.dotnet
   ```
3. Copy LEAN to `~/lean` in WSL, then build it:
   ```bash
   dotnet build Launcher/QuantConnect.Lean.Launcher.csproj -c Release
   ```
4. `india_terminal/lean/run_lean.sh` builds the ZILLERS algorithm on first use and runs each job. Jobs and results go
   in `work/lean-run/`.

## 2. Algorithm Framework (Lab page)

`india_terminal/framework.py` ports LEAN's framework design to NSE stocks natively, in Python. No LEAN install is
needed. It keeps LEAN's five swappable models and their names:

| Step | Models |
|---|---|
| Universe | Top 10/20/40 of the ZILLERS potential ranking, or your own list |
| Alpha | EMA cross 12/26 · RSI 14 (30/70) · historical returns 63d · MACD 12/26/9 · NIFTY residual momentum |
| Portfolio | Equal weighting · insight (confidence) weighting · risk parity · minimum variance (long-only); each capped at the account's per-position limit |
| Risk | Max drawdown per security 5 % · trailing stop 5 % · max sector exposure 30 % · max portfolio drawdown 10 % |
| Execution | Immediate, at the next open, with slippage, the 1 %-of-volume cap, NSE CNC charges and LEAN's minimum order size (1 % of NAV) |

Statistics follow LEAN's `PortfolioStatistics` definitions (`india_terminal/lean_stats.py`). Sharpe and Sortino use a
6.5 % Indian risk-free rate. The output also includes:

- Probabilistic Sharpe ratio;
- alpha and beta versus NIFTY 50;
- information ratio and tracking error;
- Treynor ratio;
- drawdown recovery;
- win/loss rate, profit-loss ratio and expectancy;
- annual turnover.

Past results do not predict future returns.
