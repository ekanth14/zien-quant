# The momentum portfolio

A paper portfolio that holds up to 12 shares which have been rising steadily. You start and stop it yourself on the
[Bots page](http://127.0.0.1:8900/bots). It has its own paper wallet of ₹1 lakh to ₹10 lakh, so it can't touch the main paper
account, and the main account's risk limits don't apply to it. Like everything in ZILLERS, it never sends a real order.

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

The settings are under `momentum` in [`config/india.json`](../config/india.json).

## How it did on past prices

NSE's daily files, 13 May 2024 to 14 December 2026, with all charges and 0.1% lost on every fill:

| | Momentum rules | NIFTY 50 |
| --- | --- | --- |
| A year, on average | +12.2% | +6.4% |
| Worst fall from a peak | −26.7% | −15.8% |
| 2024, from May | +14.6% | +7.0% |
| 2025 | −7.1% | +10.5% |
| 2026, to 14 December | +26.5% | −0.8% |

40% of its 156 trades made money.

**This is weak evidence, and it can be luck:**

- The rules need a share's sector, and the sector list is today's. Shares that have left the exchange since are mostly missing from
  it, which flatters the result. Without that rule, and so with those shares, it is 10.8% a year, with a loss of 14.3% in 2025.
- Holding the same 200 shares in equal parts made 11.5% a year, so most of the gain came from the shares it chose among, not from
  the ranking.
- 21% of portfolios picked at random from the same shares, under the same rules, did better.
- The lead over the NIFTY 50 is 5.2 points a year, but with so few years the true figure could lie anywhere between −11 and +21.
- After short-term capital gains tax about 9.8% a year remains, against 5.6% for the index. If fills lose 0.5% instead of 0.1%, it is
  8.1% before tax.
- The NIFTY 50 figures leave out dividends, and so do the portfolio's.

The rules were tested as they came. Nothing was adjusted to make the result look better.

The finished wallet was also driven through the same history day by day, from November 2023. It made the same 188 trades as the
simulation and ended with the same 12 shares.

## Where it comes from

- The ranking is Andreas Clenow's, from *Stocks on the Move* (2015).
- The rules and settings are from [pull request 6](https://github.com/ekanth14/zien-quant/pull/6) by
  [chethanchintu](https://github.com/chethanchintu), as are the ideas for the radar on the Flow page and for filling paper orders from
  the order book. They were written again in Rust for ZILLERS. The Python version in `india_terminal/` is the reference, and the
  tests compare the two.

This is research software, not investment advice.
