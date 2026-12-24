"""Bridge to the Rust core (rust/): Markets, the scan, the ranking, both labs, the paper ledger and the fleet's price rules.

`run(name, python, **fields)` returns the Rust result. It returns `python()` when the library is not built, is switched off, or
reports an error; `status()` then says why. scripts/check_rust_core.py compares the two.

INDIA_RUST=0 switches the core off. On macOS and Linux it runs in a helper process: the library brings its own SQLite, and there
two copies of SQLite in one process drop each other's file locks. Windows ties locks to the open file, so the core is loaded
directly. INDIA_RUST=process and INDIA_RUST=direct force either way.
"""
from __future__ import annotations

import ctypes
import json
import os
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any, Callable, Optional

from .market import CONFIG, RUNTIME

ROOT = Path(__file__).resolve().parents[1]
_NAMES = {"win32": "zillers_core.dll", "darwin": "libzillers_core.dylib"}
LIB_PATH = ROOT / "rust" / "target" / "release" / _NAMES.get(sys.platform, "libzillers_core.so")
EXPECTED_VERSION = 10

_lib = None
_helper: Optional["_Helper"] = None
_status = "not loaded"
_failure: Optional[str] = None


class CoreError(RuntimeError):
    """The Rust core could not answer. It changed nothing."""


class CoreLost(CoreError):
    """The helper process ended during a request, so nobody knows whether the request was carried out."""


class _Helper:
    """The core in a process of its own. It answers one line of JSON with another and ends when this process does."""

    def __init__(self) -> None:
        self.lock = threading.Lock()
        self.process: Optional[subprocess.Popen] = None

    def end(self) -> None:
        process, self.process = self.process, None
        if process:
            process.kill()
            process.wait()
            for pipe in (process.stdin, process.stdout):
                try:
                    pipe.close()
                except OSError:                                # the unsent rest of a request
                    pass

    def ask(self, request: bytes) -> bytes:
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self.end()
                try:
                    self.process = subprocess.Popen([sys.executable, "-m", "india_terminal.rustcore"], cwd=ROOT,
                                                    env={**os.environ, "INDIA_RUST": "direct"}, stdin=subprocess.PIPE,
                                                    stdout=subprocess.PIPE, creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                except OSError as exc:
                    raise CoreError(f"The helper process did not start ({exc.__class__.__name__})") from exc
            try:
                self.process.stdin.write(request + b"\n")
                self.process.stdin.flush()
                reply = self.process.stdout.readline()
            except OSError:
                reply = b""
            if not reply.endswith(b"\n"):
                self.end()
                raise CoreLost("The helper process ended during a request")
            return reply


def _load() -> None:
    global _lib, _helper, _status
    mode = os.environ.get("INDIA_RUST", "1")
    if mode == "0":
        _status = "switched off by INDIA_RUST=0"
        return
    if not LIB_PATH.exists():
        _status = "not built (python scripts/build_rust.py)"
        return
    try:
        lib = ctypes.CDLL(str(LIB_PATH))
        if lib.zillers_version() != EXPECTED_VERSION:
            _status = "stale build (python scripts/build_rust.py)"
            return
        lib.zillers_call.argtypes, lib.zillers_call.restype = [ctypes.c_char_p], ctypes.c_void_p
        lib.zillers_free.argtypes, lib.zillers_free.restype = [ctypes.c_void_p], None
        lib.zillers_next.argtypes, lib.zillers_next.restype = [ctypes.c_uint64, ctypes.c_uint32], ctypes.c_void_p
        lib.zillers_answer.argtypes, lib.zillers_answer.restype = [ctypes.c_char_p, ctypes.c_char_p, ctypes.c_size_t], ctypes.c_int
        _lib, _status = lib, "loaded"
    except (OSError, AttributeError) as exc:                   # e.g. Windows Application Control blocks unsigned DLLs
        _status = f"blocked or unloadable ({exc.__class__.__name__})"
        return
    if mode == "process" or (mode != "direct" and sys.platform != "win32"):
        _helper = _Helper()


def _reset_after_fork() -> None:
    global _helper
    if _helper:
        _helper = _Helper()                                    # the old one's pipes belong to the parent process


_load()
if hasattr(os, "register_at_fork"):
    os.register_at_fork(after_in_child=_reset_after_fork)


def ready() -> bool:
    return _lib is not None


def direct() -> bool:
    """The core runs in this process, so a call that waits for the network does not hold up others."""
    return _lib is not None and _helper is None


def status() -> str:
    return f"last call failed, Python answered: {_failure}" if _failure else _status


def _answer(request: bytes) -> bytes:
    pointer = _lib.zillers_call(request)
    try:
        return ctypes.string_at(pointer)
    finally:
        _lib.zillers_free(pointer)


def next_web(server: int, wait_ms: int) -> Any:
    """The next request that the core's web server has for Python, or None when none comes in time."""
    pointer = _lib.zillers_next(server, wait_ms)
    if not pointer:
        return None
    try:
        return json.loads(ctypes.string_at(pointer))
    finally:
        _lib.zillers_free(pointer)


def answer_web(head: dict, body: bytes) -> bool:
    """Python's answer to such a request. False when nobody waits for it any more."""
    return bool(_lib.zillers_answer(json.dumps(head).encode(), body, len(body)))


def call(name: str, now: Optional[float] = None, **fields: Any) -> Any:
    """One request to the core. `now` is a Unix time (default: the present)."""
    if _lib is None:
        raise CoreError(_status)
    try:
        request = json.dumps({"fn": name, "runtime": str(RUNTIME), "now": time.time() if now is None else now,
                              "calendar": CONFIG["calendar"], "scanner": CONFIG["scanner"], **fields}).encode()
    except (TypeError, ValueError) as exc:
        raise CoreError(f"Request: {exc}") from exc
    reply = json.loads((_helper.ask if _helper else _answer)(request))
    if "error" in reply:
        raise CoreError(reply["error"])
    return reply["ok"]


def run(name: str, python: Callable[[], Any], *, repeatable: bool = True, **fields: Any) -> Any:
    """The Rust result, else `python()`. A request that must not be carried out twice is not `repeatable`: when its outcome
    is unknown, CoreLost reaches the caller."""
    global _failure
    if _lib is None:
        return python()
    try:
        out = call(name, **fields)
    except CoreError as exc:
        _failure = str(exc)[:200]
        if isinstance(exc, CoreLost) and not repeatable:
            raise
        return python()
    _failure = None
    return out


def _serve() -> None:
    signal.signal(signal.SIGINT, signal.SIG_IGN)               # Ctrl+C is for the terminal, which then ends this process
    for line in sys.stdin.buffer:
        sys.stdout.buffer.write(_answer(line.rstrip(b"\n")) + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    _serve()
