"""Build the Rust core (rust/) into rust/target/release/.

Needs Rust from https://rustup.rs and, on Windows, Visual Studio's C++ tools. The app runs without it (Python fallback).
Stop the terminal first on Windows: a loaded library cannot be replaced.

    python scripts/build_rust.py
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def build() -> Path:
    os.environ["INDIA_RUST"] = "0"           # rustcore must not load the old library: Windows could not replace it then
    from india_terminal.rustcore import LIB_PATH
    cargo = shutil.which("cargo") or shutil.which("cargo", path=str(Path.home() / ".cargo" / "bin"))
    if not cargo:
        raise SystemExit("Rust not found. Install it from https://rustup.rs or skip: the Python fallback works.")
    subprocess.run([cargo, "build", "--release", "--locked"], check=True, cwd=ROOT / "rust")
    print(f"Built {LIB_PATH}")
    return LIB_PATH


if __name__ == "__main__":
    build()
