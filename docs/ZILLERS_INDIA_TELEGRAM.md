# ZILLERS India Telegram group

A Telegram group with you, your friend and the **ZILLERS India** bot. The bot posts paper-trading alerts and answers
read-only commands. It is paper trading research, not investment advice.

## What the bot does

| | Who | What |
|---|---|---|
| Trade alerts | everyone in the group | Every paper BUY (qty, price, stop, target, strategy) and SELL (net P&L after charges, exit reason) |
| Safety alerts | everyone | Halt engaged or released, fleet started or stopped, system alerts, failed startup checks, fleet heartbeat lost for over 5 min during the session, the first paused entry of each day |
| Login reminder | everyone | Once per trading day, from 07:00 IST: the FYERS, Kite or Kite MCP login has ended and must be renewed. Only the broker chosen on the System page and its backup count |
| Morning picks | everyone | 09:00 IST on NSE session days: top 5 by the ZILLERS potential ranking, plus India VIX |
| Daily summary | everyone | 15:45 IST on session days: NAV, day P&L, trades, best and worst trade, open positions |
| `/status` `/pnl` `/positions` `/top` `/help` | everyone | Read the terminal |
| `/halt` `/pause` `/resume` | **you only** (your Telegram user id) | Halt the paper fleet, or pause and resume new entries |

Some things are never possible from Telegram: releasing a halt, starting the fleet, manual trades and any settings.
They still need the admin password on the terminal.

The bot ignores every chat except your group, including private messages. In the group it only reacts to `/`
commands. Anyone you later add to the group sees the alerts too, so keep the group to people you trust.

The token lives only in `.env` and is read only by the bot's own process, never by the web dashboard. The bot uses
long polling over HTTPS, so no ports are opened.

## Setup (about 3 minutes)

1. **Create the bot.** In Telegram, open **@BotFather** and send `/newbot`. Name it `ZILLERS India`, then pick a
   username ending in `bot`, e.g. `zillers_india_bot`. BotFather replies with a **token**. Keep it secret.
2. **Add the token** to `.env` in the stock market analyzer folder:
   ```
   INDIA_TELEGRAM_BOT_TOKEN=123456789:AA...your token...
   ```
3. **Create the group.** In Telegram, create a new group with your friend and add the bot to it, searching for its
   username.
4. **Link it.** On the laptop, run:
   ```powershell
   python -m india_terminal telegram --setup
   ```
   Then, **from your own account**, send `/setup` in the group. The bot saves the group id and your user id (as admin)
   to `.env` and confirms in the group.
5. **Optional test.** Send one test message:
   ```powershell
   python -m india_terminal telegram --test
   ```
6. **Run it.** `scripts\zillers_india_start.ps1` starts the bot automatically from now on. To run it alone:
   ```powershell
   python -m india_terminal telegram
   ```

If the bot ever leaks its token, send `/revoke` to @BotFather, put the new token in `.env`, and restart the bot.
