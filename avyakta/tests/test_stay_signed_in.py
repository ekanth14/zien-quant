"""Owner, 8 Dec 2026: stay signed in through the market day, and keep running with the screen
off. Administrator sign-ins are stored (hashed) and last through the market
day; the web server keeps macOS from idle-sleeping 08:45-15:45 IST on session days. No network, temporary files."""
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import keep_awake                                  # noqa: E402
from india_terminal.access import Access, admin_expiry                  # noqa: E402
from india_terminal.market import IST                                   # noqa: E402

MON = datetime(2026, 12, 7, tzinfo=IST)            # a session day
SAT = datetime(2026, 12, 5, tzinfo=IST)


def at(h, m=0, day=MON):
    return day.replace(hour=h, minute=m)


class Expiry(unittest.TestCase):
    def test_a_market_day_sign_in_lasts_until_half_an_hour_after_the_close(self):
        close = at(16).timestamp()
        for h, m in ((8, 30), (9, 10), (12, 0), (14, 59)):
            self.assertEqual(admin_expiry(at(h, m)), close)

    def test_otherwise_an_hour_as_before(self):
        self.assertEqual(admin_expiry(at(15, 20)), at(16, 20).timestamp())       # whichever is later
        self.assertEqual(admin_expiry(at(15, 45)), at(16, 45).timestamp())
        self.assertEqual(admin_expiry(at(20)), at(21).timestamp())
        self.assertEqual(admin_expiry(at(11, day=SAT)), at(12, day=SAT).timestamp())


class Sessions(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.path = Path(self.dir.name) / "access.db"

    def tearDown(self):
        self.dir.cleanup()

    def test_a_sign_in_survives_a_server_restart_and_ends_after_the_session(self):
        token, expires = Access(self.path).admin_start(at(9, 5))
        again = Access(self.path)                                       # a new server process
        self.assertTrue(again.admin(token, at(14, 59).timestamp()))
        self.assertFalse(again.admin(token, at(16, 1).timestamp()))
        self.assertFalse(again.admin("not-a-token", at(10).timestamp()))
        self.assertFalse(again.admin(None, at(10).timestamp()))

    def test_only_a_hash_is_stored_and_sign_out_ends_it(self):
        a = Access(self.path)
        token, _ = a.admin_start(at(10))
        self.assertNotIn(token.encode(), self.path.read_bytes())
        a.admin_end(token)
        self.assertFalse(a.admin(token, at(10, 1).timestamp()))


class Awake(unittest.TestCase):
    def test_the_window_is_0845_to_1600_on_session_days(self):
        self.assertEqual(keep_awake.seconds_left(at(8, 44)), 0)
        self.assertEqual(keep_awake.seconds_left(at(8, 45)), int(7.25 * 3600))
        self.assertEqual(keep_awake.seconds_left(at(15, 30)), 1800)
        self.assertEqual(keep_awake.seconds_left(at(16, 0)), 0)
        self.assertEqual(keep_awake.seconds_left(at(11, day=SAT)), 0)
        self.assertEqual(keep_awake.seconds_left(datetime(2026, 12, 25, 11, tzinfo=IST)), 0)    # Christmas

    def test_the_command_blocks_idle_sleep_only_and_is_tied_to_the_server(self):
        cmd = keep_awake.command(3600, 4242)
        self.assertEqual(cmd, ["/usr/bin/caffeinate", "-i", "-t", "3600", "-w", "4242"])
        self.assertNotIn("-d", cmd)                                     # the screen may still turn off

    def test_the_supervisor_starts_once_and_releases_after_the_window(self):
        started = []

        class Proc:
            def __init__(self, cmd, **kw):
                started.append(cmd)
                self.done = None

            def poll(self):
                return self.done

            def terminate(self):
                self.done = 0
        keep_awake.STATE.update(proc=None, since=None)
        try:
            self.assertTrue(keep_awake.check(at(9), spawn=Proc))
            self.assertTrue(keep_awake.check(at(9, 1), spawn=Proc))
            self.assertEqual(len(started), 1)
            self.assertEqual(started[0][3], str(int(7 * 3600)))
            self.assertFalse(keep_awake.check(at(16, 5), spawn=Proc))
            self.assertFalse(keep_awake.check(at(20), spawn=Proc))
            self.assertEqual(len(started), 1)
        finally:
            keep_awake.STATE.update(proc=None, since=None)


class Wired(unittest.TestCase):
    def test_the_web_server_uses_the_stored_sign_in_and_the_keep_awake_supervisor(self):
        src = (Path(__file__).resolve().parent.parent / "india_terminal" / "__main__.py").read_text()
        self.assertIn("access().admin(token)", src)
        self.assertIn("access().admin_start()", src)
        self.assertIn("keep_awake.supervisor()", src)
        self.assertNotIn("SESSIONS[token]", src)


if __name__ == "__main__":
    unittest.main()
