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
- **Pre-holiday effect:** now built (see section 8). Older holidays are inferred from weekdays the NIFTY archive skipped.
- **Shorting and pair trades:** delivery shorting isn't possible in the Indian cash market. Intraday (MIS) shorting is excluded by design, since the terminal is long-only. Section 8 adds the *long leg* of pairs trading.
- **Post-earnings announcement drift (PEAD):** Indian studies find drift and pre-announcement leakage ([NSE-IGIDR WP4 14-15](https://nsearchives.nseindia.com/research/content/NSE-IGIDR-WP4-14-15.pdf)), but the terminal has no quarterly result dates or earnings surprises to trade or test it on.
- **Bulk/block-deal following:** NSE studies report 5–7 % moves around bulk deals, with signs of front-running ([Managerial Finance 2022](https://emerald.com/insight/content/doi/10.1108/MF-08-2021-0374/full/pdf); [Emerging Markets Review 2015](https://econpapers.repec.org/RePEc:eee:ememar:v:23:y:2015:i:c:p:26-45)). There is no historical deal feed to backtest it. It is a candidate once deals are recorded daily.
- **More opening-range variants:** a 2024 replication on five indices found opening-range breakouts flat or negative after costs ([replication](https://www.mql5.com/en/blogs/post/776235)). The existing ORB rules stay, but no more variants were added.
- **The MAX ("lottery") filter:** Indian evidence conflicts. [Sharma & Chakraborty](https://ideas.repec.org/a/eme/sefpps/sef-04-2018-0099.html) find no negative MAX effect in India, while a [2024 study](https://doaj.org/article/0dff6467df274c0cb53bf767281e0137) finds it priced.

## 8. Literature review, November 2026: strategies added

None of these is trusted on its paper. Each one is a Lab candidate, or a framework model, behind the same gate.

| Strategy | Key (where) | Evidence | India-specific? |
|---|---|---|---|
| Frog-in-the-pan momentum: 12-1 momentum built from many small up-days (information discreteness ID ≤ −0.08) | `rs_fip_mom` (Lab), `fip` (framework, cross-sectional) | Da, Gurun & Warachka, *RFS* 2014: momentum of 5.94 % for continuous information vs −2.07 % for discrete ([paper](https://www3.nd.edu/%7Ezda/Frog.pdf)) | Indian stocks under-react in the short run ([ISB](https://blogs.isb.edu/blog/2012/04/17/momentum-and-overreaction-in-indian-capital-markets/)); ID itself is untested in India |
| Risk-managed momentum: steps aside when the stock's volatility exceeds its 1-year 80th–90th percentile | `rs_rm_mom` (Lab), `vol_target` portfolio model | Barroso & Santa-Clara, *JFE* 2015: "nearly doubles the Sharpe ratio" ([RePEc](https://econpapers.repec.org/RePEc:eee:jfinec:v:116:y:2015:i:1:p:111-120)) | Yes: Singh & Walia 2022 report it doubles the adjusted Sharpe in India ([FIIB](https://ideas.repec.org/a/sae/fbbsrw/v11y2022i3p347-358.html)) |
| Enhanced momentum: top 30 % by 12-1 return AND a positive 12-1 return | `enhanced_momentum` (framework) | — | Yes: Sehgal et al. 2024, *IJOEM*, outperforms plain price momentum in India ([Emerald](https://www.emerald.com/insight/content/doi/10.1108/IJOEM-09-2023-1518/full/html)) |
| Pairs mean reversion, distance method, long leg only | `pairs` (framework) | Gatev, Goetzmann & Rouwenhorst 2006 | Yes, but results vary by sector: [Sen 2022, arXiv 2211.07080](https://arxiv.org/pdf/2211.07080) (auto and realty pairs best, IT pairs negative) |
| First-hour intraday momentum: first hour up ≥ 0.3 % and above the open at 14:00 → hold to the MIS square-off | `rs_intraday_mom` (Lab, 15m) | Gao, Han, Li & Zhou ([paper](https://c.mql5.com/forextsd/forum/173/intraday_momentum_-_the_first_half-hour_return_predicts_the_last_half-hour_return.pdf)); Da et al. 1974–2020 across asset classes ([paper](https://www3.nd.edu/~zda/intramom.pdf)) | **No NSE study found.** The Lab decides |
| Short-term reversal in an up-trend: 5-session return below −2σ while above the 200-day average | `rs_st_reversal` (Lab) | Jegadeesh 1990 | Mixed: weekly contrarian profits in [Dhankar & Maheshwari](https://www.scribd.com/doc/88006578/Essay-1), short-term momentum elsewhere |
| Pre-holiday session | `rs_pre_holiday` (Lab) | — | Holiday effects "significantly persistent" in Indian indices ([2025](https://ideas.repec.org/a/sae/fbbsrw/v14y2025i2p173-183.html)); the pre-holiday part is weak in BSE crisis data ([Economics Bulletin](https://ideas.repec.org/a/ebl/ecbull/eb-16-00286.html)) |

### First results on NSE data (Yahoo history, so research only, not promotable)

**Lab, single stocks, daily CNC, 2021–2026.** No new rule passed the gate.

- **Risk-managed momentum** ranked 2nd of 46 on SBIN: +15.5 % out of sample (OOS) over 7 trades, DSR p 0.12.
- **Frog-in-the-pan** ranked 5th on INFY.
- **Pre-holiday** ranked 4th on INFY, but 44th on RELIANCE.
- **The momentum rules trade too rarely** on one stock to reach 100 OOS trades. The published effects are cross-sectional, which is what the framework versions test.

**Framework, 30 long-standing NIFTY 50 blue chips** (chosen without looking at returns), weekly rebalance, after NSE charges and slippage, 2023-10 to 2026-11. NIFTY 50 returned +35.5 % over the same period.

| Model | Return | Max drawdown | Sharpe (6.5 % risk-free) | Beta |
|---|---|---|---|---|
| Plain 63-day momentum | +10.2 % | −28.7 % | −0.16 | 0.88 |
| Enhanced momentum | +27.7 % | −18.7 % | 0.21 | 1.00 |
| Enhanced momentum + vol target | +19.9 % | −20.2 % | 0.06 | 0.91 |
| Frog-in-the-pan | +28.2 % | −11.4 % | 0.24 | 0.74 |
| Pairs long leg | +11.7 % | −11.6 % | −0.29 | 0.39 |

**Reading these results:**

- **They match the literature's direction.** Enhanced and frog-in-the-pan momentum clearly beat plain momentum, with smaller drawdowns, and pairs carries far less market risk.
- **None beat holding the index** in this strong market. A 20-stock universe picked from *today's* most liquid list showed +199 % for enhanced momentum. That figure is mostly survivorship and selection bias, which is why the blue-chip test above is the honest one.
- **Intraday momentum, judged on FYERS data (added 22 Nov 2026):** a year of FYERS 15-minute bars (about 6,000 per stock, top 100 stocks) was backfilled. FYERS keeps only about one rolling year of minute history and has no 30-second history. On the 19 most liquid stocks (MIS, Indian intraday charges) first-hour momentum **failed**:
  - 1,167 trades, 373 of them OOS;
  - **0 of 19 stocks with a positive OOS return**; mean OOS −3.0 %, mean win rate 31 %;
  - Lab rank typically 9th–34th of 42.

  The US effect is index-level and small, and it doesn't survive single-stock NSE intraday costs. The gate will never promote it. The best intraday candidates per stock were most often gap-and-go, the 30-minute opening range with volume, and VWAP reversion (3 stocks each). None passed the gate either.

## 7. Caveats

- **Yahoo history:** split-adjusted and not broker-verified. Every Lab result built on it is therefore blocked from promotion ("Unverified corporate-action coverage") until broker history (FYERS / Angel One / Upstox) and verified corporate actions are in place.
- **Multiple testing:** testing many rules raises the risk of false winners. The Deflated Sharpe trial count and PBO are there for that reason.
- **No guarantees:** nothing here promises profit. Past results don't predict future returns.

## 9. Popular Indian retail strategies (web survey, November 2026)

These are the strategies Indian retail traders discuss most: broker blogs, Zerodha Streak and Varsity, TradingView India and AlgoTest. Evidence for them is **practitioner, not academic**. One broker blog admits that only "three to four stocks out of 100" follow its pivot theory on a given day. Each is a Lab candidate with the `pp_` prefix (`india_terminal/popular_rules.py`), tested for look-ahead, and must pass the same gate.

| Key | Strategy | Rule used here | Source type |
|---|---|---|---|
| `pp_cpr_breakout` (15m) | Narrow Central Pivot Range breakout | CPR width < 0.25 % of the pivot (P=(H+L+C)/3, BC=(H+L)/2, TC=2P−BC); close above the CPR top and session VWAP, until 13:30 | [Groww](https://groww.in/blog/central-pivot-range), [Streak scanner](https://zerodha.com/z-connect/kite/introducing-the-new-streak-scanner-now-free-for-all-our-users-and-technicals-dashboard) |
| `pp_cam_h4` (15m) | Camarilla H4 breakout | close above H4 = C + 1.1(H−L)/2 | [Bajaj Finserv](https://www.bajajfinserv.in/camarilla-pivot-points), [TradingView](https://in.tradingview.com/ideas/camerilla) |
| `pp_cam_l3` (15m) | Camarilla L3 reversal | low tags L3 = C − 1.1(H−L)/4 and the bar closes back above | same |
| `pp_pivot_s1` (15m) | Classic pivot S1 bounce | low tags S1 = 2P − H and the bar closes above | [5paisa](https://www.5paisa.com/blog/how-to-use-pivot-points-in-intraday-trading), [FYERS](https://fyers.in/blog/what-are-pivot-points/) |
| `pp_open_low` (15m) | Open = Low | the first 15m bar opens at its low (within 0.05 %) and closes green | practitioner (OHOL) |
| `pp_trend_template` (1d) | Minervini trend template | close > SMA50 > SMA150 > SMA200, SMA200 rising, ≥ 1.3× 52-week low, ≥ 0.75× 52-week high | [AlgoTest](https://algotest.in/blog/swing-trading-strategies.md), Minervini (book) |
| `pp_vcp_breakout` (1d) | VCP breakout | template + 10-day range < 60 % of the prior 30 days + close above the 20-day high on ≥ 1.5× volume | [Manas Arora interview](https://karanshah137.substack.com/p/lessons-from-a-full-time-swing-trader) |
| `pp_stage2` (1d) | Weinstein stage 2 | rising 150-day SMA and a close above the 6-month high on ≥ 2× volume | Weinstein (book) |
| `pp_darvas` (1d) | Darvas box | box after a 52-week high (3-bar confirmation of top and bottom); close above the top on volume; exit below the bottom | Darvas (book) |
| `pp_ema20_pullback` (1d) | EMA-20 pullback | EMA20 > EMA50 > EMA200, low touches EMA20, green close above it | broker swing guides |
| `pp_elder_impulse` (1d) | Elder impulse system | EMA13 and MACD histogram both rising, above EMA65 | Elder (book) |
| `pp_double7` (1d) | Connors Double 7s | above SMA200, 7-day low close; exit at 7-day high | [StrategyQuant test](https://strategyquant.com/blog/larry-connors-double-7-strategy-tested-on-spy-and-8-other-markets/) (US) |
| `pp_bull_engulf` (1d) | Bullish engulfing near support | engulfing candle within 2 % of the 20-day low, above SMA200 | candlestick practice |
| `pp_fib_pullback` (1d) | Fibonacci 50–61.8 % pullback | retracement into the zone of the 60-day swing, green close above SMA200 | practitioner |
| `pp_renko_trend` (1d) | Renko trend | ATR(14) bricks from closes; long after two up bricks | practitioner |

**Not built (out of scope for a long-only, cash-equity, paper terminal):**

- **Options strategies:** 9:20 short straddle, iron condor, strangles and expiry-day plays, very popular on AlgoTest and Tradetron. They need option-chain data, margin and short premium.
- **Short selling:** delivery shorting isn't possible for retail.
- **OI-based futures signals.**

Streak's 250+ templates are combinations of indicators the Lab already has (Supertrend, Ichimoku, RSI, Bollinger, MACD and more) ([Chittorgarh review](https://www.chittorgarh.com/article/zerodha-streak-review-algo-trading-for-retail-investors/516/)).
