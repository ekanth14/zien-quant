"""Build the one-click macOS installer: dist/ZILLERS-India-macOS.zip

    python scripts/build_mac_installer.py

The zip holds "Install ZILLERS India.command" (double-click it on the Mac), the PDF installation guide and a files/
folder with the app. Unix permissions are stored in the zip, so the scripts stay executable after macOS unzips it.
No secrets go in: .env, the runtime data, logs and compiled binaries are never packed (checked below).
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
MAC = ROOT / "installer" / "macos"
DIST = ROOT / "dist"
TOP = "ZILLERS-India-macOS"
GUIDE = "ZILLERS India - Installation Guide.pdf"

# (source, destination inside files/) - directories are walked
PAYLOAD = [
    ("india_terminal", "india_terminal"),
    ("config/india.json", "config/india.json"),
    ("native/quant_kernels.cpp", "native/quant_kernels.cpp"),
    ("rust", "rust"),
    ("ocaml/risk_gate/risk_gate.ml", "ocaml/risk_gate/risk_gate.ml"),
    ("ocaml/risk_gate/dune", "ocaml/risk_gate/dune"),
    ("ocaml/risk_gate/dune-project", "ocaml/risk_gate/dune-project"),
    ("scripts/connect_fyers.py", "scripts/connect_fyers.py"),
    ("scripts/build_native.py", "scripts/build_native.py"),
    ("scripts/build_rust.py", "scripts/build_rust.py"),
    ("installer/macos/zillers.sh", "mac/zillers.sh"),
    ("installer/macos/setup_wizard.py", "mac/setup_wizard.py"),
    ("installer/macos/pull_progress.py", "mac/pull_progress.py"),
    ("installer/macos/uninstall.sh", "mac/uninstall.sh"),
]
DOCS = ["ZILLERS_INDIA_LEAN.md", "ZILLERS_INDIA_TELEGRAM.md", "ZILLERS_INDIA_QANAT.md", "ZILLERS_INDIA_QUANT.md", "INDIA_ALGOS_RESEARCH.md",
        "ZILLERS_INDIA_DATA_PROVIDERS.md"]
SKIP_DIR = {"__pycache__", "build", "_build", "target", ".pytest_cache"}
SKIP_FILE = re.compile(r"(^test_.*\.py$|^tests\.py$|\.pyc$|\.(dll|so|dylib|exe|o|cmi|cmx)$|^\.env)")
TEXT = {".py", ".sh", ".command", ".ml", ".rs", ".toml", ".lock", ".md", ".txt", ".json", ".js", ".css", ".html", ".cs", ".csproj", ""}
EXECUTABLE = {".sh", ".command"}
# Anything that looks like a live credential stops the build.
SECRET = re.compile(rb"(FYERS_ACCESS_TOKEN=\S{20,}|eyJ[A-Za-z0-9_-]{20,}\.[A-Za-z0-9_-]{20,}|\d{8,10}:AA[A-Za-z0-9_-]{30,})")


def files():
    for src, dest in PAYLOAD:
        path = ROOT / src
        if path.is_dir():
            for f in sorted(path.rglob("*")):
                rel = f.relative_to(path)
                if f.is_file() and not SKIP_DIR & set(rel.parts) and not SKIP_FILE.search(f.name):
                    yield f, f"files/{dest}/{rel.as_posix()}"
        else:
            yield path, f"files/{dest}"
    for name in DOCS:
        if (ROOT / "docs" / name).exists():
            yield ROOT / "docs" / name, f"files/docs/{name}"


def add(z, path: Path, arc: str, data: bytes | None = None):
    data = path.read_bytes() if data is None else data
    suffix = Path(arc).suffix
    if suffix in TEXT and b"\0" not in data:
        data = data.replace(b"\r\n", b"\n")                    # bash and python on macOS need LF line endings
        if SECRET.search(data):
            raise SystemExit(f"Refusing to pack {arc}: it looks like it contains a credential")
    info = zipfile.ZipInfo(f"{TOP}/{arc}", date_time=time.localtime()[:6])
    mode = 0o755 if suffix in EXECUTABLE or arc.endswith("run_lean.sh") else 0o644
    info.external_attr = (0o100000 | mode) << 16               # regular file + permissions, read by macOS Archive Utility
    info.create_system = 3                                     # "made on Unix", so the permissions are honoured
    info.compress_type = zipfile.ZIP_DEFLATED
    z.writestr(info, data)


def version():
    try:
        sha = subprocess.check_output(["git", "rev-parse", "--short", "HEAD"], cwd=ROOT, text=True).strip()
    except (OSError, subprocess.CalledProcessError):
        sha = "local"
    return f"ZILLERS India for macOS · built {time.strftime('%Y-%m-%d %H:%M')} · {sha}\n"


README = """ZILLERS India for macOS
=======================

1. Double-click  "Install ZILLERS India.command".
   If macOS says it can't verify the file: open System Settings > Privacy & Security, scroll down and click
   "Open Anyway" next to "Install ZILLERS India.command", then double-click it again.
2. Answer the questions in the windows that appear (administrator password, FYERS or another broker, Telegram).
3. ZILLERS India opens in your browser at http://127.0.0.1:8900

Full instructions: "ZILLERS India - Installation Guide.pdf" in this folder.
Paper trading only: ZILLERS India never places real orders. Not investment advice.
"""


def build(out: Path = DIST / f"{TOP}.zip", guide: Path | None = None):
    out.parent.mkdir(parents=True, exist_ok=True)
    guide = guide or DIST / GUIDE
    count = 0
    with zipfile.ZipFile(out, "w") as z:
        add(z, MAC / "Install ZILLERS India.command", "Install ZILLERS India.command")
        add(z, Path("README"), "READ ME FIRST.txt", README.encode())
        add(z, Path("VERSION"), "files/VERSION", version().encode())
        if guide.exists():
            add(z, guide, GUIDE)
        else:
            print("note: no PDF guide yet (scripts/build_mac_guide.py makes it)", file=sys.stderr)
        for path, arc in files():
            add(z, path, arc)
            count += 1
    print(f"Built {out} ({out.stat().st_size / 1e6:.1f} MB, {count} app files)")
    return out


if __name__ == "__main__":
    build()
