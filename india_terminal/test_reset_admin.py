"""Local administrator password reset. Run: python -m unittest india_terminal.test_reset_admin"""
import io
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path

from .__main__ import reset_admin
from .ledger import Ledger
from .passwords import hash_password, verify_password

OLD, NEW = "old-password-123", "brand-new-password-456"


class ResetAdmin(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.ledger = Ledger(Path(self.tmp.name) / "t.db")

    def admin_hash(self):
        with self.ledger.tx() as db:
            row = db.execute("SELECT hash FROM admins WHERE id=1").fetchone()
        return row[0] if row else None

    def make_admin(self):
        with self.ledger.tx() as db:
            db.execute("INSERT INTO admins VALUES(1,?)", (hash_password(OLD),))

    def reset(self, confirm="RESET", first=NEW, second=NEW):
        answers = iter([first, second])
        with redirect_stdout(io.StringIO()):
            reset_admin(self.ledger, ask=lambda _: confirm, secret=lambda _: next(answers))

    def test_new_password_replaces_old_and_is_logged(self):
        self.make_admin()
        self.reset()
        h = self.admin_hash()
        self.assertTrue(verify_password(NEW, h))
        self.assertFalse(verify_password(OLD, h))
        with self.ledger.tx() as db:
            rows = db.execute("SELECT kind,detail FROM events WHERE kind='AdminPasswordReset'").fetchall()
        self.assertEqual(len(rows), 1)
        self.assertNotIn(NEW, rows[0][1])                       # the log never holds the password
        self.assertEqual(json.loads(rows[0][1]), {"via": "local command"})

    def test_cancel_and_bad_passwords_change_nothing(self):
        self.make_admin()
        before = self.admin_hash()
        with self.assertRaisesRegex(ValueError, "Cancelled"):
            self.reset(confirm="reset please")
        with self.assertRaisesRegex(ValueError, "too short"):
            self.reset(first="short", second="short")
        with self.assertRaisesRegex(ValueError, "differ"):
            self.reset(first=NEW, second=NEW + "x")
        self.assertEqual(self.admin_hash(), before)
        self.assertTrue(verify_password(OLD, self.admin_hash()))

    def test_requires_an_existing_administrator(self):
        with self.assertRaisesRegex(ValueError, "setup"):
            self.reset()
        self.assertIsNone(self.admin_hash())


if __name__ == "__main__":
    unittest.main()
