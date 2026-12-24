# Zerodha Kite login

ZILLERS can read live NSE prices through the [Kite CLI](https://github.com/zerodha/kite-cli), Zerodha's own free command-line tool.
You need a Zerodha account. You don't need an API plan or a key, and nothing goes in `.env`.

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
