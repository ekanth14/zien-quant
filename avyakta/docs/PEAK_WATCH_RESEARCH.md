# Peak watch — research and design (8 Dec 2026)

Owner's request: sell near the top of a big-player rise and buy back lower, which needs a way to see the peak. So: a
notify-only peak watch on the radar cards, built on research over many companies.

The peak watch is **notification only**. It lives in `india_terminal/peakwatch.py` and is shown on the Flow page's
radar cards. The paper fleet, the ledger and every order path never import it; tests check this. Short-direction
trading rules are untouched.

## Data

| Set | What | Size |
|---|---|---|
| 15-minute bars | The candle archive, replayed through the radar (`bigplayer.scan`) | 329 stocks, 239 sessions (Dec 2025 – Dec 2026), 13,678 upward shocks |
| 1-minute bars | Upstox historical candles for every stock-day with a radar up-shock **and** a ≥ 3 % rise within about an hour | **3,426 stock-days, 317 companies** (1,315 month requests) |
| 30-second snapshots | The radar's own Upstox feed (`radar_live.db`): price, volume, 5-level book | 8 Dec 2026, 323 stocks |

Costs: about 18 bp per round trip (charges plus half the spread each side).

## 1. Fading the rise on 15-minute bars (radar history)

The first upward shock per stock per day, shorted at the next bar's open. The stop sits just above the high so far.

| Short entry | Trades | Wins | Avg net |
|---|---|---|---|
| Right after the shock | 7,680 | 25 % | −19 bp |
| After a 35 % give-back (the radar's reversal watch) | 4,093 | 46 % | −17 bp |
| Same, vertical spikes only (one bar ≥ +4 %) | 60 | 60 % | +29 bp — but first half of the year +125 bp, second half −9 bp |

Big rises mostly **continued**. For rises that reached +4 % or more, the day's top came a median 11 bars (about 2¾ hours)
after the first shock, and by the close only about a quarter of the rise had been given back.

## 2. Peak calls on 1-minute bars

The rule (`peakwatch.DEFAULTS`), judged at each minute's close with only what was known then:

- **Spike:** a close ≥ 3 % above the lowest low of the previous 60 minutes. The base is that low; the top is the
  highest high since.
- **Peak call** fires when all of these hold:
  - at least 1/3 of the rise has been given back;
  - at least 3 minutes since the top, with no new high;
  - the last 5 minutes' volume is ≤ 60 % of the spike's busiest 5 minutes;
  - less than 75 % has been given back, and the time is before 14:30.
- **Cancelled:** by any new high; the watch then restarts from the new top.
- **"Right" (held):** the price closes halfway back to the base before any new high.

Variants tested on the last five weeks:
- A 20 % give-back fires earlier, but is right only 40 % of the time.
- A 40–50 % give-back is right more often, but fires so late that most of the fall is already over.
- The volume-fade requirement removes a few wrong calls.
- A 4–5 % spike threshold fires on fewer spikes and is not more accurate.

The chosen rule balances accuracy against how early the call comes.

### Accuracy over the year (2,008 calls, 292 stocks, 19 Dec 2025 – 8 Dec 2026)

| | Calls | Right | Call is below the top by (median) | Further fall before a new high (median) |
|---|---|---|---|---|
| All | 2,008 | **58 %** | 1.5 % | 0.83 % |
| Dec–Jun / Jul–Dec | 849 / 1,159 | 62 % / 56 % | | |
| First call on a spike / later calls | 1,693 / 314 | 59 % / 52 % | | |
| **Fast spike (≤ 20 min), top before 10:30** | 443 | **67 %** (69 % / 65 %) | 1.5 % | 1.1–1.2 % |
| Steady (20–60 min), morning | 584 | 59 % | 1.4 % | 0.8 % |
| Slow (> 60 min), 10:30–12:30 | 472 | 48 % | 1.7 % | 0.7 % |
| Calls after 12:30 | 508 | 44–46 % | 1.6 % | 0.55 % |

The card shows the confidence of the spike's own group:
- **HIGH:** right ≥ 65 % of the time;
- **MEDIUM:** 55–65 %;
- **LOW:** below 55 %.

The figures are in `india_terminal/peakwatch_stats.json`.

### PEAK CONFIRMED: a stricter second check (added 8 Dec, evening)

The owner asked to raise the accuracy. Every one of the year's early calls was tagged with what was known at the
call, and the right and wrong calls were compared (`wrong.py` in the study scratch area). These separated them most:

| At the call | Right |
|---|---|
| Close at or below the day's VWAP −1 % | 74 % |
| A bounce after the pullback that failed (a lower high of ≥ 20 % of the rise) | 68 % |
| 3–20 minutes after the top / more than 60 minutes after | 64–68 % / 40 % |
| Call after 12:30 | 45 % |
| Selling volume still heavy (5-min volume 45–60 % of the spike's busiest) / dried up | 71 % / 51 % |

The last row is why the confirmed rule drops the volume-fade condition.

Rules were searched on Dec–Jun and judged on Jul–Dec, which was not looked at while choosing (`grid3.py`: 288
combinations; `grid4.py`: fine-tuning). First call per spike:

| Rule | Dec–Jun right | Jul–Dec right | Spikes with a call (Jul–Dec) |
|---|---|---|---|
| Early call (unchanged) | 62.6 % | 57.0 % | 70 % |
| + below VWAP, failed bounce ≥ 15 %, before 12:30 | 78.7 % | 76.4 % | 35 % |
| **+ below VWAP, failed bounce ≥ 20 %, before 12:30, no volume rule (chosen)** | **79.0 %** | **78.8 %** | 29 % |
| Same plus selling volume ≥ 35 % | — | 84 % | 13 % |
| A 25 % give-back instead of 33 % | — | 67–72 % | — |

`peakwatch.CONFIRM` runs the same spike logic with the chosen settings. Spikes are identical between the two runs; only
the calls differ. All calls over the year, first and repeat (`peakwatch_stats.json` → `confirmed`):

- **670 calls, 79 % right** (Dec–Jun 79.5 %, Jul–Dec 79.1 %), every month 69–91 %.
- Median further fall after the call is 1.07 %, against 0.83 % for the early call. So it is not only right because it
  comes closer to the halfway line.
- It comes later: a median 1.8 % below the top, against 1.5 %.
- Fast morning spikes: 78 % (n = 303). Steady morning: 78 % (n = 255). Midday groups: 81–93 % (n = 30–48).
- The dip buy after a confirmed call: +51 bp for calls before 10:30, −15 bp for 10:30–12:30.

The card shows **▼ PEAK LIKELY (early)** first, with "not confirmed yet". When the stricter check passes it turns into
**▼▼ PEAK CONFIRMED** and shows its own history line. A new high cancels both.

**Replays:**
- **8 Dec**, from the radar's own snapshots (81 stocks with a rising card): 24 spikes.
  - Early calls: 23. Of these, 15 fell halfway, 1 was wrong and 7 were open at the close.
  - Confirmed calls: 2. One held (TATACHEM); one was still open at the close (SHUKRAMED).
- **7 Dec**, from exchange 1-minute bars: see `PEAK_WATCH_REPLAY.md`.

### Trading the call (for information; nothing is traded)

**Shorting at the call lost money with every stop and exit tested.** Over July–December (about 1,000 calls) the
average was −34 to −77 bp, using:
- stops: above the top; above the 10-minute high; fixed 0.8 % or 1.2 %;
- exits: the base, 2R, 3R, or 15:00.

The call is right more often than not, but the price drift after it leans upward on average.

**Buying the dip after the call** (the owner's second step) did better. Buy at the call, stop below the spike's start,
sell at 15:00:
- **All calls:** +12 bp on average (Dec–Jun 0 bp, Jul–Dec +20 bp).
- **Calls before 10:30:** +41 bp (n = 741), positive in 8 of 12 months. Fast morning spikes: +44 bp. Steady morning
  spikes: +23 bp.
- **Midday and afternoon calls:** about 0 or negative.

This is a modest, month-to-month uneven edge. The card shows each group's figure, negatives included.

### Live check

On 8 Dec, peak calls from the radar's 30-second snapshots were compared with calls from the exchange's 1-minute bars.
The tops matched exactly, and the call times agreed within 0–10 minutes. The snapshot volume is coarser.

## Caveats

- Stock-days were chosen because they had a radar up-shock and a ≥ 3 % rise, so these numbers describe big-player
  spikes, not all rises.
- Calls overlap in time across stocks on busy days.
- About a year of data, a single parameter choice and no live trading: a description of the past, not a promise.
- The 30-second snapshots are now kept for 60 days (`bigplayer.LIVE_KEEP_DAYS`) so the live version can be re-checked
  against its own data.

## Pause after an hour with nothing new (9 Dec 2026)

The owner saw the DMART and SAMMAANCAP cards still "watching" an hour and a half after their tops, with the price
already off the peak, and asked the radar to stop watching. A card with no new high and no new call for an hour now
shows as PAUSED (`peakwatch.QUIET_MINUTES = 60`). It is not ended for good, because on the same 1-minute bars
(2,337 spikes):

| No new high for | Spikes that got there | Made a new high later that day |
|---|---|---|
| 30 min | 2,299 | 56 % |
| 45 min | 2,249 | 50 % |
| 60 min | 2,191 | 46 % |
| 90 min | 2,017 | 38 % |

About a third of the confirmed calls (242 of 670) came 60 minutes or more after the top. So a new high or a new peak
call reopens the card. The pause changes only what the card shows: the spikes, the calls and the figures above are
unchanged.

