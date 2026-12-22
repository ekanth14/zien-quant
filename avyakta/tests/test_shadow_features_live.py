"""The five shadow features the owner switched live on 2 Dec 2026: the adaptive bracket for new
automatic entries, the 1.2 net reward/risk gate, the Chandelier trailing stop for open positions, the THX-02 / Laya
veto, and the sector-relative short watch. Each has its own switch (config/india.json); these tests set it explicitly.
No network."""
import asyncio
import os
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from test_cnc import APPROVE, FRI, MON, kinds, market, observe        # noqa: E402
from test_fleet_directions import Harness as FleetHarness            # noqa: E402
from india_terminal import brackets, models, short_rules             # noqa: E402
from india_terminal.fleet import Event, Fleet                       # noqa: E402
from india_terminal.ledger import Ledger                            # noqa: E402
from india_terminal.market import CONFIG                            # noqa: E402
from feature_switches import long_rules_off, single_pot, together                       # noqa: E402
setUpModule, tearDownModule = together(long_rules_off(), single_pot())   # 8 Dec 2026 long rules: tested in test_long_rules


def flat(n, t0=1_800_000_000, price=100.0):
    """n completed 15-minute bars with a true range of exactly 1.0 (ATR 1.0)."""
    return [{"t": t0 + i * 900, "o": price, "h": price + .5, "l": price - .5, "c": price, "v": 1000.0} for i in range(n)]


def climb(start_t, n, price=100.0, step=.5, sign=1):
    """n bars moving `step` a bar in the sign's direction, each with a true range of exactly 1.0."""
    out = []
    for i in range(n):
        hi, lo = (price + .75, price - .25) if sign > 0 else (price + .25, price - .75)
        out.append({"t": start_t + i * 900, "o": price, "h": hi, "l": lo, "c": price + sign * step, "v": 1000.0})
        price += sign * step
    return out


class EntryLevels(unittest.TestCase):
    def cfg(self, on):
        return {**brackets.settings(), "adaptive_bracket": on}

    def test_switch_off_keeps_the_strategy_levels(self):
        out = brackets.entry_levels("LONG", 100.0, flat(30), .05, 99.0, 101.5, self.cfg(False))
        self.assertEqual((out["stop"], out["target"], out["policy"]), (99.0, 101.5, "strategy"))

    def test_on_uses_atr_and_structure_with_a_2r_target(self):
        out = brackets.entry_levels("LONG", 100.0, flat(30), .05, 99.0, 101.5, self.cfg(True))
        self.assertEqual(out["policy"], "adaptive")
        self.assertEqual(out["strategy"], {"stop": 99.0, "target": 101.5})            # kept on record
        self.assertEqual((out["stop"], out["target"]), (98.8, 102.4))                  # 1.2 ATR, then 2R
        short = brackets.entry_levels("SHORT", 100.0, flat(30), .05, 101.0, 98.5, self.cfg(True))
        self.assertEqual((short["stop"], short["target"]), (101.2, 97.6))

    def test_warming_up_falls_back_to_the_strategy(self):
        out = brackets.entry_levels("LONG", 100.0, flat(3), .05, 99.0, 101.5, self.cfg(True))
        self.assertEqual((out["stop"], out["target"]), (99.0, 101.5))
        self.assertTrue(out["policy"].startswith("strategy"))


class FleetAdaptive(FleetHarness):
    def signal(self):
        e = self.event(0.0)
        return Event("Signal", "RELIANCE", {**e.values, "strategy": "EMA 9/21", "confidence": .75, "direction": "LONG"})

    def test_new_automatic_entries_use_the_adaptive_bracket(self):
        with mock.patch.dict(CONFIG["brackets"], {"adaptive_bracket": True}):
            self.run_(self.fleet.intent(self.signal()))
        p = self.sent[-1].values["proposal"]
        self.assertEqual((p["bracket"]["policy"], p["reprice_policy"]), ("adaptive", "fixed_levels"))
        self.assertLess(p["stop"], p["entry"])
        self.assertAlmostEqual(p["target"] - p["entry"], 2 * (p["entry"] - p["stop"]), delta=.2)
        self.assertEqual(set(p["bracket"]["strategy"]), {"stop", "target"})

    def test_switch_off_keeps_the_strategy_bracket(self):
        with mock.patch.dict(CONFIG["brackets"], {"adaptive_bracket": False}):
            self.run_(self.fleet.intent(self.signal()))
        p = self.sent[-1].values["proposal"]
        self.assertEqual((p["bracket"]["policy"], p["reprice_policy"]), ("strategy", "shift_pct"))


class LedgerCase(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.dir.name) / "p.db")
        self.ledger.control("start", FRI - timedelta(days=1))

    def tearDown(self):
        self.dir.cleanup()

    def enter(self, symbol, direction="LONG", stop=98.0, target=104.0, decision=APPROVE, bar_time=1, at=MON):
        p = dict(symbol=symbol, direction=direction, entry=100.0, stop=stop, target=target, product="MIS",
                 expires=MON.replace(hour=15).isoformat(), tier="T", strategy="t", confidence=.7, features={},
                 bar_time=bar_time)
        return self.ledger.entry(p, decision, market(at, max_correlation=.1, sector="Sector " + symbol), at)


class NetRGate(LedgerCase):
    def test_automatic_entries_need_net_reward_risk_of_1_2(self):
        with mock.patch.dict(CONFIG["brackets"], {"net_r_gate": True}):
            self.assertIn("NET_R_BELOW_MIN", self.enter("AAA", stop=99.0, target=101.0, bar_time=1))     # 1R
            self.assertEqual(self.enter("BBB", stop=99.0, target=101.0, bar_time=2,
                                        decision={**APPROVE, "manual": True}), "APPROVED")              # operator
            self.assertEqual(self.enter("CCC", stop=99.0, target=102.5, bar_time=3), "APPROVED")         # 2.5R
        with mock.patch.dict(CONFIG["brackets"], {"net_r_gate": False}):
            self.assertEqual(self.enter("DDD", stop=99.0, target=101.0, bar_time=4), "APPROVED")


class Prescreen(unittest.TestCase):
    """7 Dec 2026: the model debate (~45 s each) ran for setups the net R gate then vetoed, while other candidates
    expired unjudged. fleet.prescreen skips the debate only when even the best possible net R misses the gate."""

    def pre(self, **p):
        from types import SimpleNamespace
        me = SimpleNamespace(PRESCREEN_NOTIONAL=Fleet.PRESCREEN_NOTIONAL, PRESCREEN_MARGIN=Fleet.PRESCREEN_MARGIN)
        base = dict(symbol="AAA", direction="LONG", entry=100.0, stop=99.0, target=101.0, product="MIS")
        return Fleet.prescreen(me, {**base, **p})

    def test_skips_only_setups_that_cannot_pass(self):
        with mock.patch.dict(CONFIG["brackets"], {"net_r_gate": True, "min_net_r": 1.0}):
            self.assertIsNotNone(self.pre(target=100.8))                                  # 0.8R gross: hopeless
            self.assertIsNone(self.pre(target=101.2))                                     # may pass: the model judges it
            self.assertIsNone(self.pre(target=100.8, manual=True))
            self.assertIsNotNone(self.pre(direction="SHORT", stop=101.0, target=99.2))
        with mock.patch.dict(CONFIG["brackets"], {"net_r_gate": False}):
            self.assertIsNone(self.pre(target=100.8))

    def test_never_skips_what_the_ledger_would_approve(self):
        cfg = {**brackets.settings(), "net_r_gate": True, "min_net_r": 1.0}
        with mock.patch.dict(CONFIG["brackets"], cfg):
            for entry in (95.0, 850.0, 2615.8, 12850.0):
                for gross in (0.9, 1.0, 1.05, 1.1, 1.3, 2.0):
                    stop, target = entry * .994, entry * (1 + .006 * gross)
                    for qty in (1, 7, 40, 300, 2000):
                        real = brackets.economics("LONG", "MIS", entry, stop, target, qty, cfg)["net_r"]
                        if real is not None and real >= 1.0:
                            self.assertIsNone(self.pre(entry=entry, stop=stop, target=target),
                                              (entry, gross, qty, real))


class ChandelierLevel(unittest.TestCase):
    cfg = {**brackets.settings(), "trail_n": 5, "trail_k": 2.5, "trail_after_r": 1.0}

    def test_long_after_1r_and_five_bars(self):
        hist, post = flat(20, t0=1_800_000_000 - 20 * 900), climb(1_800_000_000, 6)
        self.assertEqual(brackets.chandelier_level("LONG", 100.0, 98.0, hist + post, post, self.cfg), 100.75)
        self.assertIsNone(brackets.chandelier_level("LONG", 100.0, 98.0, hist + post[:4], post[:4], self.cfg))  # 4 bars
        self.assertIsNone(brackets.chandelier_level("LONG", 100.0, 96.0, hist + post, post, self.cfg))  # not 1R (4.0)

    def test_short_mirrors_it(self):
        hist, post = flat(20, t0=1_800_000_000 - 20 * 900), climb(1_800_000_000, 6, sign=-1)
        self.assertEqual(brackets.chandelier_level("SHORT", 100.0, 102.0, hist + post, post, self.cfg), 99.25)


class ChandelierLedger(LedgerCase):
    def test_one_way_for_longs_and_shorts(self):
        self.assertEqual(self.enter("LLL", bar_time=1), "APPROVED")
        observe(self.ledger, MON + timedelta(minutes=30), 103.0, bid=102.95, ask=103.0, symbol="LLL")
        at = MON + timedelta(minutes=31)
        self.assertEqual(self.ledger.chandelier_update("LLL", 100.75, 1, at), 100.75)
        self.assertIsNone(self.ledger.chandelier_update("LLL", 100.0, 2, at))          # looser: refused
        self.assertIsNone(self.ledger.chandelier_update("LLL", 103.5, 3, at))          # beyond the price: refused
        self.assertIsNone(self.ledger.chandelier_update("LLL", 101.0, 3, at))          # same bar again
        pos = next(p for p in self.ledger.positions() if p["symbol"] == "LLL")
        self.assertEqual((pos["stop"], pos["initial_stop"], pos["chandelier"]["moves"]), (100.75, 98.0, 1))
        self.assertEqual(self.enter("SSS", direction="SHORT", stop=102.0, target=96.0, bar_time=2), "APPROVED")
        observe(self.ledger, MON + timedelta(minutes=30), 97.0, bid=96.95, ask=97.0, symbol="SSS")
        self.assertEqual(self.ledger.chandelier_update("SSS", 99.25, 1, at), 99.25)
        self.assertIsNone(self.ledger.chandelier_update("SSS", 100.0, 2, at))          # a short's stop never rises
        self.assertEqual(len(kinds(self.ledger, "ChandelierStopMoved")), 2)


class ChandelierFleet(LedgerCase):
    def test_trails_after_1r_and_spends_no_data_before(self):
        at = MON.replace(hour=10, minute=0)
        self.assertEqual(self.enter("CH", target=106.0, at=at), "APPROVED")
        t_open = int(at.timestamp())
        bars = flat(20, t0=t_open - 20 * 900) + climb(t_open, 6)
        broker = mock.Mock()
        broker.history.return_value = bars
        now = at + timedelta(minutes=90, seconds=10)
        f = Fleet(self.ledger, broker, judge=lambda p: APPROVE, clock=lambda: now)
        with mock.patch.dict(CONFIG["brackets"], {"chandelier_trail": True}):
            observe(self.ledger, now - timedelta(seconds=5), 101.0, bid=100.95, ask=101.0, symbol="CH")
            asyncio.run(f.chandelier_trails(now))
            broker.history.assert_not_called()                                        # under 1R: no data spent
            observe(self.ledger, now, 103.0, bid=102.95, ask=103.0, symbol="CH")
            asyncio.run(f.chandelier_trails(now))
        self.assertEqual(self.ledger.positions()[0]["stop"], 100.75)
        with mock.patch.dict(CONFIG["brackets"], {"chandelier_trail": False}):
            broker.history.reset_mock()
            asyncio.run(f.chandelier_trails(now + timedelta(minutes=15)))
            broker.history.assert_not_called()                                        # switched off


class ModelVeto(unittest.TestCase):
    def test_config_makes_the_meta_veto_binding(self):
        env = {k: v for k, v in os.environ.items() if k != "META_ENFORCE"}
        opinion = {"mean_p": .4, "thx02_p": .4, "laya_p": .4, "quality": 2, "errors": []}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(models, "debate", lambda intent: {"verdict": "APPROVE", "conviction": 7}), \
                mock.patch.object(models, "meta", lambda intent, timeout=60: opinion):
            with mock.patch.dict(CONFIG, {"models": {"meta_enforce": True}}):
                self.assertTrue(models.assess({})["meta_veto"])
                opinion["mean_p"] = None
                self.assertFalse(models.assess({})["meta_veto"])                      # no opinion: never a veto
                opinion["mean_p"] = .4
            with mock.patch.dict(CONFIG, {"models": {"meta_enforce": False}}):
                self.assertFalse(models.assess({})["meta_veto"])                      # recorded only


class SectorWatch(unittest.TestCase):
    def test_weakest_against_their_sector_are_watched_for_shorts(self):
        rows = [{"symbol": s, "sector": sec, "week": w, "reasons": []} for s, sec, w in (
            ("X", "A", -.05), ("Y", "A", -.01), ("Z", "A", .02), ("W", "A", 0.0),
            ("P", "B", -.09), ("Q", "B", -.02), ("R", "B", -.03))]
        out = short_rules.sector_watch(rows, lambda s: True, {"X"}, 2)
        self.assertEqual([r["symbol"] for r in out], ["P", "Y"])                        # X is already held / chosen
        self.assertTrue(all(r["short_only"] and r["reasons"] == [] for r in out))
        self.assertIn("weakest against B", out[0]["why"])
        self.assertEqual(short_rules.sector_watch(rows, lambda s: s != "P", set(), 5)[0]["symbol"], "X")


if __name__ == "__main__":
    unittest.main()
