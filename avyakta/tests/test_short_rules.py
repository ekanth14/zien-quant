"""Morning short setups from the short-strategy dossier (india_terminal/short_rules.py) and how the fleet uses them.
Paper only; no broker, no network. Longs must behave exactly as before."""
import asyncio
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import FakeBroker, _stub_missing    # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import fleet as fleetmod                     # noqa: E402
from india_terminal import short_rules as sr                     # noqa: E402
from india_terminal.directions import LONG, SHORT                # noqa: E402
from india_terminal.fleet import Event, Fleet                    # noqa: E402
from india_terminal.ledger import Ledger                         # noqa: E402
from india_terminal.market import IST                            # noqa: E402
from feature_switches import long_rules_off                       # noqa: E402
setUpModule, tearDownModule = long_rules_off()   # 8 Dec 2026 long rules: tested in test_long_rules

DAY = datetime(2026, 11, 23, tzinfo=IST)                          # a normal Monday session
CFG = {**sr.settings(), "rules": {r: True for r in sr.DEFAULTS["rules"]}}   # every rule, whatever config says


def at(hm, day=DAY):
    h, m = map(int, hm.split(":"))
    return int(day.replace(hour=h, minute=m).timestamp())


def bar(t, o, h, l, c, v=1000.0):
    return {"t": t, "o": o, "h": h, "l": l, "c": c, "v": v}


def yesterday(close=100.0, open_volume=1000.0):
    """Friday's 15-minute bars, flat at `close`, the opening bar with `open_volume`."""
    fri = DAY - timedelta(days=3)
    out, t = [], at("09:15", fri)
    for i in range(25):
        out.append(bar(t + i * 900, close, close + .1, close - .1, close, open_volume if i == 0 else 1000.0))
    return out


def archive_openings(n=14, volume=1000.0):
    out, d = [], DAY - timedelta(days=4)
    while len(out) < n:
        if d.weekday() < 5:
            out.append(bar(at("09:15", d), 100, 100.2, 99.8, 100, volume))
        d -= timedelta(days=1)
    return list(reversed(out))


def daily(n=30, high=105.0, close=100.0):
    out, d = [], DAY - timedelta(days=1)
    while len(out) < n:
        if d.weekday() < 5:
            out.append({"t": at("09:15", d), "o": close, "h": high if len(out) == 5 else close + 1, "l": close - 1, "c": close, "v": 1e6})
        d -= timedelta(days=1)
    return list(reversed(out))


def evaluate(today, now_hm, prev=None, archive=None, days=None, actions=(), cfg=CFG):
    bars = (prev if prev is not None else yesterday()) + today
    return sr.evaluate("ABC", bars, DAY.replace(hour=int(now_hm[:2]), minute=int(now_hm[3:]), second=10), "09:15",
                       archive if archive is not None else archive_openings(), days if days is not None else daily(),
                       actions, cfg)


class Orb(unittest.TestCase):
    def today(self, first_volume=2000.0, second_close=98.9):
        return [bar(at("09:15"), 100.5, 100.8, 99.0, 99.4, first_volume),   # red, 2x the usual opening volume
                bar(at("09:30"), 99.4, 99.6, 98.8, second_close)]

    def test_red_high_volume_opening_then_first_break_is_a_short(self):
        s = evaluate(self.today(), "09:45", prev=yesterday(close=100.5))
        self.assertEqual(s["rule"], "orb5")
        self.assertEqual(s["strategy"], "Short ORB 15m")
        self.assertAlmostEqual(s["evidence"]["opening_rvol"], 2.0)
        self.assertTrue(s["cover_by"].startswith("2026-11-23T11:00"))
        stop, target = sr.bracket(s, 98.85, .006)
        self.assertGreaterEqual(stop - 98.85, 98.85 * .006 - 1e-9)       # never tighter than the app's minimum stop
        self.assertAlmostEqual(98.85 - target, 2 * (stop - 98.85))

    def test_low_opening_volume_green_bar_or_no_break_is_nothing(self):
        self.assertIsNone(evaluate(self.today(first_volume=500.0), "09:45", prev=yesterday(close=100.5)))
        green = [bar(at("09:15"), 99.0, 100.8, 98.9, 99.5, 2000.0), bar(at("09:30"), 99.5, 99.6, 98.5, 98.6)]
        self.assertIsNone(evaluate(green, "09:45", prev=yesterday(close=100.5)))
        self.assertIsNone(evaluate(self.today(second_close=99.2), "09:45", prev=yesterday(close=100.5)))

    def test_needs_fourteen_earlier_openings(self):
        self.assertIsNone(evaluate(self.today(), "09:45", prev=yesterday(close=100.5), archive=archive_openings(10)))

    def test_only_the_first_break_of_the_day(self):
        today = self.today() + [bar(at("09:45"), 98.9, 99.5, 98.7, 99.3), bar(at("10:00"), 99.3, 99.3, 98.6, 98.7)]
        self.assertIsNone(evaluate(today, "10:15", prev=yesterday(close=100.5)))


class Switches(unittest.TestCase):
    def test_a_rule_switched_off_never_fires_and_the_next_rule_is_tried(self):
        today = [bar(at("09:15"), 101.5, 101.9, 100.6, 101.0, 2000.0), bar(at("09:30"), 101.0, 101.1, 100.4, 100.5)]
        self.assertEqual(evaluate(today, "09:45")["rule"], "gap_fade")
        off = {**CFG, "rules": {"gap_fade": False}}
        self.assertEqual(evaluate(today, "09:45", cfg=off)["rule"], "orb5")
        self.assertIsNone(evaluate(today, "09:45", cfg={**CFG, "rules": {"gap_fade": False, "orb5": False}}))
        self.assertIsNone(evaluate(today, "09:45", cfg={**CFG, "enabled": False}))


class GapFade(unittest.TestCase):
    def today(self, open_=101.0):
        return [bar(at("09:15"), open_, open_ + .4, open_ - 1.0, open_ - .5, 500.0),
                bar(at("09:30"), open_ - .5, open_ - .4, open_ - 1.3, open_ - 1.2)]

    def test_small_gap_up_red_bar_and_break_targets_the_previous_close(self):
        s = evaluate(self.today(), "09:45")
        self.assertEqual(s["rule"], "gap_fade")
        self.assertEqual(s["target_level"], 100.0)
        self.assertAlmostEqual(s["stop_level"], 101.4 + sr.TICK)

    def test_target_at_or_above_the_entry_is_refused(self):
        s = evaluate(self.today(), "09:45")
        self.assertIsNone(sr.bracket(s, 99.9, .006))                     # previous close 100 is above a 99.9 sale

    def test_large_gap_or_ex_date_is_nothing(self):
        self.assertIsNone(evaluate(self.today(open_=103.0), "09:45"))   # 3 % gap: news, not faded
        self.assertNotEqual((evaluate(self.today(), "09:45", actions=[{"date": "2026-11-23", "kind": "dividend"}]) or {}).get("rule"),
                            "gap_fade")

    def test_gap_fade_valid_bracket(self):
        today = [bar(at("09:15"), 101.5, 101.9, 100.6, 101.0, 500.0), bar(at("09:30"), 101.0, 101.1, 100.4, 100.5)]
        s = evaluate(today, "09:45")
        self.assertEqual(s["rule"], "gap_fade")
        stop, target = sr.bracket(s, 100.45, .006)
        self.assertEqual(target, 100.0)
        self.assertAlmostEqual(stop, 101.9 + sr.TICK)


class FailedRally(unittest.TestCase):
    def test_rally_above_vwap_then_close_below_previous_low(self):
        today = [bar(at("09:15"), 100, 100.3, 99.8, 100.1, 5000),
                 bar(at("09:30"), 100.1, 101.6, 101.0, 101.5, 1000),      # closes 09:45, >1 % above VWAP: armed
                 bar(at("09:45"), 101.5, 101.8, 100.9, 100.8, 1000)]      # closes below the previous low: trigger
        s = evaluate(today, "10:00", prev=yesterday(close=100.0))
        self.assertEqual(s["rule"], "failed_rally")
        self.assertAlmostEqual(s["stop_level"], 101.8 + sr.TICK)
        self.assertLess(s["target_level"], 100.8)
        stop, target = sr.bracket(s, 100.75, .006)
        self.assertLess(target, 100.75)

    def test_not_before_the_thirty_minute_wait(self):
        today = [bar(at("09:15"), 100, 102, 99.8, 101.9, 5000), bar(at("09:30"), 101.9, 102, 101.0, 100.9)]
        self.assertNotEqual((evaluate(today, "09:45") or {}).get("rule"), "failed_rally")


class FailedHigh(unittest.TestCase):
    def test_break_above_the_twenty_session_high_that_fails(self):
        today = [bar(at("09:15"), 104.0, 105.5, 103.9, 105.2, 500),       # above the 105 high of 20 sessions
                 bar(at("09:30"), 105.2, 105.3, 104.2, 104.4, 500)]       # back below: the breakout failed
        s = evaluate(today, "09:45", prev=yesterday(close=104.0))
        self.assertEqual(s["rule"], "failed_high")
        self.assertAlmostEqual(s["stop_level"], 105.5 + sr.TICK)


class Window(unittest.TestCase):
    def test_nothing_from_bars_after_10_45_or_on_special_sessions(self):
        today = [bar(at("09:15"), 101.5, 101.9, 100.6, 101.0, 500.0)]
        t = at("09:30")
        for i in range(5):
            today.append(bar(t + i * 900, 101.0, 101.1, 100.7, 100.8))
        today.append(bar(at("10:45"), 100.8, 100.9, 100.3, 100.4))       # closes 11:00: too late
        self.assertIsNone(evaluate(today, "11:00"))
        with mock.patch.dict(sr.CONFIG["calendar"]["special"], {"2026-11-23": ["09:00", "09:15", "15:30"]}):
            self.assertIsNone(evaluate([bar(at("09:15"), 101.5, 101.9, 100.6, 101.0, 500.0),
                                        bar(at("09:30"), 101.0, 101.1, 100.4, 100.5)], "09:45"))

    def test_bars_with_a_gap_are_not_used(self):
        today = [bar(at("09:15"), 101.5, 101.9, 100.6, 101.0, 500.0), bar(at("09:45"), 101.0, 101.1, 100.4, 100.5)]
        self.assertIsNone(evaluate(today, "10:00"))


class RiskOffWatch(unittest.TestCase):
    def test_only_risk_off_intraday_shortable_rows_flagged_short_only(self):
        rows = [{"symbol": "A", "tier": "POTENTIAL", "reasons": ["risk_off"]},
                {"symbol": "B", "tier": "TREND", "reasons": ["risk_off"]},
                {"symbol": "C", "tier": "POTENTIAL", "reasons": ["risk_off", "illiquid"]},
                {"symbol": "D", "tier": "SHORT_TERM", "reasons": ["risk_off"]},
                {"symbol": "E", "tier": "SHORT_TERM", "reasons": ["risk_off"]}]
        out = sr.risk_off_watch(rows, {"E"}, 5, lambda s: s != "D")
        self.assertEqual([r["symbol"] for r in out], ["A"])
        self.assertTrue(out[0]["short_only"])
        self.assertEqual(out[0]["reasons"], [])


NOW = DAY.replace(hour=9, minute=45, second=10)


class FleetUse(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.ledger.control("start", NOW)
        self.fleet = Fleet(self.ledger, FakeBroker(), judge=lambda p: {"verdict": "APPROVE", "conviction": 8}, clock=lambda: NOW)
        self.sent = []

        async def capture(event):
            self.sent.append(event)
        self.fleet.bus.send = capture
        self.store = {"entries.json": {"shorts": True}}
        self.patches = [mock.patch.object(fleetmod.service, "read", lambda name, default=None: self.store.get(name, default)),
                        mock.patch.object(sr, "settings", lambda: CFG),
                        mock.patch.object(fleetmod.service, "records",
                                          lambda symbol, interval, limit=0: archive_openings() if interval == "15m" else daily())]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def update(self, today, row=None, depth=None):
        values = {"bars": yesterday() + today, "row": row or {"tier": "POTENTIAL", "sector": "Energy", "reasons": [], "log_turnover": 22.0},
                  "depth": depth or {"bid": 100.45, "ask": 100.5, "spread": .0005, "depth": 1e9, "imbalance": -.4}}
        return Event("MarketUpdate", "ABC", values)

    GAP = [bar(at("09:15"), 101.5, 101.9, 100.6, 101.0, 500.0), bar(at("09:30"), 101.0, 101.1, 100.4, 100.5)]

    def test_short_rules_bot_signals_the_setup(self):
        asyncio.run(self.fleet.short_rules_signal(self.update(self.GAP)))
        self.assertEqual(len(self.sent), 1)
        v = self.sent[0].values
        self.assertEqual((v["direction"], v["strategy"]), (SHORT, "Short gap fade"))

    def test_no_setup_signals_when_shorts_are_off(self):
        self.store["entries.json"] = {"shorts": False}
        asyncio.run(self.fleet.short_rules_signal(self.update(self.GAP)))
        self.assertEqual(self.sent, [])

    def test_intent_uses_the_setup_levels_and_covers_by_11(self):
        e = self.update(self.GAP)
        setup = asyncio.run(self.fleet.short_setup(e))
        sig = Event("Signal", "ABC", {**e.values, "strategy": setup["strategy"], "confidence": .65, "direction": SHORT, "short_setup": setup})
        asyncio.run(self.fleet.intent(sig))
        p = self.sent[-1].values["proposal"]
        self.assertEqual((p["direction"], p["product"], p["entry"], p["target"]), (SHORT, "MIS", 100.45, 100.0))
        self.assertAlmostEqual(p["stop"], 101.95)
        self.assertTrue(p["expires"].startswith("2026-11-23T11:00"))
        self.assertEqual(p["setup"]["rule"], "gap_fade")

    def test_invalid_setup_at_the_live_price_is_dropped(self):
        e = self.update(self.GAP, depth={"bid": 99.95, "ask": 100.0, "spread": .0005, "depth": 1e9})
        setup = asyncio.run(self.fleet.short_setup(e))
        sig = Event("Signal", "ABC", {**e.values, "strategy": setup["strategy"], "confidence": .65, "direction": SHORT, "short_setup": setup})
        asyncio.run(self.fleet.intent(sig))
        self.assertEqual(self.sent, [])

    def test_long_signal_on_a_short_only_row_is_dropped_but_long_rows_unchanged(self):
        e = self.update(self.GAP, row={"tier": "POTENTIAL", "sector": "Energy", "reasons": [], "log_turnover": 22.0, "short_only": True})
        asyncio.run(self.fleet.intent(Event("Signal", "ABC", {**e.values, "strategy": "EMA 9/21", "confidence": .7, "direction": LONG})))
        self.assertEqual(self.sent, [])
        e = self.update(self.GAP)
        asyncio.run(self.fleet.intent(Event("Signal", "ABC", {**e.values, "strategy": "EMA 9/21", "confidence": .7, "direction": LONG})))
        p = self.sent[-1].values["proposal"]
        self.assertEqual((p["direction"], p["entry"]), (LONG, 100.5))
        self.assertNotIn("setup", p)
        self.assertTrue(p["expires"].startswith("2026-11-23T15:00"))

    def test_ema_short_steps_aside_for_a_setup_on_the_same_bar(self):
        e = self.update(self.GAP)                                         # 27 bars: enough for the EMA rule
        with mock.patch.object(fleetmod.indicators, "ema", side_effect=lambda c, n: [0] * (len(c) - 2) + ([200, 150] if n == 9 else [300, 300])):
            asyncio.run(self.fleet.analyst(e))
        self.assertEqual(self.sent, [])                                   # no EMA short ...
        asyncio.run(self.fleet.short_rules_signal(e))
        self.assertEqual(self.sent[-1].values["strategy"], "Short gap fade")   # ... the setup trades the bar


if __name__ == "__main__":
    unittest.main()
