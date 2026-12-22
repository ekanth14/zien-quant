"""Avyakta setup wizard (macOS): asks for the administrator password and the broker and Telegram credentials.

Run by "Install Avyakta.command" after the files are installed, and again any time from
"Avyakta Settings" on the Desktop. Native macOS dialogs (osascript); falls back to the Terminal when there is
no window server (e.g. over SSH).

- Everything typed here is saved only on this Mac: secrets go to ~/ZillersIndia/.env (readable by your user only),
  the administrator password only as a salted PBKDF2 hash. Nothing is printed or logged.
- Brokers are used for market data only. No order is ever placed: the terminal paper-trades on live prices.
"""
from __future__ import annotations

import getpass
import json
import os
import re
import secrets
import subprocess
import sys
import urllib.request
from pathlib import Path

APP = Path(__file__).resolve().parents[1]
ENV = APP / ".env"
REDIRECT = "http://127.0.0.1:8901/api/fyers/callback"          # Avyakta's dedicated local FYERS connector
AGENT_LABEL = "online.zienorganisation.zillersindia"
TITLE = "Avyakta setup"


class Cancelled(Exception):
    """The user closed the wizard."""


# ----------------------------------------------------------------------------- dialogs

def _q(text: str) -> str:
    """A Python string as an AppleScript string literal."""
    return '"' + str(text).replace("\\", "\\\\").replace('"', '\\"') + '"'


class MacUI:
    """Native dialogs through osascript. Typed text never appears on a command line (it comes back on stdout)."""

    def _run(self, script: str) -> str:
        done = subprocess.run(["osascript", "-"], input=script, capture_output=True, text=True)
        if done.returncode != 0:
            if "-128" in done.stderr:          # the Cancel button
                raise Cancelled()
            raise RuntimeError("macOS dialog failed: " + done.stderr.strip()[:200])
        return done.stdout.rstrip("\n")

    def ask(self, text, buttons=("Continue",), answer=None, hidden=False, icon="note"):
        """Show a dialog. Returns (button, typed text or None). 'Cancel' always ends the wizard."""
        buttons = list(buttons)
        script = (f"set r to display dialog {_q(text)} with title {_q(TITLE)} with icon {icon} "
                  f"buttons {{{', '.join(_q(b) for b in buttons + ['Cancel'])}}} default button {_q(buttons[0])} "
                  f"cancel button \"Cancel\"")
        if answer is not None:
            script += f" default answer {_q(answer)}" + (" with hidden answer" if hidden else "")
            script += "\nreturn (button returned of r) & linefeed & (text returned of r)"
        else:
            script += "\nreturn button returned of r"
        out = self._run(script).split("\n", 1)
        return out[0], (out[1] if answer is not None and len(out) > 1 else ("" if answer is not None else None))

    def choose(self, text, items, default):
        script = (f"set r to choose from list {{{', '.join(_q(i) for i in items)}}} with title {_q(TITLE)} "
                  f"with prompt {_q(text)} default items {{{_q(default)}}} OK button name \"Continue\"\n"
                  f"if r is false then error number -128\nreturn item 1 of r")
        return self._run(script)

    def copy(self, text):
        subprocess.run(["pbcopy"], input=text, text=True)


class TextUI:
    """The same questions in the Terminal (no windows available)."""

    def ask(self, text, buttons=("Continue",), answer=None, hidden=False, icon="note"):
        print("\n" + text)
        button = buttons[0]
        if len(buttons) > 1:
            for k, b in enumerate(buttons, 1):
                print(f"  {k}. {b}")
            pick = input(f"Choose 1-{len(buttons)} [1] (q to quit): ").strip().lower()
            if pick == "q":
                raise Cancelled()
            button = buttons[int(pick) - 1] if pick.isdigit() and 1 <= int(pick) <= len(buttons) else buttons[0]
        typed = None
        if answer is not None:
            if hidden and sys.stdin.isatty():
                typed = getpass.getpass("> (hidden) ")
            else:                                  # piped answers (no terminal): read them as plain lines
                typed = input("> " if hidden else f"> [{answer}] ") or ("" if hidden else answer)
            typed = typed.strip()
        return button, typed

    def choose(self, text, items, default):
        button, _ = self.ask(text, buttons=items)
        return button

    def copy(self, text):
        pass


# ----------------------------------------------------------------------------- .env

def read_env(path: Path = ENV) -> dict:
    out = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and not key.strip().startswith("#"):
                out[key.strip()] = value.strip()
    return out


def write_env(updates: dict, path: Path = ENV):
    """Set or (value None) remove KEY=value lines, keeping everything else. Atomic, and readable by this user only."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else [
        "# Avyakta settings and keys. Written by the setup wizard; keep this file private."]
    out, done = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in updates:
            done.add(key)
            if updates[key] is not None:
                out.append(f"{key}={updates[key]}")
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done and v is not None]
    for v in updates.values():
        if v is not None and any(c in str(v) for c in "\r\n"):
            raise ValueError("A value cannot contain a line break")
    tmp = path.with_name(".env.tmp-" + secrets.token_hex(6))
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


# ----------------------------------------------------------------------------- checks

PATTERNS = {
    "FYERS_APP_ID": (r"[A-Z0-9]{5,20}-\d{3}", "The App ID looks like ABCD1234EF-100 (from myapi.fyers.in → your app)."),
    "FYERS_SECRET_ID": (r"[A-Za-z0-9]{6,64}", "The Secret ID is letters and digits (from the same app page)."),
    "ANGEL_API_KEY": (r"[A-Za-z0-9]{4,64}", "The SmartAPI key is letters and digits (smartapi.angelbroking.com → My apps)."),
    "ANGEL_CLIENT_CODE": (r"[A-Za-z0-9]{3,20}", "Your Angel One client code, e.g. A123456."),
    "ANGEL_PIN": (r"\d{4,8}", "Your Angel One login PIN (digits)."),
    "ANGEL_TOTP_SECRET": (r"[A-Z2-7]{16,64}", "The TOTP secret is the letters/digits shown under the QR code when you enable TOTP."),
    "UPSTOX_ANALYTICS_TOKEN": (r"[A-Za-z0-9._\-]{40,4096}", "Paste the full Analytics Token from the Upstox developer apps page."),
    "INDIA_TELEGRAM_BOT_TOKEN": (r"\d{5,15}:[A-Za-z0-9_\-]{30,64}", "A bot token from @BotFather looks like 123456789:AA…"),
}


def valid(key: str, value: str) -> bool:
    return bool(re.fullmatch(PATTERNS[key][0], value or ""))


def clean(key: str, value: str) -> str:
    value = (value or "").strip().strip('"').strip("'").replace(" ", "")
    return value.upper() if key in ("FYERS_APP_ID", "ANGEL_TOTP_SECRET", "ANGEL_CLIENT_CODE") else value


def env_for_children() -> dict:
    env = dict(os.environ)
    try:
        import certifi                                     # python.org Python ships without CA certificates
        env["SSL_CERT_FILE"] = certifi.where()
    except ImportError:
        pass
    return env


def telegram_bot_name(token: str, opener=urllib.request.urlopen):
    """@username of the bot, or None if Telegram rejects the token."""
    try:
        import ssl
        ctx = None
        try:
            import certifi
            ctx = ssl.create_default_context(cafile=certifi.where())
        except ImportError:
            pass
        with opener(f"https://api.telegram.org/bot{token}/getMe", timeout=15, **({"context": ctx} if ctx else {})) as r:
            body = json.loads(r.read(65536))
        return body["result"]["username"] if body.get("ok") else None
    except Exception:
        return None


# ----------------------------------------------------------------------------- the wizard

class Wizard:
    def __init__(self, ui, app: Path = APP, run=subprocess.run, ledger=None):
        self.ui, self.app, self.run, self.ledger = ui, app, run, ledger
        self.env_path = app / ".env"
        self.summary = []

    # one secret or ID, asked until it looks right (or kept / skipped)
    def field(self, key, label, hidden=False, help_text=""):
        current = read_env(self.env_path).get(key, "")
        if current:
            button, _ = self.ui.ask(f"{label} is already saved on this Mac.", buttons=("Keep it", "Replace it"))
            if button == "Keep it":
                return current
        hint = help_text
        while True:
            _, typed = self.ui.ask(f"{label}\n\n{hint}".strip(), answer="", hidden=hidden,
                                   buttons=("Save",))
            value = clean(key, typed)
            if valid(key, value):
                write_env({key: value}, self.env_path)
                return value
            hint = "That doesn't look right. " + PATTERNS[key][1]

    def admin(self):
        sys.path.insert(0, str(self.app))
        from india_terminal.ledger import Ledger
        from india_terminal.passwords import hash_password
        ledger = self.ledger or Ledger()
        with ledger.tx() as db:
            exists = db.execute("SELECT 1 FROM admins").fetchone() is not None
        if exists:
            button, _ = self.ui.ask("An administrator password is already set for this terminal.",
                                    buttons=("Keep it", "Change it"))
            if button == "Keep it":
                self.summary.append("Administrator password: unchanged")
                return
        note = ("Choose the administrator password for Avyakta.\n\nYou'll type it to sign in on the System page and "
                "to confirm controls such as START ALL. At least 12 characters.")
        while True:
            _, first = self.ui.ask(note, answer="", hidden=True, buttons=("Next",), icon="caution")
            _, second = self.ui.ask("Type the same password again.", answer="", hidden=True, buttons=("Save",), icon="caution")
            if len(first or "") < 12:
                note = "That password is shorter than 12 characters. Choose a longer one."
            elif first != second:
                note = "The two passwords were different. Try again."
            else:
                break
        with ledger.tx() as db:
            db.execute("INSERT INTO admins VALUES(1,?) ON CONFLICT(id) DO UPDATE SET hash=excluded.hash", (hash_password(first),))
        self.summary.append("Administrator password: set")

    def provider(self):
        items = ["FYERS (recommended, free real-time data)", "Angel One SmartAPI (free real-time data)",
                 "Upstox (free real-time data)", "Skip for now (Yahoo, delayed: research only)"]
        env = read_env(self.env_path)
        default = items[1] if env.get("ANGEL_API_KEY") and not env.get("FYERS_APP_ID") else \
            items[2] if env.get("UPSTOX_ANALYTICS_TOKEN") and not env.get("FYERS_APP_ID") else items[0]
        pick = self.ui.choose("Where should Avyakta get live NSE prices?\n\nA broker account is needed for real-time "
                              "data and paper trading. It is used for market data only: no order is ever sent.", items, default)
        if pick.startswith("FYERS"):
            self.fyers()
        elif pick.startswith("Angel"):
            self.field("ANGEL_API_KEY", "Angel One SmartAPI key", help_text=PATTERNS["ANGEL_API_KEY"][1])
            self.field("ANGEL_CLIENT_CODE", "Angel One client code", help_text=PATTERNS["ANGEL_CLIENT_CODE"][1])
            self.field("ANGEL_PIN", "Angel One PIN", hidden=True, help_text=PATTERNS["ANGEL_PIN"][1])
            self.field("ANGEL_TOTP_SECRET", "Angel One TOTP secret", hidden=True, help_text=PATTERNS["ANGEL_TOTP_SECRET"][1])
            self.summary.append("Market data: Angel One SmartAPI (logs in by itself every day)")
        elif pick.startswith("Upstox"):
            self.field("UPSTOX_ANALYTICS_TOKEN", "Upstox Analytics Token", hidden=True,
                       help_text=PATTERNS["UPSTOX_ANALYTICS_TOKEN"][1] + " It is read-only and lasts one year.")
            self.summary.append("Market data: Upstox (Analytics Token, valid one year)")
        else:
            self.summary.append("Market data: Yahoo (delayed; add a broker later from Avyakta Settings)")

    def fyers(self):
        while True:
            button = self.ui.choose(
                "FYERS API app (one time)\n\n1. Open myapi.fyers.in, sign in and choose Create App.\n"
                f"2. Set the Redirect URL to exactly:\n   {REDIRECT}\n"
                "3. Tick the data permissions and create the app.\n4. Copy its App ID and Secret ID for the next two steps.",
                ("I have them", "Copy redirect URL", "Open myapi.fyers.in"), "I have them")
            if button == "Copy redirect URL":
                self.ui.copy(REDIRECT)
            elif button == "Open myapi.fyers.in":
                self.run(["open", "https://myapi.fyers.in/dashboard"])
            else:
                break
        self.field("FYERS_APP_ID", "FYERS App ID", help_text=PATTERNS["FYERS_APP_ID"][1])
        self.field("FYERS_SECRET_ID", "FYERS Secret ID", hidden=True,
                   help_text="Saved on this Mac only, so the daily login is a single click.")
        button, _ = self.ui.ask("FYERS needs a fresh login once every trading day (their rule).\n\nLog in now? A browser "
                                "window opens; sign in to FYERS with your own client ID, PIN and OTP there.",
                                buttons=("Log in now", "Later"))
        if button == "Log in now":
            done = self.run([sys.executable, str(self.app / "scripts" / "connect_fyers.py")], cwd=self.app, env=env_for_children())
            ok = getattr(done, "returncode", 1) == 0
            self.ui.ask("FYERS connected for today." if ok else
                        "The FYERS login did not finish. You can do it later with 'FYERS Daily Login' on your Desktop.",
                        icon="note" if ok else "caution")
            self.summary.append("Market data: FYERS" + (" (logged in for today)" if ok else " (daily login still needed)"))
        else:
            self.summary.append("Market data: FYERS (log in with 'FYERS Daily Login' before 09:15 IST)")

    def telegram(self):
        env = read_env(self.env_path)
        linked = env.get("INDIA_TELEGRAM_BOT_TOKEN") and env.get("INDIA_TELEGRAM_GROUP_ID")
        prompt = (("Telegram alerts are already linked to a group." if linked else
                   "Telegram alerts (optional)\n\nA bot posts trades, the morning picks and the evening summary to your "
                   "Telegram group. You need a bot token from @BotFather.") +
                  "\n\nUse a bot of its own for this Mac: one bot can only run on one computer.")
        choices = ("Keep it", "Set up again", "Skip") if linked else ("Set up", "Skip")
        if len(choices) > 2:
            button = self.ui.choose(prompt, choices, "Keep it")
        else:
            button, _ = self.ui.ask(prompt, buttons=choices)
        if button in ("Skip", "Keep it"):
            self.summary.append("Telegram: " + ("linked" if linked else "not set up"))
            return
        token = self.field("INDIA_TELEGRAM_BOT_TOKEN", "Telegram bot token", hidden=True,
                           help_text="In Telegram, message @BotFather, send /newbot and paste the token it gives you.")
        name = telegram_bot_name(token)
        if not name:
            self.ui.ask("Telegram didn't accept that token (or this Mac is offline). Check it and run Avyakta "
                        "Settings again.", icon="caution")
            self.summary.append("Telegram: token not accepted")
            return
        button, _ = self.ui.ask(f"Bot @{name} found.\n\n1. In Telegram, add @{name} to your group.\n2. Click Wait for /setup "
                                "here.\n3. Then send /setup in that group from your own account (you become the admin).\n\n"
                                "The Terminal window shows progress; it waits up to 5 minutes.",
                                buttons=("Wait for /setup", "Later"))
        if button == "Later":
            self.summary.append("Telegram: token saved; link the group later from Settings")
            return
        done = self.run([sys.executable, "-m", "india_terminal", "telegram", "--setup"], cwd=self.app, env=env_for_children())
        ok = getattr(done, "returncode", 1) == 0
        if ok:
            self.run([sys.executable, "-m", "india_terminal", "telegram", "--test"], cwd=self.app, env=env_for_children())
        self.ui.ask("Telegram group linked: a test message was sent." if ok else
                    "No /setup arrived in a group. Open Avyakta Settings later to try again.",
                    icon="note" if ok else "caution")
        self.summary.append("Telegram: " + ("linked" if ok else "group not linked yet"))

    def autostart(self, agents: Path = Path.home() / "Library" / "LaunchAgents"):
        plist = agents / f"{AGENT_LABEL}.plist"
        button, _ = self.ui.ask("Start Avyakta automatically when you log in to this Mac?\n\nIt runs in the "
                                "background; open it from 'Avyakta' on your Desktop or http://127.0.0.1:8900.",
                                buttons=("Yes, at login", "No"))
        if button == "No":
            if plist.exists():
                plist.unlink()
            self.summary.append("Start at login: off")
            return
        agents.mkdir(parents=True, exist_ok=True)
        logs = self.app / "work" / "logs"
        logs.mkdir(parents=True, exist_ok=True)
        plist.write_text(f"""<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
  <key>Label</key><string>{AGENT_LABEL}</string>
  <key>ProgramArguments</key><array><string>/bin/bash</string><string>{self.app / 'mac' / 'zillers.sh'}</string><string>start</string></array>
  <key>RunAtLoad</key><true/>
  <key>AbandonProcessGroup</key><true/>
  <key>StandardOutPath</key><string>{logs / 'login-start.log'}</string>
  <key>StandardErrorPath</key><string>{logs / 'login-start.log'}</string>
</dict></plist>
""", encoding="utf-8")
        self.summary.append("Start at login: on")

    def start(self):
        self.ui.ask("Avyakta is set up. This Mac keeps it.\n\nWelcome! It asks for: the administrator password, "
                    "where live prices come from (FYERS, Angel One or Upstox) and, optionally, Telegram alerts.\n\n"
                    "Everything stays on this Mac. Paper trading only: no real orders are placed.",
                    buttons=("Start setup",))
        self.admin()
        self.provider()
        self.telegram()
        self.autostart()
        self.ui.ask("All set.\n\n" + "\n".join("• " + s for s in self.summary) +
                    "\n\nAvyakta opens in your browser now. To trade on paper: System page → sign in → choose "
                    "PAPER → RUN CHECKS → START ALL.", buttons=("Open Avyakta",))
        return self.summary


def main():
    ui = MacUI() if sys.platform == "darwin" and os.environ.get("ZILLERS_TEXT_UI") != "1" else TextUI()
    try:
        Wizard(ui).start()
    except Cancelled:
        print("Setup closed. Open 'Avyakta Settings' on your Desktop to finish it later.")
        sys.exit(3)


if __name__ == "__main__":
    main()
