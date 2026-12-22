# Big Player Paper Bot: final report

22 December 2026. How to use the panel: [BIG_PLAYER_PAPER_BOT.md](BIG_PLAYER_PAPER_BOT.md).

## 1. In short

* **The bot is built, installed and switched off.** It sits on the Flow page below Big Player Radar and above Market River. No paper session has ever been started on your site.
* **The earlier research is reproduced exactly:** all 33 alerts, both stops, all four rules and the six results that change with the stop.
* **The four original rules lose money after costs.** Over a year of alerts, each one lost in all three periods: 0.18 % to 0.30 % of the trade value per trade.
* **I tried about 260 variations and other ideas.** One new rule you can choose, *Fresh run*, stayed above zero in all three periods of the year. It is **not proven**: a second test on one-minute prices lost money in September and October, and a few big winners carry the result.
* **Two more research rules run beside it for comparison only.** They cannot be chosen as the main rule.
* **All tests so far are offline.** The bot has not seen a live market yet. The earliest chance is 23 December, 09:15.
* **Nothing else on the site was changed:** not your two paper books, their balances, the radar's rules or the running fleet.

## 2. What was installed

New files in `~/ZillersIndia`:

| File | Purpose |
|---|---|
| `india_terminal/bigbot_rules.py` | All arithmetic: levels, touches, fills, position size, results |
| `india_terminal/bigbot.py` | The paper engine, its database and your commands |
| `india_terminal/bigbot_tap.py` | One-way recorder between the radar's feed and the bot |
| `india_terminal/bigbot_research.py` | Scores past alerts and replays recorded days through the engine |
| `india_terminal/bigbot_ideas.py` | One-minute test, clues for continuing or turning back, other ideas |
| `india_terminal/bigbot_view.py` | What the panel shows, and the CSV files |
| `india_terminal/static/bigbot.js` | The panel |
| `tests/test_bigbot*.py` (6 files), `tests/fixtures/bigbot/original_33.json` | 159 tests and the 33 original price paths |
| `docs/BIG_PLAYER_PAPER_BOT.md`, `docs/BIG_PLAYER_PAPER_BOT_REPORT.md` | Guide and this report |

Changed files, additions only:

| File | Addition |
|---|---|
| `india_terminal/radarfeed.py` | Hands each finished snapshot and scan to the recorder. If the recorder fails, the feed carries on. |
| `india_terminal/__main__.py` | The bot's web routes, its process and two commands |
| `india_terminal/static/flow.html` | The panel's place and its styles |

The originals are in `~/ZillersIndia/work/backup-before-bigbot-2026-12-22/`.

## 3. How the data flows

```
Upstox quotes, one request every 30 s (the radar's own; the bot asks for nothing extra)
   └─ radarfeed.py ──► Big Player Radar, unchanged
         └─ bigbot_tap.py  one-way copy, only while the recorder is on ──► bigbot_stream.db
                └─ bigbot.py  its own process, only while a session is open ──► bigbot.db
                       └─ bigbot_view.py ──► the panel and the CSV files
past alerts (read only) ──► bigbot_research.py + bigbot_ideas.py ──► bigbot_study.json ──► Past alerts tab
```

* Nothing flows back. The radar never reads the bot, and no trading part of the site reads it. Tests check this.
* The bot's code contains no order route, no broker module and no network access. Tests check this too.
* It reads the site's halt switch, NSE's surveillance list, the intraday (MIS) list and the exchange calendar, and changes none of them.
* An alert's strength is written down when it is first seen and never replaced. This matters: the candle archive keeps growing, and rebuilt strengths can differ.

`bigbot.db` holds sessions, one balance per rule, alerts, decisions, positions, fills, the balance over time and the journal. Every step is one transaction, so a crash leaves no half trade.

## 4. Rules and formulas

**Which alerts count.** The radar's own BIG decision: at least 1 % against the market, Z of at least 8 in the alert's direction and at least 6 times the usual volume. It must have been recorded 0 to 60 seconds after its bar closed, while the session was accepting entries. WATCH and PEAK never count.

**The seven rules**

| Rule | After BIG UP | After BIG DOWN | Stop | Target | Leaves after |
|---|---|---|---|---|---|
| Follow A | long | short | 0.3 % | 1 % | 60 minutes |
| Follow B | long | short | 0.6 % | 1 % | 60 minutes |
| Reverse A (comparison only) | short | long | 0.3 % | 1 % | 60 minutes |
| Reverse B (comparison only) | short | long | 0.6 % | 1 % | 60 minutes |
| Fresh run (research) | long | short | half the usual daily range | none | square-off 15:00 |
| Fade stretch (research, comparison only) | short | no trade | one usual daily range | none | 60 minutes |
| Smooth run (research, comparison only) | long | short | half the usual daily range | none | square-off 15:00 |

Reverse A, Reverse B, Fade stretch and Smooth run cannot be chosen as the main rule. A stop or target that a price exactly touches counts. When both could apply, the stop is tested first.

With *d* = +1 for long and −1 for short, *E* the entry price, *s* the stop and *g* the target:

| Quantity | Formula |
|---|---|
| Move in % | 100 × d × (P / E − 1) |
| Stop price, target price | E × (1 − d × s), E × (1 + d × g) |
| Example at ₹100 | long: target ₹101, stop ₹99.70 or ₹99.40. Short: target ₹99, stop ₹100.30 or ₹100.60 |
| Rounding | Both levels move away from the entry to the next tick. This changes no outcome. |
| Usual daily range (ATR) | average over the 14 trading days before the alert's day of max(high − low, \|high − previous close\|, \|low − previous close\|) / previous close. Days of 25 % or more are left out (splits). |
| Fresh run's condition | d × (close / average price of the day − 1) / ATR < 0.4 |
| Fade stretch's condition | (close / open of the alert candle − 1) / ATR ≥ 0.7, only after BIG UP |
| Smooth run's condition | d × (net change in the candle) / (all its one-minute changes added up) ≥ 0.57, with at least 13 of the 15 minutes |

**An entry needs all of this.** Otherwise the alert is a SKIP with its reason.

| What | Limit |
|---|---|
| Alert | seen 0 to 60 s after its bar closed, read by the bot at most 45 s later |
| Price | strictly later than the alert, at most 45 s after it, used within 10 s of its arrival |
| The stock trades | last trade at most 60 s old |
| Order book | bids and offers present and not crossed, spread at most 0.10 %, at least ₹5 lakh visible on the thinner side |
| Stock | share price from ₹50, last session's turnover from ₹25 crore, normal EQ series, on the intraday (MIS) list, not under NSE surveillance |
| Price limits of the day | stop and target both fit inside them |
| Market | open, no halt, and at least 20 % of the radar's stocks traded in the last minute |
| Account | no open trade in this stock, a free place, money left, daily loss limit not reached, before the last entry time |

**Fills**

| Step | Simulated price |
|---|---|
| Entry | Visible order book on the side it must cross, level by level, plus 2 bp slippage, rounded to the worse tick |
| Stop and time exit | The same on the other side, at the first fresh quote |
| Target | The target price, once a trade goes beyond it or someone waits on the other side there. An exact touch is not a fill. |
| No fresh price | No fill. An exit needs a trade at most 120 s old. If none comes before the close, the position stays UNRESOLVED until you type a price. |

**Position size.** The largest whole number of shares that fits every limit at once:

* estimated loss at the stop (price loss + half the spread + slippage + charges of both legs) ≤ opening balance × risk %
* value ≤ opening balance × most in one trade %, and ≤ what is left of the limit for all trades
* value + charges ≤ free funds (a short sets aside its full value)
* shares ≤ 25 % of the visible quantity on the thinner side

**Result.** Gross = d × shares × (exit − entry). Net = gross − brokerage, STT, exchange fee, SEBI fee, stamp duty and GST of both legs, from the site's own charge table. Each session stores the version of that table.

**Costs in the tests on past alerts:** 0.1727 % of the trade value per round trip = 0.0827 % charges on a ₹1 lakh order + 0.05 % spread + 2 × 0.02 % slippage.

**Break-even.** The share of trades that must reach the 1 % target before the stop is (s + c) / (s + 1 %), where c is the cost:

| Stop | Without costs | With costs | Seen in the 33 original alerts |
|---|---:|---:|---:|
| 0.3 % | 23.1 % | 36.4 % | 30.3 % (10 of 33) |
| 0.6 % | 37.5 % | 48.3 % | 48.5 % (16 of 33) |

## 5. The earlier research, reproduced

I checked the supplied files, then rebuilt the same results from your own recorded prices.

| Check | Result |
|---|---|
| 33 price paths, 3,985 prices, 66 + 132 outcomes in the CSV files | no difference |
| Follow A (0.3 % stop) | 22 stops, 10 targets, 1 time exit |
| Follow B (0.6 % stop) | 16 stops, 16 targets, 1 time exit |
| Alerts whose result changes with the wider stop | 6: VMM, SHREEJISPG, RVNL, GREAVESCOT, CUB, PARAGMILK |
| Reverse A and Reverse B, recomputed from the prices, not by flipping signs | 24 / 8 / 1 and 19 / 11 / 3 (stop / target / time) |
| 447 alert windows from your databases | same counts for all six stop and target pairs |
| 837-alert study (±1 % and ±1.5 %) | same counts |

Three things the original text did not say, or that differ:

* A full hour must end by 15:30:00. Without this rule I got 455 windows and 35 BIG alerts instead of 447 and 33.
* The 837-alert study leaves out the closing-auction windows. With them there are 883.
* Your candle archive has grown since. Rebuilding strengths today moves some alerts across the BIG limit, and one end price (PATANJALI) is now 352.5 instead of 352.3. This is why the bot writes the strength down at the first sight.

## 6. Results

All results below are averages per trade after costs, as a share of the trade value, with the number of trades in brackets. They were scored on 22 December with prices up to 15:30.

### 6.1 A year of 15-minute candles (1,903 BIG alerts)

The research rules were chosen on the first period only. The later two periods only checked them.

| Rule | Chosen on: 19 Dec 2025 to 31 Aug 2026 | Checked on: 1 Sep to 30 Nov 2026 | Final check: 1 to 22 Dec 2026 |
|---|---:|---:|---:|
| Follow A | −0.22 % (641) | −0.21 % (478) | −0.23 % (251) |
| Follow B | −0.22 % (641) | −0.18 % (478) | −0.18 % (251) |
| Reverse A | −0.20 % (641) | −0.23 % (478) | −0.26 % (251) |
| Reverse B | −0.24 % (641) | −0.30 % (478) | −0.29 % (251) |
| Fresh run | +0.15 % (214) | +0.03 % (181) | +0.42 % (72) |
| Fade stretch | +0.20 % (135) | −0.23 % (94) | −0.01 % (59) |

When a candle touched both the stop and the target, it counts as a stop. Smooth run needs one-minute prices, so it is missing here.

The original rules' losses are more than bad luck: t lies between −3.3 and −11.4 in every period. Fresh run's gains can be luck:

| Fresh run, harder tests | Chosen on | Checked on | Final check |
|---|---:|---:|---:|
| As scored | +0.15 % | +0.03 % | +0.42 % |
| Costs doubled | −0.03 % | −0.15 % | +0.25 % |
| Without its three best trades | 0.00 % | −0.07 % | −0.10 % |
| Per ₹1 risked | +₹0.04 | −₹0.02 | +₹0.16 |
| t (2 or more is hard to get by luck) | 1.11 | 0.19 | 1.29 |

### 6.2 One-minute candles, a second and smaller test (392 alerts)

| Rule | 1 Sep to 31 Oct | November | 1 to 22 December |
|---|---:|---:|---:|
| Follow A | −0.17 % (113) | −0.22 % (106) | −0.14 % (93) |
| Follow B | −0.20 % (113) | −0.13 % (106) | −0.13 % (93) |
| Reverse A | −0.10 % (113) | −0.21 % (106) | −0.18 % (93) |
| Reverse B | −0.17 % (113) | −0.27 % (106) | −0.29 % (93) |
| Fresh run | −0.53 % (43) | +0.42 % (32) | +0.74 % (21) |
| Fade stretch | +0.03 % (24) | −0.24 % (32) | +0.29 % (17) |
| Smooth run | +0.28 % (56) | +0.42 % (63) | +0.03 % (53) |

Fresh run did **not** hold here in September and October. Smooth run was above zero each time, but its condition was found on these same alerts, and 172 trades are far too few.

### 6.3 Recorded 30-second prices

The samples are never pooled. "Per ₹1 risked" compares trades of equal risk. The research rules without a target can only end by stop or time.

**Original research sample, 17 to 21 December (40 BIG alerts; left out: 7 (less than an hour before the close))**

| Rule | Scored | Stop first | Target first | Time over (up / down / flat) | Before costs | After costs | Costs doubled | Per ₹1 risked | Won |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Follow A | 33 | 22 | 10 | 1 (1 / 0 / 0) | +0.04 % | −0.13 % | −0.31 % | −₹0.44 | 33.3 % |
| Follow B | 33 | 16 | 16 | 1 (1 / 0 / 0) | +0.20 % | +0.03 % | −0.14 % | +₹0.05 | 51.5 % |
| Reverse A | 33 | 24 | 8 | 1 (1 / 0 / 0) | −0.04 % | −0.21 % | −0.38 % | −₹0.69 | 27.3 % |
| Reverse B | 33 | 19 | 11 | 3 (3 / 0 / 0) | −0.02 % | −0.19 % | −0.36 % | −₹0.32 | 42.4 % |
| Fresh run | 5 | 1 | 0 | 4 (2 / 2 / 0) | +0.57 % | +0.40 % | +0.22 % | +₹0.28 | 40 % |
| Fade stretch | 11 | 0 | 0 | 11 (6 / 5 / 0) | +0.63 % | +0.46 % | +0.29 % | +₹0.24 | 54.5 % |
| Smooth run | 15 | 6 | 0 | 9 (5 / 3 / 1) | +0.02 % | −0.15 % | −0.32 % | −₹0.13 | 26.7 % |

**Newer days, 21 to 22 December (52 BIG alerts; left out: 2 (prices missing in the hold), 6 (less than an hour before the close))**

| Rule | Scored | Stop first | Target first | Time over (up / down / flat) | Before costs | After costs | Costs doubled | Per ₹1 risked | Won |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Follow A | 44 | 26 | 14 | 4 (2 / 0 / 2) | +0.13 % | −0.04 % | −0.21 % | −₹0.14 | 36.4 % |
| Follow B | 44 | 20 | 16 | 8 (4 / 2 / 2) | +0.15 % | −0.02 % | −0.20 % | −₹0.04 | 45.5 % |
| Reverse A | 44 | 30 | 9 | 5 (2 / 1 / 2) | −0.17 % | −0.35 % | −0.52 % | −₹1.15 | 22.7 % |
| Reverse B | 44 | 26 | 9 | 9 (4 / 3 / 2) | −0.26 % | −0.43 % | −0.61 % | −₹0.72 | 27.3 % |
| Fresh run | 9 | 3 | 0 | 6 (4 / 2 / 0) | +1.72 % | +1.55 % | +1.37 % | +₹0.36 | 44.4 % |
| Fade stretch | 4 | 0 | 0 | 4 (1 / 3 / 0) | −0.13 % | −0.31 % | −0.48 % | −₹0.04 | 25 % |
| Smooth run | 18 | 8 | 0 | 10 (7 / 1 / 2) | +1.00 % | +0.83 % | +0.66 % | +₹0.29 | 38.9 % |

**Earlier days, 8 to 15 December (43 BIG alerts, recording had gaps; left out: 9 (prices missing in the hold), 5 (less than an hour before the close))**

| Rule | Scored | Stop first | Target first | Time over (up / down / flat) | Before costs | After costs | Costs doubled | Per ₹1 risked | Won |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| Follow A | 29 | 20 | 8 | 1 (1 / 0 / 0) | +0.06 % | −0.11 % | −0.29 % | −₹0.38 | 31 % |
| Follow B | 29 | 15 | 10 | 4 (1 / 3 / 0) | +0.03 % | −0.14 % | −0.32 % | −₹0.24 | 37.9 % |
| Reverse A | 29 | 18 | 5 | 6 (6 / 0 / 0) | +0.04 % | −0.13 % | −0.31 % | −₹0.45 | 37.9 % |
| Reverse B | 29 | 13 | 8 | 8 (8 / 0 / 0) | +0.09 % | −0.08 % | −0.25 % | −₹0.13 | 55.2 % |
| Fresh run | 5 | 0 | 0 | 5 (3 / 2 / 0) | +0.77 % | +0.60 % | +0.42 % | +₹0.15 | 60 % |
| Fade stretch | 3 | 0 | 0 | 3 (3 / 0 / 0) | +0.67 % | +0.50 % | +0.32 % | +₹0.17 | 100 % |
| Smooth run | 14 | 1 | 0 | 13 (7 / 6 / 0) | +0.17 % | 0.00 % | −0.18 % | −₹0.05 | 50 % |

* Original sample: a 0.3 % stop was hit in both directions in 13 of 33 hours; a 0.6 % stop was hit in both directions in 2 of 33 hours. In those hours no direction would have worked.
* 16 December is left out: the radar saw alerts up to 14 minutes late that day (9 alerts). Another 25 alerts on other days were seen too late.
* On the newer days Fresh run's gain is one trade: MARSONS, +17 %. Smooth run's is three: RATNAVEER, HUBTOWN and MARSONS, +7 % to +13 %. All of them fell to their daily price limit on 22 December. Without their three best trades both rules lose more than 1 % per trade.

Harder tests on the original sample:

| Rule | As scored | Entry 30 s later | Entry 60 s later | Without locked stocks | Without best day | Without best stock | Without best 3 |
|---|---:|---:|---:|---:|---:|---:|---:|
| Follow A | −0.13 % | −0.13 % | −0.13 % | −0.12 % (1 out) | −0.33 % | −0.20 % | −0.25 % |
| Follow B | +0.03 % | −0.08 % | −0.07 % | +0.06 % (1 out) | −0.31 % | −0.03 % | −0.07 % |
| Reverse A | −0.21 % | −0.11 % | −0.22 % | −0.21 % (0 out) | −0.33 % | −0.28 % | −0.34 % |
| Reverse B | −0.19 % | −0.14 % | −0.34 % | −0.19 % (0 out) | −0.34 % | −0.27 % | −0.32 % |

By direction and time of day, original sample:

| Split | Follow A | Follow B | Reverse A | Reverse B |
|---|---:|---:|---:|---:|
| BIG UP | −0.19 % (25) | +0.06 % (25) | −0.24 % (25) | −0.16 % (25) |
| BIG DOWN | +0.05 % (8) | −0.05 % (8) | −0.12 % (8) | −0.28 % (8) |
| before 11:00 | −0.09 % (12) | −0.25 % (12) | −0.07 % (12) | +0.26 % (12) |
| 11:00 to 13:00 | −0.09 % (15) | +0.12 % (15) | −0.24 % (15) | −0.30 % (15) |
| after 13:00 | −0.33 % (6) | +0.38 % (6) | −0.40 % (6) | −0.80 % (6) |
| first alert of the day | −0.05 % (25) | +0.17 % (25) | −0.19 % (25) | −0.23 % (25) |
| repeated alert | −0.40 % (8) | −0.39 % (8) | −0.27 % (8) | −0.06 % (8) |
| no overlap with an earlier alert | −0.11 % (28) | +0.12 % (28) | −0.19 % (28) | −0.26 % (28) |

With 6 to 28 alerts in a group, none of these differences is reliable. The same tables for the other samples, and by day and stock, are in the panel under **Past alerts**.

### 6.4 Five recorded days through the bot's own engine

Example balance ₹5,00,000 per rule, with every limit and cost. 15, 17, 18, 21 and 22 December.

| Rule | Trades | Won | Before charges | Charges | Result | Of trade value | Largest fall | With twice the spread |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Follow A | 27 | 6 | −₹4,908 | ₹2,222 | −₹7,131 | −0.27 % | ₹8,997 | −₹7,681 |
| Follow B | 27 | 9 | −₹6,126 | ₹2,222 | −₹8,349 | −0.31 % | ₹10,187 | −₹12,167 |
| Reverse A | 27 | 6 | −₹4,684 | ₹2,223 | −₹6,907 | −0.26 % | ₹6,907 | −₹7,468 |
| Reverse B | 27 | 11 | −₹2,252 | ₹2,223 | −₹4,474 | −0.17 % | ₹4,474 | −₹4,759 |
| Fresh run | 8 | 5 | +₹5,838 | ₹477 | +₹5,361 | +1.11 % | ₹1,984 | +₹5,244 |
| Fade stretch | 7 | 5 | +₹2,568 | ₹308 | +₹2,259 | +0.78 % | ₹534 | +₹2,172 |
| Smooth run | 12 | 5 | +₹314 | ₹803 | −₹489 | −0.06 % | ₹7,109 | −₹681 |

These days had no recorded bids and asks, so both are an estimate around the last price. About half of the alerts were refused because less than ₹5 lakh was visible in the order book. That is the site's own minimum, and I did not loosen it.

### 6.5 Will a move carry on or turn back?

Each clue splits the alerts into two halves. The number is how much further the price went *with* the alert in the upper half during the next hour, before costs.

| Clue (more of it means …) | Chosen on | Checked on | Final check | Same way every time |
|---|---:|---:|---:|---:|
| Relative volume: more volume than usual for the time of day | +0.07 % | +0.13 % | −0.41 % | no |
| Strength (Z): a move further outside the stock's usual moves | −0.16 % | −0.41 % | +0.04 % | no |
| Size of the candle: a candle that is large for the stock | −0.52 % | 0.00 % | +0.07 % | no |
| Distance from the average price: a price far from the day's average | −0.50 % | −0.40 % | +0.03 % | no |
| Close at the extreme: a close nearer to the candle's high (UP) or low (DOWN) | −0.07 % | +0.20 % | −0.54 % | no |
| Repeated alert: a second or later BIG alert of the stock that day | −0.17 % | +0.01 % | −0.06 % | no |
| Steady move: a steady way up or down inside the candle | +0.56 % | +0.49 % | +1.36 % | **yes** |
| Buying or selling pressure: more of the candle's volume in minutes that moved the alert's way | −0.53 % | 0.00 % | +1.11 % | no |
| Order book: more shares waiting on the alert's side of the visible book | — | — | −0.45 % | too little data |

Only the steady move pointed the same way in all periods. Eight clues had enough data, and about two of eight would do that by luck alone. Without 22 December, three clues would: the size of the candle and the distance from the average price as well. One more day with 38 alerts changed both.

This weakens two research rules. Fresh run rests on the distance from the average price, Fade stretch on the size of the candle.

### 6.6 Other ideas

| Idea | Prices | Chosen on | Checked on | Final check |
|---|---:|---:|---:|---:|
| Target 1.5 %, stop 0.3 % | 15-minute candles | −0.17 % (641) | −0.20 % (478) | −0.18 % (251) |
| Target 1.5 %, stop 0.6 % | 15-minute candles | −0.16 % (641) | −0.15 % (478) | −0.11 % (251) |
| Target 1.5 %, stop 0.6 %, reversed | 15-minute candles | −0.21 % (641) | −0.27 % (478) | −0.26 % (251) |
| Trailing stop 0.6 % | 15-minute candles | −0.10 % (641) | −0.13 % (478) | +0.14 % (251) |
| Trailing stop, half the daily range | 15-minute candles | −0.15 % (641) | 0.00 % (478) | +0.29 % (251) |
| Confirmed reversal | 15-minute candles | −0.24 % (169) | −0.14 % (101) | +0.28 % (52) |
| Follow B, high volume only | 15-minute candles | −0.21 % (319) | −0.23 % (264) | −0.17 % (161) |
| PEAK LIKELY | one-minute candles | −0.03 % (32) | −0.02 % (20) | −0.39 % (27) |
| PEAK CONFIRMED | one-minute candles | +0.45 % (6) | −0.28 % (3) | −0.14 % (2) |
| Buying or selling pressure | one-minute candles | −0.33 % (56) | +0.44 % (61) | +0.47 % (53) |

None made money in every period. The bot uses none of them.

### 6.7 What paper trading can prove, and when

From how widely the results of single trades scatter, and the number of trades in the five replayed days:

| Question | Trades needed | About |
|---|---:|---:|
| Does Follow B really lose 0.2 % per trade? | 70 | 2 to 3 weeks |
| Is Fresh run's 0.14 % per trade real? | 800 | 2 years |

So a few good weeks of Fresh run would not prove it.

## 7. Outside research

| Source | What it says | What I did with it |
|---|---|---|
| [Kaminski and Lo](https://dspace.mit.edu/handle/1721.1/114876) | If prices move at random, a stop can only lower the average result | A stop cannot rescue a signal, so every rule is compared with its break-even |
| [Lo and Remorov, 2017](https://dspace.mit.edu/handle/1721.1/107017) | Tight stops mostly lose once trading costs are paid | The research rules use wide stops and few exits |
| [Broadie, Glasserman and Kou, 1997](https://ideas.repec.org/a/bla/mathfi/v7y1997i4p325-349.html) | A level watched only now and then is touched less often than one watched all the time | Second test on one-minute highs and lows |
| [Bailey and others on overfitting](https://escholarship.org/content/qt4w1110bb/qt4w1110bb.pdf) | The more variations you try, the better the best one looks by luck | Rules chosen on one period and checked on two others; the number of tries is stated |
| [Zawadowski, Andor and Kertész](https://arxiv.org/abs/cond-mat/0406696) | Extreme moves within a day tend to turn back partly | Fade stretch |
| "Stocks in play" ([summary](https://www.cxoadvisory.com/individual-investing/intraday-trading-of-overactive-stocks-via-opening-range-breakout/), [replication](https://www.quantconnect.com/research/18444/opening-range-breakout-for-stocks-in-play/)) and ["Beat the Market"](https://alexandria.unisg.ch/server/api/core/bitstreams/a99aba00-f967-49b3-aceb-f544dc386e0b/content) | Follow strong moves within the day and stay until the close unless a stop is hit. "Stocks in play" takes the stop from the stock's usual range | The form of Fresh run and Smooth run |
| [Cont, Kukanov and Stoikov](https://arxiv.org/abs/1011.6402), [Gould and Bonart](https://arxiv.org/pdf/1512.03492) | An uneven order book goes with price changes over very short times | Tested as a clue. There is only December data, and one price every 30 seconds is slow for it |
| [Llorente and others](https://www.nber.org/papers/w8312) | Moves on high volume can carry on or turn back, depending on who trades | Tested as a clue: not consistent here |
| [Xiao, Yin and Zhao, 2020](https://econpapers.repec.org/RePEc:bla:jfnres:v:43:y:2020:i:3:p:705-731), [Boudoukh and others](https://www.nber.org/papers/w18725.pdf) | Moves with news carry on more often than moves without | Not used: the site has no news with exact times |
| [SEBI's study, reported by Business Standard](https://www.business-standard.com/markets/news/7-in-10-intraday-traders-in-equity-cash-suffered-losses-in-fy23-sebi-study-124072400975_1.html) | About 7 in 10 intraday traders in shares lost money in 2022-23 | A reminder of the starting point |

I found no peer-reviewed study of single NSE stocks within the day that still made money after costs. The idea behind Smooth run, that steady moves last longer than jumpy ones, is from memory; I did not look its source up.

**Official pages checked:** [Zerodha charges](https://www.zerodha.com/charges) (your charge table matches), [tick sizes](https://zerodha.com/marketintel/bulletin/408151/revision-in-tick-size-for-nse-derivatives-and-cash-segment-from-april-15-2025), [Upstox quotes](https://upstox.com/developer/api-documentation/get-full-market-quote/) and [Upstox request limits](https://upstox.com/developer/api-documentation/rate-limiting/).

**Public projects read for how they simulate fills:** [LEAN](https://www.quantconnect.com/docs/v2/writing-algorithms/reality-modeling/trade-fills/supported-models/equity-model) (Apache 2.0), [hftbacktest](https://hftbacktest.readthedocs.io/en/latest/order_fill.html) (MIT) and [nautilus_trader](https://nautilustrader.io/docs/latest/concepts/backtesting/fill-models/) (LGPL 3.0). No outside code was downloaded, run or copied.

## 8. Your ten points

| Point | Answer |
|---|---|
| 1. Entry and exit timing | Entry only at a price strictly later than the alert, within 45 seconds, stamped when the bot acted. The recorder path and the replay booked the same 135 trades on five days, with times within half a second. |
| 2. Stop and target | Exact decimal arithmetic. Exact touches, gaps, both orders and tick rounding are tested for long and short. |
| 3. Continue or turn back | Nine clues tested (6.5). Only a steady move held, and it could be luck. |
| 4. Volume and order-book pressure | Neither helped reliably. More volume and buying pressure changed sign between periods. The order book was only recorded in December: too little data. |
| 5. Allocation and risk | Section 4. Each rule has its own balance, no borrowed money, and a daily loss limit. |
| 6. Duplicates and overlaps | One decision per alert and rule for ever, one open trade per stock and rule, no turning around. Two workers or eight open tabs cannot book anything twice. |
| 7. No future data | Clues use only what was known at the alert. Fresh run and Fade stretch were chosen on the first period and checked on the later ones. Smooth run was found on the same alerts it is shown on, so it has no clean check yet. |
| 8. Realistic costs | Section 4. Results are also shown with doubled costs and twice the spread. |
| 9. Data connection | One real Upstox request for three stocks went through recorder and bot correctly. Old, missing, one-sided or contradictory prices block an entry. |
| 10. Same conditions | All seven rules see the same alerts and prices with the same settings. The panel also compares only the alerts all four original rules traded. |

## 9. Tests

**Offline**

| Check | Result |
|---|---|
| Whole test suite | 823 tests: 821 passed, 1 skipped, 1 failed. The failure is the known close-marks test (off by ₹2 lakh since 9 December), which you chose to leave. |
| Of these, for the bot | 159 tests, all passed |
| Recorder and worker against the replay, five days | the same 135 trades in side, size, prices, charges and result |
| Panel on a computer and a phone screen, with test copies | every tab, the forms, start, pause, resume, end and the CSV files; no errors on the page |
| Signed out | no rupee amount visible, commands refused; a command from another website is refused |
| Roll back (section 12), tried on a separate copy | the three files are identical to before, the 664 older tests give the same result, the radar page works, and the restart command does what it should (tried with stand-ins) |
| Speed with 4,950 closed trades | the panel answers in 0.02 seconds (0.16 the first time) |

**On your site, after installing (market closed)**

* All pages open. The bot reports OFF. `bigbot.db` and the recorder switch do not exist, because nothing was started.
* The fleet, the feeds and Telegram kept running. Only the web server was restarted.
* One read-only Upstox request (RELIANCE, CGCL, CUB): prices, order book, trade times, price limits and tick sizes arrived correctly.

**In a live market:** nothing yet.

## 10. Limits and risks

* **No proven edge.** The likely result of the original rules is a loss. Fresh run may well be luck.
* **Prices come every 30 seconds.** A short touch of a stop or target can be missed. On 106 alerts this changed 2 or 3 results per rule.
* **Fills are estimates.** Real orders wait in a queue, move the price and can be rejected.
* **Few trades.** Expect about half the alerts to be refused for a thin order book, and only one or two Fresh run trades a day.
* **The buyer or seller behind an alert is unknown.** "Big player" is the radar's name for an unusual move.
* **Short sales** need the stock on the site's intraday (MIS) list. Whether a broker would really lend it at that moment is not modelled.
* **The first live day may show something the tests could not.** If the bot fails, entries stop and the radar carries on.
* **From 1 January 2027 nothing can start** until the 2027 NSE holidays are in the site's calendar.

## 11. Found along the way: NSE's closing time

Until 22 December your site's calendar ended the trading day at 15:15. According to [Zerodha's notice of 2 December](https://zerodha.com/z-connect/general/changes-to-closing-auction-session-cas), since 7 December shares trade normally until 15:30 and the closing auction starts after that. Your own recorded prices agree: on 15, 21 and 22 December every tracked stock still traded between 15:15 and 15:30.

This calendar also drives your two paper books, so I left it alone while building the bot. You approved the correction on the evening of 22 December, and since then the site's day ends at 15:30. The bot is not affected: it leaves by 15:00.

## 12. Start, stop, roll back

**Start and stop:** in the panel, described in the guide. To stop everything: **End session**, then **Data health → Switch the recorder off**.

**Roll back** only this bot, outside market hours and with no session open:

1. Put the three original files back:

```bash
cd ~/ZillersIndia && cp -p work/backup-before-bigbot-2026-12-22/india_terminal/radarfeed.py work/backup-before-bigbot-2026-12-22/india_terminal/__main__.py india_terminal/ && cp -p work/backup-before-bigbot-2026-12-22/india_terminal/static/flow.html india_terminal/static/
```

2. Restart only the web server. The fleet and the feeds keep running:

```bash
cd ~/ZillersIndia && kill "$(cat work/pids/server.pid)" && sleep 5 && export SSL_CERT_FILE="$(venv/bin/python -c 'import certifi; print(certifi.where())')" PYTHONUNBUFFERED=1 && (nohup venv/bin/python -m india_terminal serve --port 8900 >>work/logs/server.log 2>&1 </dev/null & echo $! > work/pids/server.pid)
```

The panel is then gone, and nothing uses the bot's other files any more. You can leave them, or delete the new files listed in section 2 and `work/runtime/bigbot*`. The radar's feed picks up its old file by itself at its next start.

If those three files are changed again later for another reason, do not copy the old ones back. Remove only the additions listed in section 2.
