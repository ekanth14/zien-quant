# Avyakta: what changed, by date

These versions had no numbers. Each date is the day a change was put to use. Everything trades with paper money unless
it says otherwise. The newest version is on top, and this folder holds that newest version.

## 22 December 2026

**Added**
- **Big Player Paper Bot** on the Flow page, between the radar and the river: a separate paper experiment that follows
  the radar's BIG alerts, long or short, with its own records, cost model, study mode and CSV export. It is switched off
  until someone starts a session. Its four original rules lost 0.18 to 0.30 % per trade after costs. The *Fresh run* rule
  did better but is unproven. See [the guide](docs/BIG_PLAYER_PAPER_BOT.md) and
  [the report](docs/BIG_PLAYER_PAPER_BOT_REPORT.md).

**Fixed**
- **Closing time.** NSE's continuous trading has ended at 15:30 for every share since 7 December. The clock, the closing
  value and the day's last candles now follow that.
- **AI reviews were cut off.** The local model's answers stopped at 350 tokens and were then counted as a refusal. The
  limit is now 1,500.
- Invited viewers can open the P&L and bots pages. Details of the broker account need the administrator's sign-in.
- Charts that have stopped updating say so.

## 18 December 2026

- The REVERSE view on the P&L page is now an exact mirror of the trades as they happened, before charges.
- The buy queue of the long-term book shows why each purchase is waiting.

## 17 December 2026

- **Stop guard switch** on the Live page. The stop guard blocks new entries after three stop-outs in four hours.

## 16 December 2026

- **Further-rise line** on BIG UP cards: how far similar alerts went on to rise. Display only.
- Fixed missing radar alerts: repeated long-term buy attempts had used up the quote allowance.
- Fixed fresh quotes being judged old, which had stopped every long-term purchase.

## 15 December 2026

- **SAME / REVERSE view** on the P&L page. It changes only what is shown.
- Long-term book: the ranking blends steady rise with 6 and 12-month momentum, each holding is half as large, a plan
  needs complete daily candles, and a buy waits while the spread is above 0.20 %.
- Intraday book: up to 25 entries a day, and new entries stop after a 5 % daily loss.
- Charges are shown apart from the trading result.
- Long-term orders are tried again after a network failure.
- The practice charts show the average price of the day (VWAP).

## 9 and 10 December 2026

- **Desk practice**: replay 1 September to 30 November 2026 with radar alerts and trade by hand with practice money, on
  one to four charts at once. See [docs/PRACTICE_DESK.md](docs/PRACTICE_DESK.md).
- A peak-watch card pauses after an hour without news.

## 8 December 2026

- **Two paper books**: intraday (₹2 lakh, long and short) and long-term (₹10 lakh, long only), each with its own limits.
  See [docs/BOOKS.md](docs/BOOKS.md).
- **Long-term rules**: a momentum portfolio of up to 12 shares, reviewed monthly. See
  [docs/LONGTERM_RESEARCH.md](docs/LONGTERM_RESEARCH.md).
- **Peak watch** on the radar cards, with a stricter "peak confirmed" call. It only notifies. See
  [docs/PEAK_WATCH_RESEARCH.md](docs/PEAK_WATCH_RESEARCH.md).
- A live feed for the radar, separate from the trading data.
- New entry rules for long trades. Short trades were left as they were.
- Intraday positions that could not be closed because the prices were missing are settled the same evening.
- The Mac stays awake during market hours, and an administrator stays signed in through the trading day.
- Flip mode, an experiment that trades the mirror image of every signal. It is off: over a year it lost after costs.

## 7 December 2026

- **Big Player Radar** on the Flow page: unusual buying and selling, and the bulk and block deals NSE publishes. It only
  notifies.
- The rules added since 30 November are paused by their switches: the open-risk limit, the reward-to-risk minimum, the
  trailing stop, the adaptive profit target, the delivery holding rule and the model veto. The morning short rules stay.

## 3 and 4 December 2026

- Tabs on the long pages.
- The System page checks when the Upstox token expires, and new tokens are picked up without a restart.
- Angel One: longer pauses after a failed login.

## 2 December 2026

- **Upstox** as a provider, commands to connect and test each provider, and request allowances for the free plans.
- The adaptive profit target, a trailing stop and the model veto went live on paper (paused since 7 December).
- A review panel on the P&L page, and the [run guide](docs/RUN_GUIDE.html).

## 1 December 2026

- **Several data providers**: Dhan and Angel One beside FYERS, with one shared request allowance for each account. See
  [docs/MULTI_PROVIDER_MARKET_DATA.md](docs/MULTI_PROVIDER_MARKET_DATA.md).
- **Paper-trading audit**: every fill comes from a recorded order book, and paper trading can only read market data. See
  [docs/PAPER_TRADING_AUDIT_IMPLEMENTATION.md](docs/PAPER_TRADING_AUDIT_IMPLEMENTATION.md).
- Two morning rules for short trades.
- No sale of delivery shares on the day they were bought, and an adaptive profit target for them (paused since
  7 December). See [docs/CNC_HOLD_AND_ADAPTIVE_TARGET.md](docs/CNC_HOLD_AND_ADAPTIVE_TARGET.md).
- One company can be at most 15 % of the account. A limit on the total open risk (paused since 7 December).

## 28 and 30 November 2026

- Position sizes use the intraday margins Zerodha publishes.
- The shortlist is refreshed every 30 minutes.
- No new purchases while the daily candles are behind.
- Overnight positions are valued at NSE's official close.

## 25 November 2026

- The name Avyakta, with its icon.
- **Telegram group bot** set up on the Mac.
- LEAN cross-check on the Mac, and NIFTY 50 history for the Lab.
- FYERS request budget shared by all parts of the program.
- Fixes for the chart intervals, the start and the Lab.
- More checks before real trading can be armed.

## 24 November 2026

- **Long and short** paper trades.
- Only shares with more than 3 times intraday leverage are traded.
- **Real-trading panel** on the Live page. It is off, and an administrator has to arm it.

## 22 and 23 November 2026

- The starting point: the "ZILLERS India for macOS" package (build 50519e4) with the first pages, the paper fleet, the
  Strategy Lab, the order-flow river, the paper bots and the installer.
- Fixes for the start on a Mac and for the pace of FYERS requests.
