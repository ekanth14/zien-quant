# Adaptive stop / target engine: review and adoption (1 Dec 2026)

Reviewed: `~/Documents/finance/AVYAKTA_ADAPTIVE_STOP_TARGET.py` (v1.0.0, 1,261 lines, standard library only, no network
or file writes). Its 26 self-tests pass. No defect was found that needed a change to the file itself.

## Its claim, checked on the paper ledger
The 9 intraday (MIS) closes had a median planned reward/risk of **1.06** before charges and **0.91** after
path-specific charges, 5 of 9 under 1 — exactly as the engine says. Cause: the app's MIS bracket sets
`target = clip(1.5 x ATR, 0.6 %, 1.5 %)` and `stop = min(max(0.6 %, 1.2 x ATR), target)`, so the stop can be as wide
as the target and the gross reward/risk is at most about 1.25.

## Adopted live (paper), because it only makes results more honest — `india_terminal/brackets.py`
| Item | Before | Now |
|---|---|---|
| Stop / target levels | unrounded | on the NSE tick grid: stop rounded away from the entry, target toward it |
| Risk sizing | `risk_fraction x NAV / (entry - stop)` | largest size whose **stressed** loss (stop + 2 bp slippage + 5 bp stress, both legs' charges) fits the same budget |
| Planned economics | not recorded | each position stores planned gross / net reward-risk, stressed loss and target reward |
| Open risk | not shown | P&L tile "OPEN RISK IF ALL STOPS HIT" and, since the owner's decision on 1 Dec 2026, a cap: every open stressed loss together within **2 % of NAV** (`brackets.open_risk_cap`). A new trade gets the room left and is sized down to fit; below 10 % of the per-trade risk budget of room (Rs 500) new entries wait (refused before the AI debate, no market sweep). In practice about 17 companies at 0.6 % stops, 12 at 1 %, 8 at 1.5 %. |
| Fill participation | 100 % of displayed size | configurable `execution.participation` (still 1.0, the audit's acceptance example) |

## Shadow only (scored on the P&L page, never used to trade)
The engine's adaptive bracket (Wilder ATR, swing structure, spread, 2R), the minimum net reward/risk gate (1.2) and
the Chandelier trailing stop. On the 267 recorded candidates with a path (4 session days, bar proxy, all
INSUFFICIENT_EVIDENCE): recorded bracket +5.4 bps mean net, adaptive +4.1; trailing rarely activates intraday; the
1.2 gate would reject 233 of 267 current candidates with no outcome difference (+6.4 vs +5.3 bps); on the 16 trades
taken the adaptive bracket did worse (−31 vs −13 bps). No evidence yet to switch.

## Not adopted
The batch portfolio allocator (cushion² x payoff weights): the fleet enters one candidate at a time and the engine
itself records that no improved return has been measured.

## Also on 1 Dec 2026
The morning short rules `orb5` and `failed_rally` run in **shadow** mode (`short_rules.rules`): each trigger is recorded
as a `ShadowCandidate` (sold at the bid, its own stop / target, covered by 11:00, with the portfolio checks that would
have blocked it) and scored next to the EMA 9/21 and volatility-breakout short controls; nothing is debated or entered.

Tests: `tests/test_brackets.py` (15) in a suite of 294.
