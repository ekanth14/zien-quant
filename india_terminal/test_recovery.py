"""Positions that missed their square-off because there were no prices. Run: python -m unittest india_terminal.test_recovery"""
import asyncio
import json
import os
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import bigplayer, intraday, recovery, rustcore
from .fleet import Fleet
from .ledger import Ledger
from .market import CONFIG, IST
from .test_bigplayer import ALERT, MARKET, T

REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
DAY = datetime(2026, 12, 22, 10, 0, 40, tzinfo=IST)
APPROVE = {"verdict": "APPROVE", "conviction": 9}


def clock(hour, minute, day=0):
    return (DAY+timedelta(days=day)).replace(hour=hour, minute=minute, second=0)


def minutes(prices, start=(14, 40), wick=0.0):
    """One-minute bars that open at each price and close at the next."""
    first = int(clock(*start).timestamp())
    return [{"t": first+60*k, "o": a, "h": max(a, b)+wick, "l": min(a, b)-wick, "c": b, "v": 1} for k, (a, b) in enumerate(zip(prices, prices[1:]))]


class Moment(unittest.TestCase):
    LOT = {"side": "LONG", "stop": 98.0, "target": 106.0, "opened": DAY.isoformat()}

    def find(self, bars, lot=None, due=None, since=clock(14, 40)):
        lot = lot or self.LOT
        return recovery.moment(bars, since.timestamp(), lot, due or (lambda price, at: "square_off" if (at.hour, at.minute) >= (15, 0) else ""))

    def test_the_square_off_the_stop_and_the_target(self):
        self.assertEqual(self.find(minutes([100.0]*30)), (clock(15, 0), 100.0, "square_off"))
        self.assertEqual(self.find(minutes([100.0]*5+[97.0]*20)), (clock(14, 44)+timedelta(seconds=30), 98.0, "stop"))
        self.assertEqual(self.find(minutes([100.0]*5+[107.0]*20)), (clock(14, 44)+timedelta(seconds=30), 106.0, "target"))
        self.assertEqual(self.find(minutes([100.0]*5+[107.0]*20, wick=10))[2], "stop")          # both within a minute: the stop
        short = {**self.LOT, "side": "SHORT", "stop": 102.0, "target": 94.0}
        self.assertEqual(self.find(minutes([100.0]*5+[103.0]*20), short)[1:], (102.0, "stop"))
        self.assertEqual(self.find(minutes([100.0]*5+[93.0]*20), short)[1:], (94.0, "target"))
        self.assertEqual(self.find(minutes([100.0]*5+[93.0]*20), {**short, "target": None})[1:], (93.0, "square_off"))

    def test_a_minute_that_opens_beyond_the_stop(self):
        bars = minutes([100.0]*30)
        bars[6].update(o=95.0, l=95.0)
        due = lambda price, at: "stop" if price <= 98 else ""
        self.assertEqual(self.find(bars, due=due), (clock(14, 46), 95.0, "stop"))

    def test_bars_that_cannot_tell(self):
        bars = minutes([100.0]*30)
        self.assertIsNone(self.find([]))
        self.assertIsNone(self.find(bars[:15]))                                                # not published up to 15:00 yet
        self.assertIsNone(self.find(bars[:3]+bars[8:]))                                        # a hole of five minutes
        self.assertIsNotNone(self.find(bars[:3]+bars[5:]))
        self.assertIsNone(self.find(bars, since=clock(14, 30)))                                # ten minutes nobody saw
        self.assertIsNone(self.find(minutes([90.0]*3, start=(15, 20)), since=clock(15, 19)))

    def test_when_a_square_off_was_missed(self):
        opened, seen = DAY.isoformat(), clock(14, 40).timestamp()
        for now, last, expected in ((clock(14, 50), seen, False), (clock(15, 10), seen, False), (clock(15, 45), seen, True), (clock(9, 20, 1), seen, True),
                                    (clock(15, 45), clock(15, 0).timestamp(), False)):
            self.assertEqual(recovery.missed(opened, last, now), expected, now)


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Settled(unittest.TestCase):
    """All three books miss the square-off; the same closing with Rust and with Python."""
    def go(self, rust, prices, now, start=(14, 40), later=None):
        class Broker:
            name, asked = "FAKE", []

            def history(self, symbol, tf, days):
                self.asked.append((symbol, tf, days))
                if prices is None:
                    raise OSError("no connection")
                return minutes(prices, start)

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, patch.dict(os.environ, {"INDIA_RUST": rust}):
            ledger = Ledger(Path(tmp)/"l.db")
            ledger.control("start", DAY)
            order = {"symbol": "MAIN", "product": "MIS", "entry": 1000.0, "stop": 985.0, "target": 1040.0, "tier": "TREND", "strategy": "x", "confidence": 1.0,
                     "features": {}, "bar_time": 1, "expires": clock(15, 0).isoformat()}
            market = {**MARKET, "sector": "Energy", "adv": 1e9, "multiplier": 1.0, "max_correlation": 0.0}
            self.assertEqual(ledger.entry(order, APPROVE, market, DAY), "APPROVED")
            intraday.start(ledger, 500_000, True, DAY)
            short = {"symbol": "SHORTED", "side": "SHORT", "strategy": "EMA 9/21", "entry": 999.9, "stop": 1010.0, "target": 975.0, "cover": clock(15, 0).isoformat(),
                     "bar": 1, "confidence": .8}
            self.assertEqual(intraday.enter(ledger, short, market, APPROVE, DAY), "APPROVED")
            bigplayer.start(ledger, 500_000, DAY)
            bigplayer.alert(ledger, ALERT, MARKET, DAY)
            # The last prices came at 14:40, and the timed trades of the bot ended an hour after the alert.
            seen = clock(14, 40)
            quote = lambda symbol: {symbol: {"price": 1000.0, "stamp": seen.timestamp()}}
            book = {"bids": [[1000.0, 10**6]], "asks": [[1000.0, 10**6]]}
            ledger.quote("MAIN", {"t": seen.timestamp(), **dict.fromkeys("ohlc", 1000.0)}, seen, lower=900., upper=1100.)
            intraday.trade(ledger, quote("SHORTED"), {}, seen)
            bigplayer.trade(ledger, quote("AAA"), {"AAA": book}, seen)
            if later:
                later(ledger)
            broker, at = Broker(), [now]
            fleet = Fleet(ledger, broker, clock=lambda: at[0])
            done = asyncio.run(fleet.recovery.step())
            again = asyncio.run(fleet.recovery.step())
            at[0] += timedelta(minutes=11)
            third = asyncio.run(fleet.recovery.step())
            with ledger.tx() as db:
                closed = [json.loads(r[0]) for r in db.execute("SELECT data FROM closed")]
                short = [json.loads(r[0]) for r in db.execute("SELECT data FROM intraday_trades")]
                equity = [tuple(r) for r in db.execute("SELECT * FROM equity")]
                events = [(r[0], r[1], r[2]) for r in db.execute("SELECT kind,symbol,detail FROM events WHERE kind IN ('Recovered','SystemAlert')")]
            follow = [t for t in bigplayer.trades(ledger) if t["closed"] > seen.isoformat()]
            return {"done": (done, again, third), "main": closed, "short": short, "follow": follow, "equity": equity, "events": events, "asked": broker.asked,
                    "left": (len(ledger.positions()), len(intraday.wallet(ledger)["held"]), sum(len(r["held"]) for r in bigplayer.wallet(ledger)["rules"].values()))}

    def both(self, *args, **kw):
        rust, python = self.go("1", *args, **kw), self.go("0", *args, **kw)
        self.assertEqual(json.dumps(rust), json.dumps(python))
        return rust

    def test_the_same_evening(self):
        got = self.both([1000.0]*30, clock(15, 45))
        self.assertEqual((got["done"], got["left"]), ((4, 0, 0), (0, 0, 0)))
        self.assertEqual(sorted({s for s, *_ in got["asked"]}), ["AAA", "MAIN", "SHORTED"])
        self.assertEqual(len(got["asked"]), 3)                                                 # one question a stock
        self.assertEqual((got["main"][0]["exit"], got["main"][0]["reason"]), (999.8, "square_off"))     # sold a little lower
        self.assertEqual((got["short"][0]["exit"], got["short"][0]["why"]), (1000.2, "square_off"))     # bought back a little dearer
        self.assertEqual({(t["rule"], t["exit"], t["why"]) for t in got["follow"]}, {("fresh_run", 999.8, "square_off"), ("smooth_run", 999.8, "square_off")})
        for trade in (*got["short"], *got["follow"]):
            self.assertEqual(trade["closed"], clock(15, 0).isoformat())
        self.assertEqual([day for day, *_ in got["equity"]], ["2026-12-22"])

    def test_the_next_morning_before_a_live_price(self):
        got = self.both([1000.0, 1000.0, 1050.0]+[1000.0]*20, clock(9, 15, 1))
        self.assertEqual(got["done"][0], 4)
        self.assertEqual((got["main"][0]["exit"], got["short"][0]["exit"], got["short"][0]["why"]), (1040.0, 1010.3, "stop"))
        self.assertEqual({days for *_, days in got["asked"]}, {2})

    def test_nothing_without_bars(self):
        got = self.both(None, clock(15, 45))
        self.assertEqual((got["done"], got["left"]), ((0, 0, 0), (1, 1, 2)))
        self.assertEqual(len([e for e in got["events"] if e[0] == "SystemAlert"]), 3)          # each stock is noted once
        got = self.both([1000.0]*10, clock(15, 45))
        self.assertEqual(got["left"], (1, 1, 2))
        self.assertEqual(len(got["asked"]), 6)                                                 # asked again ten minutes later

    def test_prices_without_buyers_wait_for_the_next_open(self):
        def later(ledger):
            at = clock(15, 1)
            ledger.quote("MAIN", {"t": at.timestamp(), **dict.fromkeys("ohlc", 1000.0)}, at, lower=900., upper=1100., bids=[])
            intraday.trade(ledger, {"SHORTED": {"price": 1000.0, "stamp": at.timestamp()}}, {}, at)
            bigplayer.trade(ledger, {"AAA": {"price": 1000.0, "stamp": at.timestamp()}}, {}, at)
        self.assertEqual(self.both([1000.0]*30, clock(15, 45), later=later)["done"][0], 0)

    def test_a_book_that_went_on_is_left_alone(self):
        def later(ledger):
            at = clock(9, 20, 1)
            for symbol, trade in (("OTHER", intraday.trade), ("OTHER", bigplayer.trade)):
                trade(ledger, {symbol: {"price": 1.0, "stamp": at.timestamp()}}, {}, at)
        got = self.both([1000.0]*30, clock(9, 25, 1), later=later)
        self.assertEqual((got["done"][0], got["left"]), (1, (0, 1, 2)))                        # only the main account, which had not


if __name__ == "__main__":
    unittest.main()
