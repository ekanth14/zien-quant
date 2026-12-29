# ZILLERS India: market-data providers

ZILLERS India reads NSE prices through one of seven providers, which you choose on the **System** page.
**AUTO** uses the first provider that is set up, checked in the order Dhan, FYERS, Angel One, Upstox, Zerodha Kite (CLI). If none is, it uses Yahoo.
Dhan comes first because its limits are far higher: 1,000 stocks per quote call and 100,000 data calls a day, against FYERS' 50 symbols per call and 5,000 a day.

| Provider | Cost | Real time | What you need |
|---|---|---|---|
| FYERS | free with a FYERS trading account | yes | `FYERS_APP_ID`, `FYERS_ACCESS_TOKEN` (see FYERS_CONNECTION.md) |
| Angel One SmartAPI | free with an Angel One account | yes | `ANGEL_API_KEY`, `ANGEL_CLIENT_CODE`, `ANGEL_PIN`, `ANGEL_TOTP_SECRET` |
| Dhan | Data API plan, ₹499 + GST a month | yes | `DHAN_CLIENT_ID`, then `DHAN_PIN` + `DHAN_TOTP_SECRET` (automatic login) or `DHAN_ACCESS_TOKEN` (24 hours) |
| Upstox | free with an Upstox account (some premium feeds need Upstox Plus) | yes | `UPSTOX_ANALYTICS_TOKEN` |
| Zerodha Kite | free with a Zerodha account | yes | the Kite CLI and a daily `kite auth login` (see [Zerodha Kite login](KITE_CONNECTION.md)); nothing in `.env` |
| Zerodha Kite MCP | free with a Zerodha account | yes, but no live ticks | a sign-in on Kite's page (see [Kite MCP as a backup](KITE_CONNECTION.md#kite-mcp-as-a-backup)); nothing in `.env`. AUTO never chooses it |
| Yahoo Finance | free, no account | **may be delayed** | nothing |

Put the keys in `.env` in the project root. That file is git-ignored. Zerodha Kite has no key: the Kite CLI keeps its own session, and the Kite MCP session is kept in the git-ignored runtime folder.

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

**Dhan**
1. On web.dhan.co go to **Profile → Get Trading & Data APIs → Data APIs** and subscribe to the Data API plan (₹499 + GST a month, renews every 30 days). The free Trading API does not include quotes or history.
2. `DHAN_CLIENT_ID` is your Dhan client ID (on your profile).
3. Pick how the terminal gets its daily token:
   - **Automatic (recommended):** enable TOTP on your Dhan account. The text secret shown when you add Dhan to an authenticator app is `DHAN_TOTP_SECRET`; your 6-digit login PIN is `DHAN_PIN`. The terminal logs in by itself each day (`auth.dhan.co/app/generateAccessToken`), and every ZILLERS process shares that one token (stored in `work/runtime/dhan.db`, git-ignored).
   - **Manual:** generate a 24-hour access token on the same Profile page every morning and put it in `DHAN_ACCESS_TOKEN`.
4. On the **System** page choose **DHAN** (or leave **AUTO**: Dhan is tried first), then **RUN CHECKS**. The Session check shows whether the Data API plan is active.
5. No static IP is needed: SEBI's static-IP rule covers order placement, and ZILLERS never places orders.

Limits the terminal keeps, across all its processes together: one quote call a second (up to 1,000 stocks each) and five data calls a second. Security IDs come from Dhan's public scrip master, cached daily as a small NSE map (`work/runtime/dhan_nse.json`).

**FYERS:** see the [FYERS login guide](FYERS_CONNECTION.md).

**Zerodha Kite:** see the [Zerodha Kite login guide](KITE_CONNECTION.md).

## A backup provider

If a second real-time provider is set up, you can choose it as the backup on the System page. It answers when the first one fails, leaves
out a stock, or stops moving for two minutes during market hours. After a failure the first provider gets a rest of 30 seconds, or five
minutes if its login has ended.

Before every purchase ZILLERS compares both prices and doesn't buy if they differ by more than 0.5%. Yahoo can't be the backup, because its
prices may be late.

## Rules

- **Paper only:** the paper fleet starts only on a **real-time** provider. Yahoo can feed charts, the scanner, the Lab and backfills, but the start-up check "Real-time data" fails with Yahoo, so the fleet never paper-trades on prices that may be delayed.
- **Unverified Yahoo history:** Yahoo's daily closes are split-adjusted, so they keep their own source tag and never count as broker-verified history in the Lab.
- **Rate limits:**
  - Angel One history: about 3 requests a second; the terminal uses 2.5.
  - Upstox: the terminal uses 4 requests a second.
  - Zerodha Kite: one quote call (up to 500 stocks) and just under three candle calls a second, across all ZILLERS processes. The CLI and the MCP server share this pace.
  - Yahoo: the terminal uses 2 a second.
- **Market halt:**
  - FYERS and Upstox report the NSE market status directly.
  - For Angel One, Zerodha Kite and Yahoo, the terminal treats the market as running only while NIFTY 50 keeps printing (a last tick under 2 minutes old during the session). Otherwise it counts as halted.
