# The Big Player Bot

Does it pay to follow a sudden burst of buying, or to bet against it? This bot tries both at the same time. When a 15-minute bar ends with
one of the strongest alerts on the [Flow page](http://127.0.0.1:8900/flow), seven rules each decide for themselves, at the same prices and
each with its own paper money.

It's **off** until you start it on the [Bots page](http://127.0.0.1:8900/bots). It can't touch the main paper account, and no real order is
ever sent. The idea and the rules come from pull request 6 by chethanchintu.

> **The four plain rules clearly lost money on past prices.** Two others came out slightly ahead, but by too little to rule out chance.

| Rule | What it does | Trades | Won | After charges | Margin of error |
| --- | --- | --- | --- | --- | --- |
| Follow A | With the alert, stop 0.3% away | 795 | 22% | −0.15% | ±0.05 |
| Follow B | With the alert, stop 0.6% away | 795 | 36% | −0.16% | ±0.07 |
| Reverse A | Against the alert, stop 0.3% away | 795 | 23% | −0.15% | ±0.05 |
| Reverse B | Against the alert, stop 0.6% away | 795 | 34% | −0.20% | ±0.07 |
| Fresh run | With the alert, if the price is still near the day's average | 294 | 45% | +0.05% | ±0.26 |
| Fade stretch | Sells short after a very large rise in one bar | 165 | 55% | +0.26% | ±0.38 |
| Smooth run | With the alert, if the price moved almost straight | – | – | not tested | – |

The figures are averages per trade, from 1,210 strong alerts in 177 shares between 18 December 2025 and 11 December 2026. The margin of
error is twice the standard error of the daily averages.

**What this test can't show:** it knows no order books, so the gap between buyers and sellers isn't in it, and real results would be a
little worse. When a bar touches both the stop and the target, the stop counts. Smooth run needs one-minute prices, which the archive lacks.

## How it trades

- A trade risks 0.25% of the rule's money, charges and spread included, and is worth 20% of it at most.
- A rule holds five shares at most, never borrows, and stops for the day after losing 2%.
- Nothing is opened after 14:00, and everything is closed at 15:00. The first four rules and Fade stretch close after an hour at the latest.
- It trades only shares that Zerodha allows intraday, when buyers and sellers are within 0.1% of each other.
- It takes a quarter of the visible orders at most and pays 0.02% extra on every fill except at a target.
- It never asks the AI.

It needs the paper fleet to run, because the fleet collects the prices and alerts. The settings are under `bigplayer` in
[`config/india.json`](../config/india.json). To repeat the test on your own prices:

```powershell
work\india-venv\Scripts\python.exe -m india_terminal.bigplayer
```
