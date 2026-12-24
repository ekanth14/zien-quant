"""The fast desk: its rules, its wallets, and the live ticks. Run: python -m unittest india_terminal.test_fast

Every step of the wallets runs in Python and in Rust and must leave the same money. No network and no login: a stand-in sends the ticks."""
import asyncio
from collections import deque
from datetime import datetime, timedelta
import gzip
import json
from pathlib import Path
import random
import tempfile
import time
import unittest
from unittest.mock import patch

import numpy as np

from . import bigplayer, fast, fast_study, fastdesk, service
from .fleet import Fleet
from .ledger import Ledger
from .market import CONFIG, IST
from .test_bigplayer import MARKET, Case

DAY = datetime(2026, 12, 22, tzinfo=IST)
PAST = {"high": 1010.0, "low": 990.0, "close": 1000.0, "range": .02, "volume15": 15_000.0, "volume": 1000.0}
RULES = [{"key": "gap", "name": "Gap", "signal": "gap_go", "side": 1, "stop_ranges": .5, "target_stops": 1.5},
         {"key": "drive", "name": "Drive", "signal": "open_drive", "stop_ranges": .5, "minutes": 30},
         {"key": "book", "name": "Book", "signal": "book_lean", "lean": .4, "stop_ranges": .25, "target_stops": 1.5, "minutes": 30}]
SETTINGS = {**CONFIG["fast"], "rules": RULES}
settings = patch.dict(CONFIG, {"fast": SETTINGS})


def at(clock, second=0):
    hour, minute = map(int, clock.split(":"))
    return DAY.replace(hour=hour, minute=minute, second=second)


def feed(day, prices, volume=1000.0, start=fast.OPEN, market=None):
    """Feeds one-minute bars that go straight from price to price. {minute of the session: signals}"""
    out = {}
    for k, (o, c) in enumerate(zip(prices, prices[1:])):
        v = volume[k] if isinstance(volume, list) else volume
        found = day.add(start+k, o, max(o, c), min(o, c), c, v, market)
        if found:
            out[k+1] = found
    return out


class Rules(unittest.TestCase):
    def test_a_gap_that_runs_on_and_one_that_turns(self):
        self.assertEqual(feed(fast.Day(PAST), [1012+k for k in range(8)]), {5: [("gap_go", 1)]})
        self.assertEqual(feed(fast.Day(PAST), [988-k for k in range(8)]), {5: [("gap_go", -1)]})
        self.assertEqual(feed(fast.Day(PAST), [1003+k for k in range(8)]), {})                      # too small a gap
        turn = [1012, 1013, 1012]*5+[1012, 1009]
        self.assertEqual(feed(fast.Day(PAST), turn, 1600.0), {16: [("open_drive", -1), ("gap_fade", -1)]})

    def test_the_opening_drive_needs_a_busy_opening(self):
        prices = [1000, 1001, 1000]*5+[1001, 1003, 1004]
        self.assertEqual(feed(fast.Day(PAST), prices, 1600.0), {16: [("open_drive", 1)]})
        self.assertEqual(feed(fast.Day(PAST), prices, 1400.0), {})

    def test_a_break_of_yesterdays_range(self):
        prices = [1005, 1006]*15+[1008, 1009, 1011, 1012]
        got = feed(fast.Day(PAST), prices, 1400.0)
        self.assertIn(("prior_break", 1), sum(got.values(), []))
        self.assertNotIn(("prior_break", 1), sum(feed(fast.Day(PAST), prices, 1000.0).values(), []))         # an ordinary day's volume

    def test_a_burst_and_the_order_of_its_two_answers(self):
        prices = [1000.0]*31+[1002, 1004, 1006, 1008, 1010]
        got = feed(fast.Day(PAST), prices, [1000.0]*30+[6000.0]*5)
        both = [s for s in sum(got.values(), []) if s[0].startswith("burst")]
        self.assertEqual(both, [("burst_follow", 1), ("burst_fade", -1)])

    def test_stronger_than_the_market(self):
        up = [1000+.2*k for k in range(80)]
        self.assertEqual([s for s in sum(feed(fast.Day(PAST), up, 100.0, market=.002).values(), []) if s[0] == "leader"], [("leader", 1)])
        for market in (None, -.002, .014):
            self.assertNotIn("leader", [s[0] for s in sum(feed(fast.Day(PAST), up, 100.0, market=market).values(), [])])

    def test_a_rush_in_the_first_five_minutes(self):
        busy = lambda volume, last: dict(feed(fast.Day(PAST), [1000, 1001, 1002, 1003, 1004, 1003, last], volume).get(6, [])).get("first_five")
        self.assertEqual([busy(3000, 1006), busy(2000, 1006), busy(3000, 1004)], [1, None, None])
        falls = feed(fast.Day(PAST), [1000, 999, 998, 997, 996, 997, 994], 3000)
        self.assertIn(("first_five", -1), falls[6])

    def test_a_break_that_does_not_hold(self):
        found = feed(fast.Day(PAST), [1000]*10+[1012]*5+[1008])
        self.assertIn(("failed_break", -1), found[15])
        self.assertNotIn(("failed_break", -1), feed(fast.Day(PAST), [1000]*10+[1012]*5+[1009.5]).get(15, []))                 # hardly back inside

    def test_every_rule_once_a_day_never_late_and_never_ahead_of_time(self):
        rng = random.Random(4)
        seen = set()
        for _ in range(60):
            prices = [1000*(1+rng.gauss(0, .008))]
            for _ in range(374):
                prices.append(prices[-1]*(1+rng.gauss(0, .0011)))
            volume = [rng.expovariate(1/1500)*(8 if rng.random() < .04 else 1) for _ in range(374)]
            got = feed(fast.Day(PAST), prices, volume, market=rng.gauss(0, .004))
            flat = sum(got.values(), [])
            self.assertEqual(len(flat), len(set(flat)))
            self.assertLessEqual(max(got, default=0), 14*60+30-fast.OPEN)
            half = {k: v for k, v in got.items() if k <= 150}
            again = feed(fast.Day(PAST), prices[:151], volume, market=0)
            strip = lambda found: {k: [s for s in v if s[0] != "leader"] for k, v in found.items()}
            self.assertEqual({k: v for k, v in strip(again).items() if v}, {k: v for k, v in strip(half).items() if v})      # nothing looks ahead
            seen |= {rule for rule, _ in flat}
        self.assertGreaterEqual(len(seen), 9)
        self.assertLessEqual(seen, set(fast.RULES))

    def test_what_earlier_days_say(self):
        session = [(fast.OPEN+15*k, 1000.0, 1010.0, 990.0, 1000.0, 3000.0) for k in range(25)]
        got = fast.before([session]*16)
        noise = got.pop("noise")
        self.assertEqual({k: round(v, 6) for k, v in got.items()},
                         {"high": 1010.0, "low": 990.0, "close": 1000.0, "range": .02, "volume15": 3000.0, "volume": 200.0})
        self.assertEqual(set(noise), set(range(30, 330, 30)))
        self.assertAlmostEqual(noise[30], 0.0)
        self.assertIsNone(fast.before([session]*14))


@settings
class Wallets(Case):
    """The Big Player Bot's wallet code with the fast desk's rules."""

    def money(self, ledger):
        with ledger.tx() as db:
            return [[tuple(r) for r in db.execute(sql)] for sql in
                    ("SELECT data FROM fast", "SELECT run,data FROM fast_trades", "SELECT * FROM seen", "SELECT stamp,kind,symbol,detail FROM events")]

    def found(self, now, lean=.0, symbol="AAA", **signals):
        return {"symbol": symbol, "t": int(now.timestamp())//60*60-60, "side": "signal", "price": 1000.0, "range": .02, "signals": signals, "lean": lean}

    def ask(self, now, found, **market):
        got = self.both(lambda b: bigplayer.alert(b, found, {**MARKET, **market}, now, "fast"))
        self.assertEqual(self.money(self.rust), self.money(self.python))
        return got

    def move(self, price, now, symbol="AAA"):
        books = {symbol: {"bids": [[price, 9999]], "asks": [[price, 9999]]}}
        got = self.both(lambda b: bigplayer.trade(b, {symbol: {"price": price, "stamp": now.timestamp()}}, books, now, "fast"))
        self.assertEqual(self.money(self.rust), self.money(self.python))
        return got

    def begin(self):
        self.both(lambda b: bigplayer.start(b, 1_000_000, at("09:16"), "fast"))

    def held(self):
        return {k: r["held"] for k, r in self.both(lambda b: bigplayer.wallet(b, "fast"))["rules"].items() if r["held"]}

    def test_only_the_rules_whose_signal_fired_answer(self):
        self.begin()
        now = at("09:20", 4)
        got = self.ask(now, self.found(now, gap_go=1))
        self.assertEqual(list(got), ["gap"])
        lot = self.held()["gap"]["AAA"]
        self.assertAlmostEqual(lot["stop"], lot["entry"]*.99, delta=.06)                 # half of a 2 % range
        self.assertAlmostEqual(lot["target"], lot["entry"]*1.015, delta=.11)             # 1.5 stops, on the 10 paise grid
        self.assertEqual(self.ask(now, self.found(now, gap_go=1)), {})                   # answered already
        later = at("09:31", 2)
        self.assertEqual(self.ask(later, self.found(later, gap_go=-1)), {})              # this rule only buys
        self.assertTrue(self.ask(at("09:32", 2), self.found(at("09:32"), open_drive=-1))["drive"].startswith("SHORT"))

    def test_the_order_book_must_agree(self):
        self.begin()
        now = at("11:00", 3)
        self.assertEqual(self.ask(now, self.found(now, lean=-.6, book_lean=1)), {"book": "BOOK_AGAINST"})
        now = at("11:01", 3)
        self.assertTrue(self.ask(now, self.found(now, lean=-.6, book_lean=-1))["book"].startswith("SHORT"))

    def test_too_slow_too_late_and_not_intraday(self):
        self.begin()
        now = at("10:00", 40)
        self.assertEqual(self.ask(now, self.found(now, gap_go=1)), {"gap": "TOO_SLOW"})
        now = at("14:30", 2)
        self.assertEqual(self.ask(now, self.found(now, gap_go=1)), {"gap": "TOO_LATE"})
        now = at("10:02", 2)
        self.assertEqual(self.ask(now, self.found(now, gap_go=1), leverage=None), {"gap": "NOT_INTRADAY"})
        now = at("10:03", 2)
        self.assertEqual(self.ask(now, {**self.found(now, gap_go=1), "range": None}), {"gap": "NO_DATA"})

    def test_the_two_bots_money_is_apart(self):
        self.begin()
        self.assertEqual(self.both(lambda b: bigplayer.wallet(b)), None)
        self.assertIn("The Big Player Bot has not been started", self.both(lambda b: bigplayer.stop(b, at("09:17"))))
        self.assertIn("The fast desk is already running", self.both(lambda b: bigplayer.start(b, 1_000_000, at("09:18"), "fast")))
        now = at("09:20", 4)
        self.ask(now, self.found(now, gap_go=1))
        self.both(lambda b: bigplayer.stop(b, at("09:21"), "fast"))
        self.assertEqual(self.move(1001.0, at("09:22")), 1)
        self.assertEqual([t["why"] for t in self.both(lambda b: bigplayer.trades(b, bot="fast"))], ["stopped"])

    def test_a_random_day_leaves_the_same_money_in_both(self):
        rng = random.Random(9)
        self.begin()
        now, price, fills = at("09:20", 2), {"AAA": 1000.0, "BBB": 400.0}, 0
        while now < at("15:10"):
            for symbol in price:
                price[symbol] = round(price[symbol]*(1+rng.gauss(0, .002)), 1)
                p = price[symbol]
                fills += self.move(p, now, symbol)
                if rng.random() < .5:
                    signal, lean = rng.choice(["gap_go", "open_drive", "book_lean"]), rng.uniform(-1, 1)
                    self.ask(now, {**self.found(now, lean, symbol, **{signal: rng.choice([1, -1])}), "price": p},
                             bids=[[round(p-.1, 1), rng.randrange(5000)+1]], asks=[[p, rng.randrange(5000)+1]], lower=p*.8, upper=p*1.2)
            now += timedelta(minutes=5)
        self.assertGreater(fills, 20)
        self.assertEqual(self.held(), {})                                                # flat by the end


def tick(price, when, volume=1e6, lean=0.0, size=4000):
    wanted = int(size*(1+lean))
    return {"price": price, "stamp": when.timestamp(), "volume": volume, "bids": [[round(price-.1, 1), wanted]], "asks": [[price, 2*size-wanted]]}


class Bars(unittest.TestCase):
    def test_minutes_from_ticks(self):
        s = fastdesk.Stock()
        for clock, second, price, volume in (("10:00", 30, 100, 1000), ("10:01", 1, 101, 1100), ("10:01", 30, 103, 1300), ("10:01", 59, 102, 1600),
                                             ("10:02", 1, 99, 1700), ("10:01", 58, 500, 1), ("10:04", 0, 98, 1900)):
            s.hear(tick(price, at(clock, second), volume))
        first = int(at("10:01").timestamp())//60
        self.assertEqual(s.waiting, [(first, 101, 103, 101, 102, 600), (first+1, 99, 99, 99, 99, 100)])       # not the half minute, nor the late tick
        self.assertTrue(fastdesk.Desk.gap(type("S", (), {"waiting": [(first+3,)], "day": type("D", (), {"bars": [(10*60+1,)]})})))

    def test_which_way_the_order_book_leans(self):
        s = fastdesk.Stock()
        for second, lean in ((0, -1), (30, .5), (40, .7)):
            s.hear(tick(100, at("10:00", second), lean=lean))
        now = at("10:00", 45).timestamp()
        self.assertAlmostEqual(s.lean(now, 20), .6)
        self.assertAlmostEqual(s.lean(now, 60), .2/3)
        self.assertEqual(s.lean(now+500, 60), 0.0)

    def flow(self, prices, seconds=180, traded=120.0, at_ask=1.0, grow=0, base=1000):
        """What the order flow says after `seconds` ticks. `at_ask`: the part of the ticks whose trades hit the sellers' price; `grow`: shares
        that the best buyers add each second."""
        s, volume = fastdesk.Stock(), 1e6
        for k in range(seconds+1):
            price, volume = prices(k), volume+traded
            hit = price+.05 if k % 100 < 100*at_ask else price-.05
            s.hear({"price": hit, "stamp": at("10:00").timestamp()+k, "volume": volume, "bids": [[price-.05, base+grow*k]], "asks": [[price+.05, base]]})
        return s.flows(at("10:00").timestamp()+seconds, 1000.0)

    def test_order_flow(self):
        rising, falling, flat = (lambda k: 100+k*.001), (lambda k: 100-k*.001), (lambda k: 100.0)
        self.assertEqual(self.flow(flat, traded=0), {})
        self.assertEqual(self.flow(rising, traded=0, grow=1000).get("book_flow"), 1)
        self.assertNotIn("book_flow", self.flow(falling, traded=0, grow=1000, seconds=100))                  # too little seen, and the price disagrees
        self.assertEqual(self.flow(rising).get("hurry"), 1)
        self.assertEqual(self.flow(falling, at_ask=0).get("hurry"), -1)
        self.assertNotIn("hurry", self.flow(rising, at_ask=.6))                                              # both sides trade
        self.assertNotIn("hurry", self.flow(rising, traded=50))                                              # a quiet minute
        self.assertEqual(self.flow(flat), {"absorbed": -1})                                                  # all buy, and the price stays: a large seller
        self.assertEqual(self.flow(flat, at_ask=0), {"absorbed": 1})
        self.assertNotIn("absorbed", self.flow(lambda k: 100+k*.003))
        self.assertEqual(fastdesk.Stock().flows(0, 1000.0), {})

    def test_the_record_survives_a_sudden_end(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            home = Path(tmp)
            for name in ("2026-10-01-091500.csv.gz", "2026-12-01-091500.csv.gz"):
                (home/name).write_bytes(b"")
            record = fastdesk.Record(home, at("09:15"))
            record.add("AAA", tick(100.5, at("09:15", 1), 2000, .5))
            record.saved = 0
            record.add("AAA", tick(100.6, at("09:15", 2), 2100))                          # reaches the disk
            cut = (home/"2026-12-22-091500.csv.gz").read_bytes()
            record.close()
            self.assertEqual(sorted(p.name[:10] for p in home.iterdir()), ["2026-12-01", "2026-12-22"])
            (home/"cut.csv.gz").write_bytes(cut)
            lines = []
            with self.assertRaises(EOFError), gzip.open(home/"cut.csv.gz", "rt") as f:
                for line in f:
                    lines.append(line.strip())
            self.assertEqual(lines[0], f"{at('09:15', 1).timestamp():.0f},AAA,100.5,2000,100.4,100.5,6000,2000,6000,2000")
            self.assertEqual(len(lines), 2)


class Broker:
    """Kite's stand-in. `say` puts ticks into the live feed."""
    name, quote_batch = "FAKE", 500

    def __init__(self, clock):
        self.clock, self.price, self.said, self.feeds, self.closed, self.asked = clock, 1012.0, deque(), [], 0, []

    def ticks(self, symbols):
        self.feeds.append(symbols)
        outer = self

        class Ticks:
            open = True

            def __iter__(self):
                while self.open:
                    if outer.said:
                        yield outer.said.popleft()
                    else:
                        time.sleep(.001)

            def close(self):
                outer.closed += self.open
                self.open = False
        return Ticks()

    def quotes(self, tickers):
        return {t: {"price": self.price, "stamp": self.clock[0].timestamp()-1, "change": 0, "volume": 1} for t in tickers}

    def depth(self, ticker):
        return {**MARKET, "bid": self.price-.1, "ask": self.price, "spread": .0001, "depth": 1e8, "imbalance": 0,
                "bids": [[self.price-.1, 40000]], "asks": [[self.price, 40000]]}

    def history(self, symbol, tf, days):
        self.asked.append((symbol, tf))
        if tf == 1:
            return [{"t": int(at("09:15").timestamp())+60*k, "o": 1012.0+k, "h": 1013.0+k, "l": 1012.0+k, "c": 1013.0+k, "v": 1000.0} for k in range(3)
                    if at("09:16").timestamp()+60*k <= self.clock[0].timestamp()]
        return [{"t": int((at("09:15")-timedelta(days=d)).timestamp())+900*k, "o": 1000.0, "h": 1010.0, "l": 990.0, "c": 1000.0, "v": 15_000.0}
                for d in range(20, 0, -1) for k in range(25)]

    def halted(self):
        return False


@settings
class Live(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.clock = [at("09:17", 30)]
        self.ledger, self.broker = Ledger(Path(tmp.name)/"l.db"), Broker(self.clock)
        self.ledger.control("start", self.clock[0])
        self.state = {"controls.json": {"session_date": "2026-12-22", "symbols": {"AAA": {"surveillance": False, "circuit_locked": False}}}}
        for p in (patch.object(service, "read", lambda name, default=None: self.state.get(name, default)), patch.object(service, "write", self.state.__setitem__),
                  patch("india_terminal.margins.table", return_value={"AAA": 5}), patch.dict(SETTINGS, {"record": False})):
            p.start()
            self.addCleanup(p.stop)
        self.fleet = Fleet(self.ledger, self.broker, clock=lambda: self.clock[0])
        self.fleet.selected = [{"symbol": "AAA", "reasons": ["risk_off"], "sector": "Energy", "log_turnover": 20}]
        self.desk = self.fleet.fast
        self.addCleanup(self.desk.hang_up)

    def go(self, clock, second, *ticks):
        """The desk's step at that time, after it has heard `ticks`."""
        self.clock[0] = at(clock, second)
        feed = self.desk.feed
        self.broker.said.extend(ticks)
        ends = time.time()+5
        while ticks and feed and self.broker.said and time.time() < ends:
            time.sleep(.002)
        time.sleep(.01)
        asyncio.run(self.both())

    async def both(self):
        await self.desk.watch()
        await self.desk.think()

    def start(self):
        bigplayer.start(self.ledger, 1_000_000, self.clock[0], "fast")

    def view(self):
        return fastdesk.view(self.ledger)

    def drive(self):
        """From the start to a purchase at 09:20 after a gap that ran on."""
        self.start()
        self.go("09:17", 30)
        self.go("09:17", 31, ("AAA", tick(5.0, datetime.fromtimestamp(0, IST))), ("AAA", tick(1014.0, at("09:17", 31), 2500)))
        self.go("09:18", 6, ("AAA", tick(1015.0, at("09:18", 1), 3000)), ("NIFTY50", tick(25000.0, at("09:18", 1), 0)))
        self.go("09:19", 1, ("AAA", tick(1016.0, at("09:19", 0), 4000)), ("NIFTY50", tick(25005.0, at("09:19", 0), 0)))
        self.go("09:19", 7)
        self.broker.price = 1017.0
        self.go("09:20", 2, ("AAA", tick(1017.0, at("09:20", 1), 5000)))
        self.assertEqual(self.view()["wallet"]["alerts"], [])                              # the index' minute is still missing
        self.go("09:20", 3, ("NIFTY50", tick(25010.0, at("09:20", 2), 0)))

    def test_nothing_runs_until_it_is_started(self):
        self.go("09:17", 30)
        self.assertEqual(self.broker.feeds, [])
        self.assertIsNone(self.view()["wallet"])

    def test_from_the_ticks_to_the_order_and_the_stop(self):
        self.drive()
        self.assertEqual(self.broker.feeds, [["AAA", "NIFTY50"]])
        page = self.view()["wallet"]
        self.assertEqual([(a["symbol"], list(a["answers"])) for a in page["alerts"]], [("AAA", ["gap"])])
        (lot,) = page["held"]
        self.assertEqual((lot["rule"], lot["side"]), ("gap", "LONG"))
        self.assertGreater(lot["entry"], 1017.0)                                          # the seller's price and slippage
        # The stop is seen on one tick and filled on the next one, at that tick's price.
        self.go("09:21", 0, ("AAA", tick(1000.0, at("09:21", 0), 6000)))
        self.assertEqual(len(self.view()["wallet"]["held"]), 1)
        self.go("09:21", 1)
        self.assertEqual(len(self.view()["wallet"]["held"]), 1)                           # no newer tick yet
        self.go("09:21", 2, ("AAA", tick(998.0, at("09:21", 2), 6100)))
        page = self.view()["wallet"]
        self.assertEqual((page["held"], page["closed"][0]["why"]), ([], "stop"))
        self.assertLess(page["closed"][0]["exit"], 998.0)
        self.assertEqual({k: self.state[fastdesk.STATE][k] for k in ("state", "ready", "stocks")}, {"state": "live", "ready": 1, "stocks": 1})

    def test_an_order_uses_the_next_tick_instead_of_a_price_call(self):
        self.start()
        self.go("09:59", 30)
        self.fleet.depths["NSE:AAA-EQ"] = self.clock[0].timestamp(), self.broker.depth("NSE:AAA-EQ")
        s = self.desk.stocks["AAA"] = fastdesk.Stock()
        self.desk.stocks.setdefault("NIFTY50", fastdesk.Stock()).hear(tick(25000.0, at("10:00", 0), 0))
        s.day = fast.Day(PAST)
        s.hear(tick(1012.0, at("10:00", 0)))
        self.clock[0] = at("10:00", 1)
        asked = []

        async def go():
            async def later():
                await asyncio.sleep(.02)
                s.hear(tick(1015.0, at("10:00", 1), 1e6+5))
            waiting = asyncio.create_task(later())
            with patch.object(self.broker, "depth", side_effect=lambda t: asked.append(t)):
                got = await self.desk.market("AAA", {"reasons": [], "sector": "Energy", "log_turnover": 20})
            await waiting
            return got
        got = asyncio.run(go())
        self.assertEqual((asked, got["ask"], got["asks"][0][0], got["fresh"], got["halted"], got["exclusions"]), ([], 1015.0, 1015.0, True, False, []))
        self.assertEqual((got["lower"], got["upper"]), (MARKET["lower"], MARKET["upper"]))
        self.clock[0] = at("10:03")                                                                         # the index has stopped
        with patch.object(self.desk, "NEXT", 0):
            self.assertEqual(asyncio.run(self.desk.market("AAA", {"reasons": [], "sector": "Energy", "log_turnover": 20}))["ask"], self.broker.price)

    def test_order_flow_is_answered_at_once_and_once_a_day(self):
        self.start()
        self.go("09:59", 30)
        s = self.desk.stocks["AAA"] = fastdesk.Stock()
        s.day = fast.Day(PAST)
        s.hear(tick(1012.0, at("10:00", 5)))
        with patch.object(fastdesk.Stock, "flows", return_value={"hurry": 1}):
            (found,) = self.desk.at_once("AAA", s, at("10:00", 6).timestamp())
            self.assertEqual((found["signals"], found["t"]), ({"hurry": 1}, int(at("09:59", 6).timestamp())))
            self.assertEqual(self.desk.at_once("AAA", s, at("10:00", 6).timestamp()), [])                    # nothing new was heard
            s.hear(tick(1012.0, at("10:00", 7)))
            self.assertEqual(self.desk.at_once("AAA", s, at("10:00", 7).timestamp()), [])                    # it had its answer today

    def test_the_fleet_watches_when_the_ticks_stop(self):
        self.drive()
        self.broker.price = 1000.0
        self.clock[0] = at("09:20", 8)
        quotes = asyncio.run(self.fleet.quotes(["AAA"]))
        asyncio.run(self.desk.trade(quotes))
        self.assertEqual(len(self.view()["wallet"]["held"]), 1)                           # ticks are fresh: not the fleet's business
        self.clock[0] = at("09:20", 40)
        asyncio.run(self.desk.trade(asyncio.run(self.fleet.quotes(["AAA"]))))
        self.assertEqual(self.view()["wallet"]["closed"][0]["why"], "stop")

    def test_stops_are_checked_while_a_new_trade_is_looked_at(self):
        self.drive()
        waits, real = asyncio.Event(), self.fleet.market

        async def slow(*args):
            await waits.wait()
            return await real(*args)

        async def go():
            self.fleet.market = slow
            s = self.desk.stocks["AAA"]
            s.waiting.append((int(at("09:20").timestamp())//60, 1017.0, 1017.0, 1016.0, 1017.0, 500.0))
            with patch.object(s.day, "add", return_value=[("open_drive", 1)]), patch.object(self.desk, "INDEX_LATE", 0), patch.object(asyncio, "sleep", lambda _: tick_on()):
                await self.desk.run()

        steps, wait = iter([(1000.0, 5), (998.0, 6), None]), asyncio.sleep

        async def tick_on():
            await wait(.05)
            step = next(steps, None)
            if step is None:
                raise asyncio.CancelledError
            self.clock[0] = at("09:21", step[1])
            self.desk.stocks["AAA"].hear(tick(step[0], self.clock[0], 6000))
        with self.assertRaises(asyncio.CancelledError):
            asyncio.run(go())
        page = self.view()["wallet"]
        self.assertEqual([t["why"] for t in page["closed"]], ["stop"])
        self.assertEqual(len(page["alerts"]), 1)                                          # the second signal was still being looked at

    def test_a_halt_opens_and_closes_nothing(self):
        self.start()
        self.ledger.control("halt", self.clock[0])
        self.go("09:17", 30)
        answer = bigplayer.alert(self.ledger, {"symbol": "AAA", "t": int(at("09:19").timestamp()), "side": "signal", "price": 1.0, "range": .02,
                                 "signals": {"gap_go": 1}, "lean": 0}, MARKET, at("09:20", 2), "fast")
        self.assertEqual(answer, {"gap": "INACTIVE"})

    def test_a_silent_or_refused_feed_is_started_again(self):
        self.start()
        self.go("09:17", 30)
        self.desk.feed.heard -= 60
        self.go("09:17", 35)
        self.assertEqual(len(self.broker.feeds), 1)                                       # not twice within ten seconds
        self.go("09:17", 41)
        self.assertEqual((len(self.broker.feeds), self.broker.closed), (2, 1))
        with patch.object(self.broker, "ticks", side_effect=ValueError("Kite is signed out")):
            self.desk.feed.heard -= 60
            self.go("09:17", 52)
            self.desk.feed.join(2)
            self.go("09:18", 3)
        self.assertEqual(self.state[fastdesk.STATE]["problem"], "Kite is signed out")

    def test_without_kite_and_after_the_close(self):
        self.start()
        with patch.object(Broker, "ticks", None):
            self.go("09:17", 30)
        self.assertEqual(self.state[fastdesk.STATE]["state"], "needs_kite")
        self.go("09:17", 45)
        self.assertEqual(len(self.broker.feeds), 1)
        self.go("15:31", 0)
        self.assertIsNone(self.desk.feed)


class Study(unittest.TestCase):
    def test_what_a_past_trade_made(self):
        bars = lambda *rows: np.array([[600+k, *r, 1.0] for k, r in enumerate(rows)])
        slip = CONFIG["fast"]["slippage"]
        path = bars((100, 100.4, 99.9, 100.2), (100.2, 102, 100, 101.8), (101.8, 102, 97, 97.5))
        made = lambda *a: round(fast_study.outcome(path, 599, *a), 6)
        self.assertEqual(made(1, .01, 1.5, 999), round(.015-slip, 6))                     # the target, a resting order
        self.assertEqual(made(1, .01, None, 999), round(-.01-2*slip, 6))                  # the stop, two bars later
        self.assertEqual(made(-1, .01, 1.5, 999), round(-.01-2*slip, 6))
        self.assertEqual(made(1, .05, None, 2), round(.018-2*slip, 6))                    # out at the open after two minutes
        both = bars((100, 102, 98, 100), (100, 100, 100, 100))
        self.assertEqual(round(fast_study.outcome(both, 599, 1, .01, 1.5, 999), 6), round(-.01-2*slip, 6))     # both in one minute: the stop
        gap = bars((100, 100, 100, 100), (97, 98, 96, 97))
        self.assertEqual(round(fast_study.outcome(gap, 599, 1, .01, None, 999), 6), round(-.03-2*slip, 6))     # opens beyond the stop

    def test_the_settings_name_known_rules_and_tested_exits(self):
        rules = json.loads((Path(__file__).parents[1]/"config/india.json").read_text(encoding="utf-8"))["fast"]["rules"]
        self.assertEqual(len({r["key"] for r in rules}), len(rules))
        for r in rules:
            self.assertIn(r["signal"], {*fast.RULES, *fast.LIVE})
            self.assertIn((r["stop_ranges"], r.get("target_stops"), r.get("minutes", fast_study.UNTIL_FLAT)), fast_study.EXITS)
        page = json.loads(fast.STUDY.read_text(encoding="utf-8"))
        self.assertEqual([r["key"] for r in page["rules"]], [r["key"] for r in rules])


if __name__ == "__main__":
    unittest.main()
