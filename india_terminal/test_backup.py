"""The backup provider: who answers, when, and never a mixed or late price. Run: python -m unittest india_terminal.test_backup"""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import providers, service
from .market import CONFIG, IST
from .providers.backup import WithBackup
from .providers.base import ProviderError, SignedOut

OPEN = datetime(2026, 12, 22, 11, 0, tzinfo=IST).timestamp()
A, B, C = ("NSE:%s-EQ" % s for s in ("AAA", "BBB", "CCC"))


class Fake:
    realtime, quote_batch, archive, runtime = True, 500, None, None

    def __init__(self, name, prices, clock, age=1):
        self.name, self.source, self.prices, self.clock, self.age = name, name, prices, clock, age
        self.error, self.asked, self.market = None, [], False

    def _go(self, what):
        self.asked.append(what)
        if self.error:
            raise self.error

    def quotes(self, tickers):
        self._go(("quotes", tuple(tickers)))
        return {t: {"price": self.prices[t], "stamp": self.clock() - self.age, "change": 0, "volume": 1} for t in tickers if t in self.prices}

    def depth(self, tick):
        self._go(("depth", tick))
        return {"bid": self.prices[tick] - .05, "ask": self.prices[tick] + .05, "bids": [[1, self.name]], "asks": [[1, self.name]]}

    def history(self, symbol, tf, days):
        self._go(("history", symbol))
        return [{"t": 1, "by": self.name}]

    def forming(self, symbol, tf):
        self._go(("forming", symbol))
        return {"t": 1, "by": self.name}

    def halted(self):
        self._go(("halted",))
        return self.market

    def status(self):
        self._go(("status",))
        return {"valid": True, "provider": self.name}


class Answers(unittest.TestCase):
    def setUp(self):
        self.now = OPEN
        clock = lambda: self.now
        self.first, self.second = Fake("KITE", {A: 100., B: 50.}, clock), Fake("FYERS", {A: 100.2, B: 50., C: 7.}, clock)
        self.both = WithBackup(self.first, self.second, clock)

    def test_the_open_candle_comes_from_who_answers(self):
        self.assertEqual(self.both.forming("AAA", 15)["by"], "KITE")
        self.first.error = ProviderError("away")
        self.assertEqual(self.both.forming("AAA", 15)["by"], "FYERS")

    def test_the_first_answers_while_it_can(self):
        self.assertEqual(self.both.quotes([A, B])[A]["price"], 100)
        self.assertEqual(self.both.depth(A)["bids"][0][1], "KITE")
        self.assertEqual(self.both.history("AAA", 15, 5)[0]["by"], "KITE")
        self.assertEqual(self.second.asked, [])
        self.assertEqual((self.both.name, self.both.realtime, self.both.report()["why"]), ("KITE", True, None))

    def test_only_missing_stocks_are_asked_elsewhere(self):
        got = self.both.quotes([A, C])
        self.assertEqual((got[A]["price"], got[C]["price"]), (100, 7))
        self.assertEqual(self.second.asked, [("quotes", (C,))])

    def test_a_failure_is_answered_by_the_second(self):
        self.first.error = ProviderError("Kite did not answer")
        self.assertEqual(self.both.quotes([A])[A]["price"], 100.2)
        book = self.both.depth(A)
        self.assertEqual({book["bids"][0][1], book["asks"][0][1]}, {"FYERS"})
        self.assertEqual(self.both.report()["why"], "Kite did not answer")
        self.first.error = None
        self.assertEqual(self.both.depth(A)["bids"][0][1], "KITE")
        self.assertIsNone(self.both.report()["why"])

    def test_signed_out_leaves_the_first_alone_for_a_while(self):
        self.first.error = SignedOut("Kite's session has ended")
        self.both.quotes([A])
        asked = len(self.first.asked)
        for _ in range(3):
            self.both.quotes([A]), self.both.depth(A), self.both.halted()
        self.assertEqual(len(self.first.asked), asked)
        self.assertTrue(self.both.report()["resting"])
        self.now += CONFIG["backup"]["signed_out"]
        self.first.error = None
        self.assertEqual(self.both.quotes([A])[A]["price"], 100)

    def test_three_failures_in_a_row_make_a_short_rest(self):
        self.first.error = ProviderError("no")
        for _ in range(5):
            self.both.depth(A)
        self.assertEqual(len(self.first.asked), 3)

    def test_both_failing_gives_the_first_reason(self):
        self.first.error, self.second.error = ProviderError("first"), ProviderError("second")
        for call in (lambda: self.both.quotes([A]), lambda: self.both.depth(A), lambda: self.both.history("AAA", 15, 5)):
            with self.assertRaisesRegex(ProviderError, "first"):
                call()
        with self.assertRaisesRegex(ProviderError, "second"):                          # the first one rests by now
            self.both.quotes([A])

    def test_frozen_prices_are_replaced_in_the_session_only(self):
        self.first.age = 600
        self.assertEqual(self.both.quotes([A])[A]["price"], 100.2)
        self.second.age = 900                                                          # an older price never wins
        self.assertEqual(self.both.quotes([A])[A]["price"], 100)
        self.now = datetime(2026, 12, 22, 20, 0, tzinfo=IST).timestamp()
        self.second.asked.clear()
        self.both.quotes([A])
        self.assertEqual(self.second.asked, [])

    def test_an_unknown_market_state_is_asked_elsewhere(self):
        self.first.market = None
        self.assertIs(self.both.halted(), False)
        self.first.market = True
        self.assertIs(self.both.halted(), True)

    def test_prices_that_differ(self):
        self.assertIsNone(self.both.agree(A, 100))
        self.assertEqual(self.both.agree(A, 101), "KITE 101.00, FYERS 100.20")
        self.second.age = 60                                                           # an old price says nothing
        self.assertIsNone(self.both.agree(A, 101))
        self.second.error = ProviderError("no")
        self.assertIsNone(self.both.agree(A, 101))


class Purchase(unittest.TestCase):
    def test_the_fleet_refuses_a_stock_whose_prices_differ(self):
        from .fleet import Fleet
        from .ledger import Ledger
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            clock = lambda: OPEN
            both = WithBackup(Fake("KITE", {A: 100.}, clock), Fake("FYERS", {A: 101.}, clock), clock)
            ledger = Ledger(Path(tmp) / "l.db")
            fleet = Fleet(ledger, both, clock=lambda: datetime.fromtimestamp(OPEN, IST))
            for want in (["PRICES_DISAGREE"], []):
                self.assertEqual(asyncio.run(fleet.compare("AAA", both.first.depth(A))), want)
                both.second.prices[A] = 100.1
            fleet.broker = both.first                                                  # no backup, nothing to compare
            self.assertEqual(asyncio.run(fleet.compare("AAA", both.first.depth(A))), [])
            with ledger.tx() as db:
                rows = db.execute("SELECT symbol,detail FROM events WHERE kind='SystemAlert'").fetchall()
            self.assertEqual([(r[0], json.loads(r[1])["detail"]) for r in rows], [("AAA", "KITE 100.00, FYERS 101.00")])


class Choice(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        for p in (patch.object(service, "STATE", Path(tmp.name)), patch.dict(os.environ, {}, clear=False),
                  patch("india_terminal.env_loader.load_dotenv", return_value={})):
            p.start()
            self.addCleanup(p.stop)
        self.made = {}

    def make(self, name):
        if name in self.made:
            return self.made[name]
        raise ProviderError(name + " is not set up")

    def build(self, *args):
        with patch.object(providers, "_make", side_effect=self.make):
            return providers.build(*args)

    def test_saving(self):
        self.assertEqual(providers.backup_choice(), "OFF")
        self.assertEqual(providers.set_choice("KITE", "admin", "FYERS")["backup"], "FYERS")
        self.assertEqual(providers.set_choice("ANGEL", "admin")["backup"], "FYERS")       # kept when not mentioned
        for bad in (("KITE", "", "YAHOO"), ("KITE", "", "KITE"), ("KITE", "", "x")):
            with self.assertRaises(ValueError):
                providers.set_choice(*bad)

    def test_building(self):
        clock = lambda: OPEN
        self.made = {n: Fake(n, {A: 1.}, clock) for n in ("KITE", "YAHOO")}
        self.made["YAHOO"].realtime = False
        providers.set_choice("KITE", "admin", "FYERS")
        broker, why = self.build()
        self.assertEqual((broker.name, why, broker.backup_problem), ("KITE", None, "FYERS is not set up"))
        self.made["FYERS"] = Fake("FYERS", {A: 1.}, clock)
        broker, why = self.build()
        self.assertEqual((type(broker).__name__, broker.second.name), ("WithBackup", "FYERS"))
        self.assertEqual(providers.write_status(broker, why)["backup"], "FYERS")
        self.assertIsInstance(self.build("KITE")[0], Fake)                               # asked for by name: that one alone
        del self.made["KITE"]
        broker, why = self.build()                                                       # the backup before late prices
        self.assertEqual((broker.name, why), ("FYERS", "KITE is not set up"))
        del self.made["FYERS"]
        self.assertEqual(self.build()[0].name, "YAHOO")


if __name__ == "__main__":
    unittest.main()
