"""1 Dec 2026, midday: START ALL cancelled by the old fleet's own late STOP, a network blip alerting as "FYERS connection
or authorization failed" and failing a whole market sweep, and ~70 doomed AI debates while the stop guard refused every
entry (each costing order-book requests and holding up the position checks). No broker, no network."""
import asyncio
import collections
import contextlib
import io
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock
from urllib.error import URLError

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _stub_missing(*names):
    import importlib
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock()


_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import broker as brokermod                            # noqa: E402
from india_terminal import fleet as fleetmod                              # noqa: E402
from india_terminal.fleet import Event, Fleet                             # noqa: E402
from india_terminal import ledger as ledgermod                            # noqa: E402
from india_terminal.ledger import Ledger                                  # noqa: E402
from india_terminal.market import IST                                     # noqa: E402

NOW = datetime(2026, 12, 1, 11, 0, 6, tzinfo=IST)


def close(ledger, symbol, minutes_ago, reason="gap_stop", net=-500.0):
    with ledger.tx() as db:
        db.execute("INSERT INTO closed(data) VALUES(?)", (json.dumps({
            "symbol": symbol, "reason": reason, "net": net, "gross": net + 40, "charges": 40.0, "direction": "LONG",
            "entry": 100.0, "exit": 99.0, "qty": 10, "product": "MIS", "tier": "LIQUID",
            "opened": (NOW - timedelta(minutes=minutes_ago + 30)).isoformat(),
            "closed": (NOW - timedelta(minutes=minutes_ago)).isoformat()}),))


sys.path.insert(0, str(Path(__file__).resolve().parent))
from feature_switches import single_pot                                # noqa: E402

setUpModule, tearDownModule = single_pot()   # one account for every position; the two books are tested in test_books

class LateStop(unittest.TestCase):
    def test_a_second_stop_records_nothing_so_the_next_start_goes_ahead(self):
        with tempfile.TemporaryDirectory() as tmp:
            ledger = Ledger(Path(tmp) / "p.db")
            ledger.control("start", NOW)
            ledger.control("stop", NOW)                                    # STOP FLEET
            with ledger.tx() as db:
                generation = db.execute("SELECT max(id) FROM events WHERE kind IN ('HALT','STOP','RELEASE')").fetchone()[0]
            ledger.control("stop", NOW + timedelta(seconds=22))            # the old loop exiting after its debate
            ledger.control("start", NOW + timedelta(seconds=60), expected_generation=generation)   # START ALL
            self.assertTrue(ledger.controls()["running"])
            with ledger.tx() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='STOP'").fetchone()[0], 1)


class PreVetoes(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.ledger.control("start", NOW)
        g = mock.patch.object(ledgermod, "ENTRIES", Path(self.tmp.name) / "entries.json")    # the STOP GUARD switch: ON
        g.start()
        self.addCleanup(g.stop)

    def tearDown(self):
        self.tmp.cleanup()

    def test_stop_guard_and_loss_cooldown(self):
        self.assertEqual(self.ledger.pre_vetoes("AAA", NOW), [])
        for sym, ago in (("K", 150), ("P", 149), ("W", 141)):
            close(self.ledger, sym, ago)
        self.assertEqual(self.ledger.pre_vetoes("AAA", NOW), ["STOP_GUARD"])
        self.assertTrue(self.ledger.stop_guarded(NOW))
        self.assertEqual(self.ledger.pre_vetoes("W", NOW), ["STOP_GUARD"])          # its loss was 141 min ago
        close(self.ledger, "T", 30, reason="time")
        self.assertEqual(self.ledger.pre_vetoes("T", NOW), ["LOSS_COOLDOWN", "STOP_GUARD"])
        self.assertFalse(self.ledger.stop_guarded(NOW + timedelta(hours=2)))       # the stops age out after 4 hours

    def test_the_same_reasons_as_the_entry_itself(self):
        for sym, ago in (("K", 150), ("P", 149), ("W", 141)):
            close(self.ledger, sym, ago)
        proposal = {"symbol": "AAA", "direction": "LONG", "entry": 100.0, "stop": 99.0, "target": 103.0,
                    "product": "MIS", "bar_time": 1, "features": {"multiplier": 1.0}, "expires": NOW.isoformat()}
        market = {"bid": 99.95, "ask": 100.0, "spread": .0005, "depth": 1e7, "lower": 90.0, "upper": 110.0,
                  "fresh": True, "exclusions": [], "halted": False, "sector": "X", "max_correlation": 0.0,
                  "multiplier": 1.0, "adv": 1e10, "short_ok": False, "leverage": 5.0}
        result = self.ledger.entry(proposal, {"verdict": "APPROVE", "conviction": 8}, market, NOW)
        self.assertIn("STOP_GUARD", result)


class Harness(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [NOW]
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.ledger.control("start", NOW)
        self.calls = collections.Counter()
        test = self

        class B:
            def quotes(self, tickers):
                test.calls["quotes"] += 1
                return {t: {"price": 100.0, "stamp": test.now[0].timestamp(), "bid": 99.95, "ask": 100.05} for t in tickers}

            def depth(self, t):
                test.calls["depth"] += 1
                return {"bid": 99.95, "ask": 100.05, "spread": .001, "depth": 1e7, "imbalance": .1, "lower": 90.0, "upper": 110.0}

            def history(self, symbol, tf, days, fresh=False):
                test.calls["history"] += 1
                last = int(test.now[0].timestamp() // 900) * 900
                return [{"t": c - 900, "o": 100, "h": 101, "l": 99, "c": 100, "v": 1000, "closed": True}
                        for c in range(last - 900 * 60, last + 1, 900)]

            def halted(self):
                return False
        self.broker = B()
        self.fleet = Fleet(self.ledger, self.broker, judge=lambda p: {"verdict": "APPROVE", "conviction": 8},
                           clock=lambda: self.now[0])
        self.fleet.selected = [{"symbol": "AAA", "tier": "LIQUID", "reasons": [], "sector": "X", "log_turnover": 22.0}]
        self.sent = []
        self.patches = [mock.patch.object(fleetmod.paperbots, "snapshot", lambda ledger: []),
                        mock.patch.object(fleetmod.service, "read", lambda name, default=None: default),
                        mock.patch.object(ledgermod, "ENTRIES", Path(self.tmp.name) / "entries.json")]   # STOP GUARD: ON
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()


class StopGuardSavesData(Harness):
    def test_no_new_bars_and_no_debate_while_the_stop_guard_is_on(self):
        for sym, ago in (("K", 150), ("P", 149), ("W", 141)):
            close(self.ledger, sym, ago)
        asyncio.run(self.fleet.poll(None))
        self.assertEqual(self.calls["history"], 0)                           # nothing could be bought
        debated = []
        self.fleet.debate = lambda e: debated.append(e)
        bars = self.broker.history("AAA", 15, 12)
        e = Event("Signal", "AAA", {"bars": bars, "row": {"tier": "LIQUID"}, "depth": {"bid": 99.95, "ask": 100.05},
                                    "strategy": "EMA 9/21", "confidence": .7, "direction": "LONG"})
        sent = []

        async def capture(ev):
            sent.append(ev)
        self.fleet.bus.send = capture
        asyncio.run(self.fleet.intent(e))
        self.assertEqual(sent, [])                                           # no TradeIntent, so no debate
        with self.ledger.tx() as db:
            row = db.execute("SELECT detail FROM events WHERE kind='EntryBlocked'").fetchone()
        self.assertEqual(json.loads(row[0])["vetoes"], ["STOP_GUARD"])

    def test_without_the_guard_new_bars_are_read(self):
        asyncio.run(self.fleet.poll(None))
        self.assertEqual(self.calls["history"], 1)


class FyersNoAnswer(Harness):
    def test_positions_are_checked_with_yahoo_when_fyers_does_not_answer(self):
        self.fleet.selected = []

        def down(tickers):
            raise ValueError("FYERS did not answer twice (timed out: network) on data/quotes")
        self.broker.quotes = down

        class Y:
            def quotes(s, tickers):
                return {t: {"price": 99.0, "stamp": self.now[0].timestamp() - 5} for t in tickers}
        self.fleet.backup = Y()
        self.fleet.bands["AAA"] = {"day": NOW.date().isoformat(), "lower": 90.0, "upper": 110.0}
        marked = []

        async def capture(ev):
            marked.append(ev)
        self.fleet.bus.send = capture
        asyncio.run(self.fleet.marks([], ["AAA"]))
        self.assertEqual([(e.kind, e.values["quote"]["price"]) for e in marked], [("Quote", 99.0)])   # marks via quotes (PAPER-02)


class OneRetry(unittest.TestCase):
    def call(self, replies):
        gw = brokermod.Fyers.__new__(brokermod.Fyers)
        gw.provider = mock.Mock(_credentials=lambda: ("APP", "TOKEN"))

        def fake_urlopen(request, timeout):
            reply = replies.pop(0)
            if isinstance(reply, Exception):
                raise reply
            return contextlib.nullcontext(reply)
        with mock.patch.object(brokermod, "urlopen", fake_urlopen), \
                mock.patch.object(brokermod, "acquire_data_api_slot", lambda *a, **k: None), \
                mock.patch.object(brokermod.time, "sleep", lambda s: None):
            return gw.call("data/quotes", {"symbols": "NSE:AAA-EQ"})

    def test_a_network_blip_is_tried_once_more(self):
        self.assertEqual(self.call([URLError("timed out"), io.BytesIO(b'{"s": "ok", "d": []}')])["s"], "ok")

    def test_two_in_a_row_say_what_happened(self):
        with self.assertRaises(ValueError) as err:
            self.call([TimeoutError("timed out"), TimeoutError("timed out")])
        self.assertEqual(str(err.exception), "FYERS did not answer twice (timed out: network) on data/quotes")


class RefreshThatChangedNothing(Harness):
    def test_does_not_trigger_another_stock_choice(self):
        self.fleet.last_scan_at = 1.0
        for b, want in (({"done": 15, "skipped": 15, "failed": 0, "finished": 10.0}, False),
                        ({"done": 1208, "skipped": 600, "failed": 0, "finished": 10.0}, True),
                        ({"done": 15, "skipped": 15, "failed": 0, "nse": 600, "finished": 10.0}, True)):
            with mock.patch.object(fleetmod.service, "read", lambda name, default=None, b=b: b if name == "backfill.json" else default):
                self.assertEqual(self.fleet.history_refreshed(), want)


if __name__ == "__main__":
    unittest.main()
