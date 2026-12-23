# market-lab → ZILLERS India: feature map and port

Source: <https://github.com/heysanjeevv/market-lab> (commit `ba3f771`, MIT License, © 2026 Market Lab contributors).
market-lab is a local NSE dashboard (port 8810) with four parts: **Smart Money**, **Sector Map**, **Charts with a
research note**, and **Swing Lab**. It pulls prices from Yahoo, NSE's website, Google News and Wikipedia.

This port follows three rules:

- **No new data sources.** Every ported feature reads what ZILLERS already archives: `candles.db` (daily and
  intraday bars), `quotes.json` (the worker's broker quotes), `controls.json` / `exchange.json` (bhavcopy turnover
  and delivery), `universe.json` (the top-2,000 liquidity ranks), `sectors.json` (board sectors), the money-flow
  snapshots, and `fundamentals.db` (NSE XBRL results). **No page calls FYERS when it is viewed.** Features that
  need Yahoo, Google News or Wikipedia are listed under *Not ported*.
- **Rewritten, not pasted.** The code is new Python/stdlib + numpy in ZILLERS' style. Rules and thresholds are the
  published ones (a 3-ATR trail, a 20-day breakout and so on); the implementations, names and UI are ZILLERS' own.
  MIT allows copying. Credit and the licence notice are at the end of this file.
- **Research and paper only.** Nothing here places orders, and live routing stays locked.

## Feature list

Status: **Exists** = ZILLERS already has an equivalent. **Partial** = ZILLERS covers part of it. **Ported** = built in
this change. **Not ported** = left out, with the reason.

### Smart Money (market-lab home page)

| market-lab feature | ZILLERS equivalent | Status |
|---|---|---|
| Every F&O stock's move since the open, as intraday paths | Quant → *Sector Rotation* (intraday sector lines from the money-flow snapshots), Live tiles with 15-minute sparklines | Exists |
| Waterfall of strongest / weakest stocks | Quant → *Sector Rotation* bullish / bearish tiles; Scanner shortlist | Exists |
| Sector chips with today's move | Quant → *Money Flow* sector board | Exists |
| Live tiles for the three indices (Nifty, Bank Nifty, Sensex) | Live page, Quant blueprint context chips (Nifty, VIX, Bank Nifty) | Partial (no Sensex: ZILLERS has no BSE feed) |
| Next F&O expiry dates | `blueprint.expiry_weekday` / `monthly_expiry` (Quant strategies) | Exists |
| 3-second tick polling of Yahoo | ZILLERS reads the worker's `quotes.json`. Polling a feed on every page view breaks the FYERS budget. | Not ported (by design) |

### Smart-money structure on charts (`sm/structure.py`, `sm/smc.py`)

| market-lab feature | ZILLERS equivalent | Status |
|---|---|---|
| Fractal swings, confirmed *n* bars later, labelled HH / LH / HL / LL | Desk → **Smart-Money Structure** panel (`india_terminal/structure.py`) | **Ported** |
| Break of structure (BOS) and change of character (CHoCH) | same panel: markers on its chart and in the event list | **Ported** |
| Order blocks (last opposite candle before the break; fresh / tested / broken) | same panel: shaded boxes | **Ported** |
| Fair-value gaps (3-candle imbalance; open / filled) | same panel: shaded boxes | **Ported** |
| Liquidity levels: previous day high / low / close, CPR, opening range, previous week high / low, and their sweeps | same panel: level lines and sweep events | **Ported** |
| Support / resistance zones (swing prices clustered within ½ ATR, scored by touches and recency) | same panel | **Ported** |
| Volatility regime (ATR percentile) and trend (price vs EMA 50 / 200, slope) | same panel, summary chips | **Ported** |
| Session VWAP | Desk chart already draws VWAP (session for intraday, rolling 20 for daily) | Exists |

### Sector Map (`sx/`, `web/sector.html`)

| market-lab feature | ZILLERS equivalent | Status |
|---|---|---|
| Sectors against Nifty for today, a week, a month and 3 months | New page **Sectors** (`/sectors`, `india_terminal/sector_map.py`) | **Ported** |
| Rank and rank change ("climbers"), weekly rank history | Sectors page: rank, change against 5 sessions ago (the previous session for *today*), and a 10-week rank trail | **Ported** |
| Drill into a sector: breadth (above the 50-DMA now and a week ago, rose this week, near the 52-week high, busy volume), movers and laggards, member table | Sectors page → sector detail | **Ported** |
| Sector vs Nifty relative chart (rebased to 100) | Sectors page → sector detail chart | **Ported** |
| One stock up close: against its sector by horizon, rank inside the sector, peers, 3-month lines (stock / sector / Nifty), volume against normal | Sectors page → stock card | **Ported** |
| Sector index PE, NSE 4-level classification (industry / basic industry), "themes" by basic industry | ZILLERS stores board sectors (`sectors.json`), not NSE's basic industries or index PE | Not ported (needs NSE quote-page scraping, a new source) |
| Market search (sectors and stocks) | Markets page search and the Desk symbol box; the Sectors page filters by name | Exists |
| News headlines pinned on charts, and the move since each headline | ZILLERS has no news feed | Not ported (Google News is a new source) |

### Charts and the research note (`lab/research.py`, `lab/industries.py`)

| market-lab feature | ZILLERS equivalent | Status |
|---|---|---|
| 1-minute to daily candles | Desk chart (30s, 1m, 5m, 15m, 1h, 1d, 1wk) | Exists |
| Daily chart with the swing rules' past signals and stop / target boxes | Swing page → stock chart with trade boxes for any of the 23 rules and 7 exits | **Ported** |
| Quarterly results for the last quarters | Desk → **Research Note** panel (`india_terminal/stock_note.py`) from `fundamentals.db` (NSE XBRL) | **Ported** (only for stocks whose filings are archived) |
| Valuation against the sector (PE vs peers) | Research Note: trailing PE from archived EPS vs the median of sector peers that have filings | **Ported** (limited by filing coverage) |
| Peers and sector strength | Research Note: sector peers' 3-month moves; stock vs sector vs Nifty | **Ported** |
| Strengths / weaknesses list and a score out of 100 | Research Note: rule-based scorecard (growth, profitability, valuation, momentum, stability) | **Ported** |
| What drives the sector (oil, rupee, rates, monsoon …) | Research Note: a short, original line per board sector (no live macro prices) | **Ported** (static text) |
| Company description (Wikipedia), debt / equity and interest cover (NSE results-comparison page), live macro prices (crude, USD/INR, copper, S&P 500 from Yahoo) | — | Not ported (new sources) |
| Quant analytics (beta, volatility, GARCH, VaR) | Desk → *Quant Analytics* | Exists (ZILLERS has more here) |

### Swing Lab (`lab/swing*.py`, `web/lab.html`)

| market-lab feature | ZILLERS equivalent | Status |
|---|---|---|
| 23 daily swing rules × 7 exit rules tested across the whole universe, next-day-open entries, gap-through-stop fills, delivery costs | New page **Swing** (`/swing`, `india_terminal/swing_lab.py`). Costs come from ZILLERS' own CNC fee table (`config/india.json`) plus slippage | **Ported** |
| Per-rule scorecard: trades, win rate, net %, average R, holding days, excess over the equal-weight universe, in-sample vs out-of-sample, positive years | Swing page → *Rule scorecard* (best exit per rule, every exit on click) | **Ported** |
| "Still working" filter and the removed list | Swing page: rules that pass (excess ≥ 0.25 %, out-of-sample excess > 0, net > 0) are marked | **Ported** |
| Candidate system (VCP break, Nifty above its 200-DMA, 3R / 40 days, 10 slots) as a portfolio vs Nifty and the equal-weight universe: CAGR, max drawdown, Sharpe, by year | Swing page → *Model portfolio* | **Ported** |
| Which kinds of stocks the candidate worked in (sector, liquidity, base width, strength vs Nifty) and its best stocks | Swing page → *Where it worked* | **Ported** (company size replaced by liquidity rank: ZILLERS has no market-cap field) |
| Radar of setups forming, tomorrow's buy list, the model's open positions, recent exits | Swing page → *Radar* | **Ported** |
| Per-symbol backtests of trend / breakout / mean-reversion rules | Lab (Strategy Lab, discovery, engines, Lean) already tests 40+ rules per symbol, VCP / Darvas / Stage 2 included | Exists |
| Cross-sectional 6-month momentum with a 200-DMA filter | Lab → *Portfolio Replay* (momentum model) and the framework | Exists |

### Intraday strategy lab (`lab/strategies.py`, `engine.py`, `analyze.py`, `adaptive.py`, `panel.py`, `gaps.py`, `regime.py`, `live.py`)

| market-lab feature | ZILLERS equivalent | Status |
|---|---|---|
| 39 intraday rules on 5-minute bars (ORB, VWAP, EMA, Supertrend, MACD, candles…) | Lab: intraday rule set (`popular_rules.intraday`, `india_rules.positions_intraday`), engines | Partial: ZILLERS has its own intraday set, not market-lab's list |
| Smart-money entry rules (sweeps, BOS, order block, FVG retest, BOS 50 % pullback, double bottom) | Not in the Lab catalogue; the structure read is ported to the Desk | Not ported (only about 110 symbols have 5-minute history, too few to test the rules) |
| Scoring by stock filter with an in-sample / out-of-sample split | Lab promotion gate (walk-forward, deflated Sharpe, verified data) | Exists |
| Monthly walk-forward strategy rotation | Lab → strategy discovery (scheduled), Scanner rotation | Exists |
| Cross-sectional "most moving stocks" panel test | Scanner ranking + framework alpha models | Exists |
| Pre-open regime (Nifty trend, efficiency ratio, India VIX) | `controls.json` regime, VIX sizing, Quant HMM regime | Exists |
| Gap study on intraday bars | — | Not ported (needs deep 60-minute history; ZILLERS has only 24 symbols) |
| Paper journal of the candidate on the indices | Paper fleet, Bots, P&L and the Quant forward journal | Exists |
| Yahoo 5-minute / hourly history downloads | ZILLERS' FYERS backfill (budgeted) and NSE bhavcopy | Not ported (new source; FYERS budget) |

## What was built

| Piece | Files | API |
|---|---|---|
| Sector Map page | `india_terminal/sector_map.py`, `static/sectors.html`, `static/sectors.js` | `GET /api/sectors?range=today|w1|m1|m3`, `GET /api/sectors/detail?name=…`, `GET /api/sectors/stock?symbol=…` |
| Swing Lab page | `india_terminal/swing_lab.py`, `static/swing.html`, `static/swing.js` | `GET /api/swing` (summary; starts a background study when none exists or a newer session has closed; `?refresh=1` re-runs, at most every 10 minutes), `GET /api/swing/trades?symbol=…&rule=…&exit=…` |
| Smart-Money Structure (Desk panel) | `india_terminal/structure.py`, `static/desk-port.js` | `GET /api/structure?symbol=…&interval=…` |
| Research Note (Desk panel) | `india_terminal/stock_note.py`, `static/desk-port.js` | `GET /api/note?symbol=…` |
| Routing | `india_terminal/ported_api.py` (one dispatcher), two lines in `__main__.py`, nav entries in `static/common.js` | — |
| Tests | `test_sector_map.py`, `test_swing_lab.py`, `test_structure.py`, `test_stock_note.py`, `test_ported_api.py` | — |

### How the data is used

- **Daily bars** come from `service.records(symbol, "1d")`. These are closed, validated bars with ZILLERS' corporate-action
  handling. A daily move over 35 % is treated as a bad print or an unadjusted split. It is dropped from equal-weight
  series, and the swing study skips trades around it.
- **Today's move** uses `quotes.json` when its stamp falls on today's open session. Otherwise it uses the last closed
  daily bar, labelled *last session*. Nifty today comes from the money-flow snapshots, or Nifty's last daily close.
- **Sectors** are the board sectors in `sectors.json` (the same as Quant's money flow), limited to the top-2,000
  universe.
- **The swing study** runs in a child process (`python -m india_terminal.swing_lab`). It reads `candles.db`
  read-only and writes `work/runtime/india/swing_lab.json`. It makes no network calls. It splits the stocks over all
  cores but two (`INDIA_SWING_WORKERS` overrides this); the result does not depend on the number of processes.
- **Results** come from `fundamentals.db`. Bank filings archive total income but no profit or EPS, because the
  bank-format XBRL is not parsed yet. For those stocks the note scores income growth only, and says so.

## Credit and licence

The rule ideas, exit set, portfolio framing and page structure come from market-lab:

```
MIT License

Copyright (c) 2026 Market Lab contributors

Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
documentation files (the "Software"), to deal in the Software without restriction, including without limitation
the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
to permit persons to whom the Software is furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all copies or substantial portions of
the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO THE
WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE AUTHORS OR
COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR
OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE SOFTWARE.
```

Educational and research software, not investment advice. Backtests describe the past on archived data, with
survivorship bias: the universe is today's top 2,000.
