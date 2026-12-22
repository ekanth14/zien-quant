# Two paper books: Intraday and Long-term (from 9 Dec 2026)

Owner's request, 8 Dec 2026: two sections, one intraday and one long-term CNC, funded separately: about Rs 2 lakh
for intraday (with leverage) and about Rs 10 lakh for long-term holding.

Code: `india_terminal/books.py` (settings), `ledger.py` (sizing, caps, limits, the P&L report), `fleet.py` (the
entry check per book). Config: the `books` block in `config/india.json`. The fleet reads it at START ALL.

## The two books

| | Intraday | Long-term |
|---|---|---|
| Product | MIS, long and short, flat by 15:00 | CNC, long only, held for weeks to months under the long-term rules (below) |
| Capital | Rs 2,00,000 | Rs 10,00,000 |
| Leverage | Zerodha MIS leverage for the stock (up to 5x), only the margin is blocked | none: cash only |
| Risk per trade | 0.5 % of the book at the stop (Rs 1,000 at the start) | the long-term rules: half of 95 % / 12 = 3.96 % of the book a holding (about Rs 39,583; 7.92 % until 15 Dec 2026); any other CNC buy: 0.5 % at the stop |
| Most in one stock | 1x the book in shares (Rs 2 lakh, Rs 40,000 margin at 5x) | 10 % of the book (Rs 1 lakh) |
| Most in shares overall | 4x the book (Rs 8 lakh); a fifth of the 5x buying power is kept as a cushion | 95 % invested; the rest is kept for charges |
| Open at once / per sector | 6 / 2 | 12 / 3 |
| New entries a day | 25 (12 until 15 Dec 2026) | 4 |
| Day's loss limit | 5 % of the day's opening value (Rs 10,000 on Rs 2 lakh; 2.5 % until 15 Dec 2026): no new entries for the rest of the day | 3 % |
| Drawdown limit | 10 % below the book's peak: no new entries until you review it | 15 % |
| Stop guard | 3 stop-outs in 4 hours in this book: it waits | the same, this book only |

Leverage raises the shares held, never the loss allowed: the 0.5 % risk at the stop decides the size first, and the
caps above only cut it further.

Each book has its own cash, value, sizing, caps, stop guard and loss limits. One book's losses never size or pause the
other. Open positions are always managed (stops, targets, square-off), paused or not.

The fleet-wide halt latch (`risk.loss_limit` 3 %, `risk.drawdown_limit` 15 % of both books together) stays as the
last line, set wider than both books. Since 15 Dec 2026 (owner, testing phase, intraday only: 25 entries a day and a
5 % day loss limit) the halt's 3 % of the day's opening (about Rs 36,000) is wider than either book's day limit alone
(Rs 10,000 or Rs 30,000) but not both at once (Rs 40,000): on a day both books lose heavily, the halt can act first.

## The start

* The books start on 9 Dec 2026 (`books.since`), with fresh capital: Rs 12 lakh in all.
* The 76 trades closed before that (25 Nov to 8 Dec, one Rs 10 lakh pot, net about -Rs 5,037) stay on record. They
  appear in Trades and Performance with Book "before the books" and count in neither book.
* The three CNC holdings still open (LAURUSLABS, INDHOTEL, HCLTECH) move into the long-term book at their entry
  prices.
* A position's book is its product: MIS is intraday, CNC is long-term.

## The P&L page

* **Paper account · both books:** the total from the books' start, and a "Before the books" line.
* **Intraday** and **Long-term (CNC)** panels, side by side:
  * a status chip: TAKING ENTRIES, NO ROOM NOW, PAUSED or FLEET STOPPED, with the reason;
  * the book's value, its P&L since the start and today's P&L. Intraday (owner, 15 Dec 2026): its P&L since the start,
    today's P&L, realised and unrealised are shown before charges, with the charges paid (since the start and today) in
    their own tile, in SAME and REVERSE alike (the DIRECTION switch); the book value, its curve, the loss and drawdown
    limits and the fleet's own rules stay after charges. The long-term panel and the account totals are unchanged;
  * its value curve against the starting capital;
  * three bars: today's loss against the limit, the drawdown against the limit, and shares held against the cap;
  * its working figures (free cash, margin, room to add, slots, entries today, risk per trade, win rate, charges);
  * its own positions.
* A Book column in Open positions and Closed trades, and a Book filter in Performance.

Telegram's P&L message adds a line per book. It loads the new code at its next restart.

## After a drawdown pause

A book that falls its `drawdown_limit` below its peak takes no new entries until you review it. To restart it, set
that book's `peak_from` in `config/india.json` to the review day (for example `"2026-12-20"`), then press STOP FLEET
and START ALL. Its peak is then measured from that day.

## The long-term rules (added 8 Dec 2026)

The long-term book now buys and sells by its own rules: a momentum portfolio of up to 12 of the 200 most traded NSE
stocks, ranked by a blend of Clenow's score with 6- and 12-month momentum (since 15 Dec 2026; Clenow's score alone
before), reviewed after the last session of each month, with a weekly 100-day-average check
and a disaster stop 25 % below each buy; no target and no time limit (`india_terminal/longterm.py`, the `longterm`
block in `config/india.json`). The research, the rules in full and the sources: docs/LONGTERM_RESEARCH.md.

* TREND-tier long signals, which used to go to delivery (CNC) for a five-session swing, now go to the intraday book
  as MIS (`longterm.trend_tier` "mis"; "cnc" restores the old route, "off" skips them).
* The three carried CNC holdings keep their own stop, target and five-session limit. They take 3 of the 12 slots
  until they close; the rules never sell them.
* The P&L page shows a **Long-term rules** panel under the two books (the next session's sells and buy queue, the
  holdings under the rules, the ranking, the log) and the research on the Research tab.
* The rules fell 24 % at their worst in the test, so the book's 15 % drawdown pause will likely trigger in a deep
  correction (see "After a drawdown pause").

## Not changed

* Entry signals.
* CNC exits of positions the long-term rules did not open: the stop, the target, or five sessions.
* The short rules: `short_rules`, its logic and its config. Shorts are now sized from the intraday book.
* The flip switch, which stays off.
