"""Risk gate rules, and parity with the OCaml shadow implementation when it is built."""
import os
import random
import unittest
import unittest.mock

from . import risk_gate as gate
from .market import CONFIG

REQUIRE = os.environ.get("ZIEN_REQUIRE_OCAML") == "1"
BASE = {"capital": 1_000_000, "risk_pct": 0.005, "entry": 1000.0, "stop": 960.0, "target": 1100.0,
        "atr": 25.0, "adv_value": 5e9}


class RiskGateRules(unittest.TestCase):
    def test_risk_based_size(self):
        r = gate.evaluate(BASE)
        self.assertEqual(r["decision"], "APPROVE")
        # 5,000 risk / (40 + 2 fees) per share = 119 shares
        self.assertEqual(r["qty"], 119)
        self.assertEqual(r["binding"], "risk")

    def test_position_cap_binds(self):
        r = gate.evaluate({**BASE, "risk_pct": 0.05})
        self.assertEqual(r["binding"], "position_cap")
        self.assertEqual(r["qty"], 150)

    def test_liquidity_binds(self):
        r = gate.evaluate({**BASE, "adv_value": 5_000_000})
        self.assertEqual((r["binding"], r["qty"]), ("liquidity", 50))

    def test_rejections_are_listed_in_rule_order(self):
        r = gate.evaluate({**BASE, "stop": 999.0, "target": 1001.0, "open_positions": 5})
        self.assertEqual(r["decision"], "REJECT")
        self.assertEqual(r["qty"], 0)
        self.assertEqual(r["reasons"], ["STOP_TOO_TIGHT", "REWARD_RISK_BELOW_MIN", "MAX_OPEN_POSITIONS"])

    def test_invalid_geometry_and_circuit_breaker(self):
        r = gate.evaluate({**BASE, "stop": 1010.0, "daily_loss_pct": 0.05})
        self.assertIn("STOP_NOT_BELOW_ENTRY", r["reasons"])
        self.assertIn("DAILY_LOSS_LIMIT", r["reasons"])

    def test_warnings(self):
        r = gate.evaluate({**BASE, "stop": 990.0, "target": 1040.0, "adv_value": 0})
        self.assertIn("STOP_INSIDE_HALF_ATR", r["warnings"])
        self.assertIn("NO_LIQUIDITY_DATA", r["warnings"])

    def test_encode_roundtrip_matches_ocaml_protocol(self):
        line = gate.encode({**BASE, "open_positions": 2})
        self.assertIn("open_positions=2", line)
        parsed = gate.parse_output("decision=REJECT qty=0 notional=0 risk_amount=0 rr=0.5 binding=none reasons=A,B warnings=-")
        self.assertEqual(parsed["reasons"], ["A", "B"])
        self.assertEqual(parsed["warnings"], [])

    def test_kelly(self):
        self.assertEqual(gate.kelly([0.1, -0.05])["status"], "INSUFFICIENT_TRADES")
        k = gate.kelly([0.04] * 20 + [-0.02] * 20)
        self.assertAlmostEqual(k["full_kelly"], 0.25)
        self.assertAlmostEqual(k["half_kelly_capped"], 0.125)


class OcamlShadow(unittest.TestCase):
    def test_binary_present_when_required(self):
        if REQUIRE:
            self.assertIsNotNone(gate.binary(), "OCaml risk gate was not built")

    @unittest.skipUnless(gate.binary(), "OCaml risk gate not built")
    def test_randomised_parity(self):
        rng = random.Random(42)
        plans = []
        for _ in range(500):
            entry = rng.uniform(5, 5000)
            plans.append({
                "capital": rng.choice([0, 50_000, 300_000, 2_000_000]), "risk_pct": rng.uniform(0.001, 0.03),
                "entry": entry, "stop": entry * rng.uniform(0.7, 1.02), "target": entry * rng.uniform(0.98, 1.5),
                "atr": entry * rng.uniform(0, 0.06), "adv_value": rng.choice([0, 1e6, 1e8, 5e10]),
                "max_position_pct": rng.uniform(0.05, 0.3), "max_participation": rng.uniform(0.001, 0.05),
                "open_positions": rng.randint(0, 6), "max_open": 5, "daily_loss_pct": rng.uniform(0, 0.05),
                "fee_per_side": 0.001, "min_rr": 1.5,
            })
        ml = gate.run_ocaml(plans)
        self.assertEqual(len(ml), len(plans))
        for plan, out in zip(plans, ml):
            self.assertEqual(gate.compare(gate.evaluate(plan), out), [], plan)

    @unittest.skipUnless(gate.binary(), "OCaml risk gate not built")
    def test_bad_input_is_reported_not_guessed(self):
        out = gate.run_ocaml([{"entry": float("nan")}])
        self.assertIn("error", out[0])


class ApprovedOrders(unittest.TestCase):
    """At Rs 100 with a stop at 98 and Rs 10 lakh, the position limit allows 1,500 shares."""
    ORDER = {"entry": 100, "stop": 98.0, "target": 106, "qty": 1500, "nav": 1_000_000, "cash": 1e6, "adv": 1e9, "open": 0}

    @unittest.skipUnless(gate.binary(), "OCaml risk gate not built")
    def test_blocks_each_broken_limit(self):
        cases = [({}, "-"), ({"qty": 1501}, "POSITION_CAP"), ({"stop": 95.0}, "RISK"), ({"adv": 1e7}, "LIQUIDITY"), ({"cash": 149_999}, "CASH"),
                 ({"open": CONFIG["risk"]["open_cap"]}, "OPEN_CAP"), ({"stop": 99.5}, "STOP_FLOOR"), ({"target": 100}, "BRACKET"), ({"stop": 0}, "BRACKET,RISK"),
                 ({"qty": 0}, "QUANTITY"), ({"qty": 10.5}, "QUANTITY")]
        found = gate.check_orders([{**self.ORDER, **change} for change, _ in cases], CONFIG["risk"], timeout=15)
        self.assertEqual([v["detail"] for v in found], [detail for _, detail in cases])
        self.assertEqual([v["status"] for v in found], ["agree"] + ["blocked"] * (len(cases) - 1))
        odd = gate.check_orders([{**self.ORDER, "nav": float("nan")}], CONFIG["risk"], timeout=15)[0]
        self.assertEqual((odd["status"], odd["qty"]), ("unavailable", 1500))

    def test_no_answer_is_unavailable(self):
        for binary in (None, gate.OCAML_DIR / "missing"):
            with unittest.mock.patch.object(gate, "binary", return_value=binary):
                self.assertEqual([v["status"] for v in gate.check_orders([self.ORDER] * 2, CONFIG["risk"])], ["unavailable"] * 2)


if __name__ == "__main__":
    unittest.main()
