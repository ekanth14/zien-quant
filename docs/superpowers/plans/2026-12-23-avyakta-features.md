# Avyakta features in ZILLERS

**Goal:** bring every feature of pull request 6 (Avyakta, by chethanchintu) into ZILLERS, except its code for real orders.

**Source:** commit history of pull request 6, folder `avyakta/`. **Already here:** the radar, the momentum portfolio, order-book
fills, the Lab, LEAN, SIP and grid bots, the Telegram bot.

## Rules for every stage

- Paper only. `live_trading.py` and the real-trading panel stay out, and no module may import code that can send an order.
- The main paper account keeps its limits (4 open, 2 a sector, 8 entries a day, 2% daily loss, 10% drawdown). New books have their own
  money and their own limits.
- A rule that lost money in the author's tests, or that the author paused, goes in switched off, with its result shown beside the switch.
- Heavy arithmetic is written in Rust with a Python reference, and tests compare the two. Every new book's orders pass the OCaml check.
- Works with any provider ZILLERS has, Kite included, and on Windows. Mac-only parts get a Windows version.
- Nothing is copied that names private files on the author's computer. The author is credited where a rule is used.
- Tests use scratch folders and stand-in answers, never the real login or `work/runtime`.

## Stages

1. **Flow page, information only.** Peak watch with its stricter "confirmed" call, the pause after a quiet hour, the further-rise line,
   and NSE's bulk and block deals with the client's name. Check NSE's closing time (15:15 or 15:30).
2. **Two more paper books.** Intraday (Rs 2 lakh, long and short, Zerodha's leverage, flat before the close) and long-term (Rs 10 lakh).
   Short selling, the two morning short rules, the no-sale-on-the-day-of-purchase rule, partial fills, stops on the tick grid,
   settling a position that couldn't be closed, and the stop-guard switch.
3. **P&L page.** What worked and what didn't, with the number of trades behind each figure, the SAME / REVERSE view, CSV files, and
   the comparison of what the AI refused with what it let through.
4. **Desk practice.** Replay past days candle by candle with radar alerts, 1 to 4 charts, buying and short selling by hand with practice
   money, and the measuring tool.
5. **Running it.** A second provider that takes over when the first fails, a request allowance for each provider, live price streams,
   account tests, keeping the PC awake during market hours, recovery after a lost connection, extra start-up checks, and read-only
   viewer links (off until the administrator makes one).
6. **Experiments, switched off.** The Big Player Paper Bot and its study, flip mode, the adaptive profit target and the trailing stop.

**Left out:** real orders; the old site's changes in the same pull request (that site is gone); Mac install scripts, except the
installer ZILLERS already has.
