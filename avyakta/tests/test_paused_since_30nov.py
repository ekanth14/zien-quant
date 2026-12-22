"""Owner, 7 Dec 2026: strategy and formula additions made after 30 Nov 2026 are paused; the short-direction rules stay
on; the newer front end, data providers and simulator stay as they are. This pins the switches."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import brackets, cnc, cnc_target, models, short_rules   # noqa: E402
from india_terminal.fleet import max_candidate_age                  # noqa: E402
from india_terminal.market import CONFIG                            # noqa: E402


class Paused(unittest.TestCase):
    def test_post_30_nov_strategy_switches_are_off(self):
        b = brackets.settings()
        for k in ("adaptive_bracket", "net_r_gate", "chandelier_trail", "stressed_sizing", "round_levels"):
            self.assertFalse(b[k], k)
        self.assertIsNone(b["open_risk_cap"])
        self.assertFalse(cnc.settings()["lock"])
        t = cnc_target.settings()
        self.assertEqual((t["mode"], t["intraday_mode"]), ("off", "off"))
        self.assertFalse(models.meta_enforced())
        self.assertEqual(max_candidate_age(), 900)

    def test_short_direction_rules_stay_on(self):
        s = CONFIG["short_rules"]
        self.assertTrue(s["enabled"])
        self.assertEqual((s["rules"]["orb5"], s["rules"]["failed_rally"]), ("paper", "paper"))
        self.assertEqual(s["sector_rank_watch"], 3)

    def test_every_paused_switch_records_its_previous_value(self):
        prev = CONFIG["paused_since_30nov"]["previous"]
        self.assertEqual(len(prev), 10)


if __name__ == "__main__":
    unittest.main()
