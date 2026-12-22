"""Fleet-level tests: how the paper bots choose a direction, the bid/ask side, and the short switch. Paper only; no broker, no network."""
import asyncio
import math
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _stub_missing(*names):
    """Heavy numeric libraries are installed in the app's own venv; where one is absent (a bare CI box) a stub lets the
    import succeed. The bot logic under test here never calls them."""
    import importlib
    from unittest import mock as _mock
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = _mock.MagicMock()


_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import fleet as fleetmod                              # noqa: E402
from india_terminal.fleet import Event, Fleet                             # noqa: E402
from india_terminal.ledger import Ledger                                  # noqa: E402
from india_terminal.market import IST                                     # noqa: E402
from feature_switches import long_rules_off                       # noqa: E402
setUpModule, tearDownModule = long_rules_off()   # 8 Dec 2026 long rules: tested in test_long_rules

NOW = datetime(2026, 11, 23, 10, 30, tzinfo=IST)


def bars(trend, n=80):
    out, price, t0 = [], 1000.0, int(NOW.timestamp()) - n * 900
    for i in range(n):
        o = price
        price = price * (1 + trend + (0.002 if i % 2 else -0.002))
        out.append({"t": t0 + i * 900, "o": o, "h": max(o, price) * 1.001, "l": min(o, price) * .999, "c": price, "v": 1000})
    return out


class FakeBroker:
    def depth(self, ticker):
        return {"bid": 999.9, "ask": 1000.1, "spread": .0002, "depth": 1e9, "imbalance": -.4, "lower": 800.0, "upper": 1200.0}

    def quotes(self, tickers):
        return {t: {"stamp": NOW.timestamp()} for t in tickers}

    def halted(self):
        return False


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.ledger.control("start", NOW)
        self.fleet = Fleet(self.ledger, FakeBroker(), judge=lambda p: {"verdict": "APPROVE", "conviction": 8}, clock=lambda: NOW)
        self.sent = []

        async def capture(event):
            self.sent.append(event)
        self.fleet.bus.send = capture
        self.store = {}
        self.patches = [mock.patch.object(fleetmod.service, "read", lambda name, default=None: self.store.get(name, default))]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def event(self, trend, **extra):
        b = bars(trend)
        values = {"bars": b, "row": {"tier": "LIQUID", "sector": "Energy", "reasons": [], "log_turnover": 22.0},
                  "depth": FakeBroker().depth("x"), **extra}
        return Event("MarketUpdate", "RELIANCE", values)

    def run_(self, coro):
        return asyncio.run(coro)


class Signals(Harness):
    def test_short_signal_only_when_switched_on(self):
        e = self.event(-0.004)
        self.run_(self.fleet.analyst(e))
        self.assertEqual(self.sent, [])                                   # shorts are OFF by default
        self.store["entries.json"] = {"shorts": True}
        self.run_(self.fleet.analyst(e))
        self.assertEqual([(x.kind, x.values["direction"]) for x in self.sent], [("Signal", "SHORT")])

    def test_uptrend_still_signals_long_and_never_short(self):
        self.store["entries.json"] = {"shorts": True}
        self.run_(self.fleet.analyst(self.event(0.004)))
        self.assertEqual([x.values["direction"] for x in self.sent], ["LONG"])


class Intent(Harness):
    def signal_event(self, direction, **extra):
        e = self.event(0.0)
        return Event("Signal", "RELIANCE", {**e.values, "strategy": "EMA 9/21", "confidence": .75, "direction": direction, **extra})

    def test_short_intent_sells_at_the_bid_with_stop_above_and_target_below(self):
        self.store["entries.json"] = {"shorts": True}
        self.run_(self.fleet.intent(self.signal_event("SHORT")))
        p = self.sent[-1].values["proposal"]
        self.assertEqual((p["direction"], p["product"], p["entry"]), ("SHORT", "MIS", 999.9))
        self.assertGreater(p["stop"], p["entry"])
        self.assertLess(p["target"], p["entry"])

    def test_short_is_forced_intraday_even_if_a_signal_asks_for_delivery(self):
        self.store["entries.json"] = {"shorts": True}
        self.run_(self.fleet.intent(self.signal_event("SHORT", product="CNC")))
        self.assertEqual(self.sent[-1].values["proposal"]["product"], "MIS")

    def test_long_intent_unchanged_buys_at_the_ask(self):
        self.run_(self.fleet.intent(self.signal_event("LONG")))
        p = self.sent[-1].values["proposal"]
        self.assertEqual((p["direction"], p["entry"]), ("LONG", 1000.1))
        self.assertLess(p["stop"], p["entry"])
        self.assertGreater(p["target"], p["entry"])

    def test_signal_without_a_direction_is_a_long(self):
        e = self.signal_event("LONG")
        del e.values["direction"]
        self.run_(self.fleet.intent(e))
        self.assertEqual(self.sent[-1].values["proposal"]["direction"], "LONG")

    def test_short_intent_dropped_when_switch_is_off(self):
        self.run_(self.fleet.intent(self.signal_event("SHORT")))
        self.assertEqual(self.sent, [])

    def test_entry_pause_blocks_both_directions(self):
        self.store["entries.json"] = {"paused": True, "shorts": True}
        self.run_(self.fleet.intent(self.signal_event("SHORT")))
        self.run_(self.fleet.intent(self.signal_event("LONG")))
        self.assertEqual(self.sent, [])


class ShortEligibility(unittest.TestCase):
    def test_fails_closed(self):
        with mock.patch.object(fleetmod.leverage, "status", return_value={"status": "ready", "eligible": {"RELIANCE": {}}}):
            self.assertTrue(fleetmod.short_allowed("RELIANCE"))
            self.assertFalse(fleetmod.short_allowed("TINYCO"))
        with mock.patch.object(fleetmod.leverage, "status", return_value={"status": "stale", "eligible": {"RELIANCE": {}}}):
            self.assertFalse(fleetmod.short_allowed("RELIANCE"))
        with mock.patch.object(fleetmod.leverage, "status", side_effect=OSError("boom")):
            self.assertFalse(fleetmod.short_allowed("RELIANCE"))


class ManualOrders(Harness):
    def setUp(self):
        super().setUp()
        row = {"symbol": "RELIANCE", "tier": "LIQUID", "sector": "Energy", "reasons": [], "log_turnover": 22.0}
        self.store["controls.json"] = {"session_date": NOW.date().isoformat(), "symbols": {"RELIANCE": {"surveillance": False, "circuit_locked": False}}}
        for p in (mock.patch.object(fleetmod.service, "scan_cached", return_value={"rows": [row]}),
                  mock.patch.object(fleetmod, "short_allowed", return_value=True),
                  mock.patch.object(fleetmod.observations, "max_correlation", return_value=None)):
            p.start()
            self.patches.append(p)

    def cmd(self, kind, **payload):
        return {"id": 1, "kind": kind, "actor": "admin", "payload": {"symbol": "RELIANCE", "inr": 100000, "stop_pct": .01, "target_pct": .03,
                                                                       "product": "MIS", **payload}}

    def test_manual_short_sells_then_covers_with_the_matching_prices(self):
        msg = self.run_(fleetmod.manual_open(self.fleet, self.cmd("MANUAL_SHORT")))
        self.assertTrue(msg.startswith("Shorted"), msg)
        pos = self.ledger.report()["positions"][0]
        self.assertEqual((pos["direction"], pos["entry"]), ("SHORT", 999.9))
        msg = self.run_(fleetmod.manual_close(self.fleet, self.cmd("CLOSE")))
        self.assertTrue(msg.startswith("Closed short"), msg)
        t = self.ledger.report()["trades"][0]
        self.assertEqual((t["direction"], t["exit"], t["reason"]), ("SHORT", 1000.1, "manual_close"))   # covered at the ask
        self.assertLess(t["gross"], 0)                                                                   # sold at the bid, bought at the ask

    def test_manual_short_in_delivery_is_forced_to_intraday(self):
        self.run_(fleetmod.manual_open(self.fleet, self.cmd("MANUAL_SHORT", product="CNC")))
        self.assertEqual(self.ledger.report()["positions"][0]["product"], "MIS")

    def test_manual_short_refused_when_not_shortable(self):
        with mock.patch.object(fleetmod, "short_allowed", return_value=False):
            msg = self.run_(fleetmod.manual_open(self.fleet, self.cmd("MANUAL_SHORT")))
        self.assertIn("SHORT_NOT_ALLOWED", msg)
        self.assertEqual(self.ledger.report()["positions"], [])

    def test_manual_short_with_an_impossible_target_is_refused(self):
        msg = self.run_(fleetmod.manual_open(self.fleet, self.cmd("MANUAL_SHORT", target_pct=1.2)))
        self.assertIn("refused", msg)
        self.assertEqual(self.ledger.report()["positions"], [])

    def test_manual_buy_is_unchanged(self):
        msg = self.run_(fleetmod.manual_open(self.fleet, self.cmd("MANUAL_BUY")))
        self.assertTrue(msg.startswith("Bought"), msg)
        self.assertEqual(self.ledger.report()["positions"][0]["entry"], 1000.1)       # long buys at the ask
        self.assertTrue(self.run_(fleetmod.manual_close(self.fleet, self.cmd("CLOSE"))).startswith("Closed long"))

    def test_closing_nothing_is_reported(self):
        self.assertIn("No open position", self.run_(fleetmod.manual_close(self.fleet, self.cmd("CLOSE"))))


class MirrorPrompt(Harness):
    """A paper entry is handed to the real-money mirror straight away, not after the rest of the poll's debates."""
    def risk_event(self):
        proposal = {"symbol": "RELIANCE", "direction": "LONG", "entry": 1000.1, "stop": 990.0, "target": 1030.0,
                    "product": "MIS", "features": {"multiplier": 1.0}, "bar_time": 1}
        row = {"tier": "LIQUID", "sector": "Energy", "reasons": [], "log_turnover": 22.0}
        return Event("DebateResult", "RELIANCE", {"proposal": proposal, "row": row, "decision": {"verdict": "APPROVE"}})

    def run_risk(self, result):
        self.fleet.mirror = mock.Mock()
        with mock.patch.object(self.ledger, "entry", lambda *a: result), \
                mock.patch.object(fleetmod.observations, "max_correlation", lambda *a: None), \
                mock.patch.object(fleetmod, "short_allowed", lambda s: True):
            asyncio.run(self.fleet.risk(self.risk_event()))
        return self.fleet.mirror.sync.call_count

    def test_approved_entry_syncs_the_mirror_at_once(self):
        self.assertEqual(self.run_risk("APPROVED"), 1)

    def test_vetoed_entry_does_not(self):
        self.assertEqual(self.run_risk("OPEN_CAP"), 0)


if __name__ == "__main__":
    unittest.main()


class Repricing(unittest.TestCase):
    def test_small_drift_moves_the_whole_bracket(self):
        p = {"direction": "LONG", "entry": 100.0, "stop": 99.0, "target": 102.0}
        q = fleetmod.reprice(p, {"ask": 100.15, "bid": 100.1})
        self.assertEqual(q["entry"], 100.15)
        self.assertAlmostEqual(q["stop"], 99.1485)
        self.assertAlmostEqual(q["target"], 102.153)
        self.assertEqual(q["repriced_from"], 100.0)

    def test_short_uses_the_bid(self):
        p = {"direction": "SHORT", "entry": 100.0, "stop": 101.0, "target": 98.0}
        self.assertEqual(fleetmod.reprice(p, {"ask": 100.2, "bid": 99.9})["entry"], 99.9)

    def test_large_drift_or_bad_price_is_left_for_the_risk_veto(self):
        p = {"direction": "LONG", "entry": 100.0, "stop": 99.0, "target": 102.0}
        self.assertIs(fleetmod.reprice(p, {"ask": 100.5}), p)
        self.assertIs(fleetmod.reprice(p, {"ask": float("nan")}), p)
        self.assertIs(fleetmod.reprice(p, {"ask": 0}), p)
        self.assertIs(fleetmod.reprice(p, {"ask": 100.0}), p)


class AffordablePicks(unittest.TestCase):
    rows = [{"symbol": "BIG", "price": 1500, "tier": "SHORT_TERM"}, {"symbol": "TRENDY", "price": 120, "tier": "TREND"},
            {"symbol": "CHEAP1", "price": 120, "tier": "POTENTIAL"}, {"symbol": "EDGE", "price": 249.9, "tier": "POTENTIAL"},
            {"symbol": "CHEAP2", "price": 80, "tier": "SHORT_TERM"}, {"symbol": "TAKEN", "price": 90, "tier": "POTENTIAL"}]

    def picks(self, settings, taken=("TAKEN",)):
        with mock.patch.object(fleetmod.service, "read", lambda name, default=None: settings if name == "live_trading.json" else default):
            return [r["symbol"] for r in fleetmod.affordable_picks(self.rows, set(taken))]

    def test_only_intraday_stocks_one_share_of_which_fits_a_company_slice(self):
        self.assertEqual(self.picks({"capital_inr": 500, "slots": 2}), ["CHEAP1", "CHEAP2"])      # ₹250 slice; EDGE too close

    def test_count_and_off_when_no_real_money(self):
        self.assertEqual(self.picks({"capital_inr": 500, "slots": 2, "affordable_picks": 1}), ["CHEAP1"])
        self.assertEqual(self.picks({}), [])
        self.assertEqual(self.picks({"capital_inr": 500, "slots": 1, "affordable_picks": 0}), [])


class RealTradingRunChecks(unittest.TestCase):
    """System page RUN CHECKS: the 'Real trading' group reports CONNECTED / NOT CONNECTED and never blocks the paper fleet."""

    def rows(self, result, settings=None):
        from india_terminal import startup
        checks = []
        with mock.patch.object(fleetmod, "real_trading_checks", return_value=result), \
             mock.patch.object(startup.service, "write", lambda *a: None), \
             mock.patch("india_terminal.live_trading.settings", return_value={**__import__("india_terminal.live_trading", fromlist=["x"]).DEFAULTS, **(settings or {})}):
            startup.real_trading_rows(checks)
        return {c["name"]: c for c in checks}

    def test_connected(self):
        rows = self.rows({"checks": [{"name": "FYERS login today", "ok": True, "detail": "Connected as A"},
                                     {"name": "FYERS order API", "ok": True, "detail": "Order book readable"}]},
                         {"armed": True, "capital_inr": 500, "slots": 2})
        self.assertEqual(rows["Real orders"]["status"], "ok")
        self.assertIn("CONNECTED to FYERS · ARMED", rows["Real orders"]["detail"])
        self.assertTrue(all(c["group"] == "Real trading" for c in rows.values()))

    def test_not_connected_is_a_warning_not_a_failure(self):
        rows = self.rows({"checks": [{"name": "FYERS login today", "ok": False, "detail": "NOT CONNECTED: token expired"}]})
        self.assertEqual(rows["Real orders"]["status"], "warn")
        self.assertIn("NOT CONNECTED", rows["Real orders"]["detail"])
        self.assertIn("paper only", rows["Real orders"]["detail"])
        self.assertNotIn("fail", {c["status"] for c in rows.values()})

    def test_a_crash_is_reported_not_raised(self):
        from india_terminal import startup
        checks = []
        with mock.patch.object(fleetmod, "real_trading_checks", side_effect=OSError("x")), mock.patch.object(startup.service, "write", lambda *a: None):
            startup.real_trading_rows(checks)
        self.assertEqual({c["status"] for c in checks}, {"warn"})
