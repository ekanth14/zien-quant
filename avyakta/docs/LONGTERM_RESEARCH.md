# Long-term rules for the CNC book: the research (8 Dec 2026)

The owner asked on 8 Dec 2026 for real long-term holding rules for the long-term (CNC) book, drawn from
published strategies and from a design of our own.

**How the outside work was used.** Strategies were collected from books, papers, NSE's index methodology, Zerodha
Varsity, Marketcalls, QuantConnect threads, TradingView scripts and open-source GitHub projects. No code was
downloaded from GitHub or anywhere else, and nothing from outside was run. Each strategy was rewritten from its
published description: in the research scripts for the tests, and in `india_terminal/longterm.py` for the rules
that now run. The sources are listed at the end, with what was taken from each.

Code: `india_terminal/longterm.py` (the rules, the plan and the schedule), `fleet.py` (`longterm_step`,
`longterm_orders`, `longterm_buy`: the paper orders), `ledger.py` (a long-term buy is sized by its share of the
book), `__main__.py` (`/api/pnl/longterm`). Config: the `longterm` block in `config/india.json`. Results:
`india_terminal/longterm_research.json`, shown on the P&L page (Research tab). Tests: `tests/test_longterm.py`.

## Data and method

* Daily candles of every NSE stock in the local archive, split and bonus jumps adjusted (open against previous
  close below 0.70 or above 1.45), impossible bars dropped. The tests run from 13 May 2024 to 8 Dec 2026 (640
  sessions, 1,266 stocks), after a year of warm-up history.
* Signals at the close, orders at the next session's open. Zerodha CNC charges on every fill, plus 0.05 % slippage
  each side.
* The long-term book's own limits: Rs 10 lakh, 12 holdings, 10 % of the book at most in one stock, 95 % invested
  at most, 3 per sector, 4 new buys a day.
* The last 30 % of the days (from 26 Feb 2026) are a holdout: they were never used to choose a setting.
* Two benchmarks over the same days: NIFTY 50 bought and held, and an equal-weight basket of the 200 most traded
  stocks (rebalanced monthly, without costs).
* 92 variants were tried in all. The deflated Sharpe ratio (Bailey and Lopez de Prado) says how much of the best
  result luck could explain after that many tries.

## What was tested

Two families, 64 variants in the league table and 28 robustness checks.

**Rotation:** hold the best-ranked stocks and review them on a calendar: monthly or quarterly, each without a market
filter, only while NIFTY is above its 200-day average, and only while NIFTY's 12-month return is positive (a weekly
review was one of the robustness checks).

| Strategy | Source | Best variant: a year | Worst drop | Sharpe |
|---|---|---|---|---|
| Clenow, Stocks on the Move (90-day regression slope x R^2) | Clenow 2015; GGabriele/momentum; QuantConnect | +18.8 % (quarterly) | -27.2 % | 0.86 |
| Zerodha Varsity momentum portfolio (63-day return) | Zerodha Varsity | +14.5 % | -24.9 % | 0.67 |
| NSE NIFTY200 Momentum 30 method (6 and 12-month returns over volatility) | NSE Indices whitepaper | +11.9 % | -30.9 % | 0.58 |
| Low volatility (NIFTY 100 style) | Marketcalls | +4.4 % | -17.2 % | 0.43 |

**Signal:** buy when a stock's own setup fires, sell on its exit. Each was tested with four exits: a chandelier stop
(3 ATR below the highest high), a close 3 ATR below the highest close, a close below the 50-day average with an 8 %
stop, and a close below the 150-day average with a 12 % stop. Each exit was run with and without a market filter
(NIFTY above its 200-day average).

| Strategy | Source | Best variant: a year | Worst drop | Sharpe |
|---|---|---|---|---|
| Minervini trend template | TradingView; RyanJHamby/stock-screener | +5.4 % | -24.6 % | 0.47 |
| Turtle / Donchian 55-day breakout | TradingView Turtles | +2.7 % | -29.5 % | 0.26 |
| Golden cross 50/200 | standard | +2.5 % | -13.3 % | 0.35 |
| George & Hwang 52-week high | J. Finance 2004; PKScreener | +1.8 % | -25.7 % | 0.21 |
| Weinstein stage 2 | LuxAlgo; TradingView Stage Analysis | +1.1 % | -17.9 % | 0.15 |

The benchmarks: NIFTY 50 +6.4 % a year (worst drop -15.8 %, Sharpe 0.52); equal weight +8.1 % a year (-22.8 %,
0.52). **Only momentum rotation beat both, at every rebalance timing tried.** No signal strategy beat even NIFTY:
in this market they bought late and were stopped out often.

## The rules chosen, and why

Clenow's ranking, run the way NSE runs its momentum index: the 200-stock universe, a monthly review, and a buffer so
a holding is kept while it stays well ranked. The published default settings, not the best-scoring ones.

| Over the same days | A year | Worst drop | Sharpe | Total | Holdout |
|---|---|---|---|---|---|
| **The long-term rules** (`momentum_v1`) | **+14.6 %** | -23.9 % | 0.78 | +42.0 % | +47.0 % |
| NIFTY 50, bought and held | +6.4 % | -15.8 % | 0.52 | +17.3 % | +2.2 % |
| Equal weight, 200 most traded | +8.1 % | -22.8 % | 0.52 | +22.4 % | +7.3 % |

| Year | The rules | Equal weight | NIFTY 50 |
|---|---|---|---|
| 2024 (from 13 May) | +20.8 % | +9.1 % | +7.0 % |
| 2025 | **-17.2 %** | +6.1 % | +10.5 % |
| 2026 (to 8 Dec) | +42.1 % | +5.7 % | -0.7 % |

148 trades, 40 % won, +0.58 % a trade after costs. Exits: 65 fell out of the top ranks, 67 closed a week below
the 100-day average, 13 failed a filter, 3 hit the disaster stop. The running module (`longterm.py`) was replayed
over the same days and matched the research.

What the checks said (each run from several start dates, averaged):

* A monthly review (+14.5 %, range +12.8 to +17.2 %) was steadier than a quarterly one (+10.1 %, range +5.4 to
  +18.5 %), so the best single quarterly result was not used.
* Keeping holdings while they rank in the top 24 (twice the 12 held) beat keeping only the top 12 (+10.7 %) or
  the top 36 to 40 (about +10 %).
* The weekly 100-day-average exit cut the worst drop (-22.0 % against -25.1 %) at no cost in return.
* A 25 % disaster stop cost little; 15 % and 20 % stops sold too often.
* **A market filter hurt:** buying only while NIFTY was above its 200-day average fell to +3.2 % a year. It is not
  used; the page shows NIFTY against its 200-day average for information only.
* ATR risk-parity sizing (QuantConnect) halved the drawdown (-9.3 %) but also cut the return to +6.7 %; equal
  weights were kept.
* Slippage of 15 or 30 bp a side still left +13.5 % and +12.0 %.
* Some settings lose: a 120-session lookback +3.4 %, a 100-stock universe +3.6 %, 20 holdings +6.0 %. A 300-stock
  universe did better (+20.2 %), but it was not chosen after the fact.

## How sure: moderate, not proof

* The deflated Sharpe ratio is about **0.30** after 92 variants; 0.95 would be convincing.
* The probabilistic Sharpe ratio (the chance the true Sharpe is above zero) is 0.89.
* Ahead of the equal-weight basket by 6.2 % a year, with a t-statistic of 0.78: plausible, not proven.
* **2025 lost 17 %** while NIFTY rose 10 %. Momentum can lag for a whole year.
* The archive holds stocks that are listed today. Stocks that were delisted or merged are missing, which flatters
  any backtest (Marketcalls shows this for NIFTY 100 momentum). The benchmarks share the same bias, but absolute
  returns are likely overstated.
* Less than three years of data, one market regime.
* Outside evidence for momentum in India is the NIFTY200 Momentum 30 index's long record against NIFTY 200 (NSE
  Indices factsheet).

So it runs in paper money against the same two benchmarks, and is judged on that.

## The rules (config `longterm`)

* **Universe:** the 200 most traded stocks by 126-session median turnover. A stock qualifies at Rs 50 or more, with
  a 20-session median turnover of at least Rs 10 crore, 252 sessions of history and a known sector ("General" is
  left out; the ledger refuses it).
* **Rank (since 15 Dec 2026, `ranking` "blend"):** by the research lab's blend: 50 % the percentile of Clenow's
  score, 25 % the percentile of 6-month and 25 % of 12-month momentum, among the stocks that pass the filters. Each
  momentum is the log return from 126 (or 252) sessions before to 21 sessions before the close, divided by the
  stock's yearly volatility over the 252 daily returns to that point (at least 8 %). A stock needs 274 unbroken
  closes; ties go by the symbol. Trades from these plans are tagged `momentum_v2`; `ranking` "clenow" restores the
  ranking below (`momentum_v1`).
* **Clenow's score:** fit a straight line to the logarithm of the last 90 closes, turn its slope into a
  yearly rate (e^(slope x 250) - 1), and multiply by R^2. A stock is ranked only if it closed above its 100-day
  average and rose less than 15 % and fell less than 13 % in each of those 90 sessions (one limit on the log
  scale: a 13 % fall undoes a 15 % rise).
* **Monthly review:** after the last session of each month (and at the first plan). Sell a holding that ranks below
  24 or fails a filter. Queue the best-ranked stocks within the top 24 for the empty slots, 3 per sector at most.
* **Weekly check:** after the last session of each week, sell a holding that closed below its 100-day average.
* **Size:** 12 holdings at half of 95 % / 12 = 3.96 % of the book each since 15 Dec 2026 (`size_scale` 0.5; 7.92 %
  before; 10 % at most), bought at the ask. A buy waits while the bid-ask spread is wider than 0.20 % (`max_spread_bps`).
* **Stop:** a disaster stop 25 % below the buy price. No target and no time limit, so a winner can run for months.
  A holding kept more than 12 months is taxed as a long-term capital gain.
* **When:** the plan is made after the close, once the evening download has put the day's daily candles in the
  archive, and only when each of the last 5 sessions has the candles of 90 % of a usual day's stocks (`min_coverage`;
  the evening NSE top-up fills up to 5 missing sessions); a holding is never sold because
  its candles are missing. Orders go in from 09:16 to 14:30 at the next session, sells first.
* **Waiting:** a buy that has to wait (the day's 4-buy limit, cash, a loss pause) stays queued until the next
  monthly review, and is dropped if it fails a filter or leaves the top 24.
* **The book's own limits still apply:** 12 open, 3 per sector, 4 new a day, 95 % invested, the 3 % day-loss pause
  and the 15 % drawdown pause.
* **Holdings the rules did not buy** (the three CNC holdings carried into the book, manual buys) keep their own
  stop, target and five-session limit. They take slots and sector room, and the rules never sell them.
* **TREND-tier signals:** before the rules, a TREND-tier long signal went to delivery (CNC) for a five-session swing.
  It now goes to the intraday book as MIS (`trend_tier: "mis"`). `"cnc"` restores the old route, `"off"` skips them.

Switches: `longterm.mode` is `paper` (plan and paper orders), `shadow` (plan only) or `off`. The fleet reads the
block at START ALL.

## 15 Dec 2026: the owner's research lab, and what went live

The owner's CNC research lab (`~/Documents/finance/Avyakta_CNC_Research_Lab_20261215.py`, a frozen copy in
`docs/research/`) replays these rules independently: its ranking, filters, review plan and charges are this site's
own functions, copied unchanged (checked identical on 15 Dec), over 610 sessions from 1 Jul 2024 to 14 Dec 2026.
Fills at the next open with 0.05 % slippage a side, CNC charges, cash earning nothing. Re-run on 15 Dec, every
figure reproduced. Simulated, before income tax:

| Over the same days | Total | A year | Worst drop | 2025 | With the book's pauses | Days paused | Half size, with the pauses | Its worst drop |
|---|---|---|---|---|---|---|---|---|
| Clenow ranking: the rules | +19.4 % | +7.6 % | -24.3 % | -17.6 % | -15.7 % | 454 | +10.5 % | -12.5 % |
| Blend: 50 % Clenow, 25 % 6-month, 25 % 12-month momentum | +23.4 % | +9.1 % | -23.3 % | -10.6 % | -11.7 % | 467 | +10.9 % | -12.4 % |
| Clenow sized by volatility, correlation and an 18 % risk cap | +18.0 % | +7.1 % | -18.8 % | -12.9 % | -13.5 % | 449 | +10.3 % | -9.3 % |
| Blend and the volatility sizing together | +16.3 % | +6.4 % | -21.1 % | -7.9 % | -16.0 % | 455 | | |
| Combined, plus a market-volatility brake and a 5 % gap veto | +11.9 % | +4.8 % | -20.5 % | -7.3 % | -15.7 % | 453 | | |
| NIFTY 50 (price index, no costs) | +8.0 % | +3.2 % | -15.8 % | +10.5 % | | | | |

* **The size was too big for the book's own pause.** At 7.92 % a holding the worst fall (24 %) is deeper than the
  15 % drawdown pause. Once paused the book sells but never buys, and cash cannot climb back to the peak, so unless
  the owner re-bases the peak it ends in cash (-15.7 %). At half size the pause fired on one day.
* **The other rankings are not proven better** (the lab's own reading). The blend's lead shrank from 4.0 to 0.6 points at 0.30 % slippage,
  it trailed the rules from a fresh January 2026 start (+30.6 % against +38.2 %), the bootstrap range of its yearly
  edge (-10.0 to +12.6 points) includes zero, and at half size it led by 0.4 points. The volatility sizing had the
  smallest falls. Stacking every overlay (the last row) gave up most of the return.
* **What went live (owner, 15 Dec 2026):** half size (`size_scale` 0.5); a plan
  only from complete daily candles (`min_coverage` 0.9: on 11 and 14 Dec the evening
  download stopped after about 140 of the usual 1,227 stocks); a holding is never sold for missing candles; a buy
  waits while the spread is over 0.20 % (`max_spread_bps` 20); the label of the move filter (a 15 % rise or a 13 %
  fall); and P&L -> Long-term rules shows a pause's date, peak, value, fall and the buys waiting. The lab's
  correlation check (0.85) was already live in the ledger, and its split / bonus adjustment in `load_daily`.
* **The blend, live later the same day (owner).** `longterm.blend()` was checked against the lab's
  own `ranking(blend=True)` on all 610 sessions it replays: the same stocks in the same order every day, scores equal
  to the 6 decimals the site keeps. So the lab's blend figures above are this ranking's: +23.4 % at full size and
  +10.9 % at half size with the pauses (Clenow alone: +19.4 % and +10.5 %), with the caveats in the bullet before
  last. On the 10 Dec closes 9 of its top 12 were also in Clenow's top 12.
* **Not live:** the volatility sizing, the quality overlay (no dated ROE / debt / EPS history in the archive), and
  shadow comparisons (the owner asked for none).

## Things to know

* **The 15 % drawdown pause will likely trigger in a correction** at full size. The rules fell 24 % at their worst
  in the test; at half size (since 15 Dec 2026) the lab's worst fall was 12.5 % with Clenow's ranking and 12.4 % with
  the blend.
  When it does, the book takes no new buys until you review it and move `books.delivery.peak_from` (docs/BOOKS.md).
  Holdings keep being managed. With this pause in the test (buying again 5 sessions after it fired), the rules
  still returned +15.1 % a year; waiting longer for a review would miss more of a rebound.
* **The NSE calendar must cover the next session.** The plan after 31 Dec needs the 2027 NSE holidays in the
  calendar. Until they are added, the January plan is not made and the page shows the next review as unknown.
* The first plan (for 9 Dec) can buy at most 4 stocks a day: with 3 carried holdings, the 9 free slots fill over
  about three sessions.

## Sources

1. Andreas F. Clenow, *Stocks on the Move* (2015): the ranking (90-session exponential regression slope x R^2), the
   100-day average and 15 % gap filters, keeping holdings while well ranked; tested weekly as in the book and
   monthly.
2. [GGabriele/momentum (GitHub)](https://github.com/GGabriele/momentum): an open-source Clenow momentum
   implementation; the score's details.
3. [QuantConnect: Andreas F. Clenow momentum](https://www.quantconnect.com/forum/discussion/3136/andreas-f-clenow-momentum/):
   community backtests of the Clenow rules (rebalance, filters, position sizing).
4. [QuantConnect: Stocks on the Move equity momentum](https://www.quantconnect.com/forum/discussion/3106/stocks-on-the-move-equity-momentum/):
   ATR risk-parity sizing (tested: lower return, lower drawdown).
5. [QuantConnect: Clenow momentum with the framework](https://www.quantconnect.com/forum/discussion/10493/andreas-clenow-momentum-strategy-using-framework-from-stocks-on-the-move-book/):
   the market filter (index above its 200-day average; tested, it hurt here).
6. [NSE Indices: momentum strategy whitepaper (2026)](https://www.niftyindices.com/docs/default-source/indices/nifty200-momentum-30/momentum-strategy-whitepaper_2026.pdf):
   the normalised momentum score (6 and 12-month returns over volatility), the 200-stock universe, reviews with a
   buffer.
7. [NSE Indices: NIFTY200 Momentum 30 factsheet](https://www.niftyindices.com/Factsheet/Factsheet_Nifty200_Momentum30.pdf):
   the index's long record against NIFTY 200.
8. [Zerodha Varsity: momentum portfolios](https://zerodha.com/varsity/chapter/momentum-portfolios/): a fixed number
   of top-return stocks, rotated (the 63-day variant).
9. [Marketcalls: NIFTY 100 momentum and survivorship bias](https://www.marketcalls.in/python/nifty-100-momentum-survivorship-bias.html):
   why a backtest on today's listed stocks flatters results.
10. [Marketcalls: NIFTY 100 low-volatility strategy](https://www.marketcalls.in/python/nifty-100-low-volatility-strategy.html):
    the low-volatility rotation variant.
11. [RyanJHamby/stock-screener (GitHub)](https://github.com/RyanJHamby/stock-screener): Minervini trend template and
    stage-2 screening logic.
12. [pkjmesra/PKScreener (GitHub)](https://github.com/pkjmesra/PKScreener): NSE breakout, 52-week-high and trend
    scans.
13. [mcf-long-short/stocks-momentum-strategy (GitHub)](https://www.github.com/mcf-long-short/stocks-momentum-strategy):
    cross-sectional momentum ranking and rebalancing.
14. [TradingView: Minervini Trend Template](https://www.tradingview.com/script/zygjiw4C-Minervini-Trend-Template): the
    eight trend-template conditions.
15. [LuxAlgo: Weinstein stage analysis](https://www.luxalgo.com/library/concept/weinstein-stage-analysis.md): stage 2,
    above a rising 30-week (150-day) average, breakout on volume.
16. [TradingView: Stage Analysis](https://www.tradingview.com/script/zwO4XZlA-Stage-Analysis/): stage definitions,
    cross-checked.
17. [StockCharts ChartSchool: Chandelier Exit](https://chartschool.stockcharts.com/table-of-contents/technical-indicators-and-overlays/technical-overlays/chandelier-exit):
    the 22-day, 3 ATR chandelier exit.
18. [TradingView: Turtles Strategy](https://www.tradingview.com/script/EHnZGhY5-Turtles-Strategy): the 55-day Donchian
    breakout.
19. George and Hwang, "The 52-Week High and Momentum Investing", *Journal of Finance* (2004): the 52-week-high
    breakout variant.
20. Bailey and Lopez de Prado, "The Deflated Sharpe Ratio" (2014): the check for luck after trying many variants.
