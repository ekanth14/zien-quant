# ZILLERS India: moving the terminal to Rust

Approved on 2026-12-22. Paper trading only. Live order routing stays locked in every stage.

## Why

The terminal re-reads and re-validates the same prices for every page, in interpreted code, on one core. Most of a scan
is that overhead. The port keeps every rule and every API response, and removes the overhead.

## Languages

| Language | Parts | Reason |
|---|---|---|
| Rust | Data layer, scanner, labs, ranking, paper fleet, ledger, risk decision, brokers, Telegram, web server | Fast, memory safe, safe on many threads |
| C++ | The simulation kernels that already exist in `native/quant_kernels.cpp` | Written and tested; nothing in the app calls them yet |
| OCaml | The risk gate that already exists in `ocaml/risk_gate` | Independent second opinion on each order |
| Rattle | Proof of the risk rules | Built for proofs; Linux only and a research preview, so never in the live path |
| Python | The four backtest engines and the AI sidecar | They depend on Python libraries |
| JavaScript | Web pages | Unchanged |

## Rules for every stage

1. **Python stays the reference.** A part switches over only when its output matches Python on the real archive and on
   made-up edge cases. Text, order, flags and dates must be equal. Numbers may differ by one part in 10^12.
2. **The terminal always works.** If the library is missing, switched off (`INDIA_RUST=0`) or reports an error, the
   Python code answers, and the System page says so.
3. **Reads never write.** The Rust data layer opens `candles.db` and `stock_master.db` read-only. Only the paper ledger is
   written, in one transaction a call that commits last: Python repeats a call only when Rust changed nothing.
4. **Risk checks can only be added.** Rust makes the decision; OCaml and Rattle can block an order, never approve one.

## Approaches considered

- **A library that Python calls, then a Rust server (chosen).** Each part can be compared and switched on its own. It is
  the way `native.py` already loads C++. The same crate becomes the server's core in the last stage.
- **A separate Rust server from day one.** Two servers would share one set of files and one login during the change-over.
- **PyO3 extension modules.** Nicer calls, but a second build system that the finished Rust server would not need.

## How the library is called

`zillers_call(json) -> json` over a C interface, through `india_terminal/rustcore.py`. A request names the function, the
runtime folder, the time to use and the current calendar and scanner settings, so a result depends only on its request and
the files. A panic is caught in the library and returned as an error.

On macOS and Linux the library runs in a helper process. It brings its own SQLite, and there two copies of SQLite in one
process drop each other's file locks. Windows is not affected.

## Network and web server (Windows only)

- **HTTPS** goes through WinHTTP, the client that is part of Windows. No package is added, and Windows keeps the certificates
  current. macOS and Linux keep the Python versions: there the library runs in a helper process, one request at a time.
- **Keys** stay in the environment. Rust reads them there; no request to the library, error text or log contains one. Unlike
  Python, Rust never follows a redirect with a key.
- **A broker's refusal is final.** Python takes over only when the library itself fails, so no call is made twice.
- **The web server** listens on 127.0.0.1 only. It answers pages, their files and seven reading routes. Every other request
  goes to `Handler` in `__main__.py` through `zillers_next` and `zillers_answer`, so the rules for signing in exist once.
- **Tests** set `INDIA_FAKE_NETWORK=http://127.0.0.1:<port>`: every call goes to a stand-in on this computer, and any other
  host is refused.

## Stages

1. Data layer and scanner. Done. Plan: `docs/superpowers/plans/2026-12-22-rust-data-scanner.md`
2. Strategy Lab, Swing Lab, potential ranking; connect the C++ simulation kernels. Done. Plan:
   `docs/superpowers/plans/2026-12-22-rust-labs.md`
3. Paper fleet, ledger and risk gate. Done. Plan: `docs/superpowers/plans/2026-12-22-rust-ledger.md`. The event loop, the
   broker calls and the AI debate wait for the network, so Rust gains little there
4. Brokers, Telegram and the web server. Done on Windows. Plan: `docs/superpowers/plans/2026-12-22-rust-network.md`. The
   fleet's main loop, the AI debate, sign-in, every change and the research routes stay in Python
5. Rattle proof of the risk limits. Done. Plan: `docs/superpowers/plans/2026-12-22-rattle-limits.md`. Rust tests every order
   against the limits last, and Rattle has proved that this test keeps its promises. `rattle/README.md` says what that leaves out

Each stage gets its own plan.
