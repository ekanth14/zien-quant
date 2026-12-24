"""How many stocks the bots may watch, hold and buy: as many as the scan allows and the money pays for."""
import asyncio
import math
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

from . import controls, fleet as F, portfolio_replay, service
from .ledger import Ledger
from .market import CONFIG, IST
from .tests import clock

HELD = {"symbol": "HELD"}


def row(symbol, *reasons):
    return {"symbol": symbol, "tier": "TREND", "reasons": list(reasons)}


class Rotation(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        state = patch.object(service, "STATE", Path(folder.name))
        state.start()
        self.addCleanup(state.stop)
        self.now, self.alerts = datetime(2026, 11, 27, 9, 25, tzinfo=IST), []
        case = self

        class Book:
            held = []
            def positions(self): return self.held
            def tx(self): return tempfile.SpooledTemporaryFile()                 # anything that `with` accepts
            def event(self, db, now, kind, symbol="", detail=None): case.alerts.append(detail["reason"])
        self.book = Book()
        self.bot = F.Fleet(self.book, None, clock=lambda: self.now)

    def rotate(self, rows, fresh=True, refresh=None):
        with patch.object(service, "scan", return_value={"rows": rows}), patch.object(F, "controls_fresh", return_value=fresh), \
                patch.object(F.observations, "refresh", side_effect=refresh):
            asyncio.run(self.bot.rotate(None))
        return [r["symbol"] for r in self.bot.selected]

    def test_twenty_stocks_are_watched(self):
        rows = [row(f"S{i}") for i in range(30)] + [row("BAD", "illiquid")]
        self.assertEqual(self.rotate(rows), [f"S{i}" for i in range(20)])

    def test_a_holding_does_not_freeze_the_list(self):
        self.book.held = [HELD]
        self.assertEqual(self.rotate([row("A")]), ["A"])
        self.assertEqual(self.rotate([row("B")]), ["A"])                         # the same 75 minutes
        self.now = self.now.replace(hour=11)
        self.assertEqual(self.rotate([row("B")]), ["B"])

    def test_holdings_are_watched_during_a_refresh(self):
        self.book.held, watched = [HELD], []
        async def guard(): watched.append(1)
        self.bot.guard, self.bot.POLL_EVERY = guard, .02
        self.rotate([row("A")], fresh=False, refresh=lambda *a: time.sleep(.2))
        self.assertGreater(len(watched), 1)

    def test_a_failed_refresh_keeps_the_list_and_does_not_stop_the_round(self):
        self.book.held = [HELD]
        self.rotate([row("A")])
        self.now = self.now.replace(hour=11)
        tries = []
        def broken(*a):
            tries.append(1)
            raise ValueError("NSE is away")
        self.assertEqual(self.rotate([row("B")], fresh=False, refresh=broken), ["A"])       # raises nothing: the poll follows
        self.assertEqual(self.rotate([row("B")], fresh=False, refresh=broken), ["A"])
        self.assertEqual((len(tries), self.alerts), (1, ["choosing stocks"]))               # not again at once
        self.now = self.now.replace(minute=29)
        self.assertEqual(self.rotate([row("B")], fresh=False), ["B"])


class OrderBooks(unittest.TestCase):
    liquid = [f"S{i}" for i in range(60)]

    def test_every_liquid_stock_when_the_broker_sends_many_at_once(self):
        asked = []
        class Broker:
            def depths(self, tickers):
                asked.append(tickers)
                return {t: {"ask": 1} for t in tickers if t != "NSE:S3-EQ"}
        found = controls.books(Broker(), self.liquid, {"S50"})
        self.assertEqual((len(asked), len(asked[0]), len(found)), (1, 60, 59))
        self.assertEqual(found["S59"], {"ask": 1})

    def test_the_most_traded_ones_when_it_sends_one_at_a_time(self):
        class Broker:
            def depth(self, ticker):
                if ticker == "NSE:S1-EQ":
                    raise ValueError("no depth")
                return {"ask": 1}
        found = controls.books(Broker(), self.liquid, {"S50"})
        self.assertEqual(list(found), [s for s in self.liquid[:CONFIG["scanner"]["depth_sweep"]] if s != "S1"] + ["S50"])


class Buying(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.now = clock()
        self.book = Ledger(Path(folder.name) / "ledger.db")
        self.book.control("start", self.now, mode="PAPER")

    def buy(self, symbol, **market):
        intent = dict(symbol=symbol, entry=100., stop=98., target=106., product="CNC", tier="TREND", strategy="EMA 9/21", bar_time=1,
                      expires=self.now.replace(year=2027).isoformat())
        return self.book.entry(intent, {"verdict": "APPROVE", "conviction": 9}, {
            "fresh": True, "exclusions": [], "halted": False, "lower": 80, "upper": 120, "sector": "Financials", "adv": 1e10,
            "multiplier": 1, "max_correlation": .1, **market}, self.now)

    def test_money_is_the_limit(self):
        got = [self.buy(f"S{i}") for i in range(9)]
        self.assertEqual(got[:6], ["APPROVED"] * 6)
        self.assertNotIn("CAP", ",".join(got))
        self.assertIn("MARGIN", got[-1])
        self.assertGreaterEqual(self.book.report()["cash"], 0)

    def test_the_protective_rules_stay(self):
        self.assertEqual(self.buy("A"), "APPROVED")
        self.assertEqual(self.buy("B", sector="General"), "SECTOR_CAP")          # a stock of unknown sector
        self.assertEqual(self.buy("C", max_correlation=.9), "CORRELATION")
        self.assertEqual(self.buy("D", halted=True), "MARKET_CONTROLS")

    def test_the_ai_is_not_asked_about_a_stock_that_is_held(self):
        self.assertEqual(self.buy("ACME"), "APPROVED")
        asked, bar = [], self.now.timestamp() - 900
        bars = [dict(t=bar - 900 * (80 - i), o=100 + i * .1, h=100.3 + i * .1, l=99.8 + i * .1, c=100.1 + i * .1, v=1e6) for i in range(81)]
        bot = F.Fleet(self.book, None, judge=lambda p: asked.append(p) or {"verdict": "APPROVE", "conviction": 9}, clock=lambda: self.now)
        values = {"bars": bars, "row": {"tier": "TREND", "reasons": [], "log_turnover": math.log(1e10)}, "strategy": "EMA 9/21",
                  "confidence": .7, "quote": {}, "depth": {"ask": 108., "bid": 107.9, "spread": .0001}}
        with patch.object(service, "read", side_effect=lambda name, default: default):
            asyncio.run(bot.bus.send(F.Event("Signal", "ACME", values)))
        self.assertEqual(asked, [])
        self.assertEqual(self.book.report()["vetoes"].get("ALREADY_LONG"), 1)


class Replay(unittest.TestCase):
    def test_the_replay_keeps_its_own_portfolio_size(self):
        self.assertEqual((CONFIG["replay"]["open_cap"], CONFIG["replay"]["sector_cap"]), (4, 2))
        series = {f"S{i}": [dict(t=0, o=100, h=100, l=100, c=100 + j * (.1 + i / 100), v=1e8) for j in range(130)] for i in range(12)}
        sectors = {s: "ABC"[i % 3] for i, s in enumerate(series)}
        got = portfolio_replay.rank_candidates(series, dict.fromkeys(series, 129), sectors, "momentum")
        self.assertEqual(len(got), 4)


if __name__ == "__main__":
    unittest.main()
