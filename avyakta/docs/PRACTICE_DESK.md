# Desk: Big Player Radar practice (from 9 Dec 2026)

The Desk page (`/`) is now a practice simulator for the Big Player Radar. You pick a trading day between
1 September and 30 November 2026 and the session replays from 09:15 IST, like a live day. The radar alerts its
companies when it would have that day. Each company's chart then fills in one closed candle at a time, and you
trade it by hand with ₹2,50,000 of practice money. You can go long (BUY, then SELL) or short (SELL SHORT, then
BUY BACK).

Stock links across the site (`/?symbol=X`) still open the original Desk stock chart.

## Using it

- **Pick a day.** Use the Trading day list or the ‹ › buttons. Holidays and the 8 Nov Muhurat session are listed but
  greyed out.
- **Run the replay.**
  - **Start** opens the session at 09:15.
  - **Pause** and **Resume** stop and continue it.
  - **Next candle** closes the candle now forming and opens the next one: the clock stops one second into the new
    candle, where its opening price is known, so a waiting order fills on that press. You can also press → or N.
  - **Speed** runs from 1× (real time) to 300×.
  - **Reset day** clears that day's practice.
  - Space starts or pauses.
- **Watch for companies.** A company appears in the radar panel on the right at its first alert. Its chart opens on
  the left with candles from 09:15 up to the last closed candle. By default the replay pauses when a new company is
  alerted; there is a tick box to turn this off.
- **Choose how many charts (Charts 1 · 2 · 3 · 4).**
  - 1: one large chart. 2: one above the other. 3: two side by side, one wide below. 4: a 2 × 2 grid, one chart
    per radar company of the day. On a phone the charts stack in one column.
  - Each new radar company goes on the next empty chart. When no chart is empty and the replay pauses for the alert,
    it replaces a chart whose company has no open position or waiting order. The active chart is tried first. If
    every chart holds a position or a waiting order, nothing is replaced: the status line says so, and the new
    company's card puts it on a chart.
  - Click a chart to make it active (blue edge). The order row, Next candle's length and the source line under the
    charts follow the active chart. A radar card makes its chart active if the company is already shown; otherwise
    the company replaces the active chart's company. Cards say which chart shows them (CHART 1–4).
  - Changing the number of charts keeps the companies already shown (always the active one) and fills empty charts
    with the other alerted companies in alert order. The choice is kept for every day; each day remembers its own
    charts.
- **Use the charts.**
  - Choose 1m, 3m, 5m or 15m candles for all charts. The longer candles are built from the 1-minute ones already
    revealed. A company with only 15-minute data stays on 15m and says so in its legend. − / + / Fit / Latest act on
    every chart.
  - The legend shows the last finished candle's OHLC and volume, then LTP: the opening price of the candle now
    forming. Its high, low and close appear only when it ends, since no ticks are archived. Hovering shows any
    candle.
  - Radar alerts are marked on the chart (BIG↑ / W↑ / REV), and so are your fills (B / S, SQ for a square-off).
- **Trade.**
  - The BUY / SELL buttons on each chart work like Kite's: BUY buys back if you are short, and SELL sells short if you
    hold nothing. They trade that chart's company, with the quantity in the order row, and make that chart active.
  - The order row below the chart has separate BUY, SELL, SELL SHORT and BUY BACK buttons. A quantity smaller than
    your position is a partial exit. Max fills in the largest affordable buy, or your whole position.
  - Positions have an "Exit all" button. Waiting orders can be cancelled.
- **Saving and export.**
  - Progress is saved in the browser and comes back paused after a refresh. Each day has its own account.
  - Saving starts only after the saved practice has been read, so a page that fails to load never overwrites it.
  - Each save rewrites only the day that tab has open, so two tabs on different days don't undo each other. Two tabs
    on the same day: the last save wins.
  - Saved text that can't be read is kept aside under the key `avyakta.practice.v1.unreadable`, not dropped.
  - At speeds above 1×, the replay pauses when the browser tab is hidden.
  - "Export this day" and "Export all days" download the orders as CSV.

## Data (work/runtime/practice.db)

Build or rebuild it in the Avyakta folder with:

```
venv/bin/python -m india_terminal.practice build
```

The 1-minute candles are cached in `work/runtime/practice_minutes.db`, so a rebuild does not ask Upstox again.

- **Companies.**
  - The radar's own scan (`bigplayer.scan`) runs on the 15-minute candle archive, with history from May for its
    15-session baselines.
  - On each day it takes the first four companies with a BIG alert, in time order. If there are fewer than four, it
    takes the earliest companies with a watch alert. The picking alert must leave at least 45 minutes of trading, and
    the company must have a complete day of archived bars from one source.
  - Result: 60 days × 4 = 240 company-days, 173 of them picked on a BIG alert. This is the same roster as the
    standalone replay file of 9 Dec (`~/Documents/finance/Avyakta_Radar_Simulator_Complete_Code_Data_Research.html`).
- **Selection bias.** The four are picked knowing the whole day, so practice days are busier than random days. The
  live radar would also have listed other companies. Those are counted under "Also on the radar" without charts.
- **Alerts.**
  - Every alert of a picked company that day is shown, timed at the close of its 15-minute bar. Confirmed
    price-only reversal watches are included.
  - All alerts are rebuilt from archived candles. The live radar has saved its alerts only since 7 Dec 2026, so none
    of these days has a live record.
  - Price and volume cannot say who traded. No buyer or seller is named.
- **Candles.**
  - Upstox historical 1-minute candles (read-only API, fetched 9 Dec 2026), 375 per day from 09:15 to 15:29.
  - Each day is checked before use:
    - minute times inside the session, in order, with no duplicates;
    - sane prices (low ≤ open, close ≤ high);
    - the 15-minute sums agree with the radar's archive (median close gap 5.7 bp).
  - 236 of the 240 company-days passed. The other 4 use the archive's 15-minute candles and are marked:
    - TECHM on 18 Sep and 12 Oct: the 1-minute prices are exactly half the archive's, which looks like an adjustment
      for a later corporate action;
    - FINCABLES on 23 Oct and TATACONSUM on 27 Oct: about 0.9 % apart.
  - No ticks or order books exist for these days, so nothing inside a candle is shown or used.
- **Days not playable.** The NSE holidays (14 Sep, 2 Oct, 20 Oct, 10 Nov, 24 Nov) and the 8 Nov Muhurat special
  session. The Muhurat bars are off the regular grid, so the radar has no same-time history for them.

## The replay never runs ahead of its clock

`GET /api/practice/replay?day=&until=&since=` returns only what was known at `until`:

- candles that had closed;
- the open of the minute then trading, with no high, low, close or volume;
- alerts whose 15-minute bar had closed;
- other radar alerts up to then.

A company is not returned before its first alert. `GET /api/practice/days` lists the days without naming any company.
The page asks for data up to its own clock only and checks each answer before using it (times, session limits, prices,
alert timing). If a check fails, trading stops with an error.

## Fill model and session end

- A market order fills at the open of the first candle that starts at or after the moment you click: the first
  archived price after the click.
- The fill price is moved 3 bp against you for spread and slippage, since there is no historical bid or ask.
- Each fill pays the app's MIS charges from `config/india.json` (brokerage, STT, exchange, SEBI, IPFT, stamp, GST),
  computed to the paisa exactly as `market.charges_inr` does.
- **Cash.** Positions block their full value (no leverage), and an entry blocks 1 % more than the current price until
  it fills. If a gap makes the fill unaffordable, the order is rejected.
- **Trading hours.**
  - New positions until 15:10; exits until 15:15.
  - Since 3 Aug 2026 the continuous market of closing-auction stocks stops at 15:15, so at 15:15 the simulator
    squares off anything still open at the 15:14 candle's close, 3 bp against you. These exits are marked
    "Simulator square-off".
  - The chart keeps running to 15:30.

## Separation from trading

- Practice orders live only in the browser (localStorage key `avyakta.practice.v1`). They never reach a broker, the
  paper fleet, the paper ledger or the P&L page.
- The server side (`practice.py`) only reads its own database.
- `tests/test_practice.py` checks that no trading module reads it and that the page sends nothing to the server.

## Tests

- `tests/test_practice.py`:
  - company picking, alert timing and candle checks;
  - the replay at random clock times, confirming nothing later than the clock;
  - the two routes through the real web handler;
  - the built data on this Mac, every day;
  - the trading engine in Node (`tests/practice_engine_test.cjs`).
- The engine tests cover:
  - long and short trades, partial exits, capital checks and gap rejections;
  - charges to the paisa against `market.charges_inr` on about 470 cases;
  - the 15:15 square-off and fill timing;
  - saving, CSV export and data checks.

The practice shows how you traded these days. It does not show that a strategy makes money.
