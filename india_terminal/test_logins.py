"""Which broker login has to be renewed by hand. Run: python -m unittest india_terminal.test_logins"""
import unittest
from unittest.mock import patch

from . import logins as L
from .providers.base import ProviderError, SignedOut

NOW = 1_798_000_000.0


class Case(unittest.TestCase):
    def setUp(self):
        self.files, self.fyers_ends, self.kite, self.kite_asked = {}, NOW - 60, SignedOut("Kite's daily session has ended"), 0
        for target, name, new in ((L.service, "read", lambda n, d=None: self.files.get(n, d)), (L, "Kite", self.make_kite),
                                  (L.Fyers, "token_expiry", lambda: self.fyers_ends)):
            patcher = patch.object(target, name, new)
            patcher.start()
            self.addCleanup(patcher.stop)

    def make_kite(self):
        self.kite_asked += 1
        if self.kite:
            raise self.kite

    def needed(self, choice, backup="OFF", active=None):
        self.files = {"provider.json": {"choice": choice, "backup": backup}, "provider_status.json": {"active": active}}
        text = L.Reminder()(NOW) or ""
        return [name for name in ("FYERS", "Kite") if f"<b>{name} login needed</b>" in text]


class WhichLogin(Case):
    def test_only_the_broker_in_use_counts(self):
        self.assertEqual(self.needed("KITE"), ["Kite"])                   # the old FYERS token has ended too, and nobody needs it
        self.assertEqual(self.needed("FYERS"), ["FYERS"])
        for name in ("DHAN", "ANGEL", "UPSTOX", "YAHOO"):                 # they renew themselves or need no login
            self.assertEqual(self.needed(name), [])

    def test_a_backup_counts_too(self):
        self.assertEqual(self.needed("DHAN", backup="KITE"), ["Kite"])
        self.assertEqual(self.needed("KITE", backup="FYERS"), ["FYERS", "Kite"])

    def test_auto_takes_the_first_one_set_up(self):
        self.assertEqual(self.needed("AUTO", active="YAHOO"), ["FYERS"])  # it fell back to Yahoo because the token ended
        self.assertEqual(self.needed("AUTO", active="DHAN"), [])
        self.fyers_ends = None
        self.assertEqual(self.needed("AUTO", active="YAHOO"), ["Kite"])

    def test_a_login_that_still_works_needs_nothing(self):
        self.kite, self.fyers_ends = None, NOW + 7200
        self.assertEqual(self.needed("KITE", backup="FYERS"), [])
        self.fyers_ends = NOW + 1200                                      # it would end within half an hour
        self.assertEqual(self.needed("FYERS"), ["FYERS"])

    def test_a_check_that_fails_is_no_reminder(self):
        for problem in (ProviderError("Kite CLI is not installed"), OSError("no such file"), AttributeError("list")):
            self.kite = problem
            self.assertEqual(self.needed("KITE"), [])


class HowOften(Case):
    def test_at_most_every_five_minutes(self):
        self.files = {"provider.json": {"choice": "KITE"}}
        remind = L.Reminder()
        texts = [remind(NOW + s) for s in (0, 20, 299)]
        self.assertEqual((self.kite_asked, len(set(texts))), (1, 1))
        self.kite = None                                                  # signed in meanwhile
        self.assertIsNone(remind(NOW + 300))
        self.assertEqual(self.kite_asked, 2)


if __name__ == "__main__":
    unittest.main()
