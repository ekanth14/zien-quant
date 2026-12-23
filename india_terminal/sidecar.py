"""Manage a loopback classifier process for the lifetime of one fleet worker."""
import atexit
import json
import os
from pathlib import Path
from queue import Empty, Queue
import secrets
import subprocess
import threading

from .market import ROOT

_process = None
_connection = None


def close():
    global _process, _connection
    process, _process, _connection = _process, None, None
    if process is None:
        return
    try:
        process.stdin.close()
        process.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        process.terminate()
    finally:
        process.stdout.close()


atexit.register(close)


def connection():
    if _process and _process.poll() is None and _connection:
        return _connection
    token = os.getenv("ZILLERS_SIDECAR_TOKEN")
    if token:
        return int(os.getenv("ZILLERS_SIDECAR_PORT", "8950")), token
    raise ValueError("Classifier service is offline")


def start():
    global _process, _connection
    if os.getenv("ZILLERS_SIDECAR_TOKEN") or (_process and _process.poll() is None):
        return connection()
    close()
    script = "india_terminal/models_sidecar/server.py"
    # Start with a small environment. The broker worker may hold a FYERS token.
    env = {k:v for k,v in os.environ.items() if k.upper() in
           {"SYSTEMROOT","WINDIR","PATH","HOME","USERPROFILE","TEMP","TMP","LOCALAPPDATA"}}
    python = os.getenv("INDIA_MODELS_PYTHON")
    if python or os.name != "nt":
        command = [python or str(Path.home()/".zillers-models-venv/bin/python"), script, "--worker"]
        env["ZILLERS_MODELS_DIR"] = os.getenv("ZILLERS_MODELS_DIR",str(Path.home()/"zillers-models"))
    else:
        command = ["wsl.exe","--cd",str(ROOT),"--exec","sh","-c",
                   'export ZILLERS_MODELS_DIR="$HOME/zillers-models"; exec "$HOME/.zillers-models-venv/bin/python" india_terminal/models_sidecar/server.py --worker']
    _process = subprocess.Popen(command, cwd=ROOT, env=env, stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, encoding="utf8",
                                creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
    token = secrets.token_urlsafe(32)
    first_line = Queue(maxsize=1)
    try:
        _process.stdin.write(json.dumps({"token":token})+"\n")
        _process.stdin.flush()
        stream = _process.stdout
        threading.Thread(target=lambda:first_line.put(stream.readline()), daemon=True).start()
        port = json.loads(first_line.get(timeout=30))["port"]
        if type(port) is not int or not 0 < port < 65536:
            raise ValueError("Invalid classifier port")
        _connection = port,token
        return _connection
    except (Empty, OSError, ValueError, KeyError):
        close()
        raise ValueError("Could not start the isolated classifier runtime") from None
