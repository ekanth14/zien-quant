# CNC holding rule and adaptive target: implementation and research (1 Dec 2026)

Inputs (read only, unchanged): `~/Documents/finance/AVYAKTA_CNC_HOLD_AND_TARGET_DESIGN.md` and
`~/Documents/finance/AVYAKTA_CNC_RESEARCH_ENGINE.py`.

## 1. Holding rule: no sale of shares bought on this NSE trading date (LIVE in paper)

`india_terminal/cnc.py`, used by every CNC sell path in `ledger.py` and `fleet.py`.

- Each CNC buy fill is a lot (fill id, quantity, execution time, NSE trading date from the exchange calendar; a special
  session such as Muhurat keeps its own date). Positions opened before lots existed get a reconstructed lot from
  their entry. Midnight, 24 hours or a relabel never release a lot; a later NSE trading date does.
- `cnc.release` = `next_session` (default: T1 / BTST sale the next trading date, the design's Friday-100 /
  Monday-40 example) or `settled` (after the T+1 pay-out; `settlement_holidays` move it). Stocks listed in
  `delivery_required` (e.g. trade-to-trade) always wait for settlement. Sellable = eligible lots, oldest first; a
  same-day top-up stays locked.
- Purchase day: a stop breach becomes a **deferred protective exit** (`deferred_stop`, counts for the stop guard),
  kept even if the price recovers and sold from the release date against a fresh executable book; a target touch is
  recorded only (`TARGET_TOUCH_LOCKED`), so yesterday's touch earns no profit; manual close, `close_now` and the legacy
  bar exit refuse with the release date; the fleet reads no order book for a locked exit (no FYERS request).
- A sale that loses more than the planned stressed loss (e.g. a deferred stop after an overnight gap) records
  `excess_loss`. MIS and shorts are unchanged. Each fill and lot consumption is written once, in one transaction.

Your six same-day CNC exits, replayed under the rule on the 15-minute archive (bar proxy: the first eligible book is
the next session's opening price):

| Stock | Bought | Recorded | Under the rule | Difference |
|---|---|---:|---:|---:|
| INDHOTEL | 25 Nov 10:20, gap_stop | −748.75 | −1,143.68 (sold 26 Nov at the open 903.67) | −394.93 |
| KOTAKBANK | 25 Nov 10:18, gap_stop | −935.75 | −957.85 | −22.10 |
| ICICIBANK | 25 Nov 12:32, gap_stop | −869.20 | +109.43 (26 Nov opened above the entry) | +978.63 |
| KOTAKBANK, WELSPUNLIV, SONACOMS | 1 Dec | | pending until 2 Dec's bars exist | |

(24 Nov 2026 was an NSE holiday, so 25 Nov purchases became sellable on 26 Nov.) Three trades are far too few to
judge the rule's P&L; it is a broker-mechanics rule, not a strategy.

## 2. Adaptive target: ACTIVE for CNC (bounded trail) and, since 2 Dec 2026 ~10:00 IST, for intraday too (owner's decisions)

`india_terminal/cnc_target.py` (decision), `cnc_research.py` (research), `fleet.adaptive_targets` (monitor hook),
`ledger.auto_revise` / `ledger.trail_update` (versioned changes with their own event types).

The design's eight steps are implemented as gates with a full audit record: exits first (pending exit or executable
target wins; an observation gap skips), approach from below (0 < T − B ≤ 0.35 ATR, B > entry), independent demand
(≥ 2 BUY signal families — trend, breakout, relative strength, Lab strategies mapped by name — fresh within two
completed bars, after entry or the last revision, never reused; any SELL family vetoes), price and participation
(close > session VWAP, > close ten bars back, signed efficiency ratio ≥ 0.50, same-slot relative volume ≥ 1.20 over
20 sessions), one fresh sized book (spread, band room, bid depth for the whole exit at the simulator's participation),
levels on the tick grid, economics on the executable book with CNC fees and the stock's own 95th-percentile overnight
gap, at most two revisions, initial risk and deadline frozen, effective only on a later qualifying observation.

### What the research added

**The key point.** Under a driftless random walk every exit rule has the same expected value, and the chance of
reaching the new target before the new stop is exactly the design's break-even probability D / (U + D). An extension
only helps if prices continue more often than that, which needs evidence. So each policy is tested on Avyakta's own
archive before it may act. The live gate is the **statistical edge**: a held-out improvement over the fixed target
whose 90 % interval is above zero and whose Deflated Sharpe Ratio exceeds 0.95. For the design's extension, the
lower Wilson bound of the historical hit rate must also beat this trade's break-even probability.

**The study** (`python -m india_terminal cncresearch`, or RUN CNC RESEARCH on the P&L page; refreshed after each
evening backfill). It covers 100 stocks and 1 Dec 2025 to 1 Dec 2026, with 28,210 events, 13,111 of which pass every
continuation gate. It runs a paired triple-barrier comparison on the same bars: gaps fill at the open, a bar touching
both levels counts as the stop, stops pay 2 bp slippage and the sell leg pays CNC fees. Events of one stock never
overlap. Confidence intervals come from a bootstrap by trading date. The holdout is the dates from 13 Aug 2026 on.

| Policy vs fixed target (bp of the bid) | All events | Holdout (90 % CI) | Median | Better | Verdict |
|---|---:|---:|---:|---:|---|
| Design: extend T by 0.75 ATR, stop B − 1 ATR | +1.8 | +1.6 (−0.7, +3.9) | +26 | 56 % | INSUFFICIENT_EVIDENCE (DSR 0.21) |
| Chandelier trail (stop max(B − 1 ATR, HH − 2.5 ATR), no target) | +8.4 | +9.3 (+1.0, +18.4) | −46 | 32 % | ADOPT_CANDIDATE (DSR 0.999) |
| **Bounded trail** (same, capped at T0 + 2 R0) | +7.3 | **+6.9 (+1.7, +12.6)** | −45 | 32 % | **ADOPT_CANDIDATE (DSR 0.9997)** |
| Half at T, half trailing | +4.2 | +4.6 (+0.5, +9.2) | −23 | 32 % | ADOPT_CANDIDATE (DSR 0.999) |

- The design's extension barely beats the fixed target: its hit rate (52.0 %) is below its mean break-even (52.9 %).
- Turning the target into a trailing stop when continuation evidence appears beats selling at the target in both
  periods. The payoff is skewed, as trend following predicts: it loses the median trade (gives back about 45 bp) and
  pays on a minority of large runs. It holds about 5 bars instead of 1.
- The gates matter. Without them the bounded trail gains only +2.7 bp (interval −1.0 to +6.2) and the design's
  extension −0.5 bp. With them they gain +7.3 and +1.8.
- Slices of the design rule: positive when the market proxy is rising (+2.3) and late in the day (+5.0, holdout +8.4),
  negative when the market is falling (−0.1, holdout −2.2).

So the policy is the **bounded trail**, which stays within the design's cap of T0 + 2R0. The design's extension
remains selectable (`cnc.adaptive_target.policy = "extension"`).

**Modes since 2 Dec 2026 (owner's decision).** CNC longs: `mode = "active"`. When every gate passes, including the
held-out edge, the fleet stores the proposal and applies it on the next qualifying price (`ledger.auto_revise`,
version-checked, event `TargetAutoRevised`). From then on the stop trails the highest completed-bar high minus
2.5 ATR and is never lowered (`TrailStopRaised`). Intraday (MIS) longs and shorts: `intraday_mode = "active"` since
2 Dec 2026 (owner; it was "shadow" before). They are evaluated with the same gates,
mirrored for shorts (approach from above, SELL families as demand, below VWAP, the asks as the exit side); an
intraday proposal is stored and applied exactly like a CNC one, and the holding deadline (the 15:00 square-off) is
kept. A trailing short follows the lowest completed-bar low plus 2.5 ATR, ceiled to the tick, never raised
(`TrailStopLowered`). Trailing updates of open positions are never held back by the intraday evaluation budget: at
most `intraday_max_per_bar` (4) intraday evaluations run per bar, and only while `intraday_min_allowance` (1,500)
FYERS requests remain today. Shorts have no measured edge (the replay models longs), so their edge is unknown and,
with `require_edge`, a short is logged but not changed until a short-side study exists.

### Intraday profile (shadow evidence)
The same study runs on intraday geometry: stop 1.2 ATR, target 1.5 ATR, MIS fees, squared off at the 15:00 bar,
events only with at least four bars to the square-off. It covers 22,426 events, 10,670 of them gated.

| Intraday policy vs fixed target | All | Holdout (90 % CI) | Median | Verdict |
|---|---:|---:|---:|---|
| Design's extension | +1.3 | +1.2 (−0.7, +2.9) | +27 | INSUFFICIENT_EVIDENCE (DSR 0.11) |
| Chandelier trail | +5.9 | +7.0 (+2.3, +11.6) | −25 | ADOPT_CANDIDATE (DSR 0.996) |
| Bounded trail (cap T0 + 2 R0) | +4.4 | +4.3 (+0.9, +7.6) | −25 | ADOPT_CANDIDATE, borderline (DSR 0.96; 0.91 on a slightly different stock list) |
| Half at target, half trailing | +2.9 | +3.5 (+1.1, +5.8) | −12 | ADOPT_CANDIDATE (DSR 0.996) |

The intraday evidence for the bounded trail is borderline (DSR 0.96). It was kept in shadow on 2 Dec morning and made
active the same day at the owner's request; the P&L page keeps scoring proposals apart for CNC and intraday, and a
later research run that stops confirming the edge stops the trail being applied (the statistical-edge gate).

### Limits of this evidence (stated, not hidden)
- One year of 15-minute bars, today's liquid stocks (survivorship), bar-proxy fills, no real queue position.
- Events are synthetic "near the target" states using Avyakta's CNC bracket (stop 1.5 ATR, target 2R), not your
  actual entries. The shadow log on real positions is the confirmation step.
- Relative strength uses an equal-weight market proxy in the study (no 15-minute NIFTY archived) and NIFTY 50 live.
- 13 variants were tried (a 3 x 3 grid of the extension plus four policies); the Deflated Sharpe Ratio accounts for
  that, nothing else was searched.

## Sources (exact revisions)
- Zerodha support: CNC/MIS, BTST and T1 holdings, short delivery, trade-to-trade stocks (cited in the design).
- QuantConnect/Lean @ `4315b988f55afdf25aad029c5a3640746df3d914`: `Indicators/KaufmanEfficiencyRatio.cs`
  (ratio; made signed here as the design asks), `Indicators/AverageTrueRange.cs` (Wilder ATR, as `brackets.wilder_atr`).
- bukosabino/ta @ `a890410710a6e483c9ba08da7f3dd5089e4b9dff` `ta/volatility.py` (ATR seed/recurrence, MIT), as
  noted in the research engine.
- baobach/mlfinpy @ `e21e4066164fafd6e59e1d067e75e6096bfc8d07` `mlfinpy/labeling/labeling.py` (MIT): triple-barrier
  labelling after López de Prado, *Advances in Financial Machine Learning* (2018) ch. 3. Here it uses bar highs and
  lows with pessimistic ordering, not closes only.
- Bailey & López de Prado (2014), *The Deflated Sharpe Ratio* (davidhbailey.com/dhbpapers/deflated-sharpe.pdf).
- Two-barrier first passage of drifted Brownian motion (Anderson 1960), used as a diagnostic (`p_model`).
- Wilson (1927) score interval; Kaminski & Lo (2014) on stop-loss rules; Leung & Zhang (arXiv 1701.03960) on a
  trailing stop with a sell limit; LeBeau's Chandelier exit.

Tests: `tests/test_cnc.py` (28) in a suite of 390.
