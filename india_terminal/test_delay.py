"""From a finished candle to a decision: what the bots do at once, and when the AI is asked."""
import asyncio
import math
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import experiments, fleet as F, models, service
from .ledger import Ledger
from .market import IST
from .providers.base import Provider

NOW = datetime(2026, 12, 23, 11, 0, 2, tzinfo=IST)
QUARTER = int(datetime(2026, 12, 23, 10, 45, tzinfo=IST).timestamp())          # the candle that has just ended
YES = {"verdict": "APPROVE", "conviction": 8, "bull": "a", "bear": "b", "risk": "c"}
SNAP = {"session_date": "2026-12-23", "symbols": {s: {"surveillance": False, "circuit_locked": False} for s in ("AAA", "BBB", "CCC")}}


def rising(last, count=80):
    return [dict(t=last-900*(count-1-i), o=92+i*.1, h=92.3+i*.1, l=91.9+i*.1, c=92.1+i*.1, v=1e6) for i in range(count)]


class Broker:
    """Kite's behaviour: many order books in one call, and a finished candle at once."""
    prompt_bars = True

    def __init__(self, clock):
        self.clock, self.price, self.calls = clock, 100.0, []

    def _book(self):
        return dict(ask=self.price, bid=self.price-.01, lower=80, upper=120, spread=.0001, depth=2e6, imbalance=.3)

    def quotes(self, tickers):
        self.calls.append("quotes")
        return {t: {"price": self.price, "stamp": self.clock().timestamp()} for t in tickers}

    def depth(self, ticker):
        self.calls.append("depth")
        return self._book()

    def depths(self, tickers):
        self.calls.append(("depths", len(tickers)))
        return {t: self._book() for t in tickers}

    def history(self, symbol, tf, days):
        self.calls.append("history")
        return rising(int(self.clock().timestamp()//900*900-900))

    def forming(self, symbol, tf):
        self.calls.append("forming")
        t = int(self.clock().timestamp()//900*900)
        return dict(t=t, o=100., h=100.2, l=99.9, c=100.1, v=9e5)

    def halted(self):
        return False


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.now, self.asked = NOW, []
        self.book = Ledger(Path(folder.name)/"ledger.db")
        self.book.control("start", self.now, mode="PAPER")
        self.broker = Broker(lambda: self.now)
        self.fleet = F.Fleet(self.book, self.broker, judge=lambda p: self.asked.append(p) or YES, clock=lambda: self.now)
        for p in (patch.object(service, "read", side_effect=lambda name, default: SNAP if name == "controls.json" else default),
                  patch.object(experiments, "on", return_value=set()), patch.object(F.observations, "max_correlation", return_value=.1)):
            p.start()
            self.addCleanup(p.stop)

    def watch(self, *symbols, **change):
        self.fleet.selected = [{"symbol": s, "sector": "Energy", "log_turnover": math.log(1e10), "tier": "TREND", "reasons": [], **change} for s in symbols]

    def poll(self, **ago):
        self.now += timedelta(**ago)
        asyncio.run(self.fleet.poll(None))

    def events(self, kind):
        import json
        with self.book.tx() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind=? ORDER BY id", (kind,))]


class Refusals(Case):
    ORDER = dict(symbol="AAA", entry=100., stop=98., target=106., product="CNC", tier="TREND", strategy="EMA 9/21", bar_time=1,
                 expires="2027-01-20T15:00:00+05:30")
    MARKET = {"fresh": True, "exclusions": [], "halted": False, "lower": 80, "upper": 120, "sector": "Energy", "adv": 1e10, "multiplier": 1,
              "max_correlation": .1}

    def everything(self):
        with self.book.tx() as db:
            return [[tuple(r) for r in db.execute(f"SELECT * FROM {t}")] for t in ("events", "seen", "positions", "fills", "equity", "controls")]

    def test_the_rules_are_asked_without_writing_anything(self):
        for rust in ("1", "0"):
            with patch.dict(os.environ, {"INDIA_RUST": rust}):
                before = self.everything()
                self.assertEqual(self.book.refusal(self.ORDER, self.MARKET, self.now), "")
                self.assertEqual(self.book.refusal(self.ORDER, {**self.MARKET, "sector": None, "max_correlation": .9}, self.now), "SECTOR_CAP")
                self.assertEqual(self.book.refusal({**self.ORDER, "stop": 99.99}, self.MARKET, self.now), "STOP_FLOOR")
                self.assertEqual(self.everything(), before)
        self.assertEqual(self.book.entry(self.ORDER, YES, self.MARKET, self.now), "APPROVED")          # a trial does not use the signal up
        for rust in ("1", "0"):
            with patch.dict(os.environ, {"INDIA_RUST": rust}):
                self.assertEqual(self.book.refusal({**self.ORDER, "bar_time": 2}, self.MARKET, self.now), "ALREADY_LONG")

    def test_the_ai_is_not_asked_about_an_order_that_the_rules_refuse(self):
        for name in [f"S{i}" for i in range(9)]:                                         # the money is used up
            self.book.entry({**self.ORDER, "symbol": name}, YES, self.MARKET, self.now)
        self.watch("AAA")
        self.poll()
        self.assertEqual(self.asked, [])
        self.assertEqual(self.events("TradeIntent"), [])
        last = self.events("RiskDecision")[-1]
        self.assertEqual((last["vetoes"], last["qty"], last["plan"]["entry"]), (["MARGIN"], 0, 100.0))

    def test_an_excluded_stock_and_an_unknown_sector_do_not_reach_the_ai(self):
        self.watch("AAA", reasons=["risk_off"])
        self.poll()
        self.watch("BBB", sector="General")
        self.poll(seconds=11)
        self.assertEqual((self.asked, [d["vetoes"] for d in self.events("RiskDecision")]), ([], [["MARKET_CONTROLS"], ["SECTOR_CAP"]]))

    def test_an_allowed_order_is_debated_and_bought(self):
        self.watch("AAA")
        self.poll()
        self.assertEqual([p["symbol"] for p in self.asked], ["AAA"])
        self.assertEqual([p["symbol"] for p in self.book.positions()], ["AAA"])
        self.assertEqual(self.events("DecisionAudit"), [{"decision": "APPROVED", "seconds": 2.0}])


class Data(Case):
    def test_all_order_books_in_one_call(self):
        self.fleet.judge = lambda p: {"verdict": "REJECT", "conviction": 0}
        self.watch("AAA", "BBB", "CCC")
        self.poll()
        self.assertIn(("depths", 3), self.broker.calls)
        self.assertEqual(self.broker.calls.count("depth"), 3)                            # only the new book right before each order
        self.broker.calls.clear()
        self.poll(seconds=11)
        self.assertEqual(self.broker.calls, ["quotes"])                                  # nothing new until the next candle

    def test_an_order_takes_one_price_call_where_the_broker_can(self):
        def once(ticker):
            self.broker.calls.append("order")
            return self.broker._book(), {"price": 100., "stamp": self.now.timestamp()}, stopped
        self.broker.order_facts = once
        for name, stopped, held in (("AAA", True, 0), ("BBB", False, 1)):
            self.broker.calls.clear()
            self.watch(name)
            self.fleet.last_poll = 0
            self.poll()
            self.assertEqual((self.broker.calls.count("order"), self.broker.calls.count("depth"), len(self.book.positions())), (1, 1, held))

    def test_a_failed_call_for_all_books_does_not_end_the_round(self):
        with patch.object(self.broker, "depths", side_effect=ValueError("Kite is busy")):
            self.watch("AAA", "BBB")
            self.poll()
        self.assertEqual(len(self.book.positions()), 2)

    def test_a_broker_with_single_books_works_as_before(self):
        self.broker.depths = None
        self.watch("AAA", "BBB")
        self.poll()
        self.assertEqual(len(self.book.positions()), 2)

    def test_a_round_starts_right_after_the_candle(self):
        self.watch("AAA")
        self.now = NOW.replace(hour=10, minute=59, second=57)
        self.assertEqual(self.fleet.pause(), 4)
        self.poll()
        self.broker.calls.clear()
        self.poll(seconds=4)                                                             # 4 s later, not 10: a candle ended
        self.assertIn("history", self.broker.calls)
        self.broker.calls.clear()
        self.poll(seconds=4)
        self.assertEqual(self.broker.calls, [])
        self.assertEqual(self.fleet.pause(), 5)

    def test_other_brokers_keep_their_pace(self):
        self.broker.prompt_bars = False
        self.now = NOW.replace(hour=10, minute=59, second=57)
        self.assertEqual(self.fleet.pause(), 5)
        self.poll()
        self.broker.calls.clear()
        self.poll(seconds=5)
        self.assertEqual(self.broker.calls, [])


class Ahead(Case):
    def before_the_candle(self):
        """The round 80 s before a quarter hour ends."""
        self.fleet.judge = lambda p: {"verdict": "REJECT", "conviction": 0, "reason": "not now"}
        self.watch("AAA")
        self.now = NOW.replace(minute=0)
        with patch.object(self.fleet, "refusal", return_value="MARGIN"):                 # reads the last candle, buys nothing
            self.poll()
        self.fleet.judge = lambda p: self.asked.append(p) or YES
        self.now = NOW.replace(minute=13, second=40)
        self.poll()

    def test_the_answer_is_there_when_the_candle_is(self):
        self.before_the_candle()
        self.assertEqual((len(self.asked), self.book.positions()), (1, []))              # asked, but nothing is bought before the candle ends
        self.poll(seconds=11)
        self.assertEqual(len(self.asked), 1)                                             # once for each quarter hour
        self.now = NOW.replace(minute=15, second=2)
        self.poll()
        self.assertEqual(len(self.asked), 1)
        self.assertEqual([p["symbol"] for p in self.book.positions()], ["AAA"])
        self.assertEqual(self.events("DebateResult")[-1]["ahead"], 82)

    def test_the_stocks_with_an_answer_come_first(self):
        self.watch("AAA", "BBB", "CCC")
        self.fleet.ahead["CCC"] = 0, {}, {}
        read = []
        with patch.object(self.broker, "history", side_effect=lambda symbol, tf, days: read.append(symbol) or []):
            self.poll()
        self.assertEqual(read, ["CCC", "AAA", "BBB"])

    def test_an_answer_about_another_price_or_an_old_one_is_not_used(self):
        for change in ("price", "age", "rule"):
            with self.subTest(change):
                self.setUp()
                self.before_the_candle()
                self.now = NOW.replace(minute=15, second=2)
                if change == "price":
                    self.broker.price = 100.2                                            # more than 0.1 % away
                elif change == "age":
                    at, order, answer = self.fleet.ahead["AAA"]
                    self.fleet.ahead["AAA"] = at-200, order, answer
                else:
                    self.fleet.ahead["AAA"][1]["strategy"] = "Volatility breakout"
                self.poll()
                self.assertEqual(len(self.asked), 2)

    def test_the_rules_still_decide(self):
        self.before_the_candle()
        self.now = NOW.replace(minute=15, second=2)
        with patch.object(self.broker, "halted", return_value=True):
            self.poll()
        self.assertEqual((self.book.positions(), self.events("DecisionAudit")[-1]["decision"]), ([], "MARKET_CONTROLS"))

    def test_not_while_halted_or_too_late(self):
        self.before_the_candle()
        for minute, second, halted in ((28, 40, True), (44, 50, False)):
            self.asked.clear()
            self.now = NOW.replace(minute=minute, second=second)
            if halted:
                self.book.control("halt", self.now)
            asyncio.run(self.fleet.think_ahead())
            self.assertEqual(self.asked, [])
            self.book.control("release", self.now)


class Models(Case):
    def test_nothing_waits_for_an_opinion_that_cannot_refuse(self):
        with patch.object(models, "debate", return_value=dict(YES)), patch.object(models, "meta", side_effect=lambda i: {"mean_p": .2}) as meta:
            with patch.dict(os.environ, {"META_ENFORCE": "0"}):
                self.assertEqual((models.assess({})["meta_veto"], meta.called), (False, False))
            with patch.dict(os.environ, {"META_ENFORCE": "1"}):
                self.assertEqual((models.assess({})["meta_veto"], meta.called), (True, True))

    def test_the_second_opinion_on_a_purchase_is_written_down(self):
        self.watch("AAA")
        self.fleet.judge = models.assess

        async def round_and_rest():
            await self.fleet.poll(None)
            await asyncio.gather(*self.fleet.tasks)
        with patch.object(models, "debate", return_value=dict(YES)), patch.object(models, "meta", return_value={"mean_p": .4}), \
                patch.dict(os.environ, {"META_ENFORCE": "0"}):
            asyncio.run(round_and_rest())
        self.assertEqual((len(self.book.positions()), self.events("SecondOpinion")), (1, [{"mean_p": .4}]))

    def test_the_candle_that_is_still_open(self):
        class Kite(Provider):
            """Like the real one: candles start at the very second that was asked for, unless that was on an earlier day."""
            def __init__(self): pass
            def _history(self, kind, symbol, tf, start, end):
                return [dict(t=t, o=1., h=1., l=1., c=1., v=1.) for t in range(int(start.timestamp()), int(end.timestamp()), 60*tf)]
        for clock, want in (((11, 7, 9), QUARTER+900), ((9, 15, 3), QUARTER-5400), ((9, 14, 0), None)):
            with patch("india_terminal.providers.base.datetime", wraps=datetime) as fake:
                fake.now.return_value = NOW.replace(hour=clock[0], minute=clock[1], second=clock[2])
                self.assertEqual((Kite().forming("SBIN", 15) or {}).get("t"), want)


if __name__ == "__main__":
    unittest.main()
