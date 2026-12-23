"""Viewing links, sign-ins that last the day, and keeping the computer awake. Run: python -m unittest india_terminal.test_access"""
import io
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import redirect_stdout
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import __main__ as terminal, keep_awake, service
from .access import HOUR, Access, lasts_until
from .ledger import Ledger
from .market import CONFIG, IST
from .passwords import hash_password


def at(text):
    return datetime.fromisoformat(text).replace(tzinfo=IST)


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.store = Access(self.home/"access.db")


class Links(Case):
    def test_a_link_opens_as_many_browsers_as_agreed(self):
        token = self.store.invite("Asha", days=2, browsers=2, now=1000)
        with ThreadPoolExecutor(8) as pool:                                                # all at once
            got = [x for x in pool.map(lambda _: self.store.accept(token, now=1000), range(8)) if x]
        self.assertEqual(len(got), 2)
        self.assertEqual({left for _, left in got}, {2*86400})
        self.assertEqual([self.store.viewer(t, now=1001) for t, _ in got], ["Asha", "Asha"])
        self.assertIsNone(self.store.viewer(token, now=1001))                              # the link itself opens nothing
        self.assertIsNone(self.store.viewer("", now=1001))

    def test_it_ends(self):
        token = self.store.invite("Asha", days=1, now=1000)
        session, _ = self.store.accept(token, now=1000)
        self.assertEqual(self.store.viewer(session, now=1000+86399), "Asha")
        self.assertIsNone(self.store.viewer(session, now=1000+86400))
        self.assertIsNone(self.store.accept(token, now=1000+86400))
        self.assertEqual(self.store.links(now=1000+86400), [])

    def test_removing_signs_out(self):
        keep, gone = (self.store.accept(self.store.invite(n))[0] for n in ("Asha", "Bo"))
        self.store.remove(next(x["id"] for x in self.store.links() if x["name"] == "Bo"))
        self.assertEqual((self.store.viewer(keep), self.store.viewer(gone)), ("Asha", None))
        with self.assertRaises(ValueError):
            self.store.remove(2)
        self.store.leave(keep)
        self.assertIsNone(self.store.viewer(keep))
        self.assertEqual([(x["name"], x["used"]) for x in self.store.links()], [("Asha", 0)])

    def test_bad_wishes(self):
        for wish in (("",), (None,), ("  ",), ("A", 0), ("A", 366), ("A", 5, 0), ("A", 5, 6), ("A", "x")):
            with self.assertRaises(ValueError):
                self.store.invite(*wish)
        self.assertEqual(self.store.links(), [])

    def test_the_file_holds_no_token(self):
        link = self.store.invite("Asha")
        session, _ = self.store.accept(link)
        self.store.keep("an-administrator-session", 1e12)
        raw = b"".join(p.read_bytes() for p in self.home.iterdir())
        for token in (link, session, "an-administrator-session"):
            self.assertNotIn(token.encode(), raw)


class Today(Case):
    def test_when_it_ends(self):
        def ends(now, today=True):
            return datetime.fromtimestamp(lasts_until(at(now), today), IST).strftime("%d %H:%M")
        self.assertEqual(ends("2026-12-22T10:00", False), "22 11:00")
        self.assertEqual(ends("2026-12-22T10:00"), "22 16:00")                             # trading until 15:30
        self.assertEqual(ends("2026-12-22T15:40"), "22 16:40")
        self.assertEqual(ends("2026-12-25T10:00"), "25 11:00")                             # a holiday
        self.assertEqual(ends("2026-12-26T10:00"), "26 11:00")                             # a Saturday

    def test_kept_and_forgotten(self):
        for token in "abc":
            self.store.keep(token, 1e12)
        self.assertEqual((self.store.kept("a", now=1e12-1000), self.store.kept("a", now=1e12+1), self.store.kept("x")), (1000, 0, 0))
        self.store.keep("over", 5000)
        self.assertEqual(self.store.kept("over"), 0)
        self.store.forget("b")
        self.assertEqual(self.store.kept("b"), 0)
        self.assertGreater(self.store.kept("c"), HOUR)
        self.store.forget()
        self.assertEqual(self.store.kept("c"), 0)

    def test_a_new_password_ends_them(self):
        ledger = Ledger(self.home/"l.db")
        with ledger.tx() as db:
            db.execute("INSERT INTO admins VALUES(1,?)", (hash_password("old-password-123"),))
        self.store.keep("c", 1e12)
        with patch.object(service, "RUNTIME", self.home), redirect_stdout(io.StringIO()):
            terminal.reset_admin(ledger, ask=lambda _: "RESET", secret=lambda _: "brand-new-password-456")
        self.assertEqual(self.store.kept("c"), 0)


class Awake(unittest.TestCase):
    def test_when(self):
        for now, running, want in (("2026-12-22T08:44", True, False), ("2026-12-22T08:45", True, True), ("2026-12-22T15:59", True, True),
                                   ("2026-12-22T16:00", True, False), ("2026-12-22T11:00", False, False), ("2026-12-25T11:00", True, False),
                                   ("2026-12-26T11:00", True, False)):
            self.assertIs(keep_awake.wanted(at(now), running), want, now)
        with patch.dict(CONFIG, keep_awake=False):
            self.assertIs(keep_awake.wanted(at("2026-12-22T11:00"), True), False)

    def test_asks_only_for_changes(self):
        asked = []
        with patch.dict(keep_awake.STATE, awake=False, since=None):
            for now in ("08:00", "09:00", "09:01", "15:00", "16:00", "17:00"):
                keep_awake.step(lambda on: asked.append(on) or True, at("2026-12-22T"+now), True)
            self.assertEqual(asked, [True, False])
            keep_awake.step(lambda on: False, at("2026-12-22T09:00"), True)                 # refused: not shown as awake
            self.assertFalse(keep_awake.STATE["awake"])


if __name__ == "__main__":
    unittest.main()
