"""Keep the Mac awake through the market day (owner, 8 Dec 2026: keep running with the screen off).

This Mac's power settings put the whole system to sleep one minute after the display goes dark (pmset sleep 1),
on battery and on the charger, which stopped the paper fleet, the data feeds and the website mid-session (7 Dec:
asleep from 14:44, so nothing could be squared off at 15:06).

From 08:45 to 16:00 IST on NSE session days the web server holds macOS's built-in `caffeinate -i` assertion: the
system does not idle-sleep, the display may still turn off. The assertion is tied to the server's process (-w) and
times out at 16:00 (-t), so it never outlives the server or the session. Nothing is installed and no system setting
is changed: outside these hours the Mac sleeps exactly as before. Closing the lid still sleeps a MacBook (unless
an external display and power are connected); software cannot prevent that.
"""
from __future__ import annotations

import os
import subprocess
import sys
import threading
import time
from datetime import datetime
from typing import List, Optional

from .market import IST, session

START, END = (8, 45), (16, 0)       # IST, NSE session days only
EVERY = 60                            # seconds between checks
CAFFEINATE = "/usr/bin/caffeinate"
STATE = {"proc": None, "since": None}


def seconds_left(now: Optional[datetime] = None) -> int:
    """Seconds the Mac should stay awake from `now`: until 16:00 IST on a session day from 08:45, else 0."""
    now = (now or datetime.now(IST)).astimezone(IST)
    try:
        if not session(now).get("open"):
            return 0
    except Exception:
        return 0
    start = now.replace(hour=START[0], minute=START[1], second=0, microsecond=0)
    end = now.replace(hour=END[0], minute=END[1], second=0, microsecond=0)
    if not start <= now < end:
        return 0
    return max(1, int((end - now).total_seconds()))


def command(seconds: int, pid: int) -> List[str]:
    """No idle system sleep (-i; the display may sleep) for `seconds`, released early if process `pid` exits."""
    return [CAFFEINATE, "-i", "-t", str(int(seconds)), "-w", str(int(pid))]


def available() -> bool:
    return sys.platform == "darwin" and os.path.exists(CAFFEINATE)


def holding() -> bool:
    proc = STATE["proc"]
    return proc is not None and proc.poll() is None


def check(now: Optional[datetime] = None, spawn=subprocess.Popen) -> bool:
    """One supervisor step: start the assertion when it is due and not held; release it outside the window.
    Returns whether it is held afterwards."""
    left = seconds_left(now)
    if left > 0 and not holding():
        STATE["proc"] = spawn(command(left, os.getpid()), stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                              stderr=subprocess.DEVNULL)
        STATE["since"] = time.time()
    elif left <= 0 and holding():
        STATE["proc"].terminate()
        STATE["proc"] = None
    return holding()


def status() -> dict:
    return {"holding": holding(), "since": STATE["since"] if holding() else None,
            "window": f"{START[0]:02d}:{START[1]:02d}-{END[0]:02d}:{END[1]:02d} IST, NSE session days"}


def supervisor(every: int = EVERY) -> None:
    if not available():
        return

    def loop():
        while True:
            try:
                check()
            except Exception:
                pass
            time.sleep(every)
    threading.Thread(target=loop, name="keep-awake", daemon=True).start()
