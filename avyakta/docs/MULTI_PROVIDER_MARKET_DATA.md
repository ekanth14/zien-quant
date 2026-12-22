# Multi-provider market data: implementation (1 Dec 2026)

Source plan: `~/Documents/finance/AVYAKTA_MULTI_PROVIDER_MARKET_DATA_PLAN.md` (read only, unchanged).
Status: **everything is installed and switched off.** The site behaves exactly as before (FYERS only) until you add
keys, pass a smoke test and switch routes on in **System → Data providers**.

## What exists now

| Plan item | Where | State |
|---|---|---|
| One limiter per provider account, shared by every process; separate Angel One quote / history / login lanes and Dhan quote / history / account lanes; second, minute, hour and IST-day windows; atomic reservation; throttle pause; urgent reserve | `india_terminal/quota.py` (SQLite `work/runtime/market_data.db`) | ready |
| FYERS keeps its installed guard (40/min, 4,500/day, 2,000 reserve), now **counted per endpoint** (quotes, depth, history, market status): the baseline the plan asked for | `fyers_limits.py`, `broker.py`, `fyers_history.py` | **live now** |
| Normalised quote / book / bar contract with separate receipt, exchange-feed and last-trade clocks; validation; freshness; like-with-like comparison; source selection with hysteresis; volume deltas only inside one continuous sequence | `india_terminal/marketdata.py` | ready |
| Additive observation store: immutable observation ids, monotonic latest view, per-source candles with revisions and known-at (as-of replay), comparisons, disagreement suspensions, coverage with missing sessions, versioned instrument mappings; canonical projection into the existing `candles.db` that never lets a lower source overwrite a broker candle | `india_terminal/obsstore.py` (`work/runtime/market_observations.db`) | ready |
| **Paper fills cite immutable observation ids** (the exact order book an entry or exit was simulated against); fill evidence and the price-trigger source are shown separately on the P&L page and in the trade CSV | `fleet.py`, `execution.py`, `ledger.py`, `paper_report.py`, `pnl.js` | **live now** |
| Dhan adapter (DhanHQ v2): quote snapshots with 5-level depth (1,000 instruments a request), daily and 1/5/15/25/60-minute history in 88-day chunks, profile / entitlement, RenewToken, optional PIN + TOTP token, instrument list with ISIN and tick | `providers/dhan.py` | ready, needs keys |
| Angel One adapter: **login path corrected** to the official SDK route; one FULL reply reused for quote and book for 2 s; exchange feed time and last-trade time kept; five levels with sizes; shared lanes instead of the per-instance history limiter; refresh token instead of a new TOTP login | `providers/angel.py` | ready, needs keys |
| Request layer: endpoint allowlist (order, position, fund, GTT, IP paths refused before connecting), quota charge, error classes (throttled / auth_required / not_entitled / bad_request / mapping / server / network), secret redaction | `india_terminal/netio.py` | ready |
| Router in front of FYERS by use: marks / exits / entries, books, scanner, charts, backfill; failover; in-process request sharing; background shadow comparisons; entry veto while two providers disagree | `providers/multi.py`, `mdconfig.py` | off (single mode) |
| Live feeds: Dhan market feed v2 and Angel One SmartStream v2 parsers, a reconnecting stream with heartbeats and "recovering" state, on a standard-library WebSocket client that verifies TLS | `feeds.py`, `wsclient.py` | off |
| One data worker owning the live-feed connections; started and stopped by the web server only while a stream route is on | `datafeed.py`, `__main__.datafeed_supervisor` | off |
| Read-only account smoke tests | `smoke.py`; `python -m india_terminal marketdata --smoke DHAN` or the TEST button | ready |
| System → Data providers: Pending verification / Ready / Shadow / Active / Throttled / Unavailable, keys present, smoke result, per-route switches, app allowance per window, last success, data-worker health, shadow agreement table, suspended stocks, Yahoo switch | `mdpanel.py`, `system.html`, `system.js` | **live now** |
| Charts show Fresh / Stale / Archived and how bars were made; 30 s bars say "sampled from <source> quotes" | `service.chart_status`, `chartfeed.read30`, `desk.js` | **live now** |
| Yahoo: out of the new router; one owner switch for all automated use (default on = today's behaviour; flagged "permission not verified") | `mdconfig.yahoo_allowed` (fleet, chart feed, Live tiles) | live, default unchanged |

## Improvements over the plan

1. **Clock basis is measured, not assumed.** Dhan's live feed writes IST wall-clock time as epoch seconds (the official
   SDK formats it in UTC to display IST). A future-timestamp rule would reject every such quote; trusting it would
   shift every trade 5½ hours. `ClockBasis` votes from receipt-minus-exchange time during the session and keeps
   exchange times `None` (flag `clock_unverified`) until decided. Candle replies are checked against the
   09:15–15:30 IST session window the same way (`dhan.align_intraday`).
2. **Shadow cost follows batch size.** Dhan prices 1,000 stocks per request, so its shadow covers the whole market
   sweep for 2 requests; Angel One (50 per request, 1 a second) samples 30 names: head, tail and a random middle,
   mixing liquid and illiquid stocks.
3. **Late shadow tasks are skipped, not mis-compared.** A comparison is made only when event times are within 2 s;
   a queued task older than 1.5 s is dropped and counted (`skipped_late`).
4. **Gates in code, not only in the plan.** A route cannot leave "off" without a passed smoke test; marks and books
   (paper decisions) cannot go active before two complete shadow sessions (≥50 comparable checks spread over ≥4.5 h
   of one IST day).
5. **Published limits are hard ceilings.** Where official pages disagree the stricter value wins (Angel One quote 1/s
   not 10/s; Dhan Data API 20,000/day not 1,00,000/day). Local settings can only lower them.
6. **Clock-safe windows.** A slot reserved before the wall clock stepped back is shifted by the step, so it neither
   frees room early nor blocks the lane.
7. **TLS is verified.** The official Angel One SDK disables certificate checks (`ssl.CERT_NONE`) and logs request
   headers (API key) on errors; this client does neither.
8. **Candle disagreements never suspend trading.** Vendors aggregate bars differently; only price disagreements
   (LTP, bid, ask) suspend new entries in a stock.
9. **Renewed Dhan tokens are shared safely:** `work/runtime/dhan_session.json`, mode 0600, keyed by a hash of the client
   id, so every worker uses the newest token without editing `.env`.

## Not done (and why)

- **FYERS data WebSocket.** Its v3 socket uses a proprietary binary protocol that is only implemented in FYERS's SDK;
  a hand-written client without a way to test it against live data was not worth the risk. FYERS stays REST, now
  with per-endpoint counts. Angel One and Dhan cover live feeds.
- **Live-mirror changes.** Real-money order routing is untouched; the data worker has no order capability.
- **Profitability claims.** None. The plan's acceptance checks (freshness, agreement, capacity, decision parity,
  failure recovery) are measured in shadow before anything is switched on.

## Upstox replaces Dhan (2 Dec 2026, owner's decision)

Dhan's free plan has no market data (below), so the owner replaced it with **Upstox**, whose market data is free with
the read-only **Analytics Token** (account.upstox.com/developer/apps -> Analytics -> Generate Token; valid 1 year, no
daily login, no static IP for market data; only one active per account). Upstox developer documentation, read 2 Dec 2026:

* Limits: 50/s, 500/min and 2,000 per 30 minutes, per API and per user; exceeded = HTTP 429 / UDAPI10005 (repeated
  breaches can suspend access). Avyakta's lanes (quota.py): UPSTOX:quote, UPSTOX:history, UPSTOX:intraday each
  0.25 s spacing, 200/min and 1,800/h (so no 30 minutes can exceed 2,000), UPSTOX:auth for the market-status check.
* Full market quote GET /v2/market-quote/quotes: up to 500 instruments a request, last price, last trade time (ms),
  volume, net change, 5-level depth with quantities, circuit limits. Keys are ISIN based (NSE_EQ|INE002A01018) from the
  public NSE.json.gz master (tick_size in paise).
* Candles V3: historical /v3/historical-candle/{key}/{unit}/{n}/{to}/{from} (minutes 1-15: a month a request, from
  Jan 2022; hours: a quarter; days: a decade, from 2000); today's bars on /v3/historical-candle/intraday/..., asked only
  on a trading day and, for daily candles, only after 15:35 (the morning catch-up stays at one request a stock).
* Market Data Feed V3 (free: 2 connections) is protobuf, not decoded here: Upstox serves history, scanner, marks and
  books; Angel One keeps the live feed (mdconfig.STREAMING / supported()).
* Order of the bulk routes (mdconfig.PREFERRED): Upstox, then Dhan, then Angel One, then FYERS. Marks and books: FYERS
  primary, the active providers as failovers. The adapter (providers/upstox.py) goes through netio: GET-only allowlist
  (quotes, candles, market status), Upstox error format (errors[0].errorCode), token redacted from every message.
* Setup: `--keys UPSTOX` (hidden token entry, then the read-only test) and `--activate UPSTOX ANGEL`. Dhan's adapter
  stays in the code, dormant, for a paid Data API later.

## The data allowance on the owner's free plans (2 Dec 2026)

The owner has the free Dhan plan and the free Angel One SmartAPI. Checked against the providers' own pages:

* **Dhan free plan = Trading APIs only** (orders, positions, funds). Quotes, historical candles and the live feed are the
  Data API, ₹499 + tax a month; the old "free after 25 trades" offer is discontinued (dhan.co support FAQ). Avyakta's
  Dhan adapter is read-only market data, so on the free plan **every Dhan route stays off**: its smoke test fails at
  Entitlement, `--activate DHAN` refuses and says why, and no Dhan keys are needed.
* **Angel One free SmartAPI includes market data.** Published limits used as ceilings (quota.PUBLISHED): getCandleData
  3/s, 180/min, 5,000/h (staff-confirmed on the SmartAPI forum); quotes 1/s by the endpoint note (the stricter of two
  pages); WebSocket streaming 3 connections per client code. Several 2026 forum threads report AB1021 "Too many requests"
  on getCandleData far below those limits, so AB1021 is classified as a throttle (netio.classify): the lane pauses, its
  per-minute ceiling drops for the day (quota.STRIKE_SCALE) and the router falls back to FYERS.

| Work | Served by (active Angel One, Dhan off) | Avyakta ceiling (provider limit) |
|---|---|---|
| Prices for stops / entries (marks) | live feed (data worker, Angel One) -> FYERS -> Angel One REST | feed: 1 of 3 connections, <= 50 monitored stocks; FYERS 40/min, 4,500/day |
| Order books for paper fills | FYERS -> Angel One (5 levels, one source per fill) | FYERS: last 2,000/day reserved for the fleet in market hours |
| 15-minute signal bars, adaptive-target bars | FYERS (decision data stays on the primary) | FYERS 40/min |
| Scanner sweeps / charts' snapshots | live-feed cache -> Angel One (50 a FULL request) -> FYERS | ANGEL:quote 1.15 s spacing, 45/min, 2,500/h, 3,500/day (1/s, 500/min, 5,000/h) |
| Evening refresh, BACKFILL, chart history | Angel One -> FYERS | ANGEL:history 0.45 s spacing, 120/min, 3,500/h, 6,000/day (3/s, 180/min, 5,000/h) |

A typical day's Angel One candle need: 1,208 daily series (1 request each; the 506 stocks with no daily history get their
3-year window in one ONE_DAY request of up to 2,000 days) plus the top 100's 15-minute year (200 days a request): about
1,300-1,400 requests, ~12 minutes at 120/min, well inside 3,500/h. That is the load that exhausted FYERS on 1 Dec 2026
(1,190 stocks deferred); FYERS's 4,500 a day are left to the trading fleet. Setup: `--keys ANGEL`, then
`--activate ANGEL`, then STOP FLEET -> START ALL.

## How to switch it on (your steps)

From Terminal in `~/ZillersIndia` (`india_terminal/mdcli.py`; the same rules as the System page):

1. `venv/bin/python -m india_terminal marketdata --keys DHAN` and `... --keys ANGEL`: type the keys (secrets hidden;
   saved only in `.env`, owner-only, other lines kept): Dhan `DHAN_CLIENT_ID`, `DHAN_ACCESS_TOKEN` (web.dhan.co → My
   Profile → Access DhanHQ APIs; Data API subscription needed), optional `DHAN_PIN` + `DHAN_TOTP_SECRET` (Avyakta then
   makes its own daily token); Angel One `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET`. Each
   run ends with the provider's read-only smoke test (also `--smoke DHAN`, or System → Data providers → **TEST**).
2. `venv/bin/python -m india_terminal marketdata --activate DHAN ANGEL`: multi-provider mode with **every route active**.
   The owner chose on 2 Dec 2026 to skip the shadow stage, so the two-session wait for marks and books is gone; only a
   passed smoke test is still required (a wrong key must never cut off prices). Dhan is asked first for the bulk routes
   (history, scanner). FYERS stays the primary for marks and books, with the live feed first and the extra providers as
   failovers.
3. Running paper fleet: **STOP FLEET → START ALL** to move it onto the new sources. `--status` shows where things
   stand; `--single` (or Mode **Single provider**) switches everything back to FYERS at once.

## Sources (exact revisions)

- Dhan: `dhan-oss/DhanHQ-py` @ `a7b384ab2aa7621fa3c2b9801f62fd9052831858`: `src/dhanhq/marketfeed.py` (packet layouts),
  `_market_feed.py`, `_historical_data.py`, `dhan_http.py`, `auth.py`, `_security.py`.
  `dhan-oss/dhanhq-skills` @ `6b43f98b97209368e27932fa604ab243c5120a99`: `references/live-feed.md` (5 connections,
  5,000 instruments, 100 per subscribe message), `market-data.md`, `error-codes.md` (rate table, DH-90x / 80x codes),
  `instruments.md`.
- Angel One: `angel-one/smartapi-python` @ `7f10dad8baad16c4c17d658818cfd574a90cbf53`: `SmartApi/smartConnect.py`
  (routes, login, token refresh), `SmartApi/smartWebSocketV2.py` (SmartStream binary layout, headers).
- RFC 6455 (WebSocket framing). FYERS limits and the plan's other citations are as listed in the plan.

Tests: `tests/test_market_data.py` (37) and `tests/test_providers_multi.py` (30), in a suite of 362.
