# Risk limits for Rust and Rattle: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Stage 5: one file holds the limits that no approved paper order may break. Rust runs it before every order, and Rattle can
prove from the same file that it keeps its promises.

**Architecture:** `rust/src/limits.rs` is plain Rust on whole numbers. Its promises are comments that start with `//@`.
`scripts/build_rattle.py` turns them into Rattle contracts and writes a Rattle crate. `gate.rs` rounds an order's figures to whole
numbers and asks `limits.rs` last, after the gate has sized the order.

**Tech Stack:** Rust standard library. Rattle and AnTT (Linux, built from source) for the proof only.

**Spec:** `docs/superpowers/specs/2026-12-22-rust-port-design.md`

## Global Constraints

- The check can block an order, never approve one or change its size. The gate, the ledger and its journal stay as they are.
- `limits.rs` uses only what Rust and Rattle's Rust dialect share: `u64`, `u128`, `bool`, structs and functions. No floats, no
  `cfg`, no tests in the file.
- Amounts are `u64` billionths of a rupee, fractions `u64` in units of 10^-12. Products are `u128`, so no input can overflow:
  rustc wraps on overflow in a release build and Rattle panics, and this way neither happens.
- One paisa of tolerance on an amount, because the gate works in floats.
- Rattle is never in the live path. Nothing claims to be proved until AnTT has accepted the proof.
- No download, installation or rented machine without the user's yes.

## What is promised

For an order that passes, with its figures rounded to a billionth of a rupee:

| Rule | Promise |
|---|---|
| Size | At least one share |
| Bracket | 0 < stop < price < target |
| Stop floor | The stop is at least the smallest distance away |
| Risk | Shares x (price - stop) is within the risk share of the account |
| Position | Shares x price is within the position share of the account |
| Liquidity | Shares x price is within the allowed share of the daily turnover |
| Cash | Shares x price + fees is within the cash |
| Counts | Open positions, positions in the sector and today's orders are below their caps |

Not covered: whether the figures themselves are right, the debate, the session, the loss breaker, and the paper bots' own wallets.

## Review Focus

- A figure that is not a number, negative or too large: the order is blocked, except that a very large account counts as smaller.
- An order exactly at a limit: it passes, as in the gate.
- An unknown sector: blocked.
- A stale Rust library without this check: refused by its version, so Python answers.
- Someone edits `limits.rs` and forgets the promise: the generated crate comes from the same file, so the proof fails.

## Task 1: The limits

**Files:** create `rust/src/limits.rs`; modify `rust/src/gate.rs`, `rust/src/ledger.rs`, `rust/src/lib.rs`, `india_terminal/rustcore.py`

**Produces:** `limits::{Ticket, Caps}` and one `fn(&Ticket, &Caps) -> bool` a rule; `gate::broken(&Order, &Facts, &Limits, shares, fee)
-> Vec<&'static str>`; vetoes `LIMIT_...`, one a rule; `{"fn": "limits", "orders": [...], "limits": {...}}` for the comparison

- [x] Each rule blocks alone, and passes exactly at its limit
- [x] An approved order that breaks a rule is not written

## Task 2: The Rattle crate

**Files:** create `scripts/build_rattle.py`, `rattle/limits/specs/Lib.antt`, `rattle/limits/proofs/Lib.antt`, `rattle/limits/BUILD.bazel`,
`rattle/limits/lemmas/Lib.antt`, `rattle/README.md`; tests in Task 3's file

- [x] The generated file is the Rust file plus its promises, nothing else
- [x] Every rule in the Rust file has a promise

## Task 3: Comparison

**Files:** create `india_terminal/test_rust_limits.py`

- [x] Against exact fractions: no order that breaks a limit by more than the tolerance passes, and no order inside is blocked
- [x] Against OCaml: both block the same broken orders
- [x] The random histories of stage 3 give the same ledger: the check never blocks what Python approves

## Task 4: Proof

**Files:** create `rattle/verdict/`; change `rattle/limits/specs/Lib.antt`, `rattle/limits/lemmas/Lib.antt`, `scripts/build_rattle.py`

- [x] AnTT accepts the arithmetic, and rejects false versions of it
- [x] Rattle accepts the crate
- [x] Rattle rejects planted mistakes, each at the promise that it breaks
- [x] A program that states the limits again, without `specs/`, gets a verdict

## Results so far

- **Promises against code:** 20,000 orders near their limits. A rule that passes keeps its promise, and one that blocks breaks it.
- **Exact fractions:** 20,000 orders, from the settings and not from the promises. Nothing within a limit is blocked, and nothing
  more than a paisa over it passes.
- **OCaml** names the same broken limits wherever the two tolerances do not decide.
- **Planted mistakes:** six changes to the limits. The tests first missed one, where the promise was changed along with the code. The
  exact test then got its own check of the counts, the bracket and the stop floor, and each of the six is caught.
- **Tests from the project:** 371 pass with Rust on, the slow engine test included, and none fails with it off. The real ledger file
  and `.env` are unchanged.
- **Ledger:** the random histories give the same rows as Python, so the check blocks nothing that Python approves. It does block an
  order that breaks a limit: an account of 10 million million rupees, too large for 64 bits, shows it.
- **Proof:** Rattle proves every promise in `limits.rs`, with no axioms. The compiler was built from Anthropic's source at commit
  `3237c14` in a GitHub Codespace with 4 cores, in 6 hours 50 minutes. The files needed two missing lines, an import and a `mod`. The
  default tactic then answered every goal.
- **On this PC:** the same check passes in WSL with a copy of that compiler, in 5 minutes. The verified program is byte for byte the
  one from the Codespace.
- **Rejected by Rattle,** in both places: nine planted mistakes. Eight in the code: a limit that is left out, the wrong amount or the wrong whole, `<=`
  for `<`, a missing fee and a product of 64 bits. One in the promises: no tolerance of a paisa.
- **Not covered:** see `rattle/README.md`. Above all, rustc and not Rattle makes the Windows library.
