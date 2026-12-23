# India stock terminal change record

## 14 Dec 2026 · ZILLERS India market data and Strategy Lab

- Updated the local research archive through 14 December. The 2,000 universe closes matched the full NSE cash report. Refreshed Nifty 50 and F&O membership, 110 stocks at 15 minutes and 13 daily indices. Yahoo observations remain research-only. The day's surveillance and price-band files were unavailable at the time of the check.
- Added a dated, size-limited NSE final UDiFF fallback for missing full reports. It leaves delivery percentages unknown and permits later replacement by the full report. Yahoo writes cannot overwrite other sources. Broker refreshes can replace recent public history. The dashboard retains provider identity and rejects future timestamps for live tiles.
- Checked the NSE CM holiday master, added the 1 February Budget session and included configured weekend sessions in history imports. The universe scheduler checks for validated calendar updates daily, including the next year from October. The 2027 response was empty. Unknown years remain unavailable.
- Rechecked 266 saved Lab histories for coverage. Replayed all 24 discovery candidates across RELIANCE, HDFCBANK and INFY using the updated archive. No promotions in 72 evaluations. The most active had 24 out-of-sample trades, below 100 required. 59 had nonpositive net expectancy. Results are in the local runtime file work/runtime/india/promotion_audit.json. No promotion criteria were relaxed.
- Raised the Lab and discovery history limits to 8,000 bars. A strict corrected timing test requires at least 20 times the candidate count plus one shift. Added timing, coverage, trade count and rejection diagnostics. Preserved recent public closes when selecting the research window.
- Fixed a time-dependent Dhan login test by pinning its clock. Added regression tests for public data, exchange archives, calendars, broker refresh and promotion diagnostics. Replaced personal file paths in the historical feature report and removed the personal support address from the installer guide.
- Preserved the existing Git migration and working edits. No broker sign-in, orders, commits or pushes.
- Verification passed for 284 terminal tests with slow tests enabled, nine installer tests, the separate 30-test regression rerun, 21 JavaScript syntax checks, Python compilation and the working-tree secret scan.

## 21 Nov 2026 · Migration in progress

Created this record before editing the application. The starting checkout is `99fc360` plus the existing uncommitted research workstation. Those changes include the Action Desk, Strategy Lab, portfolio analytics, native kernels, risk gate and their tests.

The India build specification defines the target. The companion algorithm reference supplies the decision rules. NSE cash equity, INR, Indian sessions, and the existing FYERS integration take precedence over the reference system's crypto-specific assumptions.

Implementation, verification and removal entries below describe work actually performed.

### Implemented

| Area | Addition or modification |
| --- | --- |
| Calendar and costs | Added `config/india.json` and `india_terminal/market.py` for configured sessions, CAS, Muhurat, directional charges, yearly tax estimates and split/bonus adjustments. |
| Data and scanner | Added `data.py`, `broker.py`, `exchange.py`, `controls.py` and `scanner.py` for archived candles, the NSE instrument directory, FYERS worker reads, exchange reports, risk-off filters, tiers, liquidity and recorded exclusions. |
| Desk and Lab | Migrated the existing stock indicator and strategy rules into `indicators.py` and `rules.py`. Added `extra_rules.py`, `decision.py`, `indicator_catalog.py`, `validation.py` and `lab.py` for closed-bar votes, veto overlays, India candidates, after-charge bracket simulations and promotion checks. |
| Execution and accounts | Added `fleet.py`, `ledger.py`, `models.py`, `models_sidecar/server.py`, `paperbots.py` and `startup.py` for paper decisions, local model review, halt controls, paper wallets, account attribution and startup checks. |
| Dashboard | Added the package entry point, `service.py` and `static/terminal.html`, `terminal.css`, `terminal.js` and `emblem.png`. Seven local routes use the supplied chrome-on-black design and INR/IST formatting. |
| Dependencies and attribution | Added separate pinned research dependencies, a project-local ignored virtual environment and the reference project's MIT license for adapted code and branding. |
| Deletions | Zero prior application files deleted. The owner requested retirement of the **entire** prior stock application only after replacement acceptance. FYERS verification was explicitly deferred by the owner. |

### Continuation and fixes

| Area | Work completed on 21 Nov 2026 |
| --- | --- |
| Independence from the old application | Carried the FYERS history reader, environment reader, SQLite closed-candle writer and password hash functions into the replacement package. The replacement has no Python imports from `marketscope`. The existing archived data and human-operated broker login script are still in use. |
| Local models | Added a worker-owned, loopback-only classifier process. On this machine it uses the installed WSL runtime and local checkpoints. A temporary token passes through a pipe. The process exits when its worker closes. Startup now asks both classifiers a typed test question and discovers chat models by their declared capabilities. |
| Research and paper risk | Opening-range and previous-session-high strategies now require the relevant bars. Promoted strategies are selected by stock, timeframe and product. Marking a position at a circuit limit updates the loss breaker even when a simulated exit cannot fill. Quote freshness uses the observation clock during a scan. |
| Market data | Imported the 20 Nov 2026 full NSE bhavcopy with 2,980 stock records. The standalone surveillance report returned HTTP 404. Closing prices are usable independently and missing surveillance stays unknown. Joined the current Nifty 50 and F&O reference lists. Added fund instruments from the FYERS master so the default NIFTYBEES SIP can be created. Older quotes and mismatched series cannot replace more recent equity closes. |
| Corporate actions | Added `india_terminal.actions` to import a symbol, source URL, coverage interval and dated split, bonus or dividend records. Its optional CSV export writes the as-archived and adjusted OHLCV columns side by side through a specified date. |
| Dashboard | Fixed horizontal page overflow on the mobile scanner and a Windows native-library import stall when the Strategy Lab first ran under concurrent HTTP requests. Added the exchange countdown, fleet agent status on Desk, scanner rotation status, System device and model checks, and percentage distances to stops and targets on P&L. |
| Test coverage | Added regression cases for incomplete sessions, circuit-locked positions, portfolio limits, daily entry and loss gates, imported market data and decision-only model detection. Added an Edge browser test using a temporary ledger and administrator. |

### Verification and retirement decision

| Check | Observed result |
| --- | --- |
| India regression suite | 27 passed, including the offline fleet replay, indicator truncation, risk gates and ten FYERS calculator comparison cases. |
| Existing frontend suite | 61 passed. |
| Browser acceptance | Desk, Markets, Scanner, Strategy Lab, Bots, System and P&L rendered at 375 px and 1920 px. Document width matched viewport width on all 14 visits. A temporary administrator signed in, created a NIFTYBEES paper SIP and signed out. |
| Models | Qwen 3 8B completed the JSON debate. THX-02 and Laya each returned a decision on a synthetic readiness proposal. Laya's runtime warned about calibration for some choice outputs. These checks confirm inference only. |
| Research | The BPCL daily archive produced 35 candidates and 70 validation splits. PBO was about 0.66 and zero strategies passed promotion. Corporate-action coverage for this archive is unverified. |
| Dashboard and scanner | The replacement is served at `http://127.0.0.1:8900/`. Its local scanner checked 2,973 directory entries and returned zero eligible picks. The fleet stayed stopped. |
| Outstanding acceptance | The owner deferred the FYERS session, quotes, depth and history checks. A live-data scanner run and paper fleet acceptance against that feed remain pending. Optional live execution is locked. The legacy application and its uncommitted work have been retained. |

### Local commands

Run from the stock market analyzer project directory. The setup command prompts privately for the first replacement administrator password.

```powershell
.\work\india-venv\Scripts\python.exe -m india_terminal setup
.\work\india-venv\Scripts\python.exe -m india_terminal serve --port 8900
.\work\india-venv\Scripts\python.exe -m india_terminal check --defer-broker
.\work\india-venv\Scripts\python.exe -m unittest india_terminal.tests
```

NSE publishes the inputs used for the directory filters on its [Nifty 50 index page](https://www.nseindia.in/static/products-services/indices-nifty50-index) and [derivatives contract page](https://www.nseindia.in/static/products-services/equity-derivatives-contract-information).
