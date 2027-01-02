# Experiments and refused signals

## Experiments

Seven changes to how the main paper account trades. All are **off**. An administrator can switch each one on or off on the
[System page](http://127.0.0.1:8900/system). The ideas come from pull request 6 by chethanchintu, and nobody has shown that they help.

| Experiment | What it does | Intraday | Delivery |
| --- | --- | --- | --- |
| Without any | | −0.10% | −0.26% |
| Buy only early in the day | Buys nothing from 13:00 on, and no intraday trade that would gain less than 1.15 times what it risks | −0.10% | −0.27% |
| Enough gain after charges | Refuses a trade that would gain less at its target than it would lose at its stop, both after charges | −0.09% | −0.26% |
| One limit for all open trades | Refuses or shrinks a trade when all positions together could lose more than 1.5% at their stops | not tested | not tested |
| Levels from the stock's own range | Stop 1.2 times the average range away, or under the last low if that is further; target twice as far | −0.07% | −0.16% |
| Stop that follows the price | Once a trade is up by its first risk, the stop stays 2.5 average ranges below the latest high | −0.10% | −0.26% |
| Let strong risers run on | Moves target and stop up when a delivery share nears its target on a strong rise | – | −0.26% |
| Let strong risers ride | Once, when a share nears its target on a strong rise, the target moves up by twice the first risk, and a stop follows the price | −0.10% | −0.26% |

The last two columns show the average result per trade after charges: 14,023 intraday and 12,327 delivery trades of the account's two price
rules in 160 shares, from 30 December 2025 to 29 December 2026. **The rules lost money with every experiment, too.** The test has no AI,
no order book and no limit on open positions, so it can't judge the limit for all open trades.

- A switch counts from the next trade. The stop and target experiments also move positions that are already open.
- A stop only ever moves up.
- Every risk limit still applies.

The settings are under `experiments` in [`config/india.json`](../config/india.json). To repeat the test on your own prices:

```powershell
work\india-venv\Scripts\python.exe -m india_terminal.experiments
```

## Why the rules are not reversed

Someone who loses money may think that doing the opposite would win. On past prices it doesn't. You can still watch it on paper: the
[intraday book](INTRADAY.md#doing-the-opposite) has a switch for it. These are average results per trade after
charges, for the same signals as they are and turned around, measured on 29 December 2026:

| Where | Trades | As it is | Turned around |
| --- | --- | --- | --- |
| Main account, delivery, EMA 9/21 | 10,470 | −0.24% | −0.38% |
| Main account, delivery, breakout | 4,477 | −0.27% | −0.36% |
| Main account, intraday, EMA 9/21 | 10,488 | −0.09% | −0.12% |
| Main account, intraday, breakout | 4,479 | −0.10% | −0.11% |
| Intraday book, six rule and side pairs | 22,790 | −0.06% to −0.10% | −0.10% to −0.14% |
| Fast desk, nineteen rules | 23,231 | −0.14% to +0.02% | −0.04% to −0.41% |

Before charges the rules make almost nothing, between −0.08% and +0.07% a trade. So turning them around earns nothing either, and the
charges stay the same: about 0.1% for an intraday trade and 0.3% for delivery, with slippage. The rules lose because of the charges, not because
they point the wrong way.

The [momentum portfolio](MOMENTUM.md) turned around, buying the steadiest fallers instead of the steadiest risers, made 7.9% a year from 2019
to 2026. As it is, it made 26.5%, and the NIFTY 50 made 11.6%.

## What the refused signals would have made

The [P&L page](http://127.0.0.1:8900/pnl) follows every signal that the main account refused, as if it had been bought as planned, and
groups the results by the reason. A minus sign means that the refusal saved money.

It takes many trading days until these figures mean anything. They leave out signals that were refused before they had a stop and a target.

Below it stands **Is the AI worth asking?** It follows every signal the AI was asked about, also those that a limit refused afterwards,
and compares its yes with its no. It needs 20 ended signals for each answer.

## Shares held overnight

A share keeps the last price that the bots saw. If they stop before the close, that price is old. ZILLERS therefore values delivery shares
at NSE's official closing price once the day's file is out, for every session that the bots missed. It changes what the account is worth,
never what it holds.

## Intraday trades that missed their closing time

Intraday trades must be closed at 15:00. If prices are missing just then, for example because the internet is down, ZILLERS settles them
later from that day's one-minute prices: at the first price after the stop, the target or 15:00 was due, whichever came first. Without
those prices the position stays open, and ZILLERS keeps trying. This covers the main account, the intraday book, the Big
Player Bot and the [fast desk](FAST_DESK.md).
