"""Fleet: promoted DAILY strategies trade as CNC once per session. Run: python -m unittest india_terminal.test_fleet_daily"""
import asyncio
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import fleet as F, lab, service
from .ledger import Ledger
from .test_lean import daily
from .tests import clock, history


class DailyPromotions(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.now = clock()
        self.book = Ledger(Path(self.tmp.name) / "j.db")
        self.fl = F.Fleet(self.book, object(), clock=lambda: self.now)
        self.daily = daily(300, seed=3)
        bars15 = history(80)
        self.event = F.Event("MarketUpdate", "ACME", {"row": {"tier": "SHORT_TERM", "sector": "X", "log_turnover": 25.0, "reasons": []},
                                                      "bars": bars15, "quote": {"price": 100.0}, "depth": {"ask": 100.0}})
        self.files = {"promoted_strategies.json": {"ACME.1d.CNC": {"strategies": ["pp_double7"], "version": lab.PROMOTION_VERSION}}}

    def run_promoted(self, flips):
        sent = []
        pos = {"pp_double7": ("Connors Double 7s", [0] * (len(self.daily) - 2) + flips)}
        with patch.object(service, "read", side_effect=lambda n, d=None: self.files.get(n, d)), \
             patch.object(service, "records", return_value=self.daily), \
             patch.object(F.india_rules, "context", return_value={}), \
             patch.object(F.lab, "signals", return_value=(pos, [])), \
             patch.object(self.fl.bus, "send", side_effect=lambda ev: sent.append(ev)):
            asyncio.run(self.fl.promoted(self.event))
        return sent

    def test_signals_once_per_session_as_cnc_with_daily_brackets(self):
        sent = self.run_promoted([0, 1])                       # flipped on the last closed daily bar
        self.assertEqual(len(sent), 1)
        sig = sent[0]
        self.assertEqual((sig.kind, sig.values["strategy"], sig.values["product"]), ("Signal", "pp_double7", "CNC"))
        self.assertIs(sig.values["bracket_bars"], self.daily)
        self.assertEqual(self.run_promoted([0, 1]), [])         # same session: checked already, no repeat debate
        self.now = clock("2026-11-23", "10:15")
        self.assertEqual(self.run_promoted([1, 1]), [])         # next session, no new flip: nothing

    def test_intent_uses_cnc_and_daily_atr(self):
        sig = self.run_promoted([0, 1])[0]
        out = []
        with patch.object(service, "read", side_effect=lambda n, d=None: self.files.get(n, d)), \
             patch.object(self.fl, "refusal", return_value=""), \
             patch.object(self.fl.bus, "send", side_effect=lambda ev: out.append(ev)):
            asyncio.run(self.fl.intent(sig))
        p = out[0].values["proposal"]
        self.assertEqual(p["product"], "CNC")
        daily_stop, _ = lab.brackets(self.daily[-1]["c"], F.indicators.atr(self.daily)[-1], "CNC")
        self.assertAlmostEqual(p["stop"], 100.0 * (1 - daily_stop))


if __name__ == "__main__":
    unittest.main()
