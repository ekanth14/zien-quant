# Paper-trading audit: what was implemented (1 Dec 2026)

Source spec: `~/Documents/finance/AVYAKTA_PAPER_TRADING_AUDIT_AND_UPGRADE_SPEC.json` (as of 2026-12-01 18:36 IST).
The running site is `~/ZillersIndia` (server cwd, port 8900); this bundle is its source and is synced into it.
Backup before the change: `~/ZillersIndia/work/backup-before-paper-audit-20261201/` (code, tests, config, ledger copy).

## Verified audit findings (against the installed code and a read-only copy of the ledger)
* `ledger.py` and `broker.py` hashes match the audit; `fleet.py` / `config/india.json` differed only by the
  morning short rules added after it.
* The new report reproduces every headline number to the paisa: 19 closed, net ₹14,669.16, 8 wins, median
  −₹748.75, profit factor 1.9357, fees ₹5,337.26, per-close-date totals, overnight ₹13,463.45 vs same-day
  ₹1,205.71, cost stress +5/+10/+15/+20 bps → ₹8,937.94 / ₹3,206.73 / −₹2,524.49 / −₹8,255.70, NAV ₹10,13,635.51,
  LAURUSLABS −₹1,033.65, close-to-close drawdown 0.8894 %.
* Confirmed: automatic exits built a synthetic OHLC bar from one last-traded price, so every sampled crossing
  became `gap_stop` / `gap_target` filled at LTP; the poll loop awaited the full AI debate before marking again;
  STOP / HALT left positions unmonitored with no explicit state.

## Ticket → implementation
| Ticket | Where | What |
|---|---|---|
| PAPER-01 | `paper_context.py`, `replay.py`, `fleet.run` | Fleet sees a `DataOnly` market-data view; replay refuses order-capable providers, an attached mirror or armed live trading; `import_legacy` copies a ledger read-only (immutable) into a new LEGACY_IMPORTED ledger. Run modes FORWARD_PAPER / HISTORICAL_REPLAY / SHADOW / LEGACY_IMPORTED. The owner-armed live mirror is unchanged (outside scope). |
| PAPER-02 | `execution.py`, `Ledger.observe / exit_fill / entry` | LTP marks and can trigger a stop; a target triggers only on the executable side. Exits fill against a fresh FYERS 5-level book (bids for sales, asks for covers), level by level, never beyond visible size → PARTIAL with the remainder retried. No fill from stale, crossed, one-sided, pre-trigger books or a timeout. `open_gap_*` only for a session-open first observation; intraday crossings are `stop` / `target` with slippage recorded. Legacy rows labelled `LEGACY_LTP_OR_UNKNOWN`, amounts untouched. |
| PAPER-03 | `fleet.monitor_loop`, `candidate_loop`, `dispatch`, `stale` | Position monitor in its own task at the configured 20 s / 10 s cadence; analysis in another task from a newest-bar-per-stock queue; two-stage stale check (`risk.max_candidate_age_s`, default 150 s) before analysis and before submit; per-stage timings; oldest mark age and missed marks in `fleet.json` and on the System page. |
| PAPER-04 | `Ledger.arm_exit / exit_fill / unresolved_after_close`, `fleet.cutoff_exits` | Cut-off exits that cannot fill become `UNRESOLVED_AT_CUTOFF` (quantity and margin kept, alert, shown on P&L) and are retried, including at the next session (`unresolved_recovery`). Pause keeps monitoring; STOP/HALT log `MonitoringStopped` with the residual positions, and the P&L page marks them UNMONITORED. Fill ids are unique (index) and written in the same transaction as the position change. |
| PAPER-05 | `fleet.intent / debate / risk`, `paper_report.candidates` | run_id, signal_id, proposal_id, order_id, fill_id, position_id, parent event ids, signal/queue/model/risk timings, config digest and code version. Same-bar candidates are logged (`CandidateArbitrated`) under the unchanged one-entry-per-bar policy. CSV exports of trades and candidates. |
| PAPER-06 | `paper_report.cohorts / drawdowns / position_view`, `static/pnl.*` | Filterable cohorts (strategy, direction, product, holding, bot/manual, evidence, rule version, run mode, dates) with denominators, mean/median/best/worst, fee drag, duration; INSUFFICIENT_EVIDENCE below 20 trades / 5 dates. Timestamped NAV marks → chronological drawdown; close-to-close and realised-only labelled separately. Positions show mark time/source/age, % from entry and mark, estimated exit charges and net if closed now, pending/unresolved reason. |
| PAPER-07 | `Ledger.entry / modify` | Entries are IOC limits 0.2 % beyond the best price against visible size, risk rechecked at the average fill. Initial stop/target/risk frozen; stop changes recorded; widening beyond approved risk refused. Fees per simulated order. Leverage changes margin, not company notional. Setup brackets keep fixed levels on reprice. |
| PAPER-08 | `shadow.py`, `/api/pnl/shadow` | Deterministic rules vs AI debate vs taken, on the same candidates with the shared bar-proxy model; take rate and rejected-valid-move rate; price-basis mismatches excluded. |
| PAPER-09 | `short_rules.downside_rank`, shadow by direction/strategy | Sector-relative short rank logged beside each stock choice (never used to choose); short vs long and each short strategy vs the EMA / volatility controls. |
| PAPER-10 | `execution.py` shared by ledger, replay and shadow | One simulator with evidence levels (QUOTE_BOOK, BEST_PRICE_SIZE_UNKNOWN, BAR_PROXY, LEGACY); stress at +5/+10/+15/+20 bps and doubled spread. The Lab's own back-test engine is not yet migrated to it. |

## Public references (pinned)
* QuantConnect LEAN `Common/Orders/Fills/EquityFillModel.cs` and `Tests/Common/Orders/Fills/EquityFillModelTests.cs`
  @ `c1c7ef32ed2cbcf65c7b81ad73d7f70bce97a3fb` — bid/ask market fills, no fill on stale or pre-order data, gap fills.
* nautilus_trader `crates/execution/src/matching_engine/{config.rs,tests.rs}` @ `0bc0c210c0f581e79ceedd51b76b64004f85db27`
  — level-by-level consumption (`test_market_consumes_only_executed_levels`), mark price without liquidity is not a
  market (`test_mark_price_update_without_liquidity_does_not_create_a_market`).
* backtrader `backtrader/fillers.py` @ `b853d7c90b6721476eb5a5ea3135224e33db1f14` — size-limited partial fills.
* empyrical-reloaded `src/empyrical/stats.py` @ `a470029f6d7f5932aebb6c6f710e694c2f4a8c0e` — running-peak drawdown.

## Tests
`tests/test_paper_audit.py` (29 acceptance tests, one per spec criterion) plus the existing suite: 279 tests.
