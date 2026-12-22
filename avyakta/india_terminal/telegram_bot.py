"""Avyakta Telegram group bot (paper trading research; not investment advice).

Runs as its own process, `python -m india_terminal telegram`, and is the only process that reads the bot token
(INDIA_TELEGRAM_BOT_TOKEN in .env). The web dashboard never sees it. It uses the Telegram Bot API over HTTPS with
long polling, so it needs no extra packages and no open ports.

* Group only. It answers and posts in one Telegram group (INDIA_TELEGRAM_GROUP_ID) and ignores every other chat.
* Read commands for everyone in that group: /status /pnl /positions /top /help.
* Admin commands only for INDIA_TELEGRAM_ADMIN_IDS (Telegram user ids): /halt, /pause, /resume. These only ever make
  the paper fleet safer or idle. Releasing a halt, starting the fleet and every live control still need the
  administrator password on the terminal.
* Alerts: paper entries and exits, safety events (halt, start/stop, failed checks, a stale fleet heartbeat), a daily
  summary after the close and morning picks before the open.
Setup: `python -m india_terminal telegram --setup` (see docs/ZILLERS_INDIA_TELEGRAM.md).
"""
import html
import json
import os
import re
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from pathlib import Path

from . import service
from .env_loader import load_dotenv
from .ledger import Ledger
from .market import CONFIG, IST, ROOT, RUNTIME, session

API = "https://api.telegram.org/bot{token}/{method}"
STATE = RUNTIME / "telegram_state.json"
SEND_GAP = 3.2              # Telegram allows ~20 messages a minute in a group
SUMMARY_AT = (15, 50)       # IST, session days
PICKS_AT = (9, 0)           # IST, session days
HEARTBEAT_STALE = 300       # seconds without a fleet heartbeat while running in session
TRADE_KINDS = ("Fill", "PositionClosed")
SAFETY_KINDS = {"HALT": "🛑 HALT engaged", "RELEASE": "✅ Halt released", "START": "▶️ Paper fleet started",
                "STOP": "⏹ Paper fleet stopped", "SystemAlert": "⚠️ System alert", "EntryPaused": "⏸ Entry skipped (paused)"}


def esc(v):
    return html.escape(str(v), quote=False)


def rupees(v):
    """₹ with Indian grouping (1,23,456.78)."""
    if v is None:
        return "—"
    sign, v = ("-" if v < 0 else ""), abs(float(v))
    whole, frac = f"{v:.2f}".split(".")
    head, tail = whole[:-3], whole[-3:]
    if head:
        head = ",".join(re.findall(r"\d{1,2}(?=(?:\d{2})*$)", head))
        whole = head + "," + tail
    return f"{sign}₹{whole}.{frac}"


def pct(v, d=1):
    return "—" if v is None else f"{v * 100:+.{d}f}%"


class TelegramError(RuntimeError):
    pass


def http_api(token):
    """Telegram Bot API caller. Errors never include the token."""
    def call(method, **params):
        data = urllib.parse.urlencode({k: (json.dumps(v) if isinstance(v, (list, dict)) else v) for k, v in params.items()}).encode()
        req = urllib.request.Request(API.format(token=token, method=method), data=data,
                                     headers={"User-Agent": "Avyakta/1"})
        try:
            with urllib.request.urlopen(req, timeout=int(params.get("timeout", 0)) + 15) as r:
                body = json.loads(r.read(2_000_000))
        except urllib.error.HTTPError as exc:
            try:
                desc = json.loads(exc.read(4000)).get("description", "")
            except Exception:
                desc = ""
            raise TelegramError(f"Telegram {method} failed (HTTP {exc.code}) {desc[:120]}") from None
        except Exception as exc:
            raise TelegramError(f"Telegram {method} unreachable ({type(exc).__name__})") from None
        if not body.get("ok"):
            raise TelegramError(f"Telegram {method} refused: {str(body.get('description', ''))[:120]}")
        return body["result"]
    return call


def config(env=None):
    env = env if env is not None else os.environ
    admins = {int(x) for x in re.findall(r"-?\d+", env.get("INDIA_TELEGRAM_ADMIN_IDS", ""))}
    group = env.get("INDIA_TELEGRAM_GROUP_ID", "").strip()
    return {"token": env.get("INDIA_TELEGRAM_BOT_TOKEN", "").strip(),
            "group": int(group) if re.fullmatch(r"-?\d+", group) else None, "admins": admins}


class Bot:
    def __init__(self, api, group, admins, ledger=None, state_path=STATE, clock=lambda: datetime.now(IST), sleep=time.sleep,
                 token_expiry=None):
        self.api, self.group, self.admins = api, group, set(admins)
        if token_expiry is None:
            from .broker import Fyers
            token_expiry = Fyers.token_expiry
        self.token_expiry = token_expiry
        self.ledger = ledger or Ledger()
        self.state_path, self.clock, self.sleep = Path(state_path), clock, sleep
        self.state = self._load()
        self.last_send = 0.0

    # ------------------------------------------------------------------ state
    def _load(self):
        try:
            return json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return {}

    def _save(self):
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state))
        os.replace(tmp, self.state_path)

    # ------------------------------------------------------------------ sending
    def send(self, text):
        wait = self.last_send + SEND_GAP - time.monotonic()
        if wait > 0:
            self.sleep(wait)
        for attempt in range(3):
            try:
                self.api("sendMessage", chat_id=self.group, text=text[:4000], parse_mode="HTML",
                         disable_web_page_preview="true")
                break
            except TelegramError as exc:
                if "429" in str(exc) and attempt < 2:
                    self.sleep(10 * (attempt + 1))
                    continue
                raise
        self.last_send = time.monotonic()

    # ------------------------------------------------------------------ views
    def status_text(self):
        c = self.ledger.controls()
        now = self.clock()
        prov = service.read("provider_status.json", {})
        startup = service.read("startup.json", {})
        beat = service.read("fleet.json", {}).get("stamp")
        lines = [f"<b>Avyakta</b> · {esc(session(now)['status'])} · {now:%H:%M} IST",
                 f"Fleet: <b>{'RUNNING' if c['running'] else 'STOPPED'}</b> ({esc(c['mode'])})"
                 + (f" · <b>HALTED</b> {esc(c.get('reason') or '')}" if c["halted"] else ""),
                 f"Entries: {'paused' if service.read('entries.json', {}).get('paused') else 'allowed'}",
                 f"Data: {esc(prov.get('label') or prov.get('active') or 'not checked')}"
                 + (" (real time)" if prov.get("realtime") else " (may be delayed)"),
                 f"Checks: {esc(startup.get('verdict', 'not run'))}"]
        if beat:
            lines.append(f"Heartbeat: {datetime.fromtimestamp(beat, IST):%d %b %H:%M} IST")
        return "\n".join(lines)

    def pnl_text(self):
        r = self.ledger.report()
        today = self.clock().date().isoformat()
        day = next((e for e in r["equity"] if e["day"] == today), None)
        day_pnl = day["last"] - day["opening"] if day else 0.0
        start = r.get("start_capital") or CONFIG["risk"]["initial_nav"]
        closed_today = [t for t in r["trades"] if str(t.get("closed", ""))[:10] == today]
        win = "—" if r["win_rate"] is None else f"{r['win_rate'] * 100:.0f}%"
        bk = r.get("books") or {}
        split = "".join(f"\n{esc(bk[n]['label'])}: {rupees(bk[n]['nav'])} of {rupees(bk[n]['capital'])} "
                        f"({pct(bk[n]['nav'] / bk[n]['capital'] - 1)}) · today {rupees(bk[n]['today'])} · open {bk[n]['open']}"
                        + (" · PAUSED" if bk[n]["paused"] else "") for n in bk.get("order", [])) if bk.get("active") else ""
        return (f"<b>Paper account</b>\nNAV {rupees(r['nav'])} ({pct(r['nav'] / start - 1)} since start)\n"
                f"Today {rupees(day_pnl)} · realised {'since the books' if bk.get('active') else 'all-time'} {rupees(r['realised'])}\n"
                f"Open positions {len(r['positions'])} · trades closed today {len(closed_today)}\n"
                f"Win rate {win} · charges paid {rupees(r['charges'])}{split}")

    def positions_text(self):
        pos = self.ledger.report()["positions"]
        if not pos:
            return "No open paper positions."
        lines = ["<b>Open paper positions</b>"]
        for p in pos:
            pnl = (p["mark"] - p["entry"]) * p["qty"]
            lines.append(f"{esc(p['symbol'])} · {p['qty']} @ {rupees(p['entry'])} → {rupees(p['mark'])} "
                         f"({rupees(pnl)}) · stop {rupees(p.get('stop'))} · target {rupees(p.get('target'))} · {esc(p.get('strategy', ''))}")
        return "\n".join(lines)

    def top_text(self, n=10):
        doc = service.potential()
        rows = doc.get("rows", [])[:n]
        if not rows:
            return "The potential ranking is still computing; try again in a minute."
        regime = service.read("controls.json", {}).get("regime", {})
        vix = regime.get("vix")
        lines = [f"<b>Top {len(rows)} by Avyakta potential</b> (research ranking, not advice)"]
        if vix:
            lines.append(f"India VIX {vix:.1f} · NIFTY {regime.get('nifty') or '—'}")
        for i, r in enumerate(rows, 1):
            lines.append(f"{i}. {esc(r['symbol'])} · score {r.get('score', 0):.2f}"
                         + (f" · {r['high52'] * 100:.0f}% of 52-week high" if isinstance(r.get("high52"), (int, float)) else ""))
        return "\n".join(lines)

    HELP = ("<b>Avyakta bot</b> (paper trading research; not investment advice)\n"
            "/status – fleet, halt, data feed, checks\n/pnl – paper account\n/positions – open paper positions\n"
            "/top – top 10 by potential\nAdmin only: /halt, /pause (no new entries), /resume\n"
            "Releasing a halt or starting the fleet needs the terminal's admin password.")

    # ------------------------------------------------------------------ commands
    def handle(self, update):
        msg = update.get("message") or update.get("edited_message") or {}
        chat, user, text = msg.get("chat", {}), msg.get("from", {}), (msg.get("text") or "").strip()
        if chat.get("id") != self.group or not text.startswith("/"):
            return None                                       # other chats and plain chat messages are ignored
        cmd = text.split()[0].split("@")[0].lower()
        admin = user.get("id") in self.admins
        now = self.clock()
        name = esc(user.get("first_name") or "admin")
        try:
            if cmd in ("/start", "/help"):
                reply = self.HELP
            elif cmd == "/status":
                reply = self.status_text()
            elif cmd == "/pnl":
                reply = self.pnl_text()
            elif cmd == "/positions":
                reply = self.positions_text()
            elif cmd == "/top":
                reply = self.top_text()
            elif cmd in ("/halt", "/pause", "/resume"):
                if not admin:
                    reply = "Only the administrator can do that."
                elif cmd == "/halt":
                    self.ledger.control("halt", now)
                    reply = f"🛑 Halt engaged by {name}. Release it on the terminal with the admin password."
                else:
                    paused = cmd == "/pause"
                    # Keeps the LIVE page's other switches (bot shorts, leverage, stop guard): this used to replace the
                    # whole file, which reset them to their defaults (17 Dec 2026).
                    service.write("entries.json", {**(service.read("entries.json", {}) or {}), "paused": paused,
                                                   "at": time.time(), "by": "telegram"})
                    reply = f"{'⏸ New entries paused' if paused else '▶️ New entries allowed'} by {name}. Open positions keep their exits."
            else:
                return None
        except Exception as exc:                                # a bad command never stops the bot
            reply = f"Could not do that: {esc(str(exc)[:150]) if isinstance(exc, ValueError) else type(exc).__name__}"
        self.send(reply)
        return cmd

    # ------------------------------------------------------------------ alerts
    def _events_since(self, last):
        with self.ledger.tx() as db:
            return [dict(r) for r in db.execute("SELECT id,stamp,kind,symbol,detail FROM events WHERE id>? ORDER BY id LIMIT 200", (last,))]

    def alerts(self):
        """Post new trade and safety events. The first run only sets the cursor (no history replay)."""
        if "event_id" not in self.state:
            with self.ledger.tx() as db:
                self.state["event_id"] = db.execute("SELECT coalesce(max(id),0) FROM events").fetchone()[0]
            self._save()
            return 0
        sent = 0
        paused_today = self.state.get("paused_note")
        for e in self._events_since(self.state["event_id"]):
            detail = json.loads(e["detail"] or "{}")
            text = None
            if e["kind"] == "Fill" and detail.get("side") == "BUY":
                # Open position, or (if it already closed between two polls) the closed trade it became.
                pos = next((p for p in self.ledger.report()["positions"] if p["symbol"] == e["symbol"]), None) \
                    or self._closed_trade(e["symbol"]) or {}
                text = (f"🟢 <b>BUY {esc(e['symbol'])}</b> (paper) · {detail.get('qty')} @ {rupees(detail.get('price'))}\n"
                        f"Stop {rupees(pos.get('stop'))} · target {rupees(pos.get('target'))} · {esc(pos.get('strategy', ''))} · {esc(detail.get('product'))}")
            elif e["kind"] == "PositionClosed":
                trade = self._closed_trade(e["symbol"])
                if trade:
                    net = trade["net"]
                    text = (f"{'✅' if net > 0 else '🔻'} <b>SELL {esc(e['symbol'])}</b> (paper) · {trade['qty']} @ {rupees(trade['exit'])}\n"
                            f"Net {rupees(net)} ({pct(net / max(1, trade['entry'] * trade['qty']), 2)}) after charges · {esc(detail.get('reason', ''))}")
            elif e["kind"] in SAFETY_KINDS:
                if e["kind"] == "EntryPaused":
                    day = str(e["stamp"])[:10]
                    if paused_today == day:
                        continue                                # one note per day, not one per signal
                    paused_today = self.state["paused_note"] = day
                reason = detail.get("reason")
                if e["kind"] == "HALT":
                    reason = reason or self.ledger.controls().get("reason")
                text = SAFETY_KINDS[e["kind"]] + (f" · {esc(e['symbol'])}" if e["symbol"] else "") + (f"\n{esc(reason)}" if reason else "")
            if text:
                self.send(text)
                sent += 1
            self.state["event_id"] = e["id"]
            self._save()
        return sent

    def live_alerts(self, path=None):
        """REAL-money events from the FYERS mirror (live_trading.py): fills, exits, rejections and every disarm.
        The first run only sets the cursor (no history replay)."""
        import sqlite3
        path = Path(path or RUNTIME / "india" / "live.db")
        if not path.exists():
            return 0
        with sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10) as db:
            if "live_event_id" not in self.state:
                self.state["live_event_id"] = db.execute("SELECT coalesce(max(id),0) FROM live_events").fetchone()[0]
                self._save()
                return 0
            rows = db.execute("SELECT id,kind,symbol,detail FROM live_events WHERE id>? ORDER BY id LIMIT 100",
                              (self.state["live_event_id"],)).fetchall()
        sent = 0
        for eid, kind, symbol, raw in rows:
            d = json.loads(raw or "{}")
            sym = esc(symbol or "")
            text = {
                "ARMED": lambda: f"💰 <b>REAL trading ARMED</b> · {rupees(d.get('capital'))} · stop after a {rupees(d.get('daily_loss'))} loss",
                "DISARMED": lambda: f"🔒 <b>REAL trading disarmed</b>\n{esc(d.get('reason', ''))}" + (" · closing every real position" if d.get("flatten") else ""),
                "ENTRY_FILLED": lambda: f"🟢 <b>REAL entry filled · {sym}</b> · {d.get('qty')} @ {rupees(d.get('price'))} (FYERS)",
                "CLOSED": lambda: f"{'✅' if (d.get('gross') or 0) >= 0 else '🔻'} <b>REAL position closed · {sym}</b> @ {rupees(d.get('price'))} · "
                                  f"gross {rupees(d.get('gross'))} before charges · {esc(d.get('reason', ''))}",
                "ENTRY_REJECTED": lambda: f"⚠️ <b>REAL order rejected · {sym}</b>\n{esc(d.get('error', ''))}",
                "STOP_REJECTED": lambda: f"⚠️ <b>REAL stop-loss rejected · {sym}</b> · closing it now\n{esc(d.get('error', ''))}",
                "EXIT_REJECTED": lambda: f"🚨 <b>REAL exit rejected · {sym}</b>\n{esc(d.get('error', ''))}",
                "STUCK": lambda: f"🚨 <b>Could not close REAL {sym}</b>: close it yourself in the FYERS app now",
                "FLATTENED": lambda: "✅ All REAL positions are closed",
                "LOGIN_NEEDED": lambda: "🔑 FYERS login needed: real orders wait until you run  zillers.sh login",
            }.get(kind)
            if text:
                self.send(text())
                sent += 1
            self.state["live_event_id"] = eid
            self._save()
        return sent

    def _closed_trade(self, symbol):
        with self.ledger.tx() as db:
            row = db.execute("SELECT data FROM closed WHERE json_extract(data,'$.symbol')=? ORDER BY id DESC LIMIT 1", (symbol,)).fetchone()
        return json.loads(row[0]) if row else None

    def health(self):
        """Failed startup checks and a silent fleet during the session."""
        sent = 0
        startup = service.read("startup.json", {})
        verdict = startup.get("verdict")
        if verdict and not startup.get("running") and verdict != self.state.get("verdict"):
            if verdict.startswith("NOT on board"):
                self.send(f"⚠️ <b>System checks</b>: {esc(verdict)}")
                sent += 1
            self.state["verdict"] = verdict
            self._save()
        # FYERS token: one reminder per trading day once it has expired (renewal is a browser login on the laptop).
        now = self.clock()
        day = now.date().isoformat()
        if session(now.replace(hour=11, minute=0))["status"] == "Open" and 7 <= now.hour < 16 \
                and self.state.get("token_note") != day:
            exp = self.token_expiry()
            if exp is not None and exp <= now.timestamp() + 1800:
                self.send("🔑 <b>FYERS login needed</b>: today's data token has expired. On the laptop run the morning "
                          "script (scripts\\zillers_india_morning.ps1) or python scripts/connect_fyers.py. The fleet "
                          "picks up the new token automatically.")
                self.state["token_note"] = day
                self._save()
                sent += 1
        c = self.ledger.controls()
        beat = service.read("fleet.json", {}).get("stamp") or 0
        stale = c["running"] and session(self.clock())["status"] == "Open" and time.time() - beat > HEARTBEAT_STALE
        if stale and not self.state.get("stale"):
            self.send("⚠️ <b>Fleet heartbeat lost</b> for over 5 minutes during the session. Check the terminal.")
            sent += 1
        if stale != bool(self.state.get("stale")):
            self.state["stale"] = stale
            self._save()
        return sent

    def scheduled(self):
        """Morning picks (09:00 IST) and the daily summary (15:50 IST) on NSE session days."""
        now = self.clock()
        day = now.date().isoformat()
        trading_day = session(now.replace(hour=11, minute=0))["status"] == "Open"
        if not trading_day:
            return 0
        sent = 0
        if (now.hour, now.minute) >= PICKS_AT and now.hour < 15 and self.state.get("picks_day") != day:
            self.send("🌅 <b>Morning picks</b>\n" + self.top_text(5) + "\nPaper research only.")
            self.state["picks_day"] = day
            self._save()
            sent += 1
        if (now.hour, now.minute) >= SUMMARY_AT and self.state.get("summary_day") != day:
            r = self.ledger.report()
            today = [t for t in r["trades"] if str(t.get("closed", ""))[:10] == day]
            best = max(today, key=lambda t: t["net"], default=None)
            worst = min(today, key=lambda t: t["net"], default=None)
            self.send("📊 <b>Daily summary</b>\n" + self.pnl_text()
                      + (f"\nBest: {esc(best['symbol'])} {rupees(best['net'])} · worst: {esc(worst['symbol'])} {rupees(worst['net'])}" if best else "\nNo trades closed today.")
                      + "\n" + self.positions_text())
            self.state["summary_day"] = day
            self._save()
            sent += 1
        return sent

    # ------------------------------------------------------------------ loop
    def poll(self, timeout=20):
        updates = self.api("getUpdates", offset=self.state.get("offset", 0), timeout=timeout,
                           allowed_updates=["message", "edited_message"])
        for u in updates:
            self.state["offset"] = u["update_id"] + 1
            self._save()
            self.handle(u)
        return len(updates)

    ONLINE = "🤖 Avyakta bot online. /help for commands. Paper trades, plus REAL FYERS trades when armed on the Live page."

    def run_forever(self):
        # The greeting is best effort: with no internet at start-up (a Mac waking before Wi-Fi) the bot used to die
        # here with TelegramError and stayed down until the next restart. Now it keeps polling and greets once online.
        greeted = False
        while True:
            try:
                if not greeted:
                    self.send(self.ONLINE)
                    greeted = True
                self.poll()
                self.alerts()
                self.live_alerts()
                self.health()
                self.scheduled()
            except TelegramError as exc:
                print(exc, flush=True)
                self.sleep(15)
            except Exception as exc:                        # keep running; log the type only
                print("bot loop:", type(exc).__name__, str(exc)[:200], flush=True)
                self.sleep(10)


def _write_env(updates, path=ROOT / ".env"):
    """Set KEY=value lines in .env (replacing existing ones), leaving everything else untouched."""
    lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
    out, done = [], set()
    for line in lines:
        key = line.split("=", 1)[0].strip()
        if key in updates:
            out.append(f"{key}={updates[key]}")
            done.add(key)
        else:
            out.append(line)
    out += [f"{k}={v}" for k, v in updates.items() if k not in done]
    path.write_text("\n".join(out) + "\n", encoding="utf-8")


def setup(api, wait=300):
    """Find the group and the administrator: send /setup in the group (you, from your own account)."""
    me = api("getMe")
    print(f"Bot @{me['username']} is reachable. In Telegram: add it to your group, then send  /setup  in that group.")
    print(f"Waiting up to {wait // 60} minutes…", flush=True)
    offset, deadline = 0, time.time() + wait
    while time.time() < deadline:
        for u in api("getUpdates", offset=offset, timeout=20, allowed_updates=["message", "my_chat_member"]):
            offset = u["update_id"] + 1
            if "my_chat_member" in u:                     # the bot was added to / removed from a chat
                m = u["my_chat_member"]
                print(f"  bot is now '{m['new_chat_member']['status']}' in {m['chat'].get('type')} '{m['chat'].get('title', '')}'", flush=True)
                continue
            msg = u.get("message") or {}
            chat, user = msg.get("chat", {}), msg.get("from", {})
            command = (msg.get("text") or "").split("@")[0].strip().lower()
            print(f"  saw a message in {chat.get('type')} '{chat.get('title', 'private chat')}': {command[:20]!r}", flush=True)
            if command == "/setup" and chat.get("type") == "private":
                api("sendMessage", chat_id=chat["id"], text="Send /setup inside the group (not here), after adding me to it.")
                continue
            if command == "/setup" and chat.get("type") in ("group", "supergroup"):
                api("getUpdates", offset=offset, timeout=0)       # acknowledge, so the bot never replays it
                _write_env({"INDIA_TELEGRAM_GROUP_ID": chat["id"], "INDIA_TELEGRAM_ADMIN_IDS": user["id"]})
                api("sendMessage", chat_id=chat["id"], parse_mode="HTML",
                    text=f"✅ Avyakta bot linked to <b>{esc(chat.get('title', 'this group'))}</b>. "
                         f"Admin: {esc(user.get('first_name', ''))}. Everyone here gets alerts and read commands; "
                         f"only the admin can /halt or /pause. /help for commands.")
                print(f"Linked group '{chat.get('title')}' and admin {user.get('first_name')}. Saved to .env.")
                return {"group": chat["id"], "admin": user["id"]}
    raise SystemExit("No /setup message arrived in a group. Add the bot to the group and try again.")


def main(argv):
    load_dotenv(ROOT / ".env")
    cfg = config()
    if not cfg["token"]:
        raise SystemExit("Put INDIA_TELEGRAM_BOT_TOKEN=... (from @BotFather) in .env first.")
    api = http_api(cfg["token"])
    if "--setup" in argv:
        setup(api)
        return
    if cfg["group"] is None or not cfg["admins"]:
        raise SystemExit("Run  python -m india_terminal telegram --setup  first (links the group and the admin).")
    if "--test" in argv:
        Bot(api, cfg["group"], cfg["admins"]).send("✅ Test message from Avyakta. /help for commands.")
        print("Test message sent.")
        return
    Bot(api, cfg["group"], cfg["admins"]).run_forever()
