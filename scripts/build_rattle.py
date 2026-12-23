"""Write the Rattle crate that proves the risk limits, from the same file that Rust compiles.

rust/src/limits.rs holds its promises in comments that start with `//@`. Here they become contracts, and nothing else changes.
The definitions, proofs and build file come from rattle/limits/, and a program that asks for a verdict from rattle/verdict/.
See rattle/README.md for how to check the result.

    python scripts/build_rattle.py [folder [path of the Rattle sources on Linux]]          (default: work/rattle)
"""
from __future__ import annotations

import re
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "rust" / "src" / "limits.rs"
PARTS = ROOT / "rattle"
BAZEL = "9.3.1"  # The version that Rattle uses.
MODULE = '''bazel_dep(name = "rattle")
local_path_override(
    module_name = "rattle",
    path = "{path}",
)
'''


def contracts(rust: str) -> str:
    """The Rust file as Rattle: attributes stay above their function, and clauses go between its head and its body."""
    out, clauses = [], []
    for number, line in enumerate(rust.splitlines(), 1):
        promise = line.removeprefix("//@ ")
        if promise == line:
            if clauses and line.endswith("{"):
                out += [line.removesuffix(" {"), *clauses, "{"]
                clauses = []
            else:
                out.append(line)
        elif promise.startswith("#["):
            out.append(promise)
        elif re.match(r"(requires|ensures)\b.*\{.*\}$", promise):
            clauses.append("    " + promise)
        else:
            raise ValueError(f"{SOURCE.name}:{number}: not an attribute or a clause: {promise}")
    if clauses:
        raise ValueError(f"{SOURCE.name}: a promise without a function")
    first = next(i for i, line in enumerate(out) if not line.startswith("//!"))
    return "\n".join([*out[:first], "", "#![dialect(Rust)]", *out[first:]]) + "\n"


def write(folder: Path, rattle: str = "/opt/rattle/rattle") -> Path:
    """The crate, in a Bazel module that finds the Rattle sources at `rattle`."""
    for part in ("limits", "verdict"):
        shutil.copytree(PARTS / part, folder / part, dirs_exist_ok=True)
    crate = folder / "limits"
    (crate / "src").mkdir(exist_ok=True)
    (crate / "src" / "lib.rt").write_text(contracts(SOURCE.read_text(encoding="utf-8")), encoding="utf-8", newline="\n")
    (folder / "MODULE.bazel").write_text(MODULE.format(path=rattle), encoding="utf-8", newline="\n")
    (folder / ".bazelversion").write_text(BAZEL + "\n", encoding="utf-8", newline="\n")
    return crate


if __name__ == "__main__":
    print("Wrote", write(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "work" / "rattle", *sys.argv[2:3]))
