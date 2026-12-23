# FYERS login

ZILLERS uses FYERS for market data only. It never uses the order API.

## Once: your FYERS app

In your FYERS account, create an API app. Its redirect address must be exactly:

```text
http://127.0.0.1:8765/api/fyers/callback
```

Port 8765 is open only while you log in. The terminal itself runs on port 8900.

## Every trading day

FYERS ends every login at 06:00 IST, so renew it in the morning:

```powershell
work\india-venv\Scripts\python.exe scripts\connect_fyers.py
```

1. Enter the App ID and App Secret. They stay hidden as you type.
2. Approve the login on the FYERS page that opens. You have five minutes.
3. The new token is saved in `.env`, which Git ignores. The App Secret isn't saved.

The paper fleet reads the new token by itself.

## Good to know

- How far back prices go depends on your FYERS plan.
- When live FYERS prices are missing, the pages can show Yahoo prices instead, marked as possibly delayed. The paper fleet never trades
  on those.
- FYERS limits how often you can ask. The [README](../README.md#fyers-limits) has the numbers ZILLERS keeps to.
