# ZILLERS India: strategies, formulas and analytics for NSE equities

This document covers what was researched, what was built, and how strong the evidence behind each item is.

The terminal never trades on published evidence alone:
- **Lab candidates** (`india_terminal/india_rules.py`, prefix `in_`) must pass the same promotion gate as every other candidate:
  - at least 100 out-of-sample trades;
  - Deflated-Sharpe p below 0.05, deflated by every candidate tried;
  - PBO below 0.30;
  - positive expectancy after **Indian charges** (STT, exchange fee, SEBI fee, stamp duty, GST, DP);
  - positive return at 2× slippage;
  - beating random timing;
  - verified corporate actions.
- **The potential ranking** is a research view. It's not a buy list.
- **Analytics** are descriptive.

## 1. Strategies added to the Lab

| Key | Rule (decided at bar t's close, traded at t+1 open) | Evidence | Notes |
|---|---|---|---|
| `in_resid_mom` | Daily stock returns are regressed on NIFTY 50 over up to 756 sessions (minimum 504). The score is the t-statistic of residuals from t−252 to t−21. Long while score > 1 and NIFTY is above its 200-day average; exit when score < 0 or NIFTY drops below its 200-day average. | **Moderate.** Blitz, Huij & Martens (2011), *Residual momentum*, J. Empirical Finance. For NSE 500 "physical momentum" portfolios, [arXiv 2302.13245](https://arxiv.org/html/2302.13245v1) reports residual momentum with returns similar to plain momentum at about half the volatility. | A slow factor: as a single-stock timing rule it trades rarely and usually fails the 100-trade gate. Its main use is in the cross-sectional ranking (section 2). Residuals sum to zero over the regression window by construction, so the score measures *recent* stock-specific outperformance against the stock's own 3-year norm. |
| `in_mom_score` | NIFTY200 Momentum 30-style score: mean of (6m return ÷ annual vol) and (12m return ÷ annual vol). Long while > 1 and close > SMA200; exit < 0.25 or close < SMA200. | **Moderate.** Momentum is the best-documented equity anomaly (Jegadeesh & Titman 1993). NSE runs index products on this method (NIFTY200 Momentum 30). | The 200-day filter follows the common "momentum crash" defence. |
| `in_low_vol` | 252-day volatility in the lowest 30% of its own 3-year history, with close > SMA200. Exit above the 70th percentile or below SMA200. | **Mixed in India.** Some studies find a large low-volatility premium on NSE (for example, [the volatility effect across size buckets](https://www.researchgate.net/publication/335080902_The_volatility_effect_across_size_buckets_evidence_from_the_Indian_stock_market)). Others find none, or the reverse, on CNX 100 / BSE 500 samples ([Investigation of low volatility anomaly](https://www.researchgate.net/publication/305621746_An_Investigation_of_Low_Volatility_Anomaly_in_Indian_Stock_Market)). | Included because the evidence conflicts: the gate decides. |
| `in_delivery_accum` | Today's delivery % is at least 10 points above its 20-session average, on an up close above SMA50. Hold 10 sessions or until close < SMA50. | **Weak / practitioner.** Delivery % (shares taken into demat ÷ traded) is widely watched in India as "accumulation". I found no peer-reviewed out-of-sample evidence. | Data: NSE full bhavcopy `DELIV_PER`, cached per session in `nse_daily.db` (`python -m india_terminal.universe --history 300`). |
| `in_sector_rs` | The stock's NIFTY sector index beats NIFTY 50 over 63 sessions and is above its 50-day average, and the stock is above its own 50-day average. | **Moderate.** Industry momentum (Moskowitz & Grinblatt 1999). | Sector mapping covers IT, financials, pharma/healthcare, energy, FMCG, auto and metals. Unmapped stocks get no trades but still count as a trial. |
| `in_tom` | Long after closes in the last 5 calendar days of a month until the 3rd calendar day of the next. | **Moderate globally, regime-dependent.** Lakonishok & Smidt (1988), *Are seasonal anomalies real?*, RFS. | Uses each bar's own date only, so there's no look-ahead. |
| `in_gap_go`, `in_gap_fade` | 5m/15m bars only, first bar of the session. Gap up ≥ 1% that closes green, or gap down ≥ 1.5% that closes green (reversal). Flat by the 15:15 IST MIS square-off. | **Weak.** Opening gaps are popular intraday setups with little robust published evidence after costs. | Joins the existing NSE opening-range breakout (15/30 min), previous-day-high and volume-confirmed ORB candidates. |

## 2. Potential ranking (Scanner page)

**Universe:** the top-2,000 NSE stocks by 20-session median turnover, built from NSE's own bhavcopy. Fund-like and illiquid series are excluded: ETFs, BE/BZ trade-to-trade series, and stocks under ₹20.

**Method:** each factor is clipped at the 2nd and 98th percentiles and z-scored across stocks. The score is the weighted mean of the available factors, with the weights renormalised when one is missing.

| Factor | Weight | Source |
|---|---|---|
| Residual-momentum t-stat (12-1 months, NIFTY beta) | 0.30 | Blitz, Huij & Martens (2011); arXiv 2302.13245 for NSE |
| Momentum score (6m and 12m return ÷ volatility) | 0.25 | NIFTY200 Momentum 30 methodology |
| Close ÷ 52-week high | 0.15 | George & Hwang (2004), *The 52-week high and momentum investing*, J. Finance |
| Minus 1-year volatility | 0.15 | Ang, Hodrick, Xing & Zhang (2006); Indian evidence mixed (above) |
| Delivery-% shift (last 5 sessions vs 20) | 0.15 | Practitioner signal (weak evidence) |

Stocks below their 200-day average stay in the list but are flagged. A stock reaches the paper fleet only through the live scanner controls and a Lab-promoted strategy. The live controls are:
- no ASM/GSM surveillance;
- not at a circuit limit;
- spread, depth and turnover limits;
- the regime filter.

## 3. Risk-only market regime: India VIX

`fleet.vix_multiplier` sets the multiplier from India VIX:

| India VIX | Multiplier |
|---|---|
| up to 20 | 1.0 |
| up to 25 | 0.75 |
| up to 30 | 0.5 |
| above 30 | 0.25 |

It multiplies the existing VPIN / volatility-ratio size multiplier. The ledger caps the product at 1, so VIX can only shrink a position, never add one. It can be configured as `risk.vix_sizing` in `config/india.json`. The scanner's existing risk-off rule stays in force: NIFTY below its 50-day average with VIX above 20, or breadth below 0.5, leaves only the TREND tier eligible.

## 4. Quant analytics (Desk page)

`india_terminal/analytics.py` computes these from daily closed bars:

| Measure | How it's computed |
|---|---|
| Beta and correlation vs NIFTY | 252 sessions (correlation also over the last 60) |
| Relative strength | 63-session return minus NIFTY's |
| Volatility | annualised over 21, 63 and 252 sessions |
| GARCH(1,1) (Bollerslev 1986) | variance-targeted, α and β by maximum likelihood on a grid; next-session volatility forecast |
| VaR / CVaR | historical 95%, one session |
| Amihud (2002) illiquidity | mean |return| ÷ rupee turnover, per ₹1 crore |
| Drawdown | maximum over the past year, and distance from the 1-year high |
| Hurst exponent | rescaled range on 252 returns |
| Half-Kelly | buy-and-hold, informational only |
| Delivery % | latest and 20-session average |

These describe risk and character. They don't forecast returns.

## 5. FII / DII flows (Markets page)

NSE's provisional FII/FPI and DII cash-market figures are fetched from the public `api/fiidiiTradeReact` (a homepage visit sets the cookies). Each day is stored in `nse_daily.db`, building a history from when collection started.

- **Use:** analytics only, never traded.
- **Evidence:** studies generally find FII flows move *with* Indian returns, but their power to *predict* returns after costs is weak.

## 6. What was considered and not built

- **F&O open-interest build-up and options strategies:** out of scope. ZILLERS India is cash-equity, long-only and paper-only.
- **Pre-holiday effect:** the NSE holiday calendar is configured only for recent years, so a backtest over older history would be incomplete.
- **Shorting and pair trades:** delivery shorting isn't possible in the Indian cash market. Intraday (MIS) shorting is excluded by design, since the terminal is long-only.

## 7. Caveats

- **Yahoo history:** split-adjusted and not broker-verified. Every Lab result built on it is therefore blocked from promotion ("Unverified corporate-action coverage") until broker history (FYERS / Angel One / Upstox) and verified corporate actions are in place.
- **Multiple testing:** testing many rules raises the risk of false winners. The Deflated Sharpe trial count and PBO are there for that reason.
- **No guarantees:** nothing here promises profit. Past results don't predict future returns.
