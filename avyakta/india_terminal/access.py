"""Viewer access for the public link: personal invite links created by the administrator.

An invite link (https://<public host>/invite/<token>) opens a read-only viewer session in the browser that
uses it, on at most `devices` browsers. Revoking the invite ends every session it created. Only SHA-256
hashes of invite and session tokens are stored (both are 256-bit random values), so the database never
holds a usable link.

Administrator sign-ins are kept here too (owner, 8 Dec 2026: stay signed in through the market day).
They used to live in the web server's memory for one hour, so every server restart and every hour
signed the owner out. Now only the SHA-256 hash of the session token is stored, with a wall-clock expiry: one hour
from sign-in, or -- on an NSE session day -- until 30 minutes after that day's close if that is later.
"""
import hashlib
import secrets
import sqlite3
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta

from .market import IST, RUNTIME, session as market_session

LOCK = threading.Lock()
SEEN_EVERY = 60          # write last_seen at most once a minute per session
ADMIN_SECONDS = 3600     # an administrator sign-in lasts at least this long
ADMIN_AFTER_CLOSE = 30   # minutes after an NSE session's close that a sign-in made that day still lasts


def admin_expiry(now=None):
    """Epoch seconds when an administrator sign-in made at `now` ends: an hour later, or -- on an NSE session day,
    signed in before the close + 30 minutes -- at the close + 30 minutes (16:00 IST on a regular day)."""
    now = (now or datetime.now(IST)).astimezone(IST)
    hour = now.timestamp() + ADMIN_SECONDS
    try:
        info = market_session(now, cas=False)      # the market's own close (15:30), not a stock group's earlier one
    except Exception:
        return hour
    if not info.get("open") or not info.get("close"):
        return hour
    hh, mm = map(int, info["close"].split(":"))
    end = now.replace(hour=hh, minute=mm, second=0, microsecond=0) + timedelta(minutes=ADMIN_AFTER_CLOSE)
    return max(hour, end.timestamp())


def _hash(token):
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class Access:
    def __init__(self, path=None):
        self.path = path or RUNTIME / "access.db"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.tx() as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS invites(id INTEGER PRIMARY KEY, name TEXT NOT NULL, token_hash TEXT UNIQUE NOT NULL,
                created REAL NOT NULL, expires REAL NOT NULL, devices INTEGER NOT NULL, revoked REAL);
            CREATE TABLE IF NOT EXISTS viewers(session_hash TEXT PRIMARY KEY, invite_id INTEGER NOT NULL REFERENCES invites(id),
                created REAL NOT NULL, last_seen REAL NOT NULL, agent TEXT);
            CREATE TABLE IF NOT EXISTS admins(session_hash TEXT PRIMARY KEY, created REAL NOT NULL, expires REAL NOT NULL);
            """)

    @contextmanager
    def tx(self):
        with LOCK:
            db = sqlite3.connect(self.path, timeout=10)
            db.row_factory = sqlite3.Row
            try:
                with db:
                    yield db
            finally:
                db.close()

    def admin_start(self, now=None):
        """A new administrator session token and its expiry (epoch seconds). Expired sign-ins are cleared."""
        now = now or datetime.now(IST)
        ts, expires = now.timestamp(), admin_expiry(now)
        token = secrets.token_urlsafe(32)
        with self.tx() as db:
            db.execute("DELETE FROM admins WHERE expires<=?", (ts,))
            db.execute("INSERT INTO admins(session_hash,created,expires) VALUES(?,?,?)", (_hash(token), ts, expires))
        return token, expires

    def admin(self, session, now=None):
        """True while this administrator session is signed in."""
        if not session:
            return False
        now = time.time() if now is None else now
        with self.tx() as db:
            row = db.execute("SELECT 1 FROM admins WHERE session_hash=? AND expires>?", (_hash(session), now)).fetchone()
        return row is not None

    def admin_end(self, session):
        if session:
            with self.tx() as db:
                db.execute("DELETE FROM admins WHERE session_hash=?", (_hash(session),))

    def create(self, name, days=30, devices=2, now=None):
        """A new invite. The token is returned once and never stored."""
        name = " ".join(str(name or "").split())[:40]
        if not name:
            raise ValueError("Give the invite a name (who it is for)")
        days, devices = int(days), int(devices)
        if not (1 <= days <= 365 and 1 <= devices <= 5):
            raise ValueError("Invite length 1-365 days, 1-5 devices")
        now = now or time.time()
        token = secrets.token_urlsafe(32)
        with self.tx() as db:
            cur = db.execute("INSERT INTO invites(name,token_hash,created,expires,devices) VALUES(?,?,?,?,?)",
                             (name, _hash(token), now, now + days * 86400, devices))
        return {"id": cur.lastrowid, "token": token, "name": name, "expires": now + days * 86400}

    def redeem(self, token, agent="", now=None):
        """Open a viewer session from an invite token. Returns (session token, max-age seconds)."""
        now = now or time.time()
        if not isinstance(token, str) or not 20 <= len(token) <= 100:
            raise ValueError("This invite link is not valid")
        with self.tx() as db:
            inv = db.execute("SELECT * FROM invites WHERE token_hash=?", (_hash(token),)).fetchone()
            if not inv or inv["revoked"] or inv["expires"] <= now:
                raise ValueError("This invite link is not valid, has expired or was revoked")
            used = db.execute("SELECT COUNT(*) FROM viewers WHERE invite_id=?", (inv["id"],)).fetchone()[0]
            if used >= inv["devices"]:
                raise ValueError("This invite link has already been used on its maximum number of devices")
            session = secrets.token_urlsafe(32)
            db.execute("INSERT INTO viewers VALUES(?,?,?,?,?)", (_hash(session), inv["id"], now, now, str(agent)[:160]))
        return session, int(inv["expires"] - now)

    def peek(self, token, now=None):
        """An invite's name and state without opening a session (link previews must not use a device).
        status: ACTIVE, FULL (all its devices in use), EXPIRED or REVOKED; None for an unknown link."""
        if not isinstance(token, str) or not 20 <= len(token) <= 100:
            return None
        now = now or time.time()
        with self.tx() as db:
            inv = db.execute("SELECT id,name,expires,devices,revoked FROM invites WHERE token_hash=?", (_hash(token),)).fetchone()
            if not inv:
                return None
            used = db.execute("SELECT COUNT(*) FROM viewers WHERE invite_id=?", (inv["id"],)).fetchone()[0]
        status = ("REVOKED" if inv["revoked"] else "EXPIRED" if inv["expires"] <= now
                  else "FULL" if used >= inv["devices"] else "ACTIVE")
        return {"name": inv["name"], "status": status, "full": status == "FULL", "devices": inv["devices"],
                "expires": inv["expires"]}

    def reset(self, invite_id):
        """Sign out every device on an invite so the same link can be used again (devices count from zero)."""
        with self.tx() as db:
            if not db.execute("SELECT 1 FROM invites WHERE id=? AND revoked IS NULL", (int(invite_id),)).fetchone():
                raise ValueError("Unknown or revoked invite")
            db.execute("DELETE FROM viewers WHERE invite_id=?", (int(invite_id),))

    def viewer(self, session, now=None):
        """The invite name behind a live viewer session, or None."""
        if not isinstance(session, str) or not 20 <= len(session) <= 100:
            return None
        now = now or time.time()
        with self.tx() as db:
            row = db.execute("SELECT v.session_hash, v.last_seen, i.name FROM viewers v JOIN invites i ON i.id=v.invite_id "
                             "WHERE v.session_hash=? AND i.revoked IS NULL AND i.expires>?", (_hash(session), now)).fetchone()
            if row and now - row["last_seen"] >= SEEN_EVERY:
                db.execute("UPDATE viewers SET last_seen=? WHERE session_hash=?", (now, row["session_hash"]))
        return row["name"] if row else None

    def end(self, session):
        if isinstance(session, str):
            with self.tx() as db:
                db.execute("DELETE FROM viewers WHERE session_hash=?", (_hash(session),))

    def revoke(self, invite_id, now=None):
        with self.tx() as db:
            cur = db.execute("UPDATE invites SET revoked=? WHERE id=? AND revoked IS NULL", (now or time.time(), int(invite_id)))
            db.execute("DELETE FROM viewers WHERE invite_id=?", (int(invite_id),))
        if not cur.rowcount:
            raise ValueError("Unknown or already revoked invite")

    def invites(self, now=None):
        now = now or time.time()
        with self.tx() as db:
            rows = db.execute("SELECT i.id, i.name, i.created, i.expires, i.devices, i.revoked, COUNT(v.session_hash) used, "
                              "MAX(v.last_seen) last_seen FROM invites i LEFT JOIN viewers v ON v.invite_id=i.id "
                              "GROUP BY i.id ORDER BY i.id DESC LIMIT 200").fetchall()
        out = []
        for r in rows:
            status = "REVOKED" if r["revoked"] else "EXPIRED" if r["expires"] <= now else "ACTIVE"
            out.append({**{k: r[k] for k in ("id", "name", "created", "expires", "devices", "used", "last_seen")}, "status": status})
        return out
