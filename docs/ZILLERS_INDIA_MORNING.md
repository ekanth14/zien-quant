# ZILLERS India: trading-day checklist

Paper trading on live NSE prices from FYERS. Live order routing stays locked, so no real money is ever traded.

## Before 09:00 IST

1. **Laptop ready.** Plugged in, with the lid open. Sleep stops the terminal and the bot, so ZILLERS keeps the computer awake on market
   days from 08:45 to 16:00 while the paper bots run. Closing the lid still sends most laptops to sleep.
   Make sure Ollama is running (the LLM debate needs it).
2. **Log in to Windows.** Everything starts by itself from the "ZILLERS India" shortcut in your Startup folder:
   - the terminal (http://127.0.0.1:8900);
   - the chart feed;
   - the Telegram bot.

   On weekdays a **"ZILLERS India - FYERS login"** window opens when today's token has expired (it expires at 06:00
   IST daily). Log in in the browser it opens. The System page opens too. Progress is logged in
   `work\autostart.log`.

   - **No login window?** Run `scripts\zillers_india_morning.ps1` instead.
   - **Turn the autostart off:**
     ```powershell
     powershell -ExecutionPolicy Bypass -File scripts\zillers_india_autostart_install.ps1 -Remove
     ```
3. **Start the fleet** at http://127.0.0.1:8900/system, signed in:
   1. If the fleet shows **RUNNING** in **OBSERVE**, press **STOP FLEET**. OBSERVE never takes paper trades.
   2. Choose **PAPER**, then press **RUN CHECKS**. All 19 must pass: broker, data, exchange controls, models, the
      C++ and OCaml engines, and the LLMs.
      You can also run them in the evening. NSE publishes the day's price report at about 16:30 and its surveillance list
      after 19:00; until then the check uses the list of the trading day before and names its date.
   3. Press **START ALL**. The first check of the day sweeps exchange controls through the shared FYERS budget and
      takes several minutes; a check within 10 minutes of RUN CHECKS reuses that sweep and launches in about a
      minute, and the fleet's first rotation reuses it too, so picks appear right away.

**If the fleet picks no stocks,** look at the scanner's reasons. `insufficient_history` or `stale_daily_history` on
most stocks means the daily archive is behind: the chart feed refreshes it from NSE bhavcopies after 19:00 and before
09:00 (no FYERS calls), or run it by hand: `work\india-venv\Scripts\python.exe -m india_terminal.bhav_history`.

**If the fleet finds trades but buys nothing,** look at the risk check's reasons:

- `MARKET_CONTROLS`: after the AI debate, the selling price had moved by more than 0.1% (`max_move` in `config/india.json`), or
  the spread, order book, circuit or surveillance check failed. Within 0.1%, the fleet buys at the new price, with the stop and
  target moved along, and checks every limit again.
- `SECTOR_CAP`: two positions in that sector are open already, or the stock has no known sector. ZILLERS fills missing sectors from
  NSE's index lists.

## During the session (09:15–15:30 IST)

- **The Telegram group gets alerts.** Morning picks come at 09:00, then every paper BUY and SELL, safety alerts, and
  the daily summary at 15:45.
- **Rotation.** At 09:20 and every 75 minutes, the fleet refreshes exchange controls (surveillance, circuits, depth for
  the 25 most liquid stocks), then picks its stocks (scanner picks plus your pinned list).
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
