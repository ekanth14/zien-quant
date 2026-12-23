# Brokers, Telegram and web server in Rust: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stage 4: Rust makes every signed-in broker call, runs the Telegram bot and serves the web pages, with the same requests and
answers as Python.

**Architecture:** The same library, called from the same Python commands. HTTPS goes through WinHTTP, the client that is part of
Windows, so no package is added and Windows keeps the certificates current. The web server hands every route it does not know to the
Python code it replaces.

**Tech Stack:** Rust standard library, WinHTTP, SQLite as before.

**Spec:** `docs/superpowers/specs/2026-12-22-rust-port-design.md`

## Global Constraints

- No new package. Windows only: macOS and Linux keep the Python versions, because the core runs in a helper process there.
- Tests never contact a broker, Telegram or Yahoo. `INDIA_FAKE_NETWORK=http://127.0.0.1:<port>` sends every call to a local
  stand-in; any other host is refused.
- Keys stay in the environment. No request to the core, error text or log contains one. `.env` is read by Python only.
- A signed-in call never follows a redirect, so a key cannot reach another host.
- One call budget for all processes: `fyers_budget.db` and `dhan.db` keep their format, whichever language uses them.
- A broker's refusal is final: Python does not repeat the call. Python takes over only when the core itself fails.
- Limits and pauses are defined once, in Python, and sent with the request.
- `Host` and `Origin` checks, sign-in lifetime, lockout and security headers stay as they are.

## Review Focus

- A FYERS token renewed while the fleet runs: one reload of `.env`, one repeat.
- HTTP 429: every process pauses, the day's pace drops, one repeat, then an error.
- A broker answer that is damaged, late or partial: an error text without the key, never a crash.
- Port 8900 already in use: a clear message instead of two programs on one port.
- A second Telegram pass after a crash: no command or alert is handled twice.

## Task 1: Network and budget

**Files:** create `rust/src/net.rs`, `rust/src/crypto.rs`, `rust/src/budget.rs`

**Produces:** `net::send(&Call) -> Result<Answer, Trouble>`, `budget::acquire(&Timer, &Limits)`, `{"fn": "budget", "op": "slot" | "cooldown"}`

- [x] Same waits, caps and rows as `fyers_budget.py` over random call times, both languages on one file
- [x] TOTP codes of RFC 6238; a real certificate is accepted, an expired and a wrong one are refused

## Task 2: Brokers

**Files:** create `rust/src/brokers.rs` and `rust/src/brokers/{fyers,dhan,angel,upstox,yahoo}.rs`, `india_terminal/providers/core.py`,
`india_terminal/test_rust_network.py`; modify `providers/__init__.py`, `service.py`

**Produces:** `{"fn": "broker", "provider", "op": "quotes" | "history" | "depth" | "halted" | "status" | "call" | "ohlc_rows"}` →
`{"value": ...}` or `{"failed": text, "kind": ...}`; `providers.core.make(name)`

- [x] For each broker and operation: the same requests (address, headers, body) and the same answers as Python
- [x] The same errors for 401, 403, 429, 500, a dropped connection, damaged JSON and empty answers

## Task 3: Telegram

**Files:** create `rust/src/telegram.rs`, `india_terminal/test_rust_telegram.py`; modify `telegram_bot.py`

**Produces:** `{"fn": "telegram", "op": "pass" | "say"}`

- [x] The same messages and saved state as Python for every command, alert, health and schedule case

## Task 4: Web server

**Files:** create `rust/src/server.rs`, `india_terminal/core_server.py`, `india_terminal/test_rust_server.py`; modify `__main__.py`,
`rustcore.py`

**Produces:** `{"fn": "server", "op": "open" | "configure" | "close"}`, `zillers_next(id, wait_ms)`, `zillers_answer(head, body, length)`

- [x] Every page and route answers the same through both servers, signed in and signed out
- [x] Wrong `Host`, foreign `Origin`, path tricks, oversized and broken requests are refused

## Task 5: Tests, docs, switch-over

- [x] The full suite passes with Rust on and off
- [x] README and design document match; files move into the project; the ledger and `.env` are unchanged by that

## Results

- **Brokers:** about 125 cases for each market state (open and closed) over FYERS, Dhan, Angel One, Upstox and Yahoo: the same
  requests, answers and errors as Python. Only fake replies were used; no real broker or Telegram call was made.
- **Budget:** the same waits, caps and rows as Python over random call times, with both languages on one file.
- **Certificates:** a public site is accepted; expired, wrong-host, self-signed and untrusted certificates are refused.
- **Telegram:** five scripted days, every command, the ranking and nine kinds of refusal: the same messages, saved notes and
  ledger entries. After a failure Python goes on from the saved place.
- **Web server:** the same status, headers and content for every page, file and route, signed in and out. On a copy of the real
  data, 35 routes from the backup's code and the new code: 154,309 numbers, and only one "computed at" time differs. The browser
  check passes on nine pages at 375 and 1920 pixels.
- **Deliberately stricter than Python:** no redirect is followed with a key; `/DESK.JS`, `/desk.js.` and `/x/../desk.js` are not
  found; a second program can no longer share the port, which Windows allowed before.
- **Found on the way:** `scripts/build_rust.py` loaded the old library before replacing it, so Windows refused every rebuild. It no
  longer loads it.
- **Tests from the project:** 363 pass with Rust on, the slow engine test included, and none fails with it off. The real ledger
  file and `.env` are unchanged.
- **Not proven here:** real broker and Telegram accounts, macOS, Linux and the GitHub checks.

| Web server, copy of the real data | Python | Rust |
|---|---|---|
| Status, asked for all the time | 15 ms | 4 ms |
| Markets list, kept | 25 ms | 4 ms |
| Scanner, kept | 21 ms | 16 ms |
| 30 requests at once | 84 ms | 43 ms |

Broker calls and Telegram take as long as before: they wait for the network and for the call limits.
