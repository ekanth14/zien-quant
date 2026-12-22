# Big Player Paper Bot: how to use it

The panel is on the **Flow** page, directly below Big Player Radar and above Market River. The bot follows the radar's BIG alerts with
virtual money only. It has no route to a broker, and its balance is separate from your two paper books.

**It is switched off.** Nothing trades until you sign in and press **Start paper session**. The research, the test results and
the limits are in [BIG_PLAYER_PAPER_BOT_REPORT.md](BIG_PLAYER_PAPER_BOT_REPORT.md).

## Start, watch, stop

1. Sign in, open **Flow**, press **Start paper session**.
2. Choose the **main rule**: Follow A, Follow B or Fresh run. No rule is chosen for you. All seven rules run side by side on the
   same alerts and prices, each with its own balance, so you lose no comparison by choosing one. The main rule decides which
   balance is shown first and which positions you can close by hand.
3. Type the **opening balance** (virtual rupees). The line at the bottom shows what one trade may use and risk.
4. Press **Start paper session**. Before 14:00 on a trading day it runs today, otherwise on the next NSE trading day. The state
   shows READY, then RUNNING. It stops by itself at the end of that day. Each day needs a new start.

| Button | What it does |
|---|---|
| Pause entries | No new trades. Open positions stay watched. Alerts during the pause are not traded later. |
| Resume entries | Trades alerts again from now on. |
| Close (on a position of the main rule) | Leaves at the next valid price. |
| End session (press twice) | No new trades; every open position closes at its next valid price. |
| HALT (top of the page) | The site's own halt also blocks new entries of this bot. Its open positions stay watched. |

To switch everything off: **End session**, then **Data health → Switch the recorder off**.

## What the tabs show

| Tab | Content |
|---|---|
| Decisions | Every BIG alert with LONG, SHORT or SKIP for each rule. Press an answer for its reason. |
| Positions | Open trades: entry, price now, stop, target, distances, time in the trade, result now, money at risk. |
| Closed trades | Entry, exit trigger and exit as three separate prices and times, charges item by item, result. **Chart** draws the trade. |
| Comparison | All rules on the same alerts: result, average, profit factor, largest fall, costs doubled, by day, stock, side and time. It gives no reading before 30 trades on 10 days. |
| Past alerts | What the rules would have done on recorded alerts and over the past year. Not a forecast. |
| Data health | Each check a new entry depends on. BLOCKED stops new entries. |
| Journal | Everything the bot did, with the time. |

◆ is an alert, ▼ an exit trigger, ● a simulated fill. **Export CSV** saves trades, decisions, summary or journal, for one session
or all of them. Clicking a stock opens its 15-minute order-flow river below.

## The seven rules

| Rule | After BIG UP | After BIG DOWN | Stop | Target | Leaves after |
|---|---|---|---|---|---|
| Follow A | long | short | 0.3 % | 1 % | 60 minutes |
| Follow B | long | short | 0.6 % | 1 % | 60 minutes |
| Reverse A (comparison only) | short | long | 0.3 % | 1 % | 60 minutes |
| Reverse B (comparison only) | short | long | 0.6 % | 1 % | 60 minutes |
| Fresh run (research) | long | short | half the usual daily range | none | square-off 15:00 |
| Fade stretch (research, comparison only) | short | no trade | one usual daily range | none | 60 minutes |
| Smooth run (research, comparison only) | long | short | half the usual daily range | none | square-off 15:00 |

* **Fresh run** trades only while the price is still near the day's average price: less than 0.4 of the stock's usual daily range beyond it.
* **Fade stretch** trades only when the alert candle itself moved at least 0.7 of that range.
* **Smooth run** trades only when the price went there steadily: the net change is at least 0.57 of all one-minute changes in the candle added up.
* The *usual daily range* is the average true range of the last 14 trading days as a share of the price.

## Money and limits

These are the starting values in the form. You can change them, but never beyond the site's own limits.

| Setting | Start value | Meaning |
|---|---|---|
| Opening balance | none, you type it | Virtual money, the same for each rule |
| Risk per trade | 0.25 % | Estimated loss at the stop with charges, spread and slippage |
| Most in one trade | 20 % | Of the opening balance |
| Trades open at once | 5 | Per rule |
| Most in all trades | 100 % | No borrowed money; a short sets aside its full value too |
| Daily loss limit | 2 % | New entries stop, open trades stay watched |
| Slippage per side | 0.02 % (2 bp) | Added to every simulated market fill |
| Widest spread | 0.10 % (10 bp) | The site's own limit; you can only go lower |
| Share of the visible order book | 25 % | A trade never takes more |
| Square-off time | 15:00 | The site's intraday square-off; you can only go earlier |
| Skip an alert with less than a full hour left | yes | The last entry is then 14:00 |

A stock can have one open trade per rule. A second alert on it is skipped, and a trade is never turned around.

## How a trade is simulated

* **Entry:** the first valid price strictly later than the alert and at most 45 seconds after it. A purchase pays the ask, a short sale gets
  the bid, plus slippage, rounded to the worse tick. The time written down is when the bot acted, never the time of the alert.
* **Stop:** when the stock trades at or beyond the stop after the entry, the bot leaves at the other side of the book at that moment.
  That can be worse than the stop price. The difference is shown.
* **Target:** a waiting limit order. A trade exactly at the target is only a touch. It fills when a trade goes beyond it or somebody is
  waiting on the other side at that price.
* **Time:** after 60 minutes, or at the square-off if that comes first.
* **No valid price, no fill.** The exit stays open and visible until a fresh price comes.

Prices arrive every 30 seconds, so a stop or target touched for a moment between two prices can be missed.

## Common reasons for SKIP

| Reason | Meaning |
|---|---|
| too little in the order book | Less than ₹5 lakh visible on the thinner side. This is the site's own minimum and the most common reason. |
| too late in the day | Less than a full hour before the square-off |
| no buyers or no sellers | The stock is locked at its price limit |
| the condition of a research rule | For example "the price had already run 0.62 of the stock's usual daily range past the day's average price" |
| NSE surveillance, not on the MIS list, turnover or price too low | The site's normal entry checks |
| no valid quote within 45 s | The price came too late or was not usable. The text says what was wrong. |

## When something goes wrong

| What you see | What to do |
|---|---|
| **NEEDS A PRICE** | The market closed before a valid exit price came. Open **Positions**, type the stock's price, press **Settle at this price**. No new session can start before that. |
| Prices are old, or "recorder off" | Look at **Data health**. The radar's feed must run (09:15 to 15:30) and the recorder must be on. |
| The Mac slept or the server stopped | On restart the bot picks up its open trades. A stop or target passed meanwhile is written down as seen late; no fill is invented. |
| "No trading day in the next two weeks" | The 2027 NSE holidays are not in the site's calendar yet. |

## Files

| What | Where (inside `~/ZillersIndia`) |
|---|---|
| Sessions, decisions, trades, journal | `work/runtime/bigbot.db` |
| Copied alerts and prices (prices are kept 180 days) | `work/runtime/bigbot_stream.db` |
| Recorder switch | `work/runtime/bigbot_recorder.on` |
| Scored past alerts | `work/runtime/bigbot_study.json` |

These files belong to the bot alone. No other part of the site reads or changes them, and deleting them affects nothing else.

To score past alerts again, press **Past alerts → Run again on the latest data** (about 20 seconds), or run:

```bash
cd ~/ZillersIndia && venv/bin/python -m india_terminal bigbot-study
```

How to remove the bot completely: see "Roll back" in the report.
