# Rattle proof of the risk limits

**Status: proved** on 2026-12-23, with the Rattle compiler built from Anthropic's source at commit `3237c14`. No axioms.

`rust/src/limits.rs` is the last check of every paper order. Rust compiles and runs it. [Rattle](https://github.com/anthropics/rattle)
has proved that the file keeps the promises in its `//@` comments, whatever the numbers: an order that passes never breaks the risk,
position, liquidity, cash, stop or count limits, give or take one paisa, and the check itself never overflows, panics or hangs.

| Path | Contents |
|---|---|
| `limits/specs/` | What the promises mean |
| `limits/lemmas/` | The arithmetic behind them. AnTT, Rattle's proof checker, can check this folder without the compiler |
| `limits/proofs/` | The proofs: one tactic, which answers every goal |
| `verdict/` | A small program that states every limit again, in full, and calls `allowed`. Rattle's verdict on it covers both |

`python scripts/build_rattle.py FOLDER` writes the crates: `limits.rs` with its comments turned into contracts, and these folders.

## Checking it again

Do this after any change to `limits.rs`. The Python tests notice a changed promise, but only Rattle can prove it.

On this PC everything is in WSL, in `~/rattle-check`: Bazelisk in `bin/`, Rattle's sources and compiler in `source/`, and the crates
in `crate/`. In the project folder, on Windows:

```powershell
python scripts/build_rattle.py work/rattle "<your WSL home folder>/rattle-check/source/rattle"
```

Then in WSL, from the same folder:

```sh
cp -r work/rattle/. ~/rattle-check/crate/ && cd ~/rattle-check/crate
../bin/bazel --output_user_root=$HOME/rattle-check/bazel build //limits //verdict
bazel-bin/verdict/verdict       # small order: true, large order: false
```

The build fails until every goal has a proof, and names the open ones. It takes seconds, or about 5 minutes if Rattle's library has to
be proved again first.

### Setting it up again

Rattle needs x86-64 Linux with AVX2, 16 GB of memory (WSL's 15 GB were enough), 10 GB of disk and gcc.

1. Put [Bazelisk](https://github.com/bazelbuild/bazelisk/releases) in `~/rattle-check/bin/bazel`.
2. Clone `https://github.com/anthropics/rattle` to `~/rattle-check/source`, at commit `3237c1496bb7566637d2bacf51c67d8c984d4e56`.
3. Copy the compiler from `work/rattle-compiler/rattle` to `~/rattle-check/source/rattle/build/rattle`. Git ignores this copy. Its
   SHA-256 is `f33002fbf311d44a0c1d4df229dbcbed5bdb06e401a992fb12f615fdc35747e0`. Building it from source took 6 hours 50 minutes on
   a GitHub Codespace with 4 cores.

## What the proof does not cover

- That a good order passes. A check that refuses everything would keep these promises too. The tests cover this.
- Whether prices, cash and turnover are right, and their rounding to whole numbers in `gate.rs`.
- The Windows library. Rattle proves its own reading of the file; rustc compiles it separately. `test_rust_limits.py` compares that
  library with the promises, with exact fractions and with OCaml.
- The rest of the gate, such as the debate, the session and the loss breaker, and the paper bots' own wallets.
- Rattle itself, which is a research preview with [known holes](https://github.com/anthropics/rattle/blob/main/rattle/docs/THREAT_MODEL.md#known-holes).
