# ZILLERS India

A local research and **paper-trading** terminal for NSE cash equities. It reads market data from your FYERS
account, scans the top 2,000 NSE stocks, runs a fleet of paper bots through a risk governor, and keeps a
paper ledger. Live order routing is locked: nothing is ever sent to an exchange.

Everything runs on this computer at **http://127.0.0.1:8900**. Nothing is published to the internet.

The **Quant** page (`/quant`) shows sector money flow and rotation, and puts the five strategies and formulas of the
research note *Quantitative Anatomy of the NSE* to work on ZILLERS' data: see
[docs/ZILLERS_INDIA_QUANT.md](docs/ZILLERS_INDIA_QUANT.md).

## Requirements

- Windows 11 (a macOS installer is built by `scripts/build_mac_installer.py`) and Python 3.12
- A FYERS API app (Standard plan) for real-time quotes, depth and history
- Optional: Ollama with `qwen3:8b` (AI debate), MSVC Build Tools (C++ kernels, `scripts/build_native.py`),
  WSL Ubuntu with OCaml (a second check of every paper order Rust approves, `ocaml/risk_gate`)
- Recommended: Rust from https://rustup.rs with the MSVC Build Tools. `python scripts/build_rust.py` builds the Rust core,
  which answers the Markets list, the scan, the potential ranking, Strategy Lab and Swing Lab, and runs the paper ledger.
  On Windows it also makes the broker calls, runs the Telegram bot and serves the web pages.
  Without it, or with `INDIA_RUST=0`, the slower Python versions answer.
  Stop the terminal before rebuilding. `python scripts/check_rust_core.py` compares the two on your own data

## First run

```powershell
py -3.12 -m venv work\india-venv
work\india-venv\Scripts\python.exe -m pip install -r india_terminal\requirements.txt
work\india-venv\Scripts\python.exe -m india_terminal setup
```

`setup` creates the administrator password that protects the System page controls. If you forget it, see
[docs/ZILLERS_INDIA_MORNING.md](docs/ZILLERS_INDIA_MORNING.md#forgot-the-administrator-password).

## Every trading day

1. After 06:00 IST, renew the FYERS token (it expires daily at 06:00):
   `work\india-venv\Scripts\python.exe scripts\connect_fyers.py`
2. Start the terminal, chart feed and Telegram bot:
   `powershell -ExecutionPolicy Bypass -File scripts\zillers_india_start.ps1`
3. Before 09:15, open http://127.0.0.1:8900/system, sign in, choose **PAPER**, then **START ALL**.

The full checklist is in [docs/ZILLERS_INDIA_MORNING.md](docs/ZILLERS_INDIA_MORNING.md).

## FYERS limits

FYERS Standard documents 50 data calls a minute and 5,000 a day, and blocks the account for the rest of the day
after repeated per-minute breaches; in practice it refuses well below 50 a minute. Every ZILLERS process shares one
call budget (`india_terminal/fyers_budget.py`): calls are spread evenly, at most 20 a minute (one every 3 s) and
4,800 a day, and any 429 pauses everything for 65 s and lowers the cap, and the pace, for the rest of the day.

## Tests

```powershell
work\india-venv\Scripts\python.exe -m unittest discover -t . -s india_terminal -p "test*.py"
work\india-venv\Scripts\python.exe -m unittest india_terminal.tests
```

## Layout

| Path | Contents |
| --- | --- |
| `india_terminal/` | The terminal: data, scanner, Lab, fleet, ledger, web pages, tests |
| `config/india.json` | Sessions, costs, scanner and risk settings |
| `rust/` | Rust core: data layer, scanner, ranking, both labs, paper ledger, risk gate, the fleet's price rules, broker calls, Telegram bot and web server |
| `native/`, `ocaml/` | C++ quant kernels and the OCaml second risk gate (both optional) |
| `rattle/` | Rattle proof of the risk limits in `rust/src/limits.rs` |
| `scripts/` | FYERS login, start and autostart scripts, native and installer builds |
| `installer/macos/` | macOS installer |
| `docs/` | Guides: morning checklist, Quant page, Telegram, data providers, LEAN, open-source engines |
| `work/` | Local virtual environments and runtime data (git-ignored) |

## License

Copyright (c) 2026. All rights reserved.
