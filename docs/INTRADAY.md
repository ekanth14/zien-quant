# The intraday book

A second paper book for trades that end the same day. It can also sell first and buy back later (a short sale), and it uses margin.
You start and stop it on the [Bots page](http://127.0.0.1:8900/bots). It has its own wallet of ₹50,000 to ₹10 lakh and its own limits, so
it can't touch the main paper account. No real order is ever sent.

The idea, the rules and their settings come from pull request 6 by chethanchintu.

> **On past prices every rule lost money after charges.** Treat the book as an experiment.

| Rule | Side | Trades | Won | Before charges | After charges |
| --- | --- | --- | --- | --- | --- |
| EMA 9/21 | Buy first | 3,824 | 46% | +0.02% | −0.08% |
| EMA 9/21 | Sell first | 10,954 | 45% | +0.02% | −0.08% |
| Volatility breakout | Buy first | 1,102 | 45% | +0.01% | −0.09% |
| Volatility breakout | Sell first | 5,582 | 43% | 0.00% | −0.10% |
| Falling first bar | Sell first | 1,803 | 42% | +0.02% | −0.08% |
| Failed rally | Sell first | 216 | 49% | +0.03% | −0.07% |

The figures are averages per trade: 23,481 trades in 110 shares, on the 15-minute prices from 23 December 2025 to 23 December 2026.
Each trade starts at the next bar's opening price, loses 0.02% on every fill and is worth ₹2 lakh.

**What this test can't show:** it has no AI, which must agree to every real trade of the book, and no order book, so breakouts count as
if the book leaned their way. It also takes every signal, while the book holds six positions at most. When a bar touches both the stop and
the target, the stop counts.

## The rules

- **Both ways:** EMA 9/21 and volatility breakout, as in the main account. A short sale uses their mirror image.
- **Short only, in the morning, closed by 11:00:**
  - *Falling first bar:* the first 15 minutes fall on high volume, and a later bar closes below them.
  - *Failed rally:* a rise of more than 1% over the day's average price turns down.
- **Switched off, because they lost money in the author's tests:** selling a jump at the open that turns, and selling 20-day highs that
  fail.
- Everything is closed by 15:00.

## Doing the opposite

**Trade the opposite**, a button on the Bots page, turns every rule around from the next trade on: what would be bought is sold short, and
the stop and the target swap places. It is off at first. On the same past year this lost 0.10% to 0.14% a trade after charges, and the rules
themselves 0.06% to 0.10% ([why](EXPERIMENTS.md#why-the-rules-are-not-reversed)). **Show it reversed**, the button beside it, trades nothing:
it only shows the book as its mirror image.

## The limits

| Limit | Value |
| --- | --- |
| Loss planned at the stop | 0.5% of the book |
| Shares held | 4 times the book's worth at most |
| Open positions | 6, and 2 in a sector |
| New trades | 25 a day, purchases until 13:00 |
| Pause for the day | after a loss of 5% |
| Pause until you allow it again | 10% below its best |
| Stop guard | three stops within four hours |

- **The margin** comes from Zerodha's public list, fetched once a day. If the list is missing or older than four days, the book uses no
  margin and sells nothing short.
- **A short sale can lose more than planned.** If the price jumps past the stop, the loss is as large as the jump.
- **Every trade is checked twice**, in Rust and in OCaml, by the same limits as the main account. A short sale is checked as its mirror
  image.

The settings are under `intraday` in [`config/india.json`](../config/india.json).
