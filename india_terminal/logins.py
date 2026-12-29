"""Broker logins that end every morning and are renewed by hand: does ZILLERS need one of them now?

FYERS and Zerodha Kite end every login at about 06:00 IST. The other brokers renew theirs without you or need none.
The Telegram bot asks on trading days. The answer comes from this computer alone: the end of the FYERS token in .env,
what the Kite CLI says about its own session without going online, and the end of the Kite MCP session as it was at the sign-in.
"""
from . import service
from .broker import Fyers
from .providers import backup_choice, choice
from .providers.base import SignedOut
from .providers.kite import Kite
from .providers.kite_mcp import COMMAND, KiteMcp

EVERY = 300                 # seconds between two checks
SPARE = 1800                # a login that ends within half an hour counts as ended
TEXTS = {"FYERS": "🔑 <b>FYERS login needed</b>: today's data token has expired. On the laptop run the morning script "
                  "(scripts\\zillers_india_morning.ps1) or python scripts/connect_fyers.py. The fleet picks up the new token "
                  "automatically.",
         "KITE": "🔑 <b>Kite login needed</b>: Zerodha ends every session at about 06:00, so sign in again. On the laptop "
                 "run <code>kite auth login</code> in a terminal. If ZILLERS is already running on Kite, it uses the new session by itself.",
         "KITE_MCP": "🔑 <b>Kite MCP login needed</b>: its session has ended. On the laptop run this in ZILLERS' folder, then sign in on Kite's page: "
                     f"<code>{COMMAND}</code>"}


def in_use():
    """The chosen provider and its backup. AUTO stands for the first one that is set up."""
    first = choice()
    if first == "AUTO":
        active = service.read("provider_status.json", {}).get("active")
        first = active if active in ("DHAN", "ANGEL", "UPSTOX") else "KITE" if Fyers.token_expiry() is None else "FYERS"
    return {first, backup_choice()}


def ended(name, now):
    if name == "FYERS":
        ends = Fyers.token_expiry()
        return ends is not None and ends <= now + SPARE
    try:
        (KiteMcp if name == "KITE_MCP" else Kite)()
    except SignedOut:
        return True
    except Exception:       # the CLI is missing or didn't answer: that proves nothing, and must not hold up the bot's alerts
        pass
    return False


class Reminder:
    """What to renew, as a message, or None. Between two checks the last answer counts."""

    def __init__(self):
        self.due, self.text = 0., None

    def __call__(self, now):
        if now >= self.due:
            used = in_use()
            self.text = "\n\n".join(text for name, text in TEXTS.items() if name in used and ended(name, now)) or None
            self.due = now + EVERY
        return self.text
