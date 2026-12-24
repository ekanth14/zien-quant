# The fast desk

Eleven intraday rules trade on Kite's live prices, each with its own paper money. The desk hears about every watched share roughly once a
second and answers within about a second of what it hears.

It's **off** until you start it on the [Bots page](http://127.0.0.1:8900/bots). It can't touch the main paper account, and no real order is
ever sent.

> **No rule reliably paid for its charges on past prices.** Of the five that could be tested, none came out ahead by more than chance
> can explain. Treat the desk as an experiment.

## Why this isn't high-frequency trading

Banks and trading firms keep their computers inside the exchange and react within millionths of a second. A private account gets a price
update about once a second, so it can't win by speed. Charges also rule out very short trades. A purchase and a sale of ₹2 lakh cost about
0.06% together, before any slippage. This is how often a trade has to win just to break even:

| Held for | Share of trades that must win |
| --- | --- |
| 1 minute | more than all of them |
| 5 minutes | 85% |
| 15 minutes | 70% |
| 1 hour | 60% |
| 2 hours | 57% |

The figures come from 20 shares on 24 December 2026. So the desk is quick to act, but its trades last from minutes to hours.

## The rules

| Rule | What it does | Trades | Won | After charges | Margin of error |
| --- | --- | --- | --- | --- | --- |
| Opening drive | With the price when it leaves the range of a busy first quarter hour | 677 | 46% | +0.00% | ±0.08 |
| Gap that runs on | Buys a share that opens well above yesterday's close and keeps rising | 150 | 52% | +0.19% | ±0.45 |
| Break of yesterday's range | With the price when it passes yesterday's high or low on a busy day | 264 | 48% | +0.02% | ±0.11 |
| Stronger than the market | With a share that moves much further than the NIFTY 50 in the same direction | 1,304 | 44% | −0.02% | ±0.05 |
| Rush in the first five minutes | Buys when the price passes the high of a first five minutes as busy as a usual quarter hour | 175 | 47% | +0.07% | ±0.27 |
| Order book pressure | With the side that wants far more shares, if the price already moves that way | – | – | not tested | – |
| Burst with the order book | With a sudden burst of trading, if the order book agrees | – | – | not tested | – |
| Quiet break with the order book | With the price when it leaves a quiet hour, if the order book agrees | – | – | not tested | – |
| Order flow | With the side whose best offers keep growing for a minute, if the price already moves that way | – | – | not tested | – |
| Buyers or sellers in a hurry | With a busy minute in which most trades hit the other side's price | – | – | not tested | – |
| Hidden large order | Against heavy one-sided trading that fails to move the price for three minutes | – | – | not tested | – |

The last three don't wait for the end of a minute: they're asked again at every price update. Their limits were chosen on 40 recorded minutes
so that each rule finds about 20 signals a day. Nobody knows yet whether those signals make money.

The figures are averages per trade from 1 September to 23 December 2026, on one-minute prices of 70 shares. The margin of error is twice the
standard error of the daily averages. The shares were the most traded of the quarter before the test year, and each rule's stop, target and
time limit were chosen on the days from 16 January to 31 August 2026.

**What this test can't show:**

- Nineteen rules were tested in both directions. These five were kept after seeing the result, so their figures flatter them.
- The first-five-minutes rule was the best of eight added on 24 December 2026. It just missed the bar set beforehand, and the other seven did
  worse, so only this one was added.
- History has no order books, so the six rules about them are untested. Without the order book, bursts and quiet breaks lost money on
  average.
- The gap between buyers and sellers isn't in the figures.

The other rules did worse. Pullbacks to the day's average, quiet breaks and afternoon trends clearly lost money.
So did moves beyond the usual for the time of day, failed breaks of yesterday's or the opening range, returns across the day's average, and
shares that lag behind the market. Breaks of a quiet first hour and bets against one huge minute lost too, but within chance.

## How it trades

- A trade risks 0.3% of the rule's money, charges and spread included, and is worth 25% of it at most.
- A rule holds four shares at most, never borrows, and stops for the day after losing 2%.
- Nothing is opened after 14:30, and everything is closed at 15:00.
- It trades the shares that the bots watch, if Zerodha allows them intraday and buyers and sellers are within 0.06% of each other.
- An order fills from the first order book that arrives after the decision, usually within a second. It takes a quarter of the visible
  orders at most and pays 0.02% extra on every fill except at a target.
- A stop is seen on one price update and filled on a later one, because a real order would be on its way in between.
- It never asks the AI, which needs about 11 seconds.

It needs the paper fleet to run with [Kite](KITE_CONNECTION.md) as the data provider. If the live prices stop, the desk connects again, and
the fleet's own price checks watch the open positions meanwhile. The settings are under `fast` in
[`config/india.json`](../config/india.json).

## The recorded prices

While the desk runs, it saves every price update to `work/runtime/ticks`: time, share, price, volume, best buyer and seller, and how many
shares both sides want, in all and at the best price. Files older than 60 days are deleted. After some weeks they make it possible to test
the order-book rules on the past. To save nothing, set `record` to `false`.

## Repeat the test

The first command reads a year of prices from Kite and takes about 13 minutes. The second compares all nineteen rules, and the third updates
the figures on the Bots page.

```powershell
work\india-venv\Scripts\python.exe -m india_terminal.fast_study --download
```

```powershell
work\india-venv\Scripts\python.exe -m india_terminal.fast_study --search
```

```powershell
work\india-venv\Scripts\python.exe -m india_terminal.fast_study
```
