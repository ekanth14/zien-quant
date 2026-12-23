# Rust ledger, risk gate and fleet logic: implementation plan

> **For agentic workers:** use superpowers:executing-plans to work through this plan task by task.

**Goal:** Every change to the paper ledger, the pre-trade risk gate and the fleet's trade decisions come from Rust, and leave
the same database behind as Python.

**Architecture:** One `zillers_call` is one SQLite transaction: it commits as its last step or changes nothing. `Ledger` keeps
its methods; each calls Rust and falls back to its `python_…` twin. The gate is a pure function without I/O, so that Rattle can
prove that same code in stage 5.

**Tech stack:** as in stages 1 and 2; no new crates. OCaml 5.4 in WSL for the second gate.

**Spec:** `docs/superpowers/specs/2026-12-22-rust-port-design.md`

## Global constraints

- Paper trading only. Nothing here can place a live order.
- Development and tests use copies of the ledger. The code moves into the project after every check passes.
- A refused action (`ValueError` in Python) is an answer, not a failure: it must not run a second time in Python.
- Text in the database is byte for byte what `json.dumps` writes. The only exception is a proposal's `features`, which
  contain logarithms: they agree to one part in 10^12.
- Nothing is committed to git unless the user asks.

## Decisions

- **What stays in Python until stage 4:** the event loop, broker calls, the AI debate, the command queue, the administrator
  table and plain journal events. They wait for the network or belong to the web server.
- **Reads do not take the write lock.** Python opens `BEGIN IMMEDIATE` even to show a page; Rust reads one snapshot.
- **The fleet asks for positions, not for the whole report,** which grows with every event ever written.
- **One process, one SQLite.** On macOS and Linux, closing a file drops all locks the process holds on it, including those
  of Python's own SQLite. There the core runs in a helper process. Windows ties locks to the handle and is not affected.
- **The OCaml gate checks real orders.** It gets the size Rust approved and tests the limits again. It can block an order,
  never approve one or change its size. If it is not built or does not answer, Rust's decision stands and the journal says so.

## Review focus

- Two processes write at the same moment: one waits, neither loses a change.
- The library fails halfway through an entry: no `seen` key, event, fill or position is left behind.
- Whole-number prices, names with accents or emoji, very small and very large amounts: same text as Python.
- A trade closed on the anniversary of its purchase is short-term; a day later it is long-term.
- An empty ledger, and one with years of trades.

## Task 1: Risk gate

**Files:** create `rust/src/python.rs`, `rust/src/gate.rs`; modify `rust/src/money.rs`, `ocaml/risk_gate/risk_gate.ml`,
`india_terminal/risk_gate.py`, `india_terminal/test_risk_gate.py`

**Produces:** `gate::vetoes(&Order, &Facts, &Limits)`, `gate::size(&Order, &Facts, &Limits, buy_fee)`,
`Fees::charges(product, side, price, qty, dp_due)`, `risk_gate.check_orders(orders, limits) -> [{"status": "agree" | "blocked" | "unavailable", "qty", "detail"}]`

- [x] `python::dumps` equals `json.dumps` on 100,000 random values
- [x] OCaml passes every order Rust approves in the replay, and blocks each limit when it is broken

## Task 2: Ledger and paper bots

**Files:** create `rust/src/ledger.rs`, `rust/src/report.rs`, `rust/src/wallets.rs`; modify `india_terminal/ledger.py`,
`india_terminal/paperbots.py`, `india_terminal/rustcore.py`

**Produces:** `{"fn": "ledger", "op": ..., "path": ...}` for `controls`, `control`, `positions`, `report`, `quote`, `entry`,
`propose`, `close`, `modify`, `bots`, `create_bot`, `advance_bot`

- [x] A random replay leaves identical databases after every step
- [x] Two processes writing at once lose nothing
- [x] A failure before the commit leaves the database unchanged

## Task 3: Fleet decisions

**Files:** create `rust/src/fleet.rs`, `india_terminal/test_rust_ledger.py`; modify `india_terminal/fleet.py`, `india_terminal/controls.py`

**Produces:** `{"fn": "fleet_signal"}`, `{"fn": "proposal"}`, `{"fn": "correlation"}`

- [x] Same signals, proposals and correlations as Python on real 15-minute and daily bars

## Task 4: Tests, docs, switch-over

- [x] The full suite passes with Rust on, with it off, and with the core in a helper process
- [x] README, design document and macOS installer match
- [x] Files move from the copy into the project; the ledger's contents are unchanged by that

## Results

- **Same database:** 7,800 random operations in six histories left identical rows and value types after every step. A
  scripted history covers what chance rarely reaches: long-term tax, square-off, stop guard, daily cap, loss breaker.
- **Found on the way:** Python and Rust write some numbers above 5.6 x 10^14 with a different last digit when two spellings
  are equally short. `python::dumps` now follows Python.
- **OCaml** agreed with all 245 orders approved in the replay and blocks each broken limit. One call takes about 0.2 s, only
  for an approved order.
- **Same pages:** P&L, bots, controls and Live from the backup's code and the new code: 24,716 numbers, no differences. Live
  and Telegram now ask for the open positions only, not the whole report.
- **Tests from the project:** 326 pass with Rust on and with it off, and the slow engine test passes. The real ledger file
  is unchanged.
- **Not proven here:** a build on macOS or Linux. The helper process passed the full suite on Windows.

| 3,000 closed trades | Python | Rust |
|---|---|---|
| Open positions, asked at every poll | 169 ms (whole report) | 0.9 ms |
| Report for the P&L page | 163 ms | 90 ms |
| New price for a position | 32 ms | 16 ms |
| Order the gate refuses | 60 ms | 27 ms |

With 50 trades every one of these takes under 10 ms in both.
