# Rust data layer and scanner: implementation plan

> **For agentic workers:** use superpowers:executing-plans to work through this plan task by task.

**Goal:** The Markets list and the scan come from Rust, with the same output as Python.

**Architecture:** One crate, `rust/`, builds a shared library and a Rust library from the same source. Python calls it
through `india_terminal/rustcore.py`. The Python versions stay as the reference and the fallback.

**Tech stack:** Rust stable (MSVC on Windows), `rusqlite` with bundled SQLite, `serde_json`. Threads from the standard library.

**Spec:** `docs/superpowers/specs/2026-12-22-rust-port-design.md`

## Global constraints

- Databases are opened read-only.
- Text, order, flags and dates equal Python's; numbers agree to one part in 10^12.
- `INDIA_RUST=0` forces Python. A missing library or an error falls back to Python and shows on the System page.
- Nothing is committed unless the user asks.

## Review focus

- A bar that is still forming, or closed one second ago: only closed bars count.
- A split where the provider already adjusted the prices: it must not be adjusted twice.
- Missing or empty state files (first start): an empty list, not an error.
- A half-written or corrupt state file: Python's behaviour, through the fallback.
- A stock with no price history, or only today's bar: it stays in the Markets list without a price.

## Task 1: Crate, build script and loader

**Files:** create `rust/Cargo.toml`, `rust/src/lib.rs`, `scripts/build_rust.py`, `india_terminal/rustcore.py`; modify `.gitignore`

**Produces:** `rustcore.ready() -> bool`, `rustcore.status() -> str`, `rustcore.call(name, now=None, **extra)` (raises
`CoreError`), `rustcore.run(name, python) -> result`

- [x] `scripts/build_rust.py` builds the release library and prints its path
- [x] `rustcore.call("nope")` raises `CoreError`; `run` then returns Python's answer and `status()` names the error

## Task 2: Sessions, indicators and bars

**Files:** create `rust/src/clock.rs`, `rust/src/stats.rs`, `rust/src/bars.rs`

**Produces:** `Calendar::session(ts)`, `Calendar::last_close_date(ts)`, `stats::{py_sum, mean, pstdev, median, ema, rsi, sma, atr}`,
`bars::candles(db, symbol, interval, now, actions, limit, calendar) -> Vec<Bar>`

- [x] Rust unit tests: holiday, special session, the 15:15 cut-off, unknown year, compensated sum
- [x] `candles` equals `data.candles` for every interval on the real archive, with and without corporate actions

## Task 3: Markets list and scan

**Files:** create `rust/src/listing.rs`, `rust/src/scan.rs`, `scripts/check_rust_core.py`, `india_terminal/test_rustcore.py`;
modify `india_terminal/service.py`, `india_terminal/startup.py`

- [x] `scripts/check_rust_core.py --at 2026-12-01T10:30` compares both versions at a fixed time and lists differences
- [x] It finds none on the real archive during a session, after a close, on a holiday and today
- [x] The same check passes on a made-up archive that covers the review-focus cases
- [x] `service._directory` and `service._scan` use `rustcore.run`; the startup check reports the library

## Task 4: Wiring and docs

**Files:** modify `.github/workflows/ci.yml`, `scripts/build_mac_installer.py`, `installer/macos/Install ZILLERS India.command`, `README.md`

- [x] CI builds the crate on Linux and Windows, runs `cargo test`, and runs the parity test with `ZIEN_REQUIRE_RUST=1`
- [x] All Python tests pass with the library on and with `INDIA_RUST=0`

## Result (2026-12-22)

All four tasks are done. On the real archive, 64 comparisons at eight moments found no difference. CI has not run yet,
because nothing is pushed.

- SQLite's memory counter made reader threads wait for each other. `rust/.cargo/config.toml` turns it off; with it on,
  eight threads were slower than four.
- Keeping prices in memory between calls moved to stage 2. The scan runs at most every 75 seconds and now takes under a
  second, so a cache would add risk here for little gain. The labs read the same bars many times and do need it.
- `service.records` (bars for one stock) stays in Python. Rust already produces the same bars, but handing them over as
  JSON costs more than it saves for a single stock.
