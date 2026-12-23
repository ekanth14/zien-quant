"""The Big Player Bot: seven rules on the radar's strong alerts. Run: python -m unittest india_terminal.test_bigplayer

Every step runs in Python and in Rust and must leave the same wallets."""
import asyncio
import json
import os
import random
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import bigplayer, rustcore, service
from .fleet import Fleet
from .ledger import Ledger
from .market import CONFIG, IST, charges_inr

REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
NOW = datetime(2026, 12, 22, 10, 0, 40, tzinfo=IST)
T = int(datetime(2026, 12, 22, 9, 45, tzinfo=IST).timestamp())
ALERT = {"symbol": "AAA", "t": T, "side": "buying", "price": 1000.0, "open": 985.0, "range": .02, "average": 995.0, "smooth": .7}
BIDS, ASKS = [[999.9, 4000], [999.8, 4000]], [[1000.0, 4000], [1000.1, 4000]]
MARKET = {"bids": BIDS, "asks": ASKS, "fresh": True, "exclusions": [], "halted": False, "lower": 900.0, "upper": 1100.0, "leverage": 5}
KEYS = [r["key"] for r in CONFIG["bigplayer"]["rules"]]


def money(ledger):
    with ledger.tx() as db:
        return [[tuple(r) for r in db.execute(sql)] for sql in
                ("SELECT data FROM bigplayer", "SELECT run,data FROM bigplayer_trades", "SELECT * FROM seen", "SELECT stamp,kind,symbol,detail FROM events")]


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Case(unittest.TestCase):
    maxDiff = 4000

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.rust, self.python = Ledger(self.home/"rust.db"), Ledger(self.home/"python.db")
        self.both(lambda b: b.control("start", NOW))

    def both(self, act, equal=True):
        """The same step with Rust and with Python only."""
        out = []
        for ledger, rust in ((self.rust, True), (self.python, False)):
            with patch.object(rustcore, "run", rustcore.run if rust else (lambda name, python, **kw: python())):
                try:
                    out.append(act(ledger))
                except ValueError as exc:
                    out.append("refused: "+str(exc))
        if equal:
            self.assertEqual(json.dumps(out[0]), json.dumps(out[1]))
        return out[0]

    def begin(self, budget=500_000):
        self.both(lambda b: bigplayer.start(b, budget, NOW))

    def alert(self, now=NOW, market=None, **found):
        got = self.both(lambda b: bigplayer.alert(b, {**ALERT, **found}, {**MARKET, **(market or {})}, now))
        self.assertEqual(money(self.rust), money(self.python))
        return got

    def trade(self, price, minutes=1, bids=None, asks=None, now=None, symbol="AAA"):
        now = now or NOW+timedelta(minutes=minutes)
        books = {symbol: {"bids": bids or [[price, 9999]], "asks": asks or [[price, 9999]]}}
        got = self.both(lambda b: bigplayer.trade(b, {symbol: {"price": price, "stamp": now.timestamp()}}, books, now))
        self.assertEqual(money(self.rust), money(self.python))
        return got

    def wallet(self):
        return self.both(bigplayer.wallet)


class Rules(Case):
    def test_an_alert_is_answered_by_every_rule(self):
        self.begin()
        got = self.alert()
        self.assertEqual({k: v.split()[0] for k, v in got.items()},
                         {"follow_a": "LONG", "follow_b": "LONG", "reverse_a": "SHORT", "reverse_b": "SHORT", "fresh_run": "LONG", "fade_stretch": "SHORT",
                          "smooth_run": "LONG"})
        self.assertEqual(self.alert(), {})                                                 # the same alert again
        lot = self.wallet()["rules"]["follow_a"]["held"]["AAA"]
        self.assertEqual((lot["entry"], lot["stop"], lot["target"]), (1000.2, 997.15, 1010.3))   # NSE's price steps; both levels rounded away from the price
        self.assertEqual(lot["until"], (NOW+timedelta(hours=1)).isoformat())
        fresh = self.wallet()["rules"]["fresh_run"]["held"]["AAA"]
        self.assertEqual((fresh["stop"], fresh["target"], fresh["until"][11:16]), (990.15, None, "15:00"))

    def test_the_loss_at_the_stop_stays_within_the_allowed_risk(self):
        rng = random.Random(4)
        for i in range(40):
            price = rng.choice([85.0, 640.0, 1000.0, 7300.0])
            tick = .5 if price > 5000 else .05
            book = lambda side: [[round(price+side*tick*(k+(side > 0)), 2), rng.randint(1, 6000)] for k in range(5)]
            with self.subTest(i=i):
                self.setUp(), self.begin(rng.choice([50_000, 500_000, 1_000_000]))
                self.alert(price=price, open=price*.985, average=price*.995, side=rng.choice(["buying", "selling"]), range=rng.uniform(.01, .05),
                           smooth=rng.choice([-.7, .7]), market={"bids": book(-1), "asks": book(1), "lower": price*.8, "upper": price*1.2})
                w = self.wallet()
                for key, r in w["rules"].items():
                    for lot in r["held"].values():
                        sign = 1 if lot["side"] == "LONG" else -1
                        fees = sum(charges_inr("MIS", s, lot["entry"], lot["qty"])["total"] for s in ("BUY", "SELL"))
                        loss = sign*(lot["entry"]-lot["stop"])*lot["qty"]+fees
                        # Prices are rounded to NSE's steps after the size is fixed: at most a few steps a share more.
                        self.assertLessEqual(loss, w["budget"]*.0025+4*tick*lot["qty"], key)
                        self.assertLessEqual(lot["entry"]*lot["qty"], w["budget"]*.2*1.01)

    def test_the_signs(self):
        self.begin()
        got = self.alert(average=980.0, open=995.0, smooth=.4)
        self.assertEqual([got[k] for k in KEYS[4:]], ["CONDITION"]*3)
        got = self.alert(symbol="BBB", average=None, open=None, smooth=None)
        self.assertEqual([got[k] for k in KEYS[4:]], ["NO_DATA"]*3)
        got = self.alert(symbol="CCC", range=None)
        self.assertEqual([got[k] for k in KEYS[4:]], ["NO_DATA"]*3)
        got = self.alert(symbol="DDD", side="selling", open=1015.0, average=1005.0, smooth=-.7)
        self.assertEqual({k: v.split()[0] for k, v in got.items()}, {"follow_a": "SHORT", "follow_b": "SHORT", "reverse_a": "LONG", "reverse_b": "LONG",
                                                                      "fresh_run": "SHORT", "fade_stretch": "OTHER_DIRECTION", "smooth_run": "SHORT"})

    def test_refusals_for_all(self):
        self.begin()
        later = lambda **kw: NOW+timedelta(**kw)
        for i, (why, now, market) in enumerate((
                ("TOO_SLOW", later(seconds=70), {}), ("TOO_SLOW", later(minutes=-2), {}), ("TOO_LATE", NOW.replace(hour=14), {}), ("TOO_LATE", NOW.replace(hour=16), {}),
                ("MARKET_CONTROLS", NOW, {"fresh": False}), ("MARKET_CONTROLS", NOW, {"exclusions": ["surveillance"]}), ("MARKET_CONTROLS", NOW, {"halted": None}),
                ("NOT_INTRADAY", NOW, {"leverage": None}), ("ORDER_BOOK", NOW, {"bids": []}), ("ORDER_BOOK", NOW, {"bids": [[1000.0, 5]]}),
                ("SPREAD", NOW, {"bids": [[998.0, 500]]}), ("NO_ROOM", NOW, {"asks": [[1000.0, 3]]}), ("BAND", NOW, {"lower": 999.95, "upper": 1000.0}))):
            with self.subTest(why=why, i=i):
                self.assertEqual(set(self.alert(now, market, symbol=f"S{i}").values()), {why})
        self.both(lambda b: b.control("halt", NOW))
        self.assertEqual(set(self.alert(symbol="H").values()), {"INACTIVE"})

    def test_limits_of_one_rule(self):
        self.begin()
        for i in range(6):
            got = self.alert(symbol=f"S{i}")
        self.assertEqual(set(got.values()), {"OPEN_CAP"})
        self.assertEqual({len(r["held"]) for r in self.wallet()["rules"].values()}, {5})
        now = NOW+timedelta(minutes=10)
        for i in range(5):                                                                 # against the four with a stop close by, far beyond it
            self.trade(960.0, now=now, symbol=f"S{i}")
        got = self.alert(now=NOW+timedelta(minutes=15), t=T+900, symbol="NEW")
        self.assertEqual((got["follow_a"], got["reverse_a"].split()[0]), ("DAY_LOSS", "SHORT"))
        got = self.alert(now=NOW+timedelta(days=1), t=T+86400, symbol="NEW")               # the next day counts afresh
        self.assertEqual(got["follow_a"].split()[0], "LONG")


class Exits(Case):
    def closed(self):
        return self.both(lambda b: [(t["rule"], t["exit"], t["why"]) for t in bigplayer.trades(b)])

    def test_stop_target_time_and_the_close(self):
        self.begin(), self.alert()
        self.assertEqual(self.trade(1000.4), 0)
        self.trade(996.9, 2, bids=[[996.5, 9999]])
        self.assertEqual(self.closed(), [("follow_a", 996.3, "stop")])                     # below the stop, at the bid, less the slippage
        self.trade(989.0, 3, asks=[[989.2, 9999]], bids=[[988.9, 9999]])
        self.assertEqual({(r, why) for r, _, why in self.closed()[1:]},
                         {("follow_b", "stop"), ("fresh_run", "stop"), ("smooth_run", "stop"), ("reverse_a", "target"), ("reverse_b", "target")})
        self.assertEqual({p for r, p, _ in self.closed() if r.startswith("reverse")}, {989.7})   # a target is a limit order: exactly its price
        self.trade(1005.0, 61)
        self.assertEqual(self.closed()[-1][::2], ("fade_stretch", "time"))
        w = self.wallet()
        for key, r in w["rules"].items():
            net = sum(t["net"] for t in bigplayer.trades(self.rust) if t["rule"] == key)
            self.assertAlmostEqual(r["cash"], 500_000+net, places=6)
            self.assertEqual(r["held"], {})

    def test_the_square_off_and_a_missed_one(self):
        self.begin(), self.alert()
        self.trade(1000.5, now=NOW.replace(hour=15, minute=1))
        self.assertEqual({why for _, _, why in self.closed()}, {"square_off"})
        self.alert(symbol="BBB", now=NOW+timedelta(days=1), t=T+86400)
        self.trade(1000.5, now=NOW+timedelta(days=2), symbol="BBB")
        self.assertEqual(len(self.closed()), 14)

    def test_no_buyers_and_half_a_fill(self):
        self.begin(), self.alert()
        held = lambda: self.wallet()["rules"]["follow_a"]["held"].get("AAA")
        qty, now = held()["qty"], NOW+timedelta(minutes=1)
        quote = {"AAA": {"price": 990.0, "stamp": now.timestamp()}}
        self.assertEqual(self.both(lambda b: bigplayer.trade(b, quote, {}, now)), 0)
        self.assertEqual((held()["mark"], held()["why"]), (990.0, "stop"))
        self.trade(1003.0, 2, bids=[[1002.9, 10]])                                         # it stays due though the price is back
        self.assertEqual(held()["qty"], qty-10)
        self.trade(1003.0, 3)
        self.assertIsNone(held())
        self.assertAlmostEqual(sum(t["charges"] for t in bigplayer.trades(self.rust) if t["rule"] == "follow_a"),
                               self.wallet()["rules"]["follow_a"]["charges"], places=6)

    def test_old_prices_and_a_halt_change_nothing(self):
        self.begin(), self.alert()
        now = NOW+timedelta(minutes=1)
        for stamp in (now.timestamp()-31, now.timestamp()+1, NOW.timestamp()-1):
            self.assertEqual(self.both(lambda b: bigplayer.trade(b, {"AAA": {"price": 900.0, "stamp": stamp}}, {}, now)), 0)
        self.assertEqual(self.wallet()["rules"]["follow_a"]["held"]["AAA"]["mark"], 1000.2)
        self.both(lambda b: b.control("halt", NOW))
        self.assertEqual(self.trade(900.0, 1), 0)

    def test_starting_and_stopping(self):
        self.assertIsNone(self.wallet())
        self.assertIn("refused", self.both(lambda b: bigplayer.stop(b, NOW)))
        for budget in (1, 2_000_000):
            self.assertIn("refused", self.both(lambda b: bigplayer.start(b, budget, NOW)))
        self.begin(), self.alert()
        self.assertIn("already running", self.both(lambda b: bigplayer.start(b, 100_000, NOW)))
        self.both(lambda b: bigplayer.stop(b, NOW))
        self.assertEqual(set(self.alert(symbol="BBB").values()), {"INACTIVE"})
        self.assertIn("already running", self.both(lambda b: bigplayer.start(b, 100_000, NOW)))   # it still holds something
        self.trade(1000.0)
        self.assertEqual({why for _, _, why in self.closed()}, {"stopped"})
        self.assertEqual(self.both(lambda b: b.report()["cash"]), 1_000_000)                # the main account has not moved
        page = self.both(bigplayer.view)["wallet"]
        self.assertEqual((page["by"]["follow_a"]["trades"], page["held"], len(page["alerts"])), (1, [], 2))
        self.both(lambda b: bigplayer.start(b, 100_000, NOW+timedelta(minutes=2)))
        self.assertEqual(self.both(bigplayer.view)["wallet"]["closed"], [])


class Signs(unittest.TestCase):
    def test_usual_range(self):
        days = [{"h": 102.0, "l": 98.0, "c": 100.0}]*15
        self.assertAlmostEqual(bigplayer.usual_range(days), .04)
        self.assertAlmostEqual(bigplayer.usual_range([*days, {"h": 51.0, "l": 49.0, "c": 50.0}]), .04)     # an unadjusted split
        self.assertIsNone(bigplayer.usual_range(days[1:]))

    def test_straight(self):
        way = lambda prices: bigplayer.straight([{"o": a, "c": b} for a, b in zip(prices, prices[1:])])
        self.assertEqual((way(range(100, 116)), way(range(116, 100, -1)), way([100]*16)), (1, -1, 0))
        self.assertAlmostEqual(way([100, 101]*8), 1/15)
        self.assertIsNone(way(range(100, 113)))


class InTheFleet(unittest.TestCase):
    def test_from_the_alert_to_the_exit(self):
        """The radar's newest strong alerts only, with what the rules ask about them; then the positions are watched."""
        clock = [NOW]

        class Broker:
            name, quote_batch, price = "FAKE", 500, 1000.0

            def quotes(self, tickers):
                return {t: {"price": self.price, "stamp": clock[0].timestamp()-1, "change": 0, "volume": 1} for t in tickers}

            def depth(self, ticker):
                return {**MARKET, "bid": self.price-.1, "ask": self.price, "spread": .0001, "depth": 1e8, "imbalance": 0,
                        "bids": [[self.price-.1, 4000]], "asks": [[self.price, 4000]]}

            def history(self, symbol, tf, days):
                return [{"t": T+60*k, "o": 985+k, "c": 986+k} for k in range(15)]

            def ohlc_rows(self, tickers):
                return {t: [self.price, 1, 1, 1, 1, 995.0, 1] for t in tickers}

            def halted(self):
                return False

        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            ledger, broker = Ledger(Path(tmp)/"l.db"), Broker()
            ledger.control("start", NOW)
            bigplayer.start(ledger, 500_000, NOW)
            fleet = Fleet(ledger, broker, clock=lambda: clock[0])
            fleet.radar = type("Radar", (), {"quarter": T+900})()
            found = {"alerts": [{**ALERT, "tier": "big", "unusual": 9}, {**ALERT, "symbol": "OLD", "t": T-900, "tier": "big", "unusual": 9},
                                {**ALERT, "symbol": "WEAK", "tier": "watch", "unusual": 9}, {**ALERT, "symbol": "UNKNOWN", "tier": "big", "unusual": 9}]}
            state = {"radar_live.json": {"bars": {"AAA": [[T, 985.0, 1000.0, 5.0, 1000.0]]}},
                     "controls.json": {"session_date": "2026-12-22", "symbols": {"AAA": {"surveillance": False, "circuit_locked": False}}}}
            row = {"symbol": "AAA", "reasons": ["risk_off"], "sector": "Energy", "log_turnover": 20}
            daily = [{"t": T-86400*(20-k), "h": 1010.0, "l": 990.0, "c": 1000.0} for k in range(20)]

            async def go():
                desk = fleet.follower
                await desk.begin()
                await desk.look({"risk_off"})
                await desk.look({"risk_off"})
                self.assertEqual(desk.symbols(), ["AAA"])
                clock[0] += timedelta(minutes=5)
                broker.price = 960.0
                await desk.trade(await fleet.quotes(desk.symbols()))
            with patch("india_terminal.radar.scan", return_value=found) as scan, patch.object(service, "read", lambda name, default=None: state.get(name, default)), \
                    patch.object(service, "scan_cached", return_value={"rows": [row, {**row, "symbol": "OLD"}, {**row, "symbol": "WEAK"}]}), \
                    patch.object(service, "records", return_value=daily), patch("india_terminal.margins.table", return_value={"AAA": 5}):
                asyncio.run(go())
            scan.assert_called_once()                                                      # once a quarter hour
            page = bigplayer.view(ledger)["wallet"]
            self.assertEqual([(a["symbol"], sorted(set(v.split()[0] for v in a["answers"].values()))) for a in page["alerts"]], [("AAA", ["LONG", "SHORT"])])
            self.assertEqual({t["rule"]: t["why"] for t in page["closed"]},
                             {"follow_a": "stop", "follow_b": "stop", "fresh_run": "stop", "smooth_run": "stop", "reverse_a": "target", "reverse_b": "target"})
            self.assertEqual([p["rule"] for p in page["held"]], ["fade_stretch"])


if __name__ == "__main__":
    unittest.main()
