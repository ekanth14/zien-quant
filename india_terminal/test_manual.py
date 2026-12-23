"""Manual paper trading, admin controls and strategy discovery. Run: python -m unittest india_terminal.test_manual"""
import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np

from . import fleet as F, service
from .commands import CommandQueue
from .ledger import Ledger
from .tests import clock, history


class Base(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.temp.cleanup)
        self.dir = Path(self.temp.name)
        self.book = Ledger(self.dir / "journal.db")
        self.now = clock()
        self.book.control("start", self.now)
        self.intent = {"symbol": "ACME", "product": "MIS", "entry": 100, "stop": 99, "target": 102, "tier": "SHORT_TERM",
                       "bar_time": 123, "expires": clock(at="15:00").isoformat()}
        self.market = {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": "Energy",
                       "adv": 1e9, "multiplier": 1.0}
        self.debate = {"verdict": "APPROVE", "conviction": 10, "meta": {}}


class TestLedgerControls(Base):
    def test_manual_amount_only_shrinks_the_risk_capped_size(self):
        self.assertEqual(self.book.entry({**self.intent, "manual_inr": 5000}, self.debate, self.market, self.now), "APPROVED")
        self.assertEqual(self.book.report()["positions"][0]["qty"], 50)          # Rs 5,000 / Rs 100
        big = Ledger(self.dir / "big.db")
        big.control("start", self.now)
        big.entry({**self.intent, "manual_inr": 1e9}, self.debate, self.market, self.now)
        capped = big.report()["positions"][0]["qty"]
        free = Ledger(self.dir / "free.db")
        free.control("start", self.now)
        free.entry(self.intent, self.debate, self.market, self.now)
        self.assertEqual(capped, free.report()["positions"][0]["qty"])           # never above the risk caps

    def test_modify_and_close_now(self):
        self.book.entry(self.intent, self.debate, self.market, self.now)
        p = self.book.modify("ACME", 98.5, 103, self.now, "admin")
        self.assertEqual((p["stop"], p["target"]), (98.5, 103))
        with self.assertRaises(ValueError):
            self.book.modify("ACME", 101, 103, self.now)                          # stop above the price
        with self.assertRaises(ValueError):
            self.book.modify("NOPE", 1, 2, self.now)
        self.book.close_now("ACME", 100.5, clock(at="11:00"), "manual_close", "admin")
        r = self.book.report()
        self.assertFalse(r["positions"])
        self.assertEqual((r["trades"][0]["reason"], r["trades"][0]["exit"]), ("manual_close", 100.5))
        self.assertIn("ManualClose", r["funnel"])
        with self.assertRaises(ValueError):
            self.book.close_now("ACME", 100, clock(at="11:05"))                   # nothing left to close
        with self.assertRaises(ValueError):
            self.book.close_now("ACME", 100, clock(at="20:00"))                   # session closed

    def test_risk_limits_still_apply_to_manual_orders(self):
        self.book.control("halt", self.now)
        out = self.book.entry({**self.intent, "manual_inr": 5000}, self.debate, self.market, self.now)
        self.assertIn("INACTIVE", out)


class TestCommands(Base):
    def test_queue_claims_once_and_expires(self):
        q = CommandQueue(self.dir / "c.db")
        a = q.submit("MANUAL_BUY", {"symbol": "ACME"}, "admin")
        self.assertTrue(q.claim(a))
        self.assertFalse(q.claim(a))                                               # never executed twice
        b = q.submit("CLOSE", {"symbol": "ACME"}, "admin")
        self.assertEqual(q.pending(max_age=-1), [])
        self.assertEqual(q.get(b)["status"], "EXPIRED")
        with self.assertRaises(ValueError):
            q.submit("WITHDRAW", {}, "x")

    def test_worker_runs_manual_buy_and_close_through_the_ledger(self):
        ticker = "NSE:ACME-EQ"
        depth = dict(ask=100., bid=99.95, lower=90, upper=110, spread=.0005, depth=2e6, imbalance=.1)
        test = self

        class Broker:
            def quotes(self, tickers): return {ticker: {"price": 100., "stamp": test.now.timestamp()}}
            def depth(self, t): return depth
            def halted(self): return False
        q = CommandQueue(self.dir / "c.db")
        fl = F.Fleet(self.book, Broker(), clock=lambda: self.now)
        row = {"symbol": "ACME", "reasons": ["risk_off"], "tier": "TREND", "sector": "Energy", "log_turnover": 25.0}
        snap = {"session_date": self.now.date().isoformat(), "regime": {"vix": 26},
                "symbols": {"ACME": {"surveillance": False, "circuit_locked": False}}}
        cid = q.submit("MANUAL_BUY", {"symbol": "ACME", "inr": 5000, "stop_pct": .02, "target_pct": .05, "product": "CNC"}, "admin")
        with patch("india_terminal.commands._path", return_value=self.dir / "c.db"), \
             patch.object(service, "read", side_effect=lambda n, d: snap if n == "controls.json" else d), \
             patch.object(service, "scan_cached", return_value={"rows": [row]}), \
             patch("india_terminal.controls.max_correlation", return_value=0.1):
            asyncio.run(F.operator_commands(fl))
            buy = q.get(cid)
            pos = self.book.report()["positions"]
            cid2 = q.submit("CLOSE", {"symbol": "ACME"}, "admin")
            asyncio.run(F.operator_commands(fl))
        self.assertEqual(buy["status"], "DONE", buy["result"])
        self.assertEqual(pos[0]["qty"], 25)          # Rs 5,000 / Rs 100 = 50, x 0.5 India-VIX multiplier (VIX 26: 25-30 band)
        self.assertEqual(pos[0]["strategy"], "manual")
        self.assertEqual(q.get(cid2)["status"], "DONE")
        self.assertFalse(self.book.report()["positions"])

    def test_pause_blocks_bot_entries(self):
        fl = F.Fleet(self.book, object(), clock=lambda: self.now)
        e = F.Event("Signal", "ACME", {"strategy": "x", "bars": [{"t": 1}], "row": {}})
        sent = []
        with patch.object(service, "read", side_effect=lambda n, d: {"paused": True} if n == "entries.json" else d), \
             patch.object(fl.bus, "send", side_effect=lambda ev: sent.append(ev) or asyncio.sleep(0)):
            asyncio.run(fl.intent(e))
        self.assertEqual(sent, [])
        self.assertIn("EntryPaused", self.book.report()["funnel"])


class TestDiscovery(unittest.TestCase):
    def test_specs_run_through_the_india_lab_gate(self):
        from . import discovery as D
        bars = history(560)
        spec = D.validate_spec({"name": "RSI dip", "family": "mean reversion",
                                "entry": [{"left": {"ind": "rsi", "n": 3}, "op": "<", "right": 30}],
                                "exit": [{"left": {"ind": "rsi", "n": 3}, "op": ">", "right": 60}], "max_hold": 10})
        sid = D.spec_id(spec)
        out = D.test_specs({sid: spec}, {"AAA": (bars, False), "BBB": (bars, False)}, n_trials=50)
        r = out[sid]
        self.assertEqual(r["status"], "FAILED")
        self.assertIn("Unverified corporate-action coverage", r["markets"]["AAA"]["reasons"])   # Yahoo-style data never passes
        full = D.positions(spec, bars)
        self.assertEqual(D.positions(spec, bars[:400]), full[:400])                         # no look-ahead
        with self.assertRaises(D.SpecError):
            D.validate_spec({**spec, "entry": [{"left": {"ind": "close"}, "op": ">", "right": {"ind": "close", "mult": 0.99}}]})

    def test_run_once_with_fake_research_and_llm(self):
        from . import discovery as D
        bars = history(560)
        atom = b'<?xml version="1.0"?><feed xmlns="http://www.w3.org/2005/Atom"><entry><id>http://arxiv.org/abs/1</id><title>T</title><summary>Buy dips.</summary></entry></feed>'
        rule = {"name": "Dip", "family": "mean reversion", "entry": [{"left": {"ind": "rsi", "n": 2}, "op": "<", "right": 15}],
                "exit": [{"left": {"ind": "close"}, "op": ">", "right": {"ind": "sma", "n": 5}}], "max_hold": 8}
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            d = D.Discovery(klines=lambda s, i, n: (bars, False), get=lambda url, **k: atom if "arxiv" in url else b'{"items":[]}',
                            ask=lambda p: rule, path=Path(tmp) / "d.json", markets=["AAA", "BBB"])
            self.assertTrue(d.due())
            s = d.run_once()
            st = d.status()
            self.assertFalse(d.due())                  # the run reset the 3-day schedule
        self.assertEqual(s["llm_rules"], 1)
        self.assertEqual(st["total_trials"], s["new"])
        self.assertTrue(all(c["status"] == "FAILED" for c in st["candidates"]))


if __name__ == "__main__":
    unittest.main()
