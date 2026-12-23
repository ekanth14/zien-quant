"""Routes and pages of the features ported from market-lab. Run: python -m unittest india_terminal.test_ported_api"""
import json
import threading
import unittest
from unittest import mock
from urllib.error import HTTPError
from urllib.request import urlopen

from . import ported_api as P
from . import sector_map, service, swing_lab
from .test_sector_map import source
from .test_structure import daily


class Dispatch(unittest.TestCase):
    def setUp(self):
        self.snap = sector_map.build(source())
        patcher = mock.patch.object(sector_map, "snapshot", return_value=self.snap)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_sector_routes(self):
        out = P.get("sectors", {"range": "w1"}, "BPCL", "1d")
        self.assertEqual(out["range"], "w1")
        self.assertEqual(len(out["sectors"]), 3)
        self.assertEqual(P.get("sectors/detail", {"name": "Slow"}, "BPCL", "1d")["name"], "Slow")
        self.assertEqual(P.get("sectors/stock", {}, "DOWN2", "1d")["sector"], "Down")
        with self.assertRaises(ValueError):
            P.get("sectors", {"range": "y10"}, "BPCL", "1d")
        with self.assertRaises(ValueError):
            P.get("sectors/detail", {"name": "Nope"}, "BPCL", "1d")

    def test_swing_routes_validate_before_reading(self):
        with mock.patch.object(swing_lab, "summary", return_value={"available": False}) as summary:
            P.get("swing", {"refresh": "1"}, "BPCL", "1d")
            summary.assert_called_once_with(refresh=True)
        with mock.patch.object(swing_lab, "latest_bar") as latest:
            with self.assertRaises(ValueError):
                P.get("swing/trades", {"rule": "Nope"}, "TCS", "1d")
            with self.assertRaises(ValueError):
                P.get("swing/trades", {"exit": "forever"}, "TCS", "1d")
            latest.assert_not_called()

    def test_structure_route(self):
        with self.assertRaises(ValueError):
            P.get("structure", {}, "TCS", "30s")                              # chart-only interval
        with mock.patch.object(service, "records", return_value=[]), self.assertRaises(ValueError):
            P.get("structure", {}, "TCS", "1d")
        bars = [dict(b, source="FYERS") for b in daily([100 + (k % 9) - k * .05 for k in range(120)])]
        with mock.patch.object(service, "records", return_value=bars) as records:
            out = P.get("structure", {}, "TCS", "1d")
        records.assert_called_once_with("TCS", "1d", limit=1500)
        self.assertEqual((out["symbol"], out["interval"], out["count"], out["source"]), ("TCS", "1d", 120, "FYERS"))
        json.dumps(out, allow_nan=False)

    def test_unknown_route(self):
        with self.assertRaises(KeyError):
            P.get("sectors/everything", {}, "BPCL", "1d")


class Http(unittest.TestCase):
    """The pages and the API through the real handler (loopback, ephemeral port, no ledger needed for these)."""

    @classmethod
    def setUpClass(cls):
        from .__main__ import make_server
        cls.server = make_server(0, None)
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.server.shutdown()
        cls.server.server_close()

    def fetch(self, path):
        try:
            with urlopen(self.base + path, timeout=10) as r:
                return r.status, r.read()
        except HTTPError as e:
            return e.code, e.read()

    def test_pages_and_scripts_are_served(self):
        for path, marker in (("/sectors", b"sectors.js"), ("/swing", b"swing.js"), ("/", b"desk-port.js")):
            status, body = self.fetch(path)
            self.assertEqual(status, 200, path)
            self.assertIn(marker, body, path)
        for script in ("/zplot.js", "/sectors.js", "/swing.js", "/desk-port.js"):
            self.assertEqual(self.fetch(script)[0], 200, script)

    def test_api_answers_and_rejects(self):
        with mock.patch.object(sector_map, "snapshot", return_value=sector_map.build(source())):
            status, body = self.fetch("/api/sectors?range=m1")
            self.assertEqual(status, 200)
            self.assertEqual(json.loads(body)["sectors"][0]["name"], "Fast")
            self.assertEqual(self.fetch("/api/sectors?range=y10")[0], 422)
            self.assertEqual(self.fetch("/api/sectors/detail?name=Nope")[0], 422)
        self.assertEqual(self.fetch("/api/structure?symbol=TCS&interval=30s")[0], 422)
        self.assertEqual(self.fetch("/api/structure?symbol=bad%20sym")[0], 400)


if __name__ == "__main__":
    unittest.main()
