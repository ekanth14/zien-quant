# ZILLERS India: market-data providers

ZILLERS India reads NSE prices through one of four providers, which you choose on the **System** page.
**AUTO** uses the first provider whose keys are present, checked in the order FYERS, Angel One, Upstox. If none has keys, it uses Yahoo.

| Provider | Cost | Real time | What you need |
|---|---|---|---|
| FYERS | free with a FYERS trading account | yes | `FYERS_APP_ID`, `FYERS_ACCESS_TOKEN` (see FYERS_CONNECTION.md) |
| Angel One SmartAPI | free with an Angel One account | yes | `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET` |
| Upstox | free with an Upstox account (some premium feeds need Upstox Plus) | yes | `UPSTOX_ANALYTICS_TOKEN` |
| Yahoo Finance | free, no account | **may be delayed** | nothing |

Put the keys in `.env` in the project root. That file is git-ignored.

- **Who reads the keys:** only the worker process (`python -m india_terminal check` / `sync`). The dashboard never reads them.
- **What the dashboard sees:** which provider is active, and why it fell back if it did. It never sees the keys themselves.
- **Error messages:** they never contain key values.

## Getting the keys

**Angel One SmartAPI**
1. Open an Angel One account.
2. Create an app at smartapi.angelone.in to get the **API key**.
3. Under *Enable TOTP*, choose an external authenticator. The base32 secret it shows is `ANGEL_TOTP_SECRET`. The terminal generates the 6-digit code itself, following RFC 6238.
4. `ANGEL_CLIENT_CODE` is your client ID, and `ANGEL_PIN` is your login PIN.
5. A login lasts the trading day; the worker logs in again by itself.

**Upstox**
1. Open an Upstox account.
2. In the developer console (upstox.com/developer), create an **Analytics Token**. It is read-only and valid for 1 year, so there's no daily login.
3. Put it in `UPSTOX_ANALYTICS_TOKEN`.

**FYERS:** see `docs/FYERS_CONNECTION.md`.

## Rules

- **Paper only:** the paper fleet starts only on a **real-time** provider. Yahoo can feed charts, the scanner, the Lab and backfills, but the start-up check "Real-time data" fails with Yahoo, so the fleet never paper-trades on prices that may be delayed.
- **Unverified Yahoo history:** Yahoo's daily closes are split-adjusted, so they keep their own source tag and never count as broker-verified history in the Lab.
- **Rate limits:**
  - Angel One history: about 3 requests a second; the terminal uses 2.5.
  - Upstox: the terminal uses 4 requests a second.
  - Yahoo: the terminal uses 2 a second.
- **Market halt:**
  - FYERS and Upstox report the NSE market status directly.
  - For Angel One and Yahoo, the terminal treats the market as running only while NIFTY 50 keeps printing (a last tick under 2 minutes old during the session). Otherwise it counts as halted.
