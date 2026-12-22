"""Deterministic checks for the paper-only trading agent: indicators, gates, plans and replay."""

import math
import unittest
from datetime import datetime, timedelta, timezone

try:
    from marketscope import trading_agent as ta
except ImportError:
    import trading_agent as ta


IST = timezone(timedelta(hours=5, minutes=30))
DAY_OPEN = datetime(2026, 11, 23, 9, 15, tzinfo=IST).timestamp()


def make_bars(closes, *, start=DAY_OPEN, step=300, volumes=None, spread=0.4):
    bars = []
    previous = closes[0]
    for i, close in enumerate(closes):
        opening = previous
        bars.append({
            "t": int(start + i * step), "o": opening,
            "h": max(opening, close) + spread, "l": min(opening, close) - spread, "c": close,
            "v": float(volumes[i]) if volumes else 1000.0, "closed": True,
        })
        previous = close
    return bars


def base_then_rally():
    """Fixture: a sideways base followed by an accelerating rally with rising MACD momentum.

    A steady straight-line drift is not used because its MACD histogram flattens, so the
    'rising momentum' rule correctly fails there. This shape is a test fixture chosen so the
    long rules are exercised; it is not evidence of profitability.
    """
    base = [100 + 0.3 * math.sin(i * 1.3) for i in range(80)]
    rally = [100 + 0.12 * (k + 1) ** 1.2 + 0.5 * math.sin(k * 2.1) for k in range(40)]
    return base + rally


MORNING = datetime(2026, 11, 23, 11, 0, tzinfo=IST)  # inside the intraday entry window


class IndicatorTests(unittest.TestCase):
    def test_sma_and_ema_seeds_are_exact(self):
        values = [1.0, 2.0, 3.0, 4.0, 5.0]
        self.assertEqual(ta._sma(values, 3)[2:], [2.0, 3.0, 4.0])
        self.assertAlmostEqual(ta._ema([10.0] * 30, 9)[-1], 10.0)

    def test_rsi_is_100_on_pure_gains_and_50_on_flat_prices(self):
        rising = [float(i) for i in range(30)]
        self.assertEqual(ta._rsi(rising, 14)[-1], 100.0)
        self.assertEqual(ta._rsi([5.0] * 30, 14)[-1], 50.0)

    def test_macd_histogram_is_positive_in_a_steady_uptrend(self):
        _, _, hist = ta._macd(base_then_rally())
        self.assertGreater(hist[-1], 0)

    def test_session_vwap_restarts_each_ist_day(self):
        day_one = make_bars([100.0, 100.0], step=300)
        day_two_start = datetime(2026, 11, 24, 9, 15, tzinfo=IST).timestamp()
        day_two = make_bars([200.0], start=day_two_start)
        vwap = ta._session_vwap(day_one + day_two)
        # Typical price equals the close here (symmetric high/low), so VWAP is the close on each day.
        self.assertAlmostEqual(vwap[1], 100.0, places=6)
        self.assertAlmostEqual(vwap[2], 200.0, places=6)

    def test_atr_of_constant_range_equals_that_range(self):
        bars = make_bars([100.0] * 40, spread=0.5)
        self.assertAlmostEqual(ta._atr(bars, 14)[-1], 1.0, places=6)

    def test_swing_pivots_detect_a_clear_peak(self):
        # Explicit wicks: the peak's high must strictly exceed its neighbours' highs.
        highs_in = [101, 102, 103, 112, 103, 102, 101]
        bars = [{"t": int(DAY_OPEN + i * 300), "o": h - 0.5, "h": float(h), "l": h - 1.5, "c": h - 0.5, "v": 1000.0}
                for i, h in enumerate(highs_in)]
        highs, _ = ta.swing_points(bars, 2, 2)
        self.assertEqual([i for i, _ in highs], [3])


class GateTests(unittest.TestCase):
    MIS_TIME = datetime(2026, 11, 23, 11, 0, tzinfo=IST)

    def test_delivery_shorts_are_always_refused(self):
        result = ta.short_permission(product="CNC", now=self.MIS_TIME, mis_eligible=True, broker_allows_short=True)
        self.assertFalse(result["allowed"])
        self.assertTrue(any("Delivery (CNC)" in reason for reason in result["blocking"]))

    def test_overnight_equity_shorts_are_refused(self):
        result = ta.short_permission(product="NRML", now=self.MIS_TIME, mis_eligible=True, broker_allows_short=True)
        self.assertFalse(result["allowed"])
        self.assertTrue(any("Overnight" in reason for reason in result["blocking"]))

    def test_intraday_short_needs_broker_permission_and_eligibility(self):
        ok = ta.short_permission(product="MIS", now=self.MIS_TIME, mis_eligible=True, broker_allows_short=True)
        self.assertTrue(ok["allowed"], ok)
        no_broker = ta.short_permission(product="MIS", now=self.MIS_TIME, mis_eligible=True, broker_allows_short=False)
        not_eligible = ta.short_permission(product="MIS", now=self.MIS_TIME, mis_eligible=False, broker_allows_short=True)
        self.assertFalse(no_broker["allowed"])
        self.assertFalse(not_eligible["allowed"])

    def test_intraday_entries_stop_after_the_cutoff(self):
        late = datetime(2026, 11, 23, 14, 45, tzinfo=IST)
        result = ta.short_permission(product="MIS", now=late, mis_eligible=True, broker_allows_short=True)
        self.assertFalse(result["allowed"])


class DecisionTests(unittest.TestCase):
    def test_rally_with_volume_expansion_gives_an_actionable_long_plan(self):
        bars = make_bars(base_then_rally(), volumes=[1000] * 119 + [3000])
        decision = ta.decide(bars, product="MIS", now=MORNING, symbol="TEST")
        self.assertEqual(decision["signal"], "LONG", decision)
        plan = decision["plan"]
        self.assertLess(plan["stop"], plan["entry_reference"])
        self.assertGreater(plan["target"], plan["entry_reference"])
        self.assertGreaterEqual(plan["reward_to_risk"], ta.MIN_RR)
        self.assertEqual(decision["execution"], "paper_only: no broker order is placed")

    def test_flat_market_produces_no_signal(self):
        bars = make_bars([100.0 + 0.2 * math.sin(i) for i in range(120)])
        decision = ta.decide(bars, product="MIS", now=datetime.fromtimestamp(bars[-1]["t"], IST))
        self.assertEqual(decision["signal"], "NONE")
        self.assertFalse(decision["actionable"])

    def test_llm_can_veto_but_never_create_a_trade(self):
        bars = make_bars(base_then_rally(), volumes=[1000] * 119 + [3000])
        vetoed = ta.decide(bars, product="MIS", now=MORNING,
                           llm_review=lambda _: {"status": "ok", "verdict": "veto", "reason": "stretched"})
        self.assertFalse(vetoed["actionable"])
        self.assertTrue(any("vetoed" in reason for reason in vetoed["blocking"]))
        flat = make_bars([100.0 + 0.2 * math.sin(i) for i in range(120)])
        agreed = ta.decide(flat, product="MIS", now=datetime.fromtimestamp(flat[-1]["t"], IST),
                           llm_review=lambda _: {"status": "ok", "verdict": "agree", "reason": ""})
        self.assertEqual(agreed["signal"], "NONE")

    def test_llm_review_refuses_non_local_hosts_without_network_access(self):
        result = ta.ollama_review({"x": 1}, host="http://example.com:11434")
        self.assertEqual(result["status"], "unavailable")


class PlanAndTrailingTests(unittest.TestCase):
    def test_trailing_stop_only_moves_in_favour_and_after_one_r(self):
        position = {"side": "LONG", "entry": 100.0, "stop": 98.0, "risk": 2.0, "extreme": 100.0,
                    "atr": 1.0, "trailed": False}
        ta._advance_trailing(position, {"h": 101.0, "l": 99.5})
        self.assertEqual(position["stop"], 98.0)  # 1 point of profit is below 1R
        ta._advance_trailing(position, {"h": 104.0, "l": 103.0})
        self.assertEqual(position["stop"], 102.0)  # extreme 104 minus 2 ATR
        ta._advance_trailing(position, {"h": 103.0, "l": 101.0})
        self.assertEqual(position["stop"], 102.0)  # a pullback never lowers the stop

    def test_stop_is_checked_before_target_within_one_candle(self):
        position = {"side": "LONG", "entry": 100.0, "stop": 99.0, "target": 102.0, "trailed": False}
        price, reason = ta._check_exit(position, {"o": 100.0, "h": 103.0, "l": 98.5})
        self.assertEqual((price, reason), (99.0, "STOP"))

    def test_short_plan_places_stop_above_entry_and_target_below(self):
        f = ta.compute_features(make_bars([100.0 - 0.12 * i + 0.6 * math.sin(i / 2.0) for i in range(120)]))
        plan = ta.build_plan(f, "SHORT")
        self.assertIsNotNone(plan)
        self.assertGreater(plan["stop"], plan["entry_reference"])
        self.assertLess(plan["target"], plan["entry_reference"])


class ReplayTests(unittest.TestCase):
    def test_intraday_replay_has_no_position_held_overnight(self):
        bars = []
        for day in range(3):
            start = DAY_OPEN + day * 86400
            day_closes = [100 + 0.12 * i + 0.6 * math.sin(i / 2.0) + day for i in range(75)]
            bars += make_bars(day_closes, start=start)
        result = ta.replay(bars, side_mode="LONG", product="MIS")
        self.assertEqual(result["mode"], "HYPOTHETICAL_REPLAY")
        for trade in result["trades"]:
            self.assertEqual(trade["entry_time"][:10], trade["exit_time"][:10], trade)
            self.assertIn(trade["exit_reason"], {"STOP", "TRAILING STOP", "TARGET", "INTRADAY SQUARE-OFF",
                                                 "SIGNAL DECAY", "END OF DATA", "TIME STOP"})

    def test_shorts_are_never_simulated_without_permission(self):
        bars = make_bars([100.0 - 0.12 * i + 0.6 * math.sin(i / 2.0) for i in range(180)])
        result = ta.replay(bars, side_mode="SHORT", product="MIS", mis_eligible=True, broker_allows_short=False)
        self.assertEqual(result["trades"], [])

    def test_summary_fields_are_consistent_when_there_are_no_trades(self):
        bars = make_bars([100.0 + 0.2 * math.sin(i) for i in range(120)])
        result = ta.replay(bars, side_mode="BOTH", product="MIS")
        self.assertEqual(result["summary"]["trade_count"], 0)
        self.assertIsNone(result["summary"]["win_rate_pct"])
        self.assertEqual(result["summary"]["compounded_return_pct"], 0.0)


if __name__ == "__main__":
    unittest.main()
