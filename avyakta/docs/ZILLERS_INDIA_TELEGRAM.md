# ZILLERS India Telegram group

A Telegram group with you, your friend and the **ZILLERS India** bot. The bot posts paper-trading alerts and answers
read-only commands. It is paper trading research, not investment advice.

## What the bot does

| | Who | What |
|---|---|---|
| Trade alerts | everyone in the group | Every paper BUY (qty, price, stop, target, strategy) and SELL (net P&L after charges, exit reason) |
| Safety alerts | everyone | Halt engaged or released, fleet started or stopped, system alerts, failed startup checks, fleet heartbeat lost for over 5 min during the session, the first paused entry of each day |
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

## Setup on the Mac (about 3 minutes)

1. **Create the bot.** In Telegram, open **@BotFather** and send `/newbot`. Name it `Avyakta`, then pick a username
   ending in `bot`, e.g. `avyakta_trading_bot`. BotFather replies with a **token**. Keep it secret.
2. **Create the group.** In Telegram, create a new group and add the bot to it (search for its username).
3. **Run, in Terminal:**
   ```
   ~/ZillersIndia/mac/zillers.sh telegram
   ```
   Paste the token when asked (it is hidden and saved only to `.env`). Then, **from your own account**, send `/setup`
   in the group. The bot links the group and you (as admin), sends a test message and starts. From then on it starts
   with Avyakta.

Besides the paper alerts above, the bot posts **REAL-money** events from the FYERS mirror: arming, each real fill and
close, rejected orders, every disarm (with the reason), flatten and "close it yourself in FYERS" emergencies.

If the bot ever leaks its token, send `/revoke` to @BotFather, put the new token in `.env`, and restart the bot.
