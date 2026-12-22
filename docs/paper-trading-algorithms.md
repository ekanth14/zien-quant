# Paper trading algorithms and regression guarantees

This note describes the paper-only algorithms currently used by the watchlist simulator and the adaptations informed by the two external references. It does not claim predictive validity or profitability.

## Useful pieces adopted

| Algorithm or idea | How it is used here | Evidence and limits |
| --- | --- | --- |
| ATR-based initial risk bracket | The existing signal is preserved; the simulator independently derives an initial stop and target from the entry-zone midpoint, ATR, configured multiples, and minimum reward/risk gate. | Existing project logic in `strategy/papertrade_math.py`; not copied from either reference. |
| Chandelier-style trailing exit | For a long, candidate stop = highest completed candle high since entry − multiplier × signal-time ATR. For a short, candidate stop = lowest completed candle low since entry + multiplier × signal-time ATR. Long stops only rise; short stops only fall. | Adapted from the ATR-offset favorable-extreme concept in [QuanTAlib Chandelier Exit documentation](https://github.com/mihakralj/QuanTAlib/blob/main/lib/reversals/chandelier/Chandelier.md). Not the canonical rolling-period high/low plus current ATR implementation: it uses since-entry extremes and freezes the signal ATR to fit the existing intraday lifecycle. |
| Stop-order regression checks | Test the mirrored long/short formulas, monotonic stop movement, bar-close update ordering, gap handling, and ambiguous bar handling. | Informed by [QuantConnect LEAN's trailing-stop regression algorithm](https://github.com/QuantConnect/Lean/blob/master/Algorithm.Python/TrailingStopOrderRegressionAlgorithm.py), which is an engine regression demonstration, not a profitable strategy. No code was copied. |
| Cost-aware sizing and adverse fills | Existing whole-share sizing constrains planned loss including estimated fees/slippage and virtual margin; adverse slippage is applied to simulated fills. | Existing project logic; costs remain estimates and gaps can exceed planned risk. |
| Causal candle processing | Only sourced closed candles after the signal can be processed. Exits are checked before a new trailing level is calculated; a stop created from a candle cannot also claim a fill inside that same candle. | Existing project behavior. Same-bar stop/target ambiguity resolves conservatively to the stop. |

## Formula used by the trailing stop

Let `A` be the ATR captured with the signal, `m` the configured trailing multiplier, and `H_t` / `L_t` the maximum high / minimum low among completed candles since the simulated entry:

```text
candidate_long(t)  = H_t - m × A
stop_long(t)       = max(stop_long(t-1), candidate_long(t))

candidate_short(t) = L_t + m × A
stop_short(t)      = min(stop_short(t-1), candidate_short(t))
```

With the current defaults, initial risk is 1× ATR, target is 2× ATR, and the trailing offset is 2× signal-time ATR. The trailing candidate first improves the original stop after approximately a 1R favorable move. Updated levels become eligible on the next completed candle. This is a simulation convention; real broker order behavior is not modeled.

## Regression coverage added

- Hand-computed Chandelier-style long and short candidates.
- Long stop cannot decrease; short stop cannot increase.
- Since-entry extreme persists when a later candle fails to make a new favorable extreme.
- Existing lifecycle cases cover no signal-candle fill, no same-bar target assumption, stop priority when stop and target are both touched, adverse opening gaps, stale/unclosed candles, and unknown P&L when the square-off candle is missing.

The references are technical examples and formulas only. Parameter choice and strategy performance still require out-of-sample, cost-stressed NSE data validation; no backtest result or forward edge is asserted here.
