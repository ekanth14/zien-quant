"""Chart feed (1m history, live 30s bars). Run: python -m unittest india_terminal.test_chartfeed"""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import chartfeed as C
from .tests import clock


class Feed(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.files = {}
        for p in (patch.object(C, "DIR_30S", Path(self.tmp.name)),
                  patch.object(C.service, "read", side_effect=lambda n, d=None: self.files.get(n, d)),
                  patch.object(C.service, "write", side_effect=lambda n, v: self.files.__setitem__(n, v))):
            p.start()
            self.addCleanup(p.stop)

    def test_quotes_become_30_second_bars(self):
        b = C.Builder("ACME")
        t0 = clock(at="10:00").timestamp()
        for dt, px, cum in ((0, 100, 1000), (5, 101, 1100), (12, 99.5, 1250), (29, 100.5, 1300), (31, 100.7, 1400), (40, 100.2, 1450)):
            b.add(px, cum, t0 + dt)
        b.save()
        self.assertEqual(len(b.bars), 2)
        first = b.bars[0]
        self.assertEqual((first["o"], first["h"], first["l"], first["c"]), (100, 101, 99.5, 100.5))
        self.assertEqual(first["v"], 300)                       # cumulative volume deltas inside the bar
        self.assertEqual(b.bars[1]["v"], 150)
        closed = C.read30("ACME", now=t0 + 45)
        self.assertEqual(len(closed), 1)                         # the forming bar is never served
        self.assertEqual(len(C.read30("ACME", now=t0 + 61)), 2)

    def test_watch_follows_recent_requests_only(self):
        C.watch("ACME", "1m", now=1000)
        C.watch("BETA", "30s", now=1100)
        self.assertEqual([r["symbol"] for r in C.active(now=1110)], ["BETA", "ACME"])
        self.assertEqual([r["symbol"] for r in C.active(now=1000 + C.ACTIVE_FOR + 1)], ["BETA"])
        for i in range(6):
            C.watch(f"S{i}", "1m", now=2000 + i)
        self.assertEqual(len(C.active(now=2010)), C.MAX_FOLLOW)

    def test_step_fetches_1m_and_builds_30s_only_in_session(self):
        calls = []

        class Broker:
            def history(self, sym, tf, days): calls.append((sym, tf, days))
            def quotes(self, tickers): return {t: {"price": 250.0, "volume": 10} for t in tickers}
        open_ = clock(at="11:00").timestamp()
        C.watch("ACME", "1m", now=open_)
        C.watch("BETA", "30s", now=open_)
        fetched = {}
        C.step(Broker(), {}, fetched, now=open_)
        C.step(Broker(), {}, fetched, now=open_ + 10)             # 1m history at most every 30 s
        self.assertEqual(calls, [("ACME", 1, 3)])
        self.assertTrue((Path(self.tmp.name) / "BETA.json").exists())
        closed = clock("2026-11-22", "11:00").timestamp()          # Sunday: no quotes polled for 30s
        C.watch("GAMA", "30s", now=closed)
        C.step(Broker(), {}, {}, now=closed)
        self.assertFalse((Path(self.tmp.name) / "GAMA.json").exists())


if __name__ == "__main__":
    unittest.main()
