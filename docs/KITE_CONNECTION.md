# Zerodha Kite login

ZILLERS can read live NSE prices through the [Kite CLI](https://github.com/zerodha/kite-cli), Zerodha's own free command-line tool.
You need a Zerodha account. You don't need an API plan or a key, and nothing goes in `.env`.

There is a second way, [Kite MCP](#kite-mcp-as-a-backup), which works well as a backup.

## Once: install the Kite CLI

ZILLERS was written for version 0.2.8. In PowerShell:

```powershell
irm https://raw.githubusercontent.com/zerodha/kite-cli/main/scripts/install.ps1 | iex
```

ZILLERS looks for `kite` in `.local\bin` in your user folder, in the installer's own folder, and then on your PATH.

## Every trading day

Kite ends every session at about 06:00 IST, so sign in again after that. Use your own terminal:

```powershell
kite auth login
```

It asks for your Kite user ID, password and 2FA code. ZILLERS never sees them. If ZILLERS is already running on Kite, it uses the new
session by itself.

The first time, open the **System** page, choose **Zerodha Kite (Kite CLI)**, press **SAVE** and then **RUN CHECKS**. If you leave the
choice on AUTO, Kite is used only when no other broker is set up.

If you weren't signed in when ZILLERS started, it uses Yahoo instead. Sign in, then restart ZILLERS.

## What ZILLERS reads

| Data | Detail |
|---|---|
| Prices | Last price, change, volume, average price, and the day's open, high and low, for up to 500 instruments in one call |
| Order book | The best five buy and sell prices, and the circuit limits |
| Candles | 1, 5, 15 and 60 minutes, and daily |

ZILLERS asks for prices every few seconds, as it does with the other brokers. Only the [fast desk](FAST_DESK.md), once you start it, also
listens to Kite's tick stream. ZILLERS doesn't use option chains, holdings or funds.

## Safety

The Kite CLI can also place real orders. ZILLERS can't make it do that: it starts only `market quote`, `historical candles`,
`stream ticks` and `doctor --no-live`, and refuses every other command. A test checks this.

While you're signed in, though, any other program on your computer can use the Kite CLI too. To end the session early, run:

```powershell
kite auth logout
```

## Good to know

- Kite allows one price call and three candle calls a second. All parts of ZILLERS keep to that together, but Kite windows you open
  yourself share the same limits.
- Only one Kite CLI session per account works at a time. Kite's website and phone app aren't affected.

## Kite MCP as a backup

[Kite MCP](https://mcp.kite.trade) is Zerodha's own server for AI assistants. It's free with a Zerodha account and needs no program and no key.
ZILLERS can read prices, order books and candles from it.

1. Sign in, in ZILLERS' folder:

   ```powershell
   work\india-venv\Scripts\python.exe -m india_terminal kite-mcp
   ```

   Kite's page opens in your browser. It names this program "Local market data reader". Only Kite's page sees your password.
2. On the **System** page, choose **Zerodha Kite (Kite MCP)** as the **Backup**, press **SAVE** and restart ZILLERS.

When the Kite CLI has no answer, for example because it's signed out, ZILLERS then asks the MCP server.

| | Kite CLI | Kite MCP |
|---|---|---|
| Prices, order book, candles | yes | yes |
| Live ticks for the [fast desk](FAST_DESK.md) | yes | no |
| Decisions right after a candle ends | yes | no, only in the next regular round |
| Sign-in | every trading day | usually every trading day; the command tells you how long it lasts |

**It has no read-only access.** Kite's page asks you to allow all of its tools, and some of them can place orders. Triggers (GTT) and alerts
don't even need a second approval. ZILLERS can't use any of these: it asks only for quotes and candles, and for the state and the end of its
own session. A test checks this. The access token lies in `work/runtime/kite_mcp.json` on this computer, so don't share that file. To sign out
and delete it:

```powershell
work\india-venv\Scripts\python.exe -m india_terminal kite-mcp --forget
```

Zerodha made this server for AI assistants and doesn't say whether other programs may use it all day. That's why AUTO never chooses it, and why
it's better as a backup than as the main provider. Zerodha doesn't say either whether signing in here ends the Kite CLI's session. If it does, sign
in to the CLI again.
