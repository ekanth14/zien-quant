# Experiments and refused signals

## Experiments

Five changes to how the main paper account trades. All are **off**. An administrator can switch each one on or off on the
[System page](http://127.0.0.1:8900/system). The ideas come from pull request 6 by chethanchintu, and nobody has shown that they help.

| Experiment | What it does | Intraday | Delivery |
| --- | --- | --- | --- |
| Without any | | −0.10% | −0.26% |
| Enough gain after charges | Refuses a trade that would gain less at its target than it would lose at its stop, both after charges | −0.09% | −0.26% |
| One limit for all open trades | Refuses or shrinks a trade when all positions together could lose more than 1.5% at their stops | not tested | not tested |
| Levels from the stock's own range | Stop 1.2 times the average range away, or under the last low if that is further; target twice as far | −0.07% | −0.15% |
| Stop that follows the price | Once a trade is up by its first risk, the stop stays 2.5 average ranges below the latest high | −0.10% | −0.25% |
| Let strong risers run on | Moves target and stop up when a delivery share nears its target on a strong rise | – | −0.26% |

The last two columns show the average result per trade after charges: 13,871 intraday and 12,192 delivery trades of the account's two price
rules in 160 shares, from 30 December 2025 to 22 December 2026. **The rules lost money with every experiment, too.** The test has no AI,
no order book and no limit on open positions, so it can't judge the second experiment.

- A switch counts from the next trade. The stop and target experiments also move positions that are already open.
- A stop only ever moves up.
- Every risk limit still applies.

The settings are under `experiments` in [`config/india.json`](../config/india.json). To repeat the test on your own prices:

```powershell
work\india-venv\Scripts\python.exe -m india_terminal.experiments
```

## What the refused signals would have made

The [P&L page](http://127.0.0.1:8900/pnl) follows every signal that the main account refused, as if it had been bought as planned, and
groups the results by the reason. A minus sign means that the refusal saved money.

It takes many trading days until these figures mean anything. They leave out signals that were refused before they had a stop and a target.

## Intraday trades that missed their closing time

Intraday trades must be closed at 15:00. If prices are missing just then, for example because the internet is down, ZILLERS settles them
later from that day's one-minute prices: at the first price after the stop, the target or 15:00 was due, whichever came first. Without
those prices the position stays open, and ZILLERS keeps trying. This covers the main account, the intraday book, the Big
Player Bot and the [fast desk](FAST_DESK.md).
