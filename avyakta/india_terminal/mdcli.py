"""Connect the extra market-data providers (Angel One, Upstox; Dhan with a paid Data API) from Terminal:
`python -m india_terminal marketdata ...`

  --keys ANGEL|UPSTOX       type that provider's keys into .env (secrets are hidden while typed; .env stays readable
                            by this Mac user only), then run its read-only test
  --activate ANGEL UPSTOX   multi-provider mode with every route those providers can serve active (the owner's choice
                            on 2 Dec 2026: no shadow stage; Upstox has no live-feed route). FYERS stays the primary:
                            see providers/multi.py for the order
  --single                everything from FYERS again, at once
  --status                keys present, last test, routes and comparisons

The same rule as System -> Data providers (mdconfig.change): a route leaves "off" only after the provider's read-only
test passed, so a wrong key can never cut off prices. Values are never printed or logged here: only key names.
"""
from __future__ import annotations

import getpass
import os
import re
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, List, Optional

from .market import IST, ROOT

ENV = ROOT / ".env"
ACTOR = "owner (terminal)"
LABELS = {"DHAN": "Dhan", "ANGEL": "Angel One", "UPSTOX": "Upstox"}

# (key, prompt, hidden while typed, required, pattern after clean(), what it should look like)
FIELDS = {
    "DHAN": [
        ("DHAN_CLIENT_ID", "Dhan client ID", False, True, r"\d{5,20}",
         "digits, shown on web.dhan.co -> My Profile"),
        ("DHAN_ACCESS_TOKEN", "Dhan access token", True, True, r"[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+\.[A-Za-z0-9_\-]+",
         "the long token from My Profile -> Access DhanHQ APIs -> Generate Access Token (starts with eyJ)"),
        ("DHAN_PIN", "Dhan PIN (optional: with the TOTP secret, Avyakta makes its own daily token)", True, False,
         r"\d{4,8}", "the 4-6 digit PIN you log in to Dhan with (digits only, not your password)"),
        ("DHAN_TOTP_SECRET", "Dhan TOTP secret (optional, goes with the PIN)", True, False, r"[A-Z2-7]{16,64}",
         "the long secret key shown next to the QR code under Setup TOTP (16+ letters and digits 2-7), not the "
         "6-digit code your authenticator shows"),
    ],
    "ANGEL": [
        ("ANGEL_API_KEY", "Angel One SmartAPI key", True, True, r"[A-Za-z0-9]{4,64}",
         "letters and digits, from smartapi.angelone.in -> My Apps"),
        ("ANGEL_CLIENT_CODE", "Angel One client code", False, True, r"[A-Z0-9]{3,20}", "your client ID, e.g. A123456"),
        ("ANGEL_PIN", "Angel One PIN", True, True, r"\d{4,8}", "the PIN you log in to Angel One with (digits only, not your password)"),
        ("ANGEL_TOTP_SECRET", "Angel One TOTP secret", True, True, r"[A-Z2-7]{16,64}",
         "the long secret key shown under the QR code on the SmartAPI Enable TOTP page, not the 6-digit code"),
    ],
    "UPSTOX": [
        ("UPSTOX_ANALYTICS_TOKEN", "Upstox Analytics Token", True, True, r"[A-Za-z0-9._\-]{40,4096}",
         "the long token from account.upstox.com/developer/apps -> Analytics -> Generate Token (read-only, valid 1 year)"),
    ],
}
TOGETHER = {"DHAN": ("DHAN_PIN", "DHAN_TOTP_SECRET")}       # either both or neither
UPPER = {"DHAN_TOTP_SECRET", "ANGEL_TOTP_SECRET", "ANGEL_CLIENT_CODE"}
TRIES = 3


def clean(key: str, value: str) -> str:
    """Pasted values: no surrounding quotes, no spaces (TOTP secrets are often shown in groups of four)."""
    value = (value or "").strip().strip('"').strip("'").replace(" ", "")
    return value.upper() if key in UPPER else value


def read_env(path: Path = ENV) -> Dict[str, str]:
    out: Dict[str, str] = {}
    try:
        for line in path.read_text(encoding="utf-8").splitlines():
            key, sep, value = line.partition("=")
            if sep and key.strip() and not key.strip().startswith("#"):
                out[key.strip()] = value.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return out


def write_env(updates: Dict[str, Optional[str]], path: Path = ENV) -> None:
    """Set (None: remove) KEY=value lines and keep every other line as it is. Written to a new owner-only file that
    then replaces .env, so a reader never sees half a file and the keys are never readable by another user."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out, done = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in updates:
            if key not in done and updates[key] is not None:
                out.append(f"{key}={updates[key]}")
            done.add(key)                                 # a repeated line of the same key is dropped
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done and v is not None]
    tmp = path.with_name(path.name + ".tmp")
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    os.replace(tmp, path)
    os.chmod(path, 0o600)


def too_short_lived(key: str, value: str, now: Optional[float] = None) -> bool:
    """An Upstox token that expires within two days is the daily OAuth token, not the 1-year Analytics Token
    (3 Dec 2026: one was saved at midnight and stopped working at 03:30)."""
    if key != "UPSTOX_ANALYTICS_TOKEN":
        return False
    import time
    from .netio import jwt_expiry
    exp = jwt_expiry(value)
    return exp is not None and exp - (time.time() if now is None else now) < 2 * 86400


def enter_keys(name: str, ask: Callable[[str], str] = input, secret: Callable[[str], str] = getpass.getpass,
               path: Path = ENV, out: Callable[[str], None] = print, environ=None) -> List[str]:
    """Ask for one provider's keys, check their shape, save them. Enter keeps a value that is already saved (or skips
    an optional one). Returns the names of the keys saved; nothing is saved unless every required key is accepted."""
    name = name.upper()
    environ = os.environ if environ is None else environ
    have = read_env(path)
    got: Dict[str, str] = {}
    out(f"{LABELS[name]} keys for Avyakta. They are saved in {path} (readable only by you) and never shown.")
    if name == "DHAN":
        out("Note: Dhan's market data (quotes, candles, live feed) needs its paid Data API (Rs 499 + tax a month); on the "
            "free plan the test stops at Entitlement and Dhan stays off. Angel One's free SmartAPI includes market data.")
    for key, label, hidden, required, pattern, hint in FIELDS[name]:
        saved = bool(have.get(key))
        note = " [saved: Enter keeps it]" if saved else ("" if required else " [Enter to skip]")
        prompt = f"{label}{note}{' (typing is hidden)' if hidden else ''}: "
        for _ in range(TRIES):
            value = clean(key, (secret if hidden else ask)(prompt))
            if not value:
                if saved or not required:
                    break
                out(f"  Needed: {hint}.")
            elif re.fullmatch(pattern, value) and not too_short_lived(key, value):
                got[key] = value
                break
            elif re.fullmatch(pattern, value):
                out("  That is Upstox's DAILY access token (it expires at 03:30 the next morning). Use the Analytics Token: "
                    "account.upstox.com/developer/apps -> Analytics tab -> Generate Token (valid 1 year).")
            else:
                out(f"  That does not look right. Expected: {hint}.")
        else:
            raise SystemExit(f"Nothing saved: {label} was not accepted after {TRIES} tries.")
    for pair in [TOGETHER[name]] if name in TOGETHER else []:
        final = {k: got.get(k) or have.get(k) for k in pair}
        if sum(bool(v) for v in final.values()) == 1:
            dropped = [k for k in pair if k in got]
            for k in dropped:
                got.pop(k)
            out("  " + " and ".join(pair) + " work only together" + (f": {', '.join(dropped)} not saved." if dropped else
                                                                       "; add the missing one later."))
    if not got:
        out("No change: the saved keys are kept.")
        return []
    write_env(got, path)
    environ.update(got)                                    # this process tests the new keys right away
    out("Saved to .env: " + ", ".join(got) + " (values not shown).")
    return list(got)


def test(name: str, stream: bool = False, out: Callable[[str], None] = print, run=None) -> bool:
    """The provider's read-only smoke test (System -> Data providers -> TEST): the result is stored for that page."""
    if run is None:
        from .smoke import run
    out(f"Read-only test of {LABELS[name.upper()]} (10-30 s)...")
    result = run(name.upper(), stream=stream)
    for c in result["checks"]:
        out(f"{c['status'].upper():5} {c['name']}: {c['detail']}")
    out("SMOKE TEST " + ("PASSED" if result["ok"] else "FAILED") + " for " + name.upper())
    return bool(result["ok"])


def activate(names: List[str], out: Callable[[str], None] = print, change=None, results=None, sessions=None) -> bool:
    """Multi-provider mode with every route of the given providers active. Refuses (and changes nothing) while any of
    them has no passed read-only test."""
    from . import mdconfig
    change = change or mdconfig.change
    if results is None:
        from .smoke import results as smoke_results
        results = smoke_results()
    if sessions is None:
        from .mdpanel import shadow_sessions
        sessions = shadow_sessions()
    names = list(dict.fromkeys(n.upper() for n in names))
    untested = [n for n in names if not (results.get(n) or {}).get("ok")]
    if untested:
        for n in untested:
            failed = {c.get("name") for c in (results.get(n) or {}).get("checks") or [] if c.get("status") == "fail"}
            if "Entitlement" in failed:
                out(f"{LABELS[n]}: this account has no market-data subscription. "
                    + ("Dhan's free plan covers the Trading APIs only; quotes, candles and the live feed need the Data API "
                       "(Rs 499 + tax a month). Activate Angel One alone: its free SmartAPI includes market data."
                       if n == "DHAN" else "Check the SmartAPI app's permissions."))
        out("Nothing switched. First pass the read-only test: " +
            "; ".join(f"venv/bin/python -m india_terminal marketdata --keys {n}" for n in untested))
        return False
    change({"mode": "multi"}, ACTOR, results, sessions)
    for n in names:
        for route in mdconfig.supported(n):
            change({"provider": n, "route": route, "state": "active"}, ACTOR, results, sessions)
    for n in names:
        out(f"Active: {LABELS[n]} for {', '.join(mdconfig.supported(n))}"
            + ("" if n in mdconfig.STREAMING else " (no live feed: Angel One streams prices)") + ".")
    bulk = [LABELS[p] for p in mdconfig.PREFERRED["history"]]
    out("  candles and scanner sweeps: the active providers in the order " + " -> ".join(bulk) + ", then FYERS "
        "(saves FYERS's limit)")
    out("  prices for stops and entries: the live feed first (market hours), then FYERS, then the active providers")
    out("  order books for paper fills: FYERS, then the active providers if FYERS fails")
    for n in names:
        if (results.get(n) or {}).get("candles") == "throttled":
            out(f"  note: {LABELS[n]} refused candle data in its test (its rate limiter, a known issue on its side), so "
                f"candle history comes from FYERS for now and moves to {LABELS[n]} by itself once it serves candles")
    out("The data worker connects within 30 s in market hours; the paper fleet uses the new sources from its next "
        "START ALL (STOP FLEET first if it is running).")
    return True


def single(out: Callable[[str], None] = print, change=None) -> None:
    from . import mdconfig
    (change or mdconfig.change)({"mode": "single"}, ACTOR, {}, {})
    out("Single provider: everything from FYERS again. The Angel One / Upstox route choices are kept for later.")


def status(out: Callable[[str], None] = print, path: Path = ENV, settings=None, results=None, sessions=None) -> None:
    from . import mdconfig
    s = settings or mdconfig.settings()
    if results is None:
        from .smoke import results as smoke_results
        results = smoke_results()
    if sessions is None:
        from .mdpanel import shadow_sessions
        sessions = shadow_sessions()
    have = read_env(path)
    multi = s.get("mode") == "multi"
    out("Mode: " + mdconfig.describe(s) + ("" if multi else " (the routes below apply once the mode is multi)"))
    for n in mdconfig.PROVIDERS:
        if mdconfig.dormant(n, s, results):
            continue
        need = [f[0] for f in FIELDS[n] if f[3]]
        keys = "in .env" if all(have.get(k) for k in need) else "missing " + ", ".join(k for k in need if not have.get(k))
        sm = results.get(n) or {}
        tested = (("PASSED" if sm.get("ok") else "FAILED") + " " +
                  datetime.fromtimestamp(sm["at"], IST).strftime("%d %b %H:%M IST")) if sm.get("at") else "not run"
        routes = ", ".join(f"{r} {((s.get('providers') or {}).get(n) or {}).get(r, 'off')}" for r in mdconfig.supported(n))
        out(f"{LABELS[n]}: keys {keys} · test {tested} · {routes} · sessions compared with FYERS {sessions.get(n, 0)}")
