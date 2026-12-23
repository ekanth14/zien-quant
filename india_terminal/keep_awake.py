"""Keeps this computer awake while the paper bots trade: market days 08:45 to 16:00, and only while the bots run.

The screen may still turn off. No setting is changed: the request ends with the terminal, and outside those hours the computer sleeps as
always. It can't stop everything: closing the lid still sends most laptops to sleep, and on battery Windows may sleep a few minutes after
the screen goes dark.

Windows: SetThreadExecutionState. macOS: caffeinate, as in pull request 6 by chethanchintu, where the idea comes from."""
import os
import subprocess
import sys
import threading
import time
from datetime import datetime

from .market import CONFIG, IST, session

FROM,TO = (8,45),(16,0)
CONTINUOUS,SYSTEM_REQUIRED = 0x80000000,0x00000001
STATE = {"awake":False,"since":None}


def wanted(now, running):
    """Whether the computer has to stay awake at this moment."""
    return bool(CONFIG.get("keep_awake",True) and running and session(now).get("open") and FROM<=(now.hour,now.minute)<TO)


def _windows():
    import ctypes
    call = ctypes.windll.kernel32.SetThreadExecutionState
    call.argtypes,call.restype = [ctypes.c_uint],ctypes.c_uint
    return lambda on: bool(call(CONTINUOUS|SYSTEM_REQUIRED if on else CONTINUOUS))


def _mac():
    held = {}
    def ask(on):
        if on:
            held["p"] = subprocess.Popen(["/usr/bin/caffeinate","-i","-w",str(os.getpid())],stdin=subprocess.DEVNULL,
                                         stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL)
        elif held:
            held.pop("p").terminate()
        return True
    return ask


def step(ask, now, running):
    """One look at the clock. `ask` is called only when something changes."""
    want = wanted(now,running)
    if want!=STATE["awake"] and ask(want):
        STATE.update(awake=want,since=time.time() if want else None)
    return STATE["awake"]


def start(running, every=60):
    """Windows ties the request to the thread that made it, so one thread makes it and stays."""
    if sys.platform not in ("win32","darwin"):
        return None
    def loop():
        ask = _windows() if sys.platform=="win32" else _mac()
        while True:
            try:
                step(ask,datetime.now(IST),running())
            except Exception:                       # a locked ledger: look again in a minute
                pass
            time.sleep(every)
    thread = threading.Thread(target=loop,name="keep-awake",daemon=True)
    thread.start()
    return thread
