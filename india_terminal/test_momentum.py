"""The momentum portfolio: its ranking, its wallet and its orders. Run: python -m unittest india_terminal.test_momentum

Every step runs in Python and in Rust and must leave the same wallet."""
import asyncio
import json
import os
import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import data, momentum, rustcore, service
from .fleet import Event, Fleet
from .ledger import Ledger
from .market import CONFIG, IST
from .test_rustcore import bars_for, sessions, stamp

RULES = CONFIG["momentum"]
REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
NOW = datetime(2026, 12, 2, 9, 30, tzinfo=IST)
DAYS = [d for d in sessions(301, date(2026, 12, 1))]


def make_archive(home):
    """300 sessions of 40 stocks that differ in trend, plus one stock for every reason to leave a stock out."""
    daily = [stamp(d) for d in DAYS]
    out = {f"S{k:02}": list(bars_for(daily, k, drift=(k - 15) * .0002, swing=.012, start=150 + 20 * k)) for k in range(40)}
    out["NSE:NIFTY50-INDEX"] = list(bars_for(daily, 99, start=24000.0, volume=0))
    out["YOUNG"] = list(bars_for(daily[-200:], 50, drift=.004))
    out["CHEAP"] = list(bars_for(daily, 51, drift=.004, swing=.001, start=8.0, volume=5e8))
    out["THIN"] = list(bars_for(daily, 52, drift=.004, swing=.001, volume=100))
    out["SPIKE"] = [(t, o * k, h * k, l * k, c * (1.2 if i == 270 else k), v)
                    for i, (t, o, h, l, c, v) in enumerate(bars_for(daily, 53, drift=.004, swing=.001)) for k in [1.2 if i > 270 else 1]]
    out["GONE"] = list(bars_for(daily[:-4], 54, drift=.004, swing=.001))
    out["HOLE"] = [b for i, b in enumerate(bars_for(daily, 55, drift=.004, swing=.001)) if i != 280]
    for name in ("NOSECTOR", "GENERAL", "SPLIT", "BONUS"):
        out[name] = list(bars_for(daily, 56, drift=.004, swing=.001, start=100.0))
    for name, ratio in (("SPLIT", 5), ("BONUS", 2)):                                   # raw prices: nobody adjusted them
        out[name] = [(t, *(x * (ratio if i < 260 else 1) for x in p), v / (ratio if i < 260 else 1)) for i, (t, *p, v) in enumerate(out[name])]
    for name in list(out):                                                             # a session that reached only a few stocks
        if name.startswith("S") and name not in ("S01", "S02", "S03"):
            out[name] = [b for b in out[name] if b[0] != daily[250]]
    with closing(sqlite3.connect(home / "candles.db")) as db, db:
        db.execute("CREATE TABLE candles (symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, "
                   "source TEXT, PRIMARY KEY (symbol, timeframe, ts))")
        for symbol, rows in out.items():
            db.executemany("INSERT INTO candles VALUES (?,1440,?,?,?,?,?,?,'NSE')", [(symbol, *b) for b in rows])
    names = [s for s in out if ":" not in s]
    sectors = {s: ("Banks", "Energy", "IT", "Autos", "Pharma")[k % 5] for k, s in enumerate(names)} | {"NOSECTOR": None, "GENERAL": "General"}
    with closing(sqlite3.connect(home / "stock_master.db")) as db, db:
        db.execute("CREATE TABLE stocks (symbol TEXT, name TEXT, series TEXT, sector TEXT, isin TEXT, exchange TEXT)")
        db.executemany("INSERT INTO stocks VALUES (?,?,'EQ',?,?,'NSE')", [(s, s, sectors[s], "INE" + s) for s in names])
    (home / "india").mkdir()
    (home / "india" / "universe.json").write_text(json.dumps({"symbols": [{"symbol": s, "rank": k + 1} for k, s in enumerate(names)]}))


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Ranking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.home = Path(cls.tmp.name)
        make_archive(cls.home)

    def rank(self, held=None, now=NOW, home=None, **rules):
        home, rules = home or self.home, {**RULES, **rules}
        with patch.object(data, "RUNTIME", home), patch.object(service, "STATE", home / "india"), patch.dict(CONFIG, momentum=rules):
            python = momentum.python_rank(held or {}, now)
        rust = rustcore.call("momentum", now.timestamp(), runtime=str(home), held=held or {}, rules=rules)
        self.assertEqual(json.dumps(python), json.dumps(rust))
        return rust

    def test_the_steadiest_risers_come_first(self):
        found = self.rank()
        self.assertEqual((found["as_of"], found["members"]), ("2026-12-01", 50))
        names = [r["symbol"] for r in found["rows"]]
        self.assertEqual([r["rank"] for r in found["rows"]], list(range(1, len(names) + 1)))
        self.assertEqual(sorted((r["score"] for r in found["rows"]), reverse=True), [r["score"] for r in found["rows"]])
        self.assertGreater(sum(int(n[1:]) for n in names if n[1:].isdigit()) / sum(n[1:].isdigit() for n in names), 20)
        for name in ("YOUNG", "CHEAP", "THIN", "SPIKE", "GONE", "HOLE", "NOSECTOR", "GENERAL"):
            self.assertNotIn(name, names)

    def test_a_split_is_not_a_fall(self):
        rows = {r["symbol"]: r for r in self.rank()["rows"]}
        self.assertAlmostEqual(rows["SPLIT"]["score"], rows["BONUS"]["score"])
        self.assertGreater(rows["SPLIT"]["score"], 1.5)

    def test_what_it_says_about_holdings(self):
        day = DAYS[-30].isoformat()
        held = self.rank({s: day for s in ("SPLIT", "S00", "GONE", "HOLE", "UNKNOWN")} | {"S39": "2026-11-29"})["held"]   # a Sunday
        self.assertTrue(held["S00"]["below"])
        self.assertIsNone(held["S00"]["rank"])
        self.assertEqual((held["GONE"]["close"], held["GONE"]["below"], held["GONE"]["gap"]), (None, None, True))
        self.assertTrue(held["HOLE"]["gap"])
        self.assertEqual(held["UNKNOWN"], {"was": None, "close": None, "rank": None, "below": None, "gap": True})
        self.assertIsNone(held["S39"]["was"])
        self.assertGreater(held["SPLIT"]["was"], 0)

    def test_other_rules_and_moments(self):
        self.rank(universe=10, keep=5, lookback=30, trend=50, max_move=.02)
        self.rank(universe=0)
        for days in (1, 30, 120, 299, 320):
            self.rank({"S20": DAYS[-60].isoformat()}, now=NOW - timedelta(days=days))

    def test_the_blended_ranking(self):
        plain, found = self.rank(), self.rank({"YOUNG": "2026-12-01"}, **RULES["careful"])
        self.assertEqual(found["coverage"], .98)                                       # GONE has no recent prices
        scores = [r["score"] for r in found["rows"]]
        self.assertEqual(sorted(scores, reverse=True), scores)
        self.assertTrue(all(0 < x <= 1.03 for x in scores))
        self.assertNotEqual([r["symbol"] for r in plain["rows"]], [r["symbol"] for r in found["rows"]])
        self.assertTrue(found["held"]["YOUNG"]["gap"])                                 # 200 sessions: too few for 12 months
        self.rank(ranking="blend", universe=3)

    def test_nothing_to_rank(self):
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            self.assertIsNone(self.rank({"A": "2026-12-01"}, home=Path(tmp))["as_of"])


def ranking(as_of, rows=(), held=None, nifty=26000.0):
    rows = [{"symbol": s, "rank": k + 1, "score": 2.0 - k / 10, "sector": sector, "close": close} for k, (s, sector, close) in enumerate(rows)]
    return {"as_of": as_of, "nifty": nifty, "members": 50, "liquid": 40, "ranked": 30, "rows": rows, "held": held or {}}


def state(close, was=None, rank=1, below=False, gap=False):
    return {"was": was or close, "close": close, "rank": rank, "below": below, "gap": gap}


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Wallet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.books = [Ledger(Path(tmp.name) / name) for name in ("python.db", "rust.db")]
        for book in self.books:
            book.control("start", NOW)
        self.now = NOW

    def do(self, name, *args):
        """The operation in Python on one ledger and in Rust on the other. Their answers and files must be equal."""
        python, rust = self.books
        def outcome(fn, book):
            try:
                return json.dumps(fn(book, *args, self.now))
            except ValueError as exc:
                return "refused: " + str(exc)
        rustcore._failure = None
        expected, got = outcome(getattr(momentum, "python_" + name), python), outcome(getattr(momentum, name), rust)
        self.assertEqual(rustcore.status(), "loaded")
        self.assertEqual(expected, got, (name, args))
        self.assertEqual(*(self.stored(b) for b in self.books), (name, args))
        return got if got.startswith("refused") else json.loads(got)

    @staticmethod
    def stored(book):
        with closing(sqlite3.connect(book.path)) as db:
            made = db.execute("SELECT 1 FROM sqlite_master WHERE name='momentum'").fetchone()
            return db.execute("SELECT * FROM momentum").fetchall() if made else [], db.execute("SELECT * FROM events ORDER BY id").fetchall()

    @property
    def wallet(self):
        rust = momentum.wallet(self.books[1])
        self.assertEqual(json.dumps(rust), json.dumps(momentum.python_wallet(self.books[0])))
        return rust

    def trade(self, quotes=None, **books):
        quotes = {s: {"price": p, "stamp": self.now.timestamp()} for s, p in (quotes or {}).items()}
        return self.do("trade", quotes, {s: dict(zip(("bids", "asks"), b)) for s, b in books.items()})

    def bought(self, *stocks, day="2026-12-01"):
        """A started portfolio that holds `stocks`, given as (symbol, sector, price)."""
        self.do("start", 1_000_000.0)
        self.do("plan", ranking(day, stocks))
        self.assertEqual(self.trade(**{s: ([], [[p, 100_000]]) for s, _, p in stocks}), len(stocks))

    def next(self, days=1):
        self.now += timedelta(days=days)
        while self.now.weekday() > 4 or self.now.date().isoformat() in CONFIG["calendar"]["holidays"]:
            self.now += timedelta(days=1)
        return (self.now.date() - timedelta(days=1)).isoformat()

    def test_start_and_stop(self):
        self.assertIsNone(self.wallet)
        self.assertEqual(self.do("stop"), "refused: There is no momentum portfolio")
        for budget in (99_999.0, 1_000_000.5, float("nan")):
            self.assertIn("needs between", str(self.refused("start", budget)))
        self.do("start", 500_000)
        self.assertIn("already running", self.do("start", 500_000.0))
        self.do("stop")
        self.do("start", 300_000.0)                                                    # nothing held: a new start
        self.assertEqual((self.wallet["budget"], self.wallet["stopped"]), (300_000.0, False))

    def refused(self, name, *args):
        if args[0] != args[0]:                                                         # JSON has no NaN: only Python can see it
            with self.assertRaises(ValueError) as caught:
                getattr(momentum, "python_" + name)(self.books[0], *args, self.now)
            return caught.exception
        return self.do(name, *args)

    def test_a_first_portfolio(self):
        stocks = [(f"A{k}", "Banks", 100.0 + k) for k in range(5)] + [(f"B{k}", f"Sector {k}", 500.0) for k in range(12)]
        self.do("start", 1_000_000.0)
        self.assertTrue(self.do("plan", ranking("2026-12-01", stocks)))
        self.assertEqual([b["symbol"] for b in self.wallet["buys"]], ["A0", "A1", "A2"] + [f"B{k}" for k in range(9)])   # 3 of a sector, 12 in all
        self.assertFalse(self.do("plan", ranking("2026-12-01", stocks[5:])))           # once a day
        self.assertEqual(self.trade(A0=([], [[100.0, 200], [100.1, 10_000]]), B0=([], [[500.0, 10_000]])), 2)
        w = self.wallet
        lot = w["lots"]["A0"]
        self.assertEqual(lot["qty"], int(1_000_000 * .95 / 12 / 100))
        self.assertAlmostEqual(lot["entry"], (200 * 100 + (lot["qty"] - 200) * 100.1) / lot["qty"])
        self.assertAlmostEqual(w["cash"] + sum(x["cost"] for x in w["lots"].values()), 1_000_000)
        self.assertGreater(lot["cost"], lot["qty"] * lot["entry"])                     # charges
        self.assertEqual(len(w["buys"]), 10)

    def test_only_a_sensible_offer_is_taken(self):
        self.do("start", 1_000_000.0)
        self.do("plan", ranking("2026-12-01", [("A", "X", 100.0), ("DEAR", "Y", 90_000.0), ("B", "Z", 100.0)]))
        self.assertEqual(self.trade(A=([], [[100.0, 300]])), 0)                        # less than half of what is wanted
        self.assertEqual(self.trade(A=([], [[100.0, 300], [100.3, 9000]])), 0)         # the rest is too dear
        self.assertEqual(self.trade(A=([], [])), 0)
        self.assertEqual(self.trade(A=([], [[50.0, 9000]])), 0)                        # that is a split, not a bargain
        self.assertEqual(self.trade(DEAR=([], [[90_000.0, 50]])), 0)                   # one share costs more than a place
        self.assertEqual([b["symbol"] for b in self.wallet["buys"]], ["A", "B"])
        self.assertEqual(self.trade(A=([], [[100.0, 500]])), 1)
        self.assertEqual(self.wallet["lots"]["A"]["qty"], 500)

    def test_nothing_trades_while_the_fleet_is_halted_or_the_market_closed(self):
        self.do("start", 1_000_000.0)
        self.do("plan", ranking("2026-12-01", [("A", "X", 100.0)]))
        offer = dict(A=([], [[100.0, 9000]]))
        self.now = NOW.replace(hour=16)
        self.assertEqual(self.trade(**offer), 0)
        self.now = NOW
        for book in self.books:
            book.control("halt", self.now)
        self.assertEqual(self.trade(**offer), 0)

    def test_weekly_trend_daily_stop_monthly_rank(self):
        self.bought(*((s, s, 100.0) for s in ("KEEP", "TREND", "STOP", "RANK", "GAP", "GONE")))
        as_of = self.next()                                                            # the same week: only the stop counts
        weak = {"KEEP": state(101.0), "TREND": state(90.0, below=True), "STOP": state(74.0), "RANK": state(99.0, rank=None),
                "GAP": state(99.0, rank=None, gap=True), "GONE": {"was": None, "close": None, "rank": None, "below": None, "gap": True}}
        self.do("plan", ranking(as_of, held=weak))
        self.assertEqual(self.wallet["sells"], {"STOP": "stop"})
        self.next(5)
        as_of = (self.now.date() - timedelta(days=3)).isoformat()
        self.do("plan", ranking(as_of, held=weak))
        self.assertEqual(self.wallet["sells"], {"STOP": "stop", "TREND": "trend"})
        self.now = datetime(2027, 1, 4, 9, 30, tzinfo=IST)                             # a new month: not in the best 24 any more
        self.do("plan", ranking("2027-01-01", held=weak | {"KEEP": state(101.0, rank=24)}))
        self.assertEqual(self.wallet["sells"], {"STOP": "stop", "TREND": "trend", "RANK": "rank"})

    def test_sales_come_first_and_pay(self):
        with patch.dict(RULES, holdings=2):                                            # so that both places take all the money
            self.bought(("OLD", "X", 100.0), ("KEEP", "Y", 100.0))
        qty = self.wallet["lots"]["OLD"]["qty"]
        self.next(29)
        as_of = (self.now.date() - timedelta(days=1)).isoformat()
        with patch.dict(CONFIG["calendar"], years=[2026, 2027]), patch.dict(RULES, holdings=2):
            self.now = datetime(2027, 1, 4, 10, 0, tzinfo=IST)
            self.do("plan", ranking("2027-01-01", [("KEEP", "Y", 110.0), ("NEW", "Z", 50.0)], {"OLD": state(105.0, rank=30), "KEEP": state(110.0)}))
            self.assertEqual(self.trade({"OLD": 105.0}, NEW=([], [[50.0, 90_000]])), 0)
            self.assertEqual(self.trade({"OLD": 105.0}, OLD=([[104.0, 300], [103.0, 200]], []), NEW=([], [[50.0, 90_000]])), 1)
            self.assertEqual(self.wallet["lots"]["OLD"]["qty"], qty - 500)             # as many as the book took
            self.assertEqual(self.trade({"OLD": 105.0}, OLD=([[103.0, 9000]], []), NEW=([], [[50.0, 90_000]])), 2)
            w = self.wallet
        self.assertEqual(set(w["lots"]), {"KEEP", "NEW"})
        first, second = w["closed"]
        self.assertEqual((first["qty"] + second["qty"], first["exit"], second["why"]), (qty, 103.6, "rank"))
        fees = [f[5] for f in w["fills"] if f[1] == "SELL"]
        self.assertAlmostEqual(sum(t["net"] for t in w["closed"]), 500 * 103.6 + (qty - 500) * 103 - sum(fees) - (1_000_000 - w["cash"]
                               - sum(x["cost"] for x in w["lots"].values()) + 500 * 103.6 + (qty - 500) * 103 - sum(fees)), places=6)
        self.assertGreater(as_of, "2026-12")

    def test_a_sale_without_buyers_does_not_hold_up_the_rest(self):
        self.bought(("STUCK", "X", 100.0))
        self.now = datetime(2027, 1, 4, 10, 0, tzinfo=IST)
        with patch.dict(CONFIG["calendar"], years=[2026, 2027]):
            self.do("plan", ranking("2027-01-01", [("NEW", "Z", 50.0)], {"STUCK": state(95.0, rank=None)}))
            self.assertEqual(momentum.waiting(self.wallet), ["STUCK", "NEW"])
            self.assertEqual(self.trade(STUCK=([], []), NEW=([], [[50.0, 90_000]])), 1)       # there is cash for a whole place
        self.assertEqual((set(self.wallet["lots"]), self.wallet["sells"]), ({"STUCK", "NEW"}, {"STUCK": "rank"}))

    def test_a_long_pause_is_not_a_split(self):
        self.bought(("A", "X", 100.0))
        self.now = datetime(2027, 3, 1, 10, 0, tzinfo=IST)
        with patch.dict(CONFIG["calendar"], years=[2026, 2027]):
            self.do("plan", ranking("2027-02-26", held={"A": state(170.0, was=100.0, rank=None)}))
            self.assertEqual(self.trade({"A": 171.0}, A=([[170.9, 90_000]], [])), 1)
        self.assertEqual(self.wallet["closed"][0]["exit"], 170.9)

    def test_a_split_changes_the_shares_not_the_worth(self):
        self.bought(("A", "X", 1001.0))
        before = self.wallet
        qty = before["lots"]["A"]["qty"]
        as_of = self.next()
        self.assertEqual(self.trade({"A": 200.0}), 0)                                  # the price has split already: do not mark to it
        self.assertEqual(self.wallet["lots"]["A"]["mark"], 1001.0)
        self.do("plan", ranking(as_of, held={"A": state(200.0, was=1001.0 / 5)}))
        lot = self.wallet["lots"]["A"]
        self.assertEqual((lot["qty"], round(lot["entry"], 6), round(lot["mark"], 6)), (qty * 5, 200.2, 200.0))
        self.assertAlmostEqual(self.wallet["cash"], before["cash"])
        self.assertEqual(self.wallet["sells"], {})                                     # no stop at a "fall" of 80 %
        as_of = self.next()
        self.do("plan", ranking(as_of, held={"A": state(140.0, was=200.0 / 1.5)}))     # 3 for 2: half a share is paid out
        after = self.wallet
        self.assertAlmostEqual(after["cash"] - before["cash"], (qty * 5 * 1.5 % 1) * 200 / 1.5)

    def test_old_prices_are_refused(self):
        self.do("start", 200_000.0)
        for day in ("2026-11-26", "2026-12-02", None):
            self.assertIn("refresh them first", self.do("plan", ranking(day)))
        self.assertEqual(self.wallet["planned"], "")

    def test_a_stopped_portfolio_sells_everything_and_buys_nothing(self):
        self.bought(("A", "X", 100.0), ("B", "Y", 100.0))
        self.do("stop")
        self.assertIn("already running", self.do("start", 500_000.0))
        self.do("plan", ranking(self.next(), [("C", "Z", 10.0)], {"A": state(101.0), "B": state(99.0)}))
        self.assertEqual((self.wallet["sells"], self.wallet["buys"]), ({"A": "stopped", "B": "stopped"}, []))
        self.assertEqual(self.trade(A=([[100.0, 9999]], []), B=([[100.0, 9999]], [])), 2)
        self.do("start", 500_000.0)

    def test_random_months(self):
        rng, names = random.Random(4), [f"R{k}" for k in range(30)]
        price = {s: rng.uniform(40, 3000) for s in names}
        fills = 0
        with patch.dict(CONFIG["calendar"], years=[2026, 2027]):
            self.do("start", 1_000_000.0)
            for _ in range(90):
                as_of, closes = self.now.date().isoformat(), dict(price)
                self.next()
                split = {}
                for s in names:
                    price[s] *= 1 + rng.uniform(-.04, .042)
                    if rng.random() < .01:
                        split[s] = rng.choice([2, 5, 1.6])
                        price[s] /= split[s]
                best = rng.sample(names, 24)
                held = {s: state(closes[s] / split.get(s, 1) * rng.uniform(.98, 1.02), closes[s] / split.get(s, 1) if rng.random() < .95 else None,
                                 rng.choice([1, 24, 25, None]), rng.random() < .2, rng.random() < .1) for s in momentum.wallet(self.books[1])["lots"]}
                for h in held.values():
                    if rng.random() < .05:
                        h.update(close=None)
                self.do("plan", ranking(as_of, [(s, f"sector {names.index(s) % 7}", closes[s] / split.get(s, 1)) for s in best], held, rng.uniform(20000, 27000)))
                for _ in range(2):
                    side = lambda s, way: [[round(price[s] * (1 + way * .0004 * k), 2), rng.choice([0, 3, 90, 2000, 40_000])] for k in range(1, rng.choice([1, 3, 6]))]
                    fills += self.trade({s: price[s] for s in names if rng.random() < .9}, **{s: (side(s, -1), side(s, 1)) for s in names if rng.random() < .7})
            self.assertGreater(fills, 50)
            self.assertGreater(len({t["why"] for t in self.wallet["closed"]}), 1)
            self.assertGreaterEqual(self.wallet["cash"], 0)


    # ------------------------------------------------------------------------------------------------- the careful version
    def test_the_careful_version_buys_less_and_slower(self):
        for book in self.books:
            with patch.dict(os.environ, {"INDIA_RUST": "0"} if book is self.books[0] else {}):
                momentum.start(book, 1_000_000.0, self.now, True)
        self.assertEqual(self.stored(self.books[0]), self.stored(self.books[1]))
        self.assertIn("incomplete", self.do("plan", {**ranking("2026-12-01"), "coverage": .8}))
        names = [f"A{k}" for k in range(8)]
        self.do("plan", ranking("2026-12-01", [(s, s, 100.0) for s in names]))
        thin = {"A0": ([[99.0, 9000]], [[100.0, 9000]]), "A1": ([], [[100.0, 9000]])}
        self.assertEqual(self.trade(**thin), 0)                                        # 1 % between buyers and sellers; no buyers
        fair = {s: ([[99.95, 9000]], [[100.0, 9000]]) for s in names}
        self.assertEqual(self.trade(**fair), 4)
        self.assertEqual({lot["qty"] for lot in self.wallet["lots"].values()}, {395})  # half of a place
        self.next()
        self.trade({s: 80.0 for s in self.wallet["lots"]})                             # 3.2 % of the wallet lost since the last close
        self.assertTrue(momentum.paused(self.wallet))
        self.assertEqual(self.trade(**fair), 0)
        self.trade({s: 99.0 for s in self.wallet["lots"]})
        self.assertEqual(self.trade(**fair), 4)


class InTheFleet(unittest.TestCase):
    """From the first poll of the day to a filled order, with a fake broker."""
    def test_plans_and_fills(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        book, asked, moment = Ledger(Path(tmp.name) / "t.db"), [], [NOW]
        class Broker:
            def quotes(self, tickers): return {t: {"price": 100.0, "stamp": moment[0].timestamp(), "volume": 1} for t in tickers}
            def depth(self, ticker):
                asked.append(ticker)
                if ticker == "NSE:LOCKED-EQ":
                    raise ValueError("One-sided or crossed FYERS order book")
                return {"bid": 99.9, "ask": 100.0, "lower": 90.0, "upper": 110.0, "bids": [[99.9, 5000]], "asks": [[100.0, 5000]]}
        book.control("start", NOW)
        fleet = Fleet(book, Broker(), clock=lambda: moment[0])
        poll = lambda: asyncio.run(fleet.bus.send(Event("Poll", "", {})))
        found = ranking("2026-12-01", [("LOCKED", "X", 100.0)] + [(f"A{k}", f"{k}", 100.0) for k in range(4)])
        with patch.object(momentum, "rank", return_value=found) as rank:
            poll()
            rank.assert_not_called()                                                   # nobody started a portfolio
            momentum.start(book, 600_000.0, NOW)
            for _ in range(4):
                moment[0] += timedelta(seconds=11)
                poll()
            rank.assert_called_once()
        self.assertEqual(set(momentum.wallet(book)["lots"]), {"A0", "A1", "A2", "A3"})
        self.assertEqual(asked.count("NSE:LOCKED-EQ"), 1)                              # not at every poll
        self.assertFalse(book.positions())                                             # the main book is untouched
        self.assertEqual(book.report()["nav"], CONFIG["risk"]["initial_nav"])

    def test_its_problems_never_hold_up_the_main_book(self):
        for broken in ("wallet", "trade"):
            with self.subTest(broken), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                book, moment = Ledger(Path(tmp) / "t.db"), [NOW]
                book.control("start", NOW)
                proposal = {"symbol": "MAIN", "entry": 100.0, "stop": 98.0, "target": 106.0, "product": "CNC", "tier": "TREND", "strategy": "x", "confidence": 1.0,
                            "expires": (NOW + timedelta(days=9)).isoformat(), "features": {}, "bar_time": 1}
                market = {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": "X", "adv": 1e9, "multiplier": 1.0, "max_correlation": 0.0}
                self.assertEqual(book.entry(proposal, {"verdict": "APPROVE", "conviction": 9}, market, NOW), "APPROVED")
                momentum.start(book, 600_000.0, NOW)
                class Broker:
                    def quotes(self, tickers): return {t: {"price": 97.0, "stamp": moment[0].timestamp()} for t in tickers}
                    def depth(self, ticker): return {"bid": 96.9, "ask": 97.0, "lower": 90.0, "upper": 110.0, "bids": [[96.9, 9000]], "asks": [[97.0, 9000]]}
                fleet = Fleet(book, Broker(), clock=lambda: moment[0])
                with patch.object(momentum, "rank", return_value=ranking("2026-12-01", [("A", "X", 97.0)])), \
                     patch.object(momentum, broken, side_effect=RuntimeError("disk image is malformed")):
                    for _ in range(3):
                        moment[0] += timedelta(seconds=11)
                        asyncio.run(fleet.bus.send(Event("Poll", "", {})))
                report = book.report()
                self.assertEqual([t["reason"] for t in report["trades"]], ["gap_stop"])
                self.assertEqual(report["funnel"]["SystemAlert"], 1)                    # written down once, not at every poll

    def test_old_prices_do_not_stop_the_fleet(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        book = Ledger(Path(tmp.name) / "t.db")
        book.control("start", NOW)
        momentum.start(book, 600_000.0, NOW)
        class Broker:
            def quotes(self, tickers): return {}
        fleet = Fleet(book, Broker(), clock=lambda: NOW)
        with patch.object(momentum, "rank", return_value=ranking("2026-11-20")):
            asyncio.run(fleet.bus.send(Event("Poll", "", {})))
        self.assertIn("SystemAlert", book.report()["funnel"])


if __name__ == "__main__":
    unittest.main()
