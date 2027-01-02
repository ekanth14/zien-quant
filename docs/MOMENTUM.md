# The momentum portfolio

A paper portfolio that holds up to 12 shares which have been rising steadily. You start and stop it yourself on the
[Bots page](http://127.0.0.1:8900/bots). It has its own paper wallet of ₹1 lakh to ₹10 lakh, so it can't touch the main paper
account, and the main account's risk limits don't apply to it. Like everything in ZILLERS, it never sends a real order. Two
[more portfolios](PORTFOLIOS.md) work the same way with other rules.

## The rules

| When | What it does |
| --- | --- |
| Once a month | Ranks the 200 most traded shares. Sells what has left the best 24, and buys the best ranked for the free places, up to 12 shares and 3 of one sector |
| Once a week | Sells what closed the week below its own 100-session average |
| Every day | Sells what closed 25% or more below its purchase price |

- **The ranking** measures how steep and how even the rise of the last 90 sessions was: the yearly slope of a straight line through
  the logarithms of the closing prices, times how well the line fits (R²).
- **Left out:** shares below ₹50, with less than ₹10 crore of trading a day, with under 252 sessions of prices, with no known
  sector, below their 100-session average, or with a jump of 15% or more in one day. Funds are left out too.
- **Splits and bonus issues** change the number of shares, not what they are worth.
- **Orders** are planned from the last evening's closing prices and fill from the live order book while the paper fleet runs. An
  order waits if the book offers less than half of it within 0.2% of the best price. Charges are the same as in the main account.
- **Old prices** stop it from planning: the daily prices may be at most 5 days old.

### The careful version

Its author, chethanchintu, later changed the rules. Tick **Careful version** when you start the portfolio to use them:

- **Ranking:** half the score above, a quarter each the rise over 6 and over 12 months. Both leave out the last 21 sessions and are
  divided by the share's volatility. A share needs 274 sessions of prices.
- **Purchases:** half the usual amount of each share, four a day at most, and only while the best buyer and seller are within 0.2%.
- **Pauses:** it buys nothing after losing 3% since the last close or 15% since its best one. Sales go on.
- **Data:** it plans only when at least 90% of the usual shares have prices for each of the last five sessions.

In the author's test it made 10.9% a year, against 10.5% for the usual version at the same size. They call that weak evidence. The
tests below haven't been repeated for it: their figures are for the usual version only.

**Size by risk**, the second box, buys more of calm shares and less of wild ones. In a test that was no better than simply buying less:
[the rules and the results](PORTFOLIOS.md#size-by-risk).

The settings are under `momentum` in [`config/india.json`](../config/india.json).

## How it did on past prices

The same rules on NSE's daily files, with all charges and 0.1% lost on every fill. This test includes shares that have since left the
exchange:

| | Momentum rules | NIFTY 50 | Random portfolios that did better |
| --- | --- | --- | --- |
| **January 2019 to April 2023** | +21.6% a year | +12.4% a year | 3% |
| **May 2024 to December 2026** | +10.8% a year | +6.4% a year | 7% |
| **The whole stretch, 2019 to 2026** | +26.1% a year | +11.6% a year | none of 150 |

| Year | Momentum rules | NIFTY 50 |
| --- | --- | --- |
| 2019 | +11.6% | +12.4% |
| 2020 | +24.5% | +14.2% |
| 2021 | +66.5% | +24.7% |
| 2022 | +9.5% | +4.2% |
| 2023 | +65.2% | +20.1% |
| 2024 | +30.6% | +8.8% |
| 2025 | −14.0% | +10.5% |
| 2026, to 14 December | +33.9% | −0.8% |

**The first row counts most.** The settings were chosen on prices from May 2024 on, so 2019 to April 2023 had no part in choosing them.

**What speaks against it:**

- **It falls hard.** In the crash of 2020 it lost 32% in five weeks, against 37% for the NIFTY 50. Its worst fall from a peak was 35%,
  against 27% for the typical random portfolio.
- **It isn't proven.** From 2019 to April 2023 it was ahead of the NIFTY 50 in 56% of the months. The lead was 7.8 points a year, but the
  true figure could lie anywhere between −7 and +26. For the whole stretch the lead is 12.1 points, somewhere
  between +1 and +24, but that includes the years on which the settings were chosen.
- **A few big winners carry it.** Adani Green rose fourfold while it was held. 45% of the trades made money, and without the 5 best of 263
  the average trade made 2.1% instead of 5.8%.
- **The settings matter.** In 2019 to 2023, similar settings made between 6% and 30% a year. Choosing among 100 shares instead of 200 made
  only 6%.
- **Costs and tax.** If fills lose 0.5% instead of 0.1%, 2019 to 2023 drops to 17.1% a year. After short-term capital gains tax, about
  18.1% of the 21.6% is left.
- **2025 was a bad year:** it lost 14% while the NIFTY 50 gained 10.5%.

**How the test was done:**

- The rules were tested as they came, and the main measure was fixed before the first run. Nothing was adjusted afterwards.
- The portfolio only buys shares with a known sector. The sector list is today's, so shares that have left the exchange are missing from
  it. The test leaves that rule out, because it flatters the result: with it, May 2024 to December 2026 shows 12.2% a year.
- Neither side includes dividends. Before May 2023 the NIFTY 50 is worked out from a fund that follows it, checked against the index on
  known days.
- Smaller bonus issues, such as 1 for 3, count as losses, because the split check only sees bigger ones. That lowers the result a little.
- The files for 13 July 2020 and for 2 to 5 May 2023 are missing.
- The finished wallet was also driven through November 2023 to December 2026 day by day. It made the same 188 trades as the simulation and
  ended with the same 12 shares.

## Where it comes from

- The ranking is Andreas Clenow's, from *Stocks on the Move* (2015).
- The rules and settings are from [pull request 6](https://github.com/ekanth14/zien-quant/pull/6) by
  [chethanchintu](https://github.com/chethanchintu), as are the ideas for the radar on the Flow page and for filling paper orders from
  the order book. They were written again in Rust for ZILLERS. The Python version in `india_terminal/` is the reference, and the
  tests compare the two.

This is research software, not investment advice.
