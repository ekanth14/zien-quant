"""START ALL: a running fleet is not an error; a dead worker's stale flag is cleared; real-trading warnings never
downgrade the paper verdict."""
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_fleet_directions  # noqa: F401,E402  (stubs heavy numeric libraries where absent)
from india_terminal import startup                                         # noqa: E402
from india_terminal.ledger import Ledger                                   # noqa: E402
from india_terminal.market import IST                                      # noqa: E402


class Launch(unittest.TestCase):
    def setUp(self):
        self.ledger = Ledger(Path(tempfile.mkdtemp()) / "p.db")

    def gen(self):
        with self.ledger.tx() as db:
            return db.execute("SELECT coalesce(max(id),0) FROM events WHERE kind IN ('HALT','STOP','RELEASE')").fetchone()[0]

    def fleet_json(self, age):
        return mock.patch.object(startup.service, "read", lambda name, d=None: {"stamp": time.time() - age} if name == "fleet.json" else d)

    def test_fresh_start(self):
        failures = []
        self.assertIsNone(startup.start_fleet(self.ledger, "PAPER", self.gen(), failures))
        self.assertEqual(failures, [])
        self.assertTrue(self.ledger.controls()["running"])

    def test_already_running_is_ok_not_a_failure(self):
        self.ledger.control("start", datetime.now(IST))
        failures = []
        with self.fleet_json(5):
            age = startup.start_fleet(self.ledger, "PAPER", self.gen(), failures)
        self.assertEqual((age, failures), (5, []))
        self.assertTrue(self.ledger.controls()["running"])

    def test_stale_flag_from_a_dead_worker_is_cleared_and_restarted(self):
        self.ledger.control("start", datetime.now(IST))
        failures = []
        with self.fleet_json(3600):
            self.assertIsNone(startup.start_fleet(self.ledger, "PAPER", self.gen(), failures))
        self.assertEqual(failures, [])
        self.assertTrue(self.ledger.controls()["running"])

    def test_halt_still_blocks(self):
        self.ledger.control("halt", datetime.now(IST))
        failures = []
        startup.start_fleet(self.ledger, "PAPER", self.gen(), failures)
        self.assertTrue(failures)


class Verdict(unittest.TestCase):
    def test_real_trading_warnings_do_not_make_paper_partial(self):
        checks = [{"group": "Broker", "status": "ok"}, {"group": "Real trading", "status": "warn"}]
        self.assertEqual(startup.verdict_for(checks, []), "Paper trading ready · real trading not connected (see Real trading)")
        checks[1]["status"] = "ok"
        self.assertEqual(startup.verdict_for(checks, []), "Paper trading ready · real trading connected")
        checks.append({"group": "Models", "status": "warn"})
        self.assertTrue(startup.verdict_for(checks, []).startswith("Paper trading ready, with warnings"))
        self.assertTrue(startup.verdict_for(checks, ["Quote"]).startswith("NOT on board"))


if __name__ == "__main__":
    unittest.main()
