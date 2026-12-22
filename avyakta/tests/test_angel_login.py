"""Angel One logins (4 Dec 2026): an overnight candle backfill hit brief network drops while the Mac slept, tried a
fresh Angel One login for every stock, and used the day's whole login allowance (60) on attempts that never left the
Mac. Now: a request that never reached the provider is refunded, failed logins back off (2, 5, 15 min), and all Angel
One instances in a process share one session. No network."""
import socket
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import netio, quota                             # noqa: E402
from india_terminal.providers import angel                          # noqa: E402

ENV = {k: "x-" + k for k in angel.ENV}
ENV["ANGEL_TOTP_SECRET"] = "JBSWY3DPEHPK3PXP"


class Refund(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.rt = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def used(self):
        return quota.snapshot("ANGEL", runtime=self.rt)["lanes"]["auth"]["day"]["used"]

    def call(self, exc):
        def opener(req, timeout):
            raise exc
        with self.assertRaises(netio.DataError) as got:
            netio.request("ANGEL", "POST", netio.ANGEL_API + angel.LOGIN, lane="auth", priority="auth",
                          endpoint=angel.LOGIN, body={}, runtime=self.rt, opener=opener)
        return got.exception

    def test_a_request_that_never_left_the_mac_costs_nothing(self):
        e = self.call(URLError(socket.gaierror(8, "nodename nor servname provided")))
        self.assertEqual(e.kind, "network")
        self.assertIn("no DNS", str(e))
        self.assertEqual(self.used(), 0)
        self.call(URLError(ConnectionRefusedError(61, "refused")))
        self.assertEqual(self.used(), 0)

    def test_a_timeout_keeps_its_charge(self):
        self.call(URLError(socket.timeout("timed out")))                 # may have reached the provider
        self.assertEqual(self.used(), 1)


class Logins(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        angel._SESSIONS.clear()
        angel._LOGIN_FAILS.clear()
        self.logins = 0

    def tearDown(self):
        angel._SESSIONS.clear()
        angel._LOGIN_FAILS.clear()
        self.dir.cleanup()

    def make(self):
        return angel.Angel(runtime=Path(self.dir.name), env=ENV)

    def net(self, offline):
        def request(provider, method, url, **kw):
            self.logins += 1
            if offline():
                raise netio.DataError("ANGEL", "network", "ANGEL unreachable (URLError: no DNS (offline?))")
            return {"data": {"jwtToken": "jwt-%d" % self.logins, "refreshToken": "r", "feedToken": "f"}}
        return mock.patch.object(angel.netio, "request", request)

    def test_failed_logins_back_off_instead_of_retrying_per_request(self):
        a, down = self.make(), [True]
        with self.net(lambda: down[0]):
            for _ in range(30):                                          # 30 stocks in the backfill
                with self.assertRaises(netio.DataError):
                    a._login()
            self.assertEqual(self.logins, 1)
            down[0] = False
            angel._LOGIN_FAILS[a._account()]["at"] -= angel.LOGIN_BACKOFF_S[0] + 1
            self.assertEqual(a._login(), "jwt-2")                        # network back, pause over: one login
        self.assertEqual(self.logins, 2)

    def test_the_owners_test_button_is_not_held_back(self):
        a = self.make()
        with self.net(lambda: True):
            with self.assertRaises(netio.DataError):
                a._login()
            b = self.make()
            b.login_backoff = False
            with self.assertRaises(netio.DataError) as e:
                b._login()
        self.assertEqual(self.logins, 2)
        self.assertNotIn("paused", str(e.exception))

    def test_every_instance_shares_one_session(self):
        with self.net(lambda: False):
            first = self.make()._login()
            for _ in range(5):                                           # smoke test, router, stream, ...
                self.assertEqual(self.make()._login(), first)
        self.assertEqual(self.logins, 1)

    def test_a_used_up_allowance_is_not_a_login_failure(self):
        a = self.make()
        with mock.patch.object(angel.netio, "request", side_effect=quota.QuotaExhausted("ANGEL auth: daily allowance used")):
            with self.assertRaises(quota.QuotaExhausted):
                a._login()
        self.assertNotIn(a._account(), angel._LOGIN_FAILS)


if __name__ == "__main__":
    unittest.main()
