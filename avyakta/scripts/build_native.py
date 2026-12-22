"""Build native/quant_kernels.cpp into a shared library next to it (native/build/).

Windows: uses MSVC (finds vcvars64.bat through vswhere or the default VS paths).
Linux/macOS: uses g++ or clang++. The app runs without it (pure-Python fallback).

    python scripts/build_native.py
"""
from __future__ import annotations

import glob
import os
import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "native" / "quant_kernels.cpp"
OUT = ROOT / "native" / "build"


def library_name() -> str:
    if sys.platform == "win32":
        return "zien_quant.dll"
    return "libzien_quant.dylib" if sys.platform == "darwin" else "libzien_quant.so"


def find_vcvars() -> str | None:
    vswhere = Path(os.environ.get("ProgramFiles(x86)", r"C:\Program Files (x86)")) / "Microsoft Visual Studio/Installer/vswhere.exe"
    if vswhere.exists():
        try:
            path = subprocess.check_output([str(vswhere), "-latest", "-products", "*", "-property", "installationPath"],
                                           text=True).strip()
            candidate = Path(path) / "VC/Auxiliary/Build/vcvars64.bat"
            if candidate.exists():
                return str(candidate)
        except (OSError, subprocess.CalledProcessError):
            pass
    for pattern in (r"C:\Program Files\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat",
                    r"C:\Program Files (x86)\Microsoft Visual Studio\*\*\VC\Auxiliary\Build\vcvars64.bat"):
        hits = sorted(glob.glob(pattern), reverse=True)
        if hits:
            return hits[0]
    return None


def build() -> Path:
    OUT.mkdir(parents=True, exist_ok=True)
    target = OUT / library_name()
    if sys.platform == "win32":
        vcvars = find_vcvars()
        if not vcvars:
            raise SystemExit("MSVC not found. Install 'Desktop development with C++' or skip: the Python fallback works.")
        # Relative paths from the build folder avoid nested-quote problems in cmd.exe.
        cmd = f'call "{vcvars}" >nul && cl /nologo /O2 /std:c++17 /EHsc /LD ..\\quant_kernels.cpp /Fe:{target.name} /link /NOLOGO'
        subprocess.run(f'cmd /d /s /c "{cmd}"', check=True, cwd=OUT)
    else:
        cxx = os.environ.get("CXX") or shutil.which("g++") or shutil.which("clang++")
        if not cxx:
            raise SystemExit("No C++ compiler found (set CXX).")
        subprocess.run([cxx, "-O3", "-std=c++17", "-shared", "-fPIC", str(SRC), "-o", str(target)], check=True)
    print(f"Built {target}")
    return target


if __name__ == "__main__":
    build()
