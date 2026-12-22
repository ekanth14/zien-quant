"""Stop / target economics (brackets.py, adapted from AVYAKTA_ADAPTIVE_STOP_TARGET.py), its live use in the paper
ledger, the shadow-only short rules and the bracket-policy shadow. Paper only: no broker, no network, no orders."""
import asyncio
import json
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import brackets, execution, shadow, short_rules   # noqa: E402
from india_terminal import fleet as fleetmod                        # noqa: E402
from india_terminal.fleet import Event, Fleet                       # noqa: E402
from india_terminal.ledger import Ledger                            # noqa: E402
from india_terminal.market import CONFIG, IST, charges_inr          # noqa: E402

from feature_switches import module_patch, single_pot, together                          # noqa: E402
setUpModule, tearDownModule = together(module_patch(), single_pot())   # the features these tests cover are paused in config since 7 Dec 2026


T0 = datetime(2026, 11, 23, 10, 30, tzinfo=IST)
APPROVE = {"verdict": "APPROVE", "conviction": 8}


def bar(t, o, h, l, c):
    return {"t": t, "o": o, "h": h, "l": l, "c": c}


class Levels(unittest.TestCase):
    def test_stop_rounds_away_and_target_toward_the_entry(self):
        self.assertEqual(brackets.round_levels("LONG", 98.93, 103.07), (98.9, 103.05))
        self.assertEqual(brackets.round_levels("SHORT", 101.07, 96.93), (101.1, 96.95))
        self.assertEqual(brackets.round_levels("LONG", 1234.56, 1300.04), (1234.5, 1300.0))     # 0.10 grid above 1,000

    def test_stressed_stop_is_beyond_the_stop_the_adverse_way(self):
        cfg = {**brackets.settings(), "slippage_bps": 2, "stop_stress_bps": 5}
        self.assertEqual(brackets.stressed_stop("LONG", 99.0, cfg), 98.9)                    # 99 x (1 - 7 bp) = 98.93 -> down
        self.assertEqual(brackets.stressed_stop("SHORT", 101.0, cfg), 101.1)                 # 101.07 -> up


class Economics(unittest.TestCase):
    def test_both_paths_carry_their_own_charges(self):
        e = brackets.economics("LONG", "MIS", 100.0, 99.0, 102.0, 1000)
        fee_in = charges_inr("MIS", "BUY", 100.0, 1000)["total"]
        fee_stop = charges_inr("MIS", "SELL", e["stressed_stop"], 1000)["total"]
        fee_target = charges_inr("MIS", "SELL", 102.0, 1000)["total"]
        self.assertAlmostEqual(e["stressed_loss"], round((100.0 - e["stressed_stop"]) * 1000 + fee_in + fee_stop, 2))
        self.assertAlmostEqual(e["target_reward"], round(2.0 * 1000 - fee_in - fee_target, 2))
        self.assertEqual(e["gross_r"], 2.0)
        self.assertLess(e["net_r"], e["gross_r"])                                            # charges and stress cost R

    def test_the_audit_r_claim_a_1_to_1_bracket_is_under_1_after_costs(self):
        for d, stop, target in (("LONG", 99.0, 101.0), ("SHORT", 101.0, 99.0)):
            self.assertLess(brackets.economics(d, "MIS", 100.0, stop, target, 1500)["net_r"], 1.0)

    def test_size_fits_the_stressed_loss_inside_the_budget(self):
        q = brackets.size_for_risk("SHORT", "MIS", 100.0, 101.0, 5000.0, 100000)
        self.assertLessEqual(brackets.economics("SHORT", "MIS", 100.0, 101.0, 98.0, q)["stressed_loss"], 5000.0)
        self.assertGreater(brackets.economics("SHORT", "MIS", 100.0, 101.0, 98.0, q + 1)["stressed_loss"], 5000.0)
        self.assertLess(q, 5000)                                                             # the plain distance rule allowed 5,000
        self.assertEqual(brackets.size_for_risk("LONG", "MIS", 100.0, 101.0, 5000.0, 100), 0)  # stop on the wrong side
        self.assertEqual(brackets.size_for_risk("LONG", "MIS", 100.0, 99.0, 5000.0, 30), 30)   # the cap binds


class Volatility(unittest.TestCase):
    def test_wilder_atr_matches_the_engine_self_test(self):
        bars = [bar(0, 10, 11, 9, 10), bar(1, 14, 15, 13, 14), bar(2, 13, 15, 12, 13)]
        self.assertAlmostEqual(brackets.wilder_atr(bars, 2), 3.25)                           # engine: test_wilder_formula_and_gap
        self.assertIsNone(brackets.wilder_atr(bars[:1], 2))

    def test_adaptive_stop_is_beyond_structure_and_volatility(self):
        bars = [bar(i, 100, 100.4, 99.6, 100) for i in range(20)]
        bars[-2] = bar(18, 100, 100.4, 98.8, 100)                                            # a swing low inside the last 6 bars
        a = brackets.adaptive("LONG", 100.0, bars, spread_inr=0.05)
        self.assertLessEqual(a["stop"], 98.8 - 0.05)                                         # beyond the swing low + 1 tick
        self.assertTrue(a["structure_wider"])
        self.assertAlmostEqual(a["target"], execution.round_tick(100 + 2 * (100 - a["stop"]), "down"))
        s = brackets.adaptive("SHORT", 100.0, [bar(i, 100, 100.4, 99.6, 100) for i in range(20)], spread_inr=0.05)
        self.assertGreaterEqual(s["stop"] - 100.0, 100.0 * CONFIG["risk"]["stop_floor"])        # never inside the floor
        self.assertLess(s["target"], 100.0)
        self.assertIsNone(brackets.adaptive("LONG", 100.0, bars[:5]))                         # warm-up

    def test_trail_ratchets_one_way_from_the_next_bar(self):
        history = [bar(i * 900, 100, 100.5, 99.5, 100) for i in range(20)]
        rise = [bar(20 * 900 + i * 900, 100 + i, 101.2 + i, 99.8 + i, 101 + i) for i in range(6)]
        fall = [bar(26 * 900, 105.5, 105.6, 101.0, 101.2)]
        out = brackets.trail_path("LONG", 100.0, 99.0, 120.0, history, history + rise + fall, 20 * 900, 40 * 900,
                                  cfg={**brackets.settings(), "trail_n": 2, "trail_k": 1.0, "trail_after_r": 1.0})
        self.assertGreater(out["trail_moves"], 0)
        self.assertEqual(out["outcome"], "trail_stop")
        self.assertGreater(out["exit"], 100.0)                                               # locked in a profit
        flat = brackets.trail_path("LONG", 100.0, 99.0, 120.0, history, history + [bar(20 * 900, 100, 100.4, 99.6, 100.1)],
                                   20 * 900, 40 * 900)
        self.assertEqual((flat["trail_moves"], flat["outcome"]), (0, "time"))               # not activated before 1R


class Participation(unittest.TestCase):
    def test_a_configured_share_of_each_level_limits_the_fill(self):
        bk = execution.book({"bids": [(100.0, 10), (99.95, 10)], "asks": [(100.05, 10)]}, received_at=T0.timestamp())
        self.assertEqual(execution.simulate("SELL", 20, bk, T0.timestamp())["qty"], 20)        # default: all of it
        with mock.patch.dict(CONFIG, {"execution": {"participation": 0.5}}):
            sim = execution.simulate("SELL", 20, bk, T0.timestamp())
        self.assertEqual((sim["qty"], sim["remaining"], sim["evidence"]["participation"]), (10, 10, 0.5))


class LedgerUse(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.dir.name) / "p.db")
        self.ledger.control("start", T0)

    def tearDown(self):
        self.dir.cleanup()

    def market(self, **kw):
        return {"fresh": True, "exclusions": [], "halted": False, "lower": 50.0, "upper": 200.0, "sector": "E",
                "max_correlation": .1, "adv": 5e9, "multiplier": 1.0, "short_ok": True, "leverage": 5.0, **kw}

    def proposal(self, **kw):
        return {"symbol": "AAA", "direction": "LONG", "entry": 100.0, "stop": 98.93, "target": 103.07, "product": "MIS",
                "expires": (T0 + timedelta(hours=3)).isoformat(), "tier": "T", "strategy": "t", "confidence": .7,
                "features": {}, "bar_time": 1, **kw}

    def test_levels_land_on_the_tick_grid_and_the_plan_is_recorded(self):
        self.assertEqual(self.ledger.entry(self.proposal(), APPROVE, self.market(), T0), "APPROVED")
        p = self.ledger.positions()[0]
        self.assertEqual((p["stop"], p["target"], p["unrounded_levels"]), (98.9, 103.05, [98.93, 103.07]))
        self.assertAlmostEqual(p["planned"]["net_r"], brackets.economics("LONG", "MIS", 100.0, 98.9, 103.05, p["qty"])["net_r"], 4)
        self.assertEqual(p["stressed_loss_inr"], p["planned"]["stressed_loss"])
        r = self.ledger.report()
        self.assertAlmostEqual(r["open_stressed_risk"], p["stressed_loss_inr"])
        self.assertEqual(r["positions"][0]["planned_net_r"], p["planned"]["net_r"])

    def test_a_wide_stop_is_sized_by_its_stressed_loss(self):
        self.ledger.entry(self.proposal(stop=95.0, target=115.0), APPROVE, self.market(), T0)
        p = self.ledger.positions()[0]
        budget = CONFIG["risk"]["initial_nav"] * CONFIG["risk"]["risk_fraction"]
        self.assertLessEqual(p["stressed_loss_inr"], budget)
        self.assertLess(p["qty"], budget / 5.0)                                              # the old rule: budget / distance

    def test_the_open_risk_cap_resizes_a_trade_to_the_room_left_then_refuses(self):
        nav = CONFIG["risk"]["initial_nav"]
        with mock.patch.dict(CONFIG["brackets"], {"open_risk_cap": 0.002}):                  # Rs 2,000 of stressed loss
            self.assertEqual(self.ledger.entry(self.proposal(stop=98.0, target=104.0), APPROVE, self.market(), T0), "APPROVED")
            first = self.ledger.positions()[0]
            self.assertLess(first["qty"], int(CONFIG["risk"]["position_cap"] * nav / 100.0))   # sized down to fit
            self.assertLessEqual(self.ledger.report()["open_stressed_risk"], 0.002 * nav + 0.01)
            res = self.ledger.entry(self.proposal(symbol="BBB", bar_time=2), APPROVE, self.market(), T0)
            self.assertIn("OPEN_RISK_CAP", res)
            self.assertNotIn("MARGIN", res)
            self.assertIn("OPEN_RISK_CAP", self.ledger.pre_vetoes("CCC", T0))                 # no debate for it either
            f = Fleet(self.ledger, object(), judge=lambda p: APPROVE, clock=lambda: T0)
            with mock.patch.object(self.ledger, "stop_guarded", lambda now: False):
                self.assertFalse(f.room_for_entry(self.ledger.report(), T0))                # no market sweep for nothing
        self.assertNotIn("OPEN_RISK_CAP", self.ledger.pre_vetoes("CCC", T0))                  # without a cap: no such veto

    def test_with_the_configured_2_percent_cap_companies_stop_at_the_cap(self):
        nav = CONFIG["risk"]["initial_nav"]
        self.assertEqual(CONFIG["brackets"]["open_risk_cap"], 0.02)
        results = []
        for i in range(40):
            results.append(self.ledger.entry(self.proposal(symbol=f"S{i:02d}", bar_time=i, stop=99.0, target=102.0),
                                             APPROVE, self.market(sector=f"X{i}"), T0))
            if results[-1] != "APPROVED":
                break
        r = self.ledger.report()
        self.assertIn("OPEN_RISK_CAP", results[-1])
        self.assertLessEqual(r["open_stressed_risk"], 0.02 * nav + 0.01)
        self.assertGreater(r["open_stressed_risk"], 0.02 * nav - nav * CONFIG["risk"]["risk_fraction"] * 0.1)
        self.assertLess(len(r["positions"]), 35)                                             # the open-position count never binds


class ShadowRules(unittest.TestCase):
    def test_modes(self):
        cfg = {"rules": {"orb5": "shadow", "failed_rally": True, "gap_fade": False, "failed_high": "paper"}}
        self.assertEqual([short_rules.rule_mode(cfg, k) for k in ("orb5", "failed_rally", "gap_fade", "failed_high")],
                         ["shadow", "paper", "off", "paper"])
        self.assertEqual(short_rules.rule_mode({}, "orb5"), "paper")                        # older configs: true = paper

    def test_shadow_setup_is_recorded_never_signalled_and_never_displaces_the_ema_short(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(Path(d) / "p.db")
            ledger.control("start", T0)
            f = Fleet(ledger, object(), judge=lambda p: APPROVE, clock=lambda: T0)
            sent = []

            async def capture(e):
                sent.append(e)
            f.bus.send = capture
            setup = {"rule": "orb5", "strategy": "Short ORB 15m", "mode": "shadow", "rule_version": "v", "stop_offset": 0.5,
                     "reward_risk": 2.0, "cover_by": T0.replace(hour=11, minute=0).isoformat(), "evidence": {}}
            e = Event("MarketUpdate", "AAA", {"bars": [bar(int(T0.timestamp()) - 900, 100, 100, 99, 99.5)],
                                              "row": {"reasons": []}, "depth": {"bid": 99.5, "ask": 99.55, "spread": .0005}})
            with mock.patch.object(Fleet, "setups_for", lambda s, ev: asyncio.sleep(0, [setup])), \
                    mock.patch.object(fleetmod, "shorts_enabled", lambda: True), \
                    mock.patch.object(fleetmod, "short_allowed", lambda s: True):
                asyncio.run(f.short_rules_signal(e))
                asyncio.run(f.short_rules_signal(e))                                        # same day: recorded once
                self.assertIsNone(asyncio.run(f.short_setup(e)))                            # nothing for the EMA rule to yield to
            self.assertEqual(sent, [])
            with ledger.tx() as db:
                rows = [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind='ShadowCandidate'")]
            self.assertEqual(len(rows), 1)
            self.assertEqual((rows[0]["mode"], rows[0]["entry"], rows[0]["stop"] > 99.5, rows[0]["target"] < 99.5),
                             ("SHADOW", 99.5, True, True))
            self.assertEqual(ledger.report()["fills"], [])

    def test_the_shadow_report_scores_shadow_candidates_and_bracket_policies(self):
        with tempfile.TemporaryDirectory() as d:
            ledger = Ledger(Path(d) / "p.db")
            cdb = sqlite3.connect(Path(d) / "c.db")
            cdb.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, source TEXT)")
            start = int(T0.timestamp())
            for i in range(-30, 8):                                                          # history before, path after
                cdb.execute("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", ("AAA", 15, start + i * 900, 100, 100.6, 99.4, 100, 1, "t"))
            cdb.commit()
            with ledger.tx() as db:
                prop = {"symbol": "AAA", "direction": "LONG", "entry": 100.0, "stop": 99.0, "target": 101.0, "product": "MIS",
                        "expires": (T0 + timedelta(hours=2)).isoformat(), "strategy": "EMA 9/21", "proposal_id": "p1"}
                ledger.event(db, T0, "TradeIntent", "AAA", prop)
                ledger.event(db, T0, "RiskDecision", "AAA", {"vetoes": [], "proposal_id": "p1"})
                ledger.event(db, T0, "ShadowCandidate", "AAA", {"strategy": "Short ORB 15m", "rule": "orb5", "entry": 100.0,
                             "stop": 101.0, "target": 98.0, "expires": (T0 + timedelta(minutes=30)).isoformat(),
                             "would_be_vetoes": []})
            out = shadow.evaluate(Path(d) / "p.db", Path(d) / "c.db")
            bp = out["bracket_policies"]
            self.assertEqual(set(bp["policies"]), {"current", "current_trail", "adaptive", "adaptive_trail"})
            self.assertEqual(bp["policies"]["current"]["n"], 1)
            self.assertLess(bp["current_net_r"]["median"], 1.0)                              # a 1:1 bracket after costs
            self.assertEqual((out["shadow_rules"]["candidates"], out["shadow_rules"]["by_rule"]["Short ORB 15m"]["with_path"]), (1, 1))


if __name__ == "__main__":
    unittest.main()
