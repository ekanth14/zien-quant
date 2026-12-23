"""Who may look, and how long a sign-in lasts.

Viewers: the administrator makes a personal link (/invite/<token>). A browser that opens it may see the paper account and can change
nothing; every command still needs the administrator. Removing the link signs those browsers out.

Administrator: a sign-in lasts an hour. With "keep me signed in today" it lasts until 30 minutes after the market closes, also across
a restart of the terminal.

Only SHA-256 hashes of the tokens are stored, so the file holds nothing that opens a session. The terminal still answers on this
computer only (127.0.0.1): a link works in the browsers of this computer.

The idea comes from pull request 6 by chethanchintu."""
import hashlib
import secrets
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta

from . import data
from .market import IST, session

HOUR = 3600
AFTER_CLOSE = 30                  # minutes


def _hash(token):
    return hashlib.sha256(str(token).encode()).hexdigest()


def lasts_until(now, today):
    """When an administrator sign-in ends (seconds)."""
    end = now.timestamp()+HOUR
    state = session(now) if today else {}
    if not state.get("open") or not state.get("close"):
        return end
    hour,minute = map(int,state["close"].split(":")[:2])
    close = now.replace(hour=hour,minute=minute,second=0,microsecond=0)+timedelta(minutes=AFTER_CLOSE)
    return max(end,close.timestamp())


class Access:
    def __init__(self, path=None):
        self.path = path or data.RUNTIME/"access.db"
        self.path.parent.mkdir(parents=True,exist_ok=True)
        with self.db() as db, db:
            db.executescript("""CREATE TABLE IF NOT EXISTS links(id INTEGER PRIMARY KEY, name TEXT NOT NULL, token TEXT UNIQUE NOT NULL,
                                    made REAL NOT NULL, ends REAL NOT NULL, browsers INTEGER NOT NULL, removed REAL);
                                CREATE TABLE IF NOT EXISTS viewing(token TEXT PRIMARY KEY, link INTEGER NOT NULL REFERENCES links(id),
                                    made REAL NOT NULL, seen REAL NOT NULL);
                                CREATE TABLE IF NOT EXISTS signed(token TEXT PRIMARY KEY, ends REAL NOT NULL);""")

    def db(self):
        return closing(sqlite3.connect(self.path,timeout=10,isolation_level="IMMEDIATE"))

    # ---- viewers
    def invite(self, name, days=30, browsers=2, now=None):
        """The new link's token. It is shown once and can't be read again."""
        name,days,browsers = " ".join(str(name or "").split())[:40],int(days),int(browsers)
        if not name:
            raise ValueError("Write down who the link is for")
        if not (1<=days<=365 and 1<=browsers<=5):
            raise ValueError("A link lasts 1 to 365 days and opens 1 to 5 browsers")
        now,token = now or time.time(),secrets.token_urlsafe(32)
        with self.db() as db, db:
            db.execute("INSERT INTO links(name,token,made,ends,browsers) VALUES(?,?,?,?,?)",(name,_hash(token),now,now+days*86400,browsers))
        return token

    def accept(self, token, now=None):
        """(A session for this browser, the seconds it lasts), or None when the link is unknown, over, removed or used up."""
        now,fresh = now or time.time(),secrets.token_urlsafe(32)
        with self.db() as db, db:
            db.execute("BEGIN IMMEDIATE")
            link = db.execute("SELECT id,ends FROM links l WHERE token=? AND removed IS NULL AND ends>? AND "
                              "(SELECT count(*) FROM viewing WHERE link=l.id)<browsers",(_hash(token),now)).fetchone()
            if not link:
                return None
            db.execute("INSERT INTO viewing VALUES(?,?,?,?)",(_hash(fresh),link[0],now,now))
        return fresh,int(link[1]-now)

    def viewer(self, token, now=None):
        """The name on the link of this session, or None."""
        if not token:
            return None
        now,key = now or time.time(),_hash(token)
        with self.db() as db, db:
            row = db.execute("SELECT l.name,v.seen FROM viewing v JOIN links l ON l.id=v.link WHERE v.token=? AND l.removed IS NULL AND l.ends>?",
                             (key,now)).fetchone()
            if row and now-row[1]>60:
                db.execute("UPDATE viewing SET seen=? WHERE token=?",(now,key))
        return row[0] if row else None

    def leave(self, token):
        with self.db() as db, db:
            db.execute("DELETE FROM viewing WHERE token=?",(_hash(token),))

    def remove(self, link, now=None):
        with self.db() as db, db:
            if not db.execute("UPDATE links SET removed=? WHERE id=? AND removed IS NULL",(now or time.time(),int(link))).rowcount:
                raise ValueError("That link is already gone")
            db.execute("DELETE FROM viewing WHERE link=?",(int(link),))

    def links(self, now=None):
        now = now or time.time()
        with self.db() as db:
            rows = db.execute("SELECT l.id,l.name,l.ends,l.browsers,count(v.token),max(v.seen) FROM links l LEFT JOIN viewing v ON v.link=l.id "
                              "WHERE l.removed IS NULL AND l.ends>? GROUP BY l.id ORDER BY l.id DESC",(now,)).fetchall()
        return [dict(zip(("id","name","ends","browsers","used","seen"),r)) for r in rows]

    # ---- the administrator, for the day
    def keep(self, token, ends):
        with self.db() as db, db:
            db.execute("DELETE FROM signed WHERE ends<=?",(time.time(),))
            db.execute("INSERT OR REPLACE INTO signed VALUES(?,?)",(_hash(token),ends))

    def kept(self, token, now=None):
        """The seconds left of a kept sign-in, or 0."""
        with self.db() as db:
            row = db.execute("SELECT ends FROM signed WHERE token=?",(_hash(token),)).fetchone()
        return max(0.0,row[0]-(now or time.time())) if row else 0.0

    def forget(self, token=None):
        """Ends one kept sign-in, or all of them (after a new password)."""
        with self.db() as db, db:
            db.execute("DELETE FROM signed" + (" WHERE token=?" if token else ""),(_hash(token),) if token else ())
