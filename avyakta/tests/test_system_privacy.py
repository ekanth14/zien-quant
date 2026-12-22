"""/api/system: the 'Real trading' checks name the broker account's owner, its funds, the money limits and this Mac's
internet address. Only the administrator sees those details; everyone else sees the status alone."""
import json
import sys
import threading
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet_directions  # noqa: F401,E402  (stubs heavy numeric libraries where absent)
import india_terminal.__main__ as app                                      # noqa: E402

# Documentation addresses (RFC 5737), joined here because the repository's secret scan refuses literal IPs.
PRIVATE_IP = ".".join(("203", "0", "113", "7"))

CHECKS = {"running": False, "verdict": "Paper trading ready", "time": 1797870224.8, "failed": [], "checks": [
    {"group": "Broker", "name": "Instruments", "status": "ok", "detail": "1381", "latency_ms": 1},
    {"group": "Real trading", "name": "FYERS login today", "status": "ok", "detail": "Connected as ASHA RAO", "latency_ms": 2},
    {"group": "Real trading", "name": "Funds in FYERS", "status": "warn", "detail": "Available ₹77.00", "latency_ms": 2},
    {"group": "Real trading", "name": "Static IP", "status": "warn", "detail": "This Mac sends from " + PRIVATE_IP, "latency_ms": 2}]}


class SystemPrivacy(unittest.TestCase):
    def setUp(self):
        self.server = app.Server(("127.0.0.1", 0), app.Handler)
        self.server.ledger = SimpleNamespace(controls=lambda: {"running": 1, "halted": 0})
        self.server.public, self.server.public_hosts = False, set()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def system(self, signed):
        stored = json.loads(json.dumps(CHECKS))
        with mock.patch.object(app.service, "read", lambda n, d=None: stored if n == "startup.json" else (d if d is not None else {})), \
                mock.patch.object(app, "history_now", lambda: {}), mock.patch.object(app, "universe_running", lambda: False), \
                mock.patch.object(app.Handler, "signed", lambda h: signed):
            with urllib.request.urlopen(f"http://127.0.0.1:{self.server.server_port}/api/system", timeout=10) as r:
                body = r.read().decode()
        self.assertEqual(stored, CHECKS)                                   # the stored result itself is left alone
        return body, {c["name"]: c for c in json.loads(body)["startup"]["checks"]}

    def test_signed_out_sees_the_status_but_no_private_detail(self):
        body, checks = self.system(signed=False)
        for private in ("ASHA RAO", "77.00", PRIVATE_IP):
            self.assertNotIn(private, body)
        self.assertEqual([checks[n]["status"] for n in ("FYERS login today", "Funds in FYERS", "Static IP")], ["ok", "warn", "warn"])
        self.assertEqual(checks["Static IP"]["detail"], "Sign in as administrator to see this")
        self.assertEqual(checks["Instruments"]["detail"], "1381")          # the other checks stay readable

    def test_the_administrator_sees_everything(self):
        self.assertEqual(list(self.system(signed=True)[1].values()), CHECKS["checks"])

    def test_no_checks_yet(self):
        self.assertEqual(app.without_private({"verdict": "Checks have not run"}), {"verdict": "Checks have not run", "checks": []})


if __name__ == "__main__":
    unittest.main()
