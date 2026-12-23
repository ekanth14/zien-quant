# ZILLERS India: the Quant page

`http://127.0.0.1:8900/quant` puts the research note *Quantitative Anatomy of the NSE and Indian Stock Market*
(Dec 2026) to work on ZILLERS' own data. It is research and paper only: nothing on the page places orders.

## What is on the page

| Panel | What it shows | Data |
| --- | --- | --- |
| **Money flow** | Sectors on the left (inflow / outflow bars), ribbons into an INFLOW and an OUTFLOW collector, the top stocks on the right. Thickness = ₹ flow, particle speed = volume intensity, amber glow = surge. | 5-minute snapshots of the 200 most traded stocks; the last session's daily bars before the first sweep |
| **Sector rotation** | Turnover-weighted % move of each sector through the day, the strongest and weakest stocks, and a card with pivots (support / pivot / resistance), VWAP, CLV and volume intensity | Same snapshots |
| **Strategy blueprint** | The note's five strategies: every gate (✓ pass, ✗ fail, – data ZILLERS does not have), the current signal or plan, details and a backtest with a Deflated Sharpe verdict | Archive, fundamentals, snapshots |
| **Portfolio & risk** | The 55 / 30 / 15 sleeves, expected return, volatility, Sharpe, daily CVaR, Kelly leverage, SEBI 50:50 collateral, a 3-year Student-t Monte Carlo with drawdown deleveraging, kill switches, deployment stages | The note's calibrated assumptions (`config/india.json` → `blueprint`) |
| **Formula lab** | Costs & breakeven, Deflated Sharpe, Avellaneda-Stoikov quotes, Black-Scholes options, 50:50 collateral, VRP monitor, Monte Carlo | Live calculators |
| **Forward journal** | One line a day with each strategy's gates and signal: the Stage 2 forward paper record | Written when the page is first opened each day |

## The five strategies

| | Strategy | Implemented | Not available in ZILLERS (shown as "n/a") |
| --- | --- | --- | --- |
| S1 | Regime-adaptive multi-factor QMV-LV | Rule regime (Nifty vs 200-DMA, 50-DMA, VIX, 1-month drawdown) confirmed against a 3-state Gaussian HMM; momentum, low volatility, value (E/P) and quality (EPS-growth stability) z-scores on filing dates; top 25 with a 45 buffer, 5 % stock and 25 % sector caps; quarterly backtest with delivery costs | Promoter pledge, operating cash flow, ROE and D/E, 10-year yield trend |
| S2 | VIX-gated 16-delta weekly iron condor | Wednesday 09:45 entry, 12.5 ≤ VIX ≤ 28, VIX > 1.10 × RV10, ≥ 5 lots, event blackout; Black-Scholes strikes with put skew, credit, max loss, theta / gamma, all-in costs; weekly backtest with 45 % profit-take and 1.5× stop | Live option quotes (legs are modelled on India VIX) |
| S3 | Expiry-day morning-range condor | Tuesday expiry, open inside the prior range, 0.25–0.75 % morning width, VIX change and level, strikes at the 09:45 range ±50 | Put-call OI ratio, Sensex leg, intraday index history for a backtest |
| S4 | Half-life and cost-gated sector pairs | Engle-Granger ADF (AIC lags, MacKinnon 2010 values), 5 % Benjamini-Hochberg FDR, generalised Hurst < 0.45, OU half-life 5–25, 4× two-leg cost hurdle, z-score signals and stops, Bank Nifty / Nifty ratio, walk-forward backtest | Earnings calendar and MWPL ban list |
| S5 | Midcap PEAD-flow + IV crush | SUE (seasonal random walk) against the prior quarter's top-decile cutoff, 2-day abnormal return +2.5–12 %, delivery ≥ 50 %, ex-Nifty 50; 45-session hold with a 2.5× ATR trailing stop; event days from `blueprint.events` | Promoter pledge, option term structure and BF25 |

## Formula checks

`india_terminal/test_quant_formulas.py` reproduces the note's own numbers: every row of the post-April 2026 cost table
(e.g. Nifty futures 16.93-point breakeven), every row of the Deflated Sharpe table, the three-sleeve portfolio
(17.46 % return, 10.03 % volatility, Sharpe 1.09, −1.34 % daily CVaR, 14.55× full Kelly), the 50:50 collateral example
(₹83.2 lakh usable) and the Monte Carlo (median CAGR 18.58 %, deleveraging cutting the 99th-percentile drawdown to
about −12.6 %).

## Data and the FYERS budget

The chart-feed worker takes the snapshots (about one FYERS call a minute, low priority in the shared budget), keeps
Nifty, India VIX and Nifty Bank daily history current, refreshes the sector map from NSE index files weekly and,
after 15:45, tops up daily history for up to 40 more of the top 300 stocks a day. Settings live in
`config/india.json` under `blueprint` (capital, option lots, event dates, blackout dates, sleeve assumptions).
