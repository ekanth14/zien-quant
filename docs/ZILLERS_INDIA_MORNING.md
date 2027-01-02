# ZILLERS India: trading-day checklist

Paper trading on live NSE prices from the broker chosen on the System page. Live order routing stays locked, so no real money is ever traded.

## Before 09:00 IST

1. **Laptop ready.** Plugged in, with the lid open. Sleep stops the terminal and the bot, so ZILLERS keeps the computer awake on market
   days from 08:45 to 16:00 while the paper bots run. Closing the lid still sends most laptops to sleep.
   Ollama must be installed (the LLM debate needs it). The start script in step 3 starts it if it isn't running.
2. **Renew the broker login.** With **Kite**, run `kite auth login` in your own terminal: Zerodha ends every session at about 06:00.
   With FYERS, see the login window in the next step.
3. **Start ZILLERS.** In the project folder, run:
   ```powershell
   powershell -ExecutionPolicy Bypass -File scripts\zillers_india_start.ps1
   ```
   With the optional autostart (`scripts\zillers_india_autostart_install.ps1`), this happens when you log in to Windows. It starts:
   - the terminal (http://127.0.0.1:8900);
   - the chart feed;
   - the Telegram bot.

   On weekdays the autostart also opens a **"ZILLERS India - FYERS login"** window when today's FYERS token has expired. You can
   close it if you use another broker. The System page opens too. Progress is logged in `work\autostart.log`.

   - **FYERS, but no login window?** Run `scripts\zillers_india_morning.ps1` instead.
   - **Turn the autostart off:**
     ```powershell
     powershell -ExecutionPolicy Bypass -File scripts\zillers_india_autostart_install.ps1 -Remove
     ```
4. **Start the fleet** at http://127.0.0.1:8900/system, signed in:
   1. If the fleet shows **RUNNING** in **OBSERVE**, press **STOP FLEET**. OBSERVE never takes paper trades.
   2. Choose **PAPER**, then press **RUN CHECKS**. All of them should pass: broker, data, exchange controls, models, the
      C++ and OCaml engines, and the LLMs.
      You can also run them in the evening. NSE publishes the day's price report at about 16:30 and its surveillance list
      after 19:00; until then the check uses the list of the trading day before and names its date.
      Two warnings don't stop a start: **Holiday list**, a month before NSE's known holidays end, and **Tradeable stocks**, when
      fewer than five stocks pass the scanner, with the most common reasons.
   3. Press **START ALL**. The first check of the day sweeps exchange controls through the shared FYERS budget and
      takes several minutes; a check within 10 minutes of RUN CHECKS reuses that sweep and launches in about a
      minute, and the fleet's first rotation reuses it too, so picks appear right away.

**If the fleet picks no stocks,** look at the scanner's reasons. `insufficient_history` or `stale_daily_history` on
most stocks means the daily archive is behind. RUN CHECKS and the chart feed (every 15 minutes) fill it from NSE's daily files, at
any time of day and without broker calls. The **Daily prices** check says how many stocks are up to date. By hand:
`work\india-venv\Scripts\python.exe -m india_terminal.bhav_history`.

**If the fleet finds trades but buys nothing,** look at the risk check's reasons:

- `MARKET_CONTROLS`: after the AI debate, the selling price had moved by more than 0.1% (`max_move` in `config/india.json`), or
  the spread, order book, circuit or surveillance check failed. Within 0.1%, the fleet buys at the new price, with the stop and
  target moved along, and checks every limit again.
- `SECTOR_CAP`: the stock has no known sector. ZILLERS fills missing sectors from
  NSE's index lists.

## During the session (09:15–15:30 IST)

- **The Telegram group gets alerts.** Morning picks come at 09:00, then every paper BUY and SELL, safety alerts, and
  the daily summary at 15:45.
- **Rotation.** At 09:20 and every 75 minutes, the fleet refreshes exchange controls (surveillance, circuits and order books:
  every liquid stock on Kite, the 25 most traded on the other brokers), then picks its stocks: the scanner's best 20 plus your
  pinned list. It also does this while it holds positions, and keeps watching them. If a refresh fails, the old list stays and
  it tries again after 3 minutes.
- **How many stocks it can hold.** There is no limit on positions, stocks of one sector or trades a day (`risk` in
  `config/india.json`: 1,000 means none). A position takes up to 15% of the account, so the money lasts for six or seven. The
  AI takes about 11 seconds a stock, so this PC can judge the 20 watched stocks well within a quarter hour.
- **When the AI is asked.** Signals come from finished 15-minute candles. The risk rules are asked first, so the AI only judges a
  trade that is possible. On Kite, it's asked up to 110 seconds before a candle ends, about the stocks that would give a signal if it ended
  now. Its answer then waits for the finished candle, which still decides whether there is a signal. The answer is dropped if the price
  has moved by more than 0.1% or the rule is another one, and every limit is checked again before the purchase. Otherwise the AI is
  asked after the candle, as with the other brokers.
- **The second opinion** of two small models can't refuse a trade unless `META_ENFORCE=1` is set in `.env`. Without it, nothing waits
  for them, and the journal records what they say about each purchase.
- **A failed cycle never stops the fleet.** A FYERS error or data gap during a poll is logged as a SystemAlert (with the
  reason) and the fleet carries on; only STOP FLEET, HALT or the session end stops it.
- **Safety controls.** Use **HALT** (header button or `/halt` in Telegram) to stop everything; releasing a halt needs
  the admin password. `/pause` stops new entries only; open positions keep their stops and targets. MIS positions
  square off at 15:00.
- **If prices fail at 15:00,** open intraday positions are settled later from that day's one-minute prices. See
  [how it works](EXPERIMENTS.md#intraday-trades-that-missed-their-closing-time).
- **If the token was renewed late,** the running fleet picks up the new token from `.env` on its next request. No
  restart is needed.

## What "working" looks like on day one

- The System page shows **RUNNING · PAPER** with a fresh heartbeat, and **Live** shows ticking quotes.
- Signals appear in P&L → funnel. Most are vetoed: correlation, sector caps, the LLM debate, costs. A handful of paper
  trades a day is normal; zero trades on a quiet day is also possible.
- Nothing here predicts profit. Judge it after weeks of paper results, not one day.

## Let somebody else look

Sign in on the System page and make a link under **VIEWERS**. Whoever opens it can see the paper account and can't change anything. The
link works only in the browsers of this computer, and you can remove it at any time.

## Forgot the administrator password

Reset it from this computer's terminal (there is no way to do it from the web pages):

```powershell
work\india-venv\Scripts\python.exe -m india_terminal reset-admin
```

Type `RESET` to confirm, then enter the new password twice (at least 12 characters). The old password stops working
at once and the reset is recorded in the ledger's events. Restart the terminal to end sign-ins that were already open.
