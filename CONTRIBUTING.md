# Contributing to ZILLERS India

Bug reports and pull requests are welcome. For a security problem, follow [SECURITY.md](SECURITY.md) instead.

## Rules that don't bend

1. **Paper only.** Nothing in this project may send an order to an exchange or a broker.
2. **No invented data.** When a price is missing or old, say so on the page. Never fill the gap with a guess.
3. **No secrets.** Keys, tokens, databases and personal file paths stay out of Git. `.env` is ignored; keep it that way.
4. **Tests never touch the real thing.** Use temporary folders and fake broker replies, never a real login or `work/runtime`.

## Set up

Follow [Install](README.md#install) in the README, including the Rust core.

## Before you open a pull request

Run these from the project folder. GitHub runs them too, on Windows and Linux.

```powershell
work\india-venv\Scripts\python.exe scripts\secret_scan.py --working-tree-only
work\india-venv\Scripts\python.exe -m unittest discover -t . -s india_terminal -p "test*.py"
work\india-venv\Scripts\python.exe -m unittest india_terminal.tests
```

If you changed Rust, run these in the `rust` folder as well:

```powershell
cargo fmt --check
cargo clippy --release --locked -- -D warnings
cargo test --release --locked
```

`main` accepts a pull request once both `Test & Integrity Scan` checks pass and someone else has approved it.

## Changing how something works

- **Python is the reference.** Rust and C++ have to give the same answers, so change the Python version too and add a test that
  compares them. `scripts\check_rust_core.py` compares Rust with Python on your own data.
- **The risk check exists three times:** in Python, Rust and OCaml. Change all three together.
- **`rust/src/limits.rs` is proved with Rattle.** Any change to it needs a new proof. The [Rattle notes](rattle/README.md) have the steps.
- **Pages** are plain JavaScript in `india_terminal/static`, with no build step. Keep them readable on a narrow window.

Keep each commit to one change, and say in its message why the change was needed.
