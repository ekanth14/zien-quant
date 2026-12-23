"""Render the macOS installation guide (installer/macos/guide.html) to dist/ZILLERS India - Installation Guide.pdf

    python scripts/build_mac_guide.py

Uses Google Chrome (or Microsoft Edge) in headless mode to print the page (A4, no browser headers).
"""
from __future__ import annotations

import base64
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from build_mac_installer import DIST, GUIDE, version  # noqa: E402

BROWSERS = [r"C:\Program Files\Google\Chrome\Application\chrome.exe",     # Chrome first: headless Edge can exit
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",  # without writing the file
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"]


def browser():
    for b in BROWSERS + [shutil.which(n) or "" for n in ("msedge", "google-chrome", "chromium", "chrome")]:
        if b and Path(b).exists():
            return b
    raise SystemExit("Needs Microsoft Edge or Google Chrome to print the PDF")


def build(out: Path = DIST / GUIDE):
    logo = base64.b64encode((ROOT / "india_terminal/static/assets/z-emblem-large.png").read_bytes()).decode()
    html = (ROOT / "installer/macos/guide.html").read_text(encoding="utf-8")
    html = html.replace("{{LOGO}}", "data:image/png;base64," + logo).replace("{{VERSION}}", version().strip())
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory() as tmp:
        page = Path(tmp) / "guide.html"
        page.write_text(html, encoding="utf-8")
        subprocess.run([browser(), "--headless=new", "--disable-gpu", "--no-first-run", f"--user-data-dir={tmp}/profile",
                        "--no-pdf-header-footer", "--print-to-pdf-no-header", f"--print-to-pdf={out}", page.as_uri()],
                       check=True, capture_output=True, timeout=120)
    if not out.exists() or out.stat().st_size < 10000:
        raise SystemExit("The PDF was not written")
    print(f"Built {out} ({out.stat().st_size / 1e3:.0f} kB)")
    return out


if __name__ == "__main__":
    build()
