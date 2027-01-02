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
            full = momentum.python_rank(held or {}, now, by_risk=True)
        rust, measured = (rustcore.call("momentum", now.timestamp(), runtime=str(home), held=held or {}, rules=rules, by_risk=x) for x in (False, True))
        self.assertEqual(json.dumps([python, full]), json.dumps([rust, measured]))
        self.assertEqual({k: v for k, v in full.items() if k != "moves"}, python)
        self.moves = full.get("moves", {})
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
        self.assertTrue(all(len(run) == 63 for run in self.moves.values()))
        self.assertEqual([sum(x is None for x in self.moves[s]) for s in ("S00", "GONE", "HOLE", "UNKNOWN")], [0, 4, 2, 63])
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

    def named(self, book, held=None, opened=None, home=None, now=NOW):
        home = home or self.home
        with patch.object(data, "RUNTIME", home), patch.object(service, "STATE", home / "india"):
            python = momentum.python_rank(held or {}, now, book=book, opened=opened)
        rust = rustcore.call("momentum", now.timestamp(), runtime=str(home), held=held or {}, opened=opened or {}, rules=momentum.rules_for(False, book))
        self.assertEqual(json.dumps(python), json.dumps(rust))
        return rust

    def test_the_leaders_beat_the_market(self):
        found = self.named("leader", {"S00": "2026-12-01"})
        names = [r["symbol"] for r in found["rows"]]
        self.assertGreater(len(names), 10)
        self.assertGreater(sum(int(n[1:]) for n in names if n[1:].isdigit()) / sum(n[1:].isdigit() for n in names), 20)       # S39 rises most
        self.assertNotIn("out", found["held"]["S00"])
        market = [100 * 1.001 ** k * (1 + .01 * (k % 3)) for k in range(253)]
        self.assertAlmostEqual(momentum.beyond([5 * m for m in market], market, 21), 0)                                      # moves with the market
        self.assertGreater(momentum.beyond([m * 1.001 ** k for k, m in enumerate(market)], market, 21), 1)
        self.assertEqual(momentum.beyond([7.0] * 253, market, 21), 0.0)

    def test_a_break_out_of_a_quiet_spell(self):
        def archive(home, last, wide=.002, spell=30):
            """A steady rise with ranges of 2 %, then `spell` sessions with ranges of `wide`, then a last close `last` above them."""
            make_archive(home)
            daily, rows, price = [stamp(d) for d in DAYS], [], 100.0
            for i, t in enumerate(daily):
                calm = i >= len(daily) - spell
                price *= 1.002 if not calm else 1.0
                half = wide / 2 if calm else .01
                rows.append(("CALM", 1440, t, price, price * (1 + half), price * (1 - half), price, 5e7, "NSE"))
            rows[-1] = (*rows[-1][:4], price * (1 + max(last, 0) + .001), price * (1 + min(last, 0) - .001), price * (1 + last), 5e7, "NSE")
            with closing(sqlite3.connect(home / "candles.db")) as db, db:
                db.executemany("INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?)", rows)
            with closing(sqlite3.connect(home / "stock_master.db")) as db, db:
                db.execute("INSERT INTO stocks VALUES ('CALM','CALM','EQ','IT','INECALM','NSE')")
            path = home / "india" / "universe.json"
            path.write_text(json.dumps({"symbols": json.loads(path.read_text())["symbols"] + [{"symbol": "CALM", "rank": 99}]}))
        for case, last, more, bought, out in (("breaks out", .02, {}, True, None), ("stays inside", .0005, {}, False, None), ("was not quiet", .06, {"wide": .05}, False, None),
                                              ("falls out", -.02, {}, False, "low")):
            with self.subTest(case), tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
                archive(Path(tmp), last, **more)
                found = self.named("quiet", {"CALM": "2026-12-01"}, {"CALM": DAYS[-5].isoformat()}, Path(tmp))
                self.assertEqual("CALM" in [r["symbol"] for r in found["rows"]], bought)
                self.assertEqual(found["held"]["CALM"]["out"], out)

    def test_when_the_quiet_one_sells(self):
        rules, flat = momentum.rules_for(False, "quiet"), [100.0] * 15
        spans = [(101.0, 99.0)] * 15
        self.assertIsNone(momentum.weakness(flat, spans, flat, rules))
        self.assertEqual(momentum.weakness([*flat[:-1], 98.9], spans, flat, rules), "low")
        self.assertEqual(momentum.weakness(flat, spans, [108.5, 100.0], rules), "trail")                                     # 4 ranges of 2 below its best
        self.assertIsNone(momentum.weakness(flat, spans, [107.5, 100.0], rules))
        self.assertEqual([momentum.weakness(flat, spans, [100.0] * n, rules) for n in (0, 59, 60)], [None, None, "time"])
        self.assertEqual([momentum.weakness(None, None, [100.0] * n, rules) for n in (59, 60)], [None, "time"])
        days = {f"S{k:02}": DAYS[-1 - 3 * k].isoformat() for k in range(40)}
        held = self.named("quiet", {s: "2026-12-01" for s in (*days, "GONE", "HOLE", "UNKNOWN", "SPLIT")}, {**days, "GONE": DAYS[-70].isoformat(), "HOLE": "2027-01-01"})["held"]
        self.assertEqual({h["out"] for h in held.values()}, {None, "low", "trail", "time"})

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

    def do(self, name, *args, **which):
        """The operation in Python on one ledger and in Rust on the other. Their answers and files must be equal."""
        python, rust = self.books
        def outcome(fn, book):
            try:
                return json.dumps(fn(book, *args, self.now, **which))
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
            made = {r[0] for r in db.execute("SELECT name FROM sqlite_master")}
            return [db.execute(f"SELECT * FROM {t} ORDER BY 1").fetchall() for t in ("momentum", "portfolios", "events") if t in made]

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


    # ------------------------------------------------------------------------------------------------- sizes by risk
    @staticmethod
    def changes(rng, yearly, market=(), beta=0.0):
        """63 daily changes of a share that swings by `yearly`, partly with the market."""
        return [rng.gauss(0, yearly / 252 ** .5) + beta * m for m in market or [0.0] * 63]

    def test_sizes_by_risk(self):
        rng, rules = random.Random(3), {**RULES, "invest": .96}
        def scaled(yearly):                                                            # exactly this volatility
            x = self.changes(rng, yearly)
            mean = sum(x) / 63
            factor = yearly / (sum((v - mean) ** 2 for v in x) / 62 * 252) ** .5
            return [(v - mean) * factor for v in x]
        moves = {"CALM": scaled(.15), "USUAL": scaled(.28), "WILD": scaled(.5), "MAD": scaled(1.2), "STILL": [0.0] * 63, "YOUNG": [None] * 30 + scaled(.3)[30:]}
        moves["TWIN"] = [x + y / 20 for x, y in zip(moves["USUAL"], scaled(.28))]
        size = lambda holdings, *wanted: momentum.sizes(moves, holdings, wanted, rules)
        for name, expected in (("CALM", 1.15), ("USUAL", 1.0), ("WILD", (.28 / .5) ** .5), ("MAD", .6), ("STILL", 0), ("YOUNG", 0), ("NOBODY", 0)):
            self.assertAlmostEqual(size({}, name)[name], expected, msg=name)
        self.assertEqual(size({"USUAL": .08}, "TWIN"), {"TWIN": 0.0})                  # it moves like one it holds
        self.assertEqual(size({}, "USUAL", "TWIN", "CALM")["TWIN"], 0.0)               # or like one it is about to buy
        self.assertEqual(size({"YOUNG": .08}, "CALM"), {"CALM": 0.0})                  # a holding whose risk nobody knows
        self.assertEqual(size({"MAD": .5}, "CALM"), {"CALM": 0.0})                     # it swings too much already
        moves["ODD"], moves["EVEN"] = ([v if i % 2 == k and i < 62 else 0.0 for i, v in enumerate([.05, .05, -.05, -.05] * 16)][:63] for k in (0, 1))
        part = size({"ODD": .318}, "EVEN")["EVEN"] * .08                                # only a part of it still fits under 18 %
        self.assertTrue(0 < part < .6 * .08)
        variance = lambda s: sum(x * x for x in moves[s]) / 62 * 252                   # both are about 0 on average
        self.assertAlmostEqual((.318 ** 2 * variance("ODD") + part ** 2 * variance("EVEN")) ** .5, .18, places=3)

    def test_random_months_by_risk(self):
        rng, names, fills, sized = random.Random(8), [f"R{k}" for k in range(30)], 0, []
        price = {s: rng.uniform(40, 3000) for s in names}
        with patch.dict(CONFIG["calendar"], years=[2026, 2027]):
            for book in self.books:
                with patch.dict(os.environ, {"INDIA_RUST": "0"} if book is self.books[0] else {}):
                    momentum.start(book, 1_000_000.0, self.now, False, "quiet", True)
            self.assertTrue(momentum.wallet(self.books[1], "quiet")["by_risk"])
            for _ in range(60):
                as_of, closes = self.now.date().isoformat(), dict(price)
                self.next()
                price = {s: p * (1 + rng.uniform(-.04, .042)) for s, p in price.items()}
                held = {s: {**state(closes[s]), "out": rng.choice([None] * 9 + ["low"])} for s in momentum.wallet(self.books[1], "quiet")["lots"]}
                market, best = self.changes(rng, .15), rng.sample(names, 12)
                moves = {s: self.changes(rng, rng.choice([.15, .3, .6]), market, rng.choice([.5, 1, 2])) for s in sorted({*best, *held}) if rng.random() < .97}      # a set's order differs from run to run
                for run in moves.values():
                    if rng.random() < .1:
                        run[rng.randrange(63)] = None
                found = {**ranking(as_of, [(s, f"sector {names.index(s) % 7}", closes[s]) for s in best], held), "moves": moves}
                self.do("plan", found, book="quiet")
                sized += [b["size"] for b in momentum.wallet(self.books[1], "quiet")["buys"]]
                quotes = {s: {"price": price[s], "stamp": self.now.timestamp()} for s in names}
                fills += self.do("trade", quotes, {s: {"bids": [[price[s] * .9996, 9000]], "asks": [[price[s], 9000]]} for s in names if rng.random() < .8}, book="quiet")
        self.assertGreater(fills, 30)
        self.assertTrue(all(0 < x <= 1.15 for x in sized) and min(sized) < .6 and max(sized) > 1, (min(sized), max(sized)))
        lots = momentum.wallet(self.books[1], "quiet")
        self.assertGreaterEqual(lots["cash"], 0)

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


    # ------------------------------------------------------------------------------------------------- the other two
    def test_every_portfolio_has_its_own_money(self):
        for name in momentum.BOOKS:
            self.assertEqual(self.do("stop", book=name), f"refused: There is no {name} portfolio")
        self.do("start", 200_000.0, book="leader")
        self.assertIn("leader portfolio is already running", self.do("start", 200_000.0, book="leader"))
        self.assertIsNone(self.wallet)
        self.do("start", 300_000.0, book="quiet")
        self.do("start", 400_000.0)
        for name, stock in zip(momentum.BOOKS, "ABC"):
            self.do("plan", ranking("2026-12-01", [(stock, "X", 100.0)]), book=name)
            offers = {s: {"bids": [], "asks": [[100.0, 9000]]} for s in "ABC"}
            self.assertEqual(self.do("trade", {}, offers, book=name), 1)
        self.do("stop", book="quiet")
        wallets = [momentum.wallet(self.books[1], name) for name in momentum.BOOKS]
        self.assertEqual([(w["budget"], [*w["lots"]], w["stopped"]) for w in wallets],
                         [(400_000.0, ["A"], False), (200_000.0, ["B"], False), (300_000.0, ["C"], True)])
        self.assertEqual([w["lots"][s]["qty"] for w, s in zip(wallets, "ABC")], [316, 161, 242])          # 95 % and 97 % of the money
        for call in (momentum.wallet, momentum.stop):
            with self.assertRaisesRegex(ValueError, "Unknown portfolio"):
                call(self.books[1], *([] if call is momentum.wallet else [self.now]), book="other")

    def test_the_leader_sells_by_rank_only(self):
        self.do("start", 1_000_000.0, book="leader")
        names = ("KEEP", "WEAK", "RANK")
        self.do("plan", ranking("2026-12-01", [(s, "One", 100.0) for s in names]), book="leader")                 # one sector is fine
        self.assertEqual(self.do("trade", {}, {s: {"asks": [[100.0, 9000]]} for s in names}, book="leader"), 3)
        weak = {"KEEP": state(120.0), "WEAK": state(40.0 / .55, below=True), "RANK": state(99.0, rank=25)}
        self.now = datetime(2026, 12, 14, 9, 30, tzinfo=IST)
        self.do("plan", ranking("2026-12-11", held=weak), book="leader")
        self.assertEqual(momentum.wallet(self.books[1], "leader")["sells"], {})
        self.now = datetime(2027, 1, 4, 9, 30, tzinfo=IST)
        self.do("plan", ranking("2027-01-01", held=weak), book="leader")
        self.assertEqual(momentum.wallet(self.books[1], "leader")["sells"], {"RANK": "rank"})

    def test_the_quiet_one_buys_and_sells_every_day(self):
        wallet = lambda: momentum.wallet(self.books[1], "quiet")
        offer = lambda *names: {s: {"asks": [[100.0, 9000]], "bids": [[100.0, 9000]]} for s in names}
        self.do("start", 1_000_000.0, book="quiet")
        self.do("plan", ranking("2026-12-01", [("A", "X", 100.0), ("LATE", "X", 100.0)]), book="quiet")
        self.assertEqual(self.do("trade", {}, offer("A"), book="quiet"), 1)
        day = self.next()
        self.do("plan", ranking(day, [("B", "X", 100.0)], {"A": state(99.0, rank=None, below=True)}), book="quiet")
        self.assertEqual(([b["symbol"] for b in wallet()["buys"]], wallet()["sells"]), (["B"], {}))               # LATE's day is over
        self.assertEqual(self.do("trade", {}, offer("B", "LATE"), book="quiet"), 1)
        for why, stock in (("low", "A"), ("trail", "B")):
            day = self.next()
            held = {s: {**state(99.0, rank=None), "out": why if s == stock else None} for s in wallet()["lots"]}
            self.do("plan", ranking(day, held=held), book="quiet")
            self.assertEqual(wallet()["sells"], {stock: why})
            self.assertEqual(self.do("trade", {}, offer(stock), book="quiet"), 1)
        self.assertEqual([t["why"] for t in wallet()["closed"]], ["low", "trail"])

    def test_random_weeks_of_the_other_two(self):
        rng, names = random.Random(7), [f"R{k}" for k in range(30)]
        for name in ("leader", "quiet"):
            price, fills, start = {s: rng.uniform(40, 3000) for s in names}, 0, self.now
            with patch.dict(CONFIG["calendar"], years=[2026, 2027]):
                self.do("start", 1_000_000.0, book=name)
                for _ in range(60 if name == "quiet" else 200):                        # the leader reviews once a month
                    as_of, closes = self.now.date().isoformat(), dict(price)
                    self.next()
                    price = {s: p * (1 + rng.uniform(-.05, .052)) for s, p in price.items()}
                    held = {s: state(closes[s], rank=rng.choice([1, 24, 25, None]), below=rng.random() < .2, gap=rng.random() < .1) for s in momentum.wallet(self.books[1], name)["lots"]}
                    if name == "quiet":
                        for h in held.values():
                            h["out"] = rng.choice([None] * 9 + ["low", "trail", "time"])
                    best = rng.sample(names, rng.choice([0, 3, 24]))
                    self.do("plan", ranking(as_of, [(s, "One", closes[s]) for s in best], held, 25000.0), book=name)
                    side = lambda s, way: [[round(price[s] * (1 + way * .0004 * k), 2), rng.choice([0, 90, 2000, 40_000])] for k in range(1, 5)]
                    quotes = {s: {"price": price[s], "stamp": self.now.timestamp()} for s in names if rng.random() < .9}
                    fills += self.do("trade", quotes, {s: {"bids": side(s, -1), "asks": side(s, 1)} for s in names if rng.random() < .8}, book=name)
            w = momentum.wallet(self.books[1], name)
            self.assertGreater(fills, 30)
            self.assertGreaterEqual(w["cash"], 0)
            self.assertEqual({t["why"] for t in w["closed"]}, {"rank"} if name == "leader" else {"low", "trail", "time"})
            self.now = start


class InTheFleet(unittest.TestCase):
    """From the first poll of the day to a filled order, with a fake broker."""
    def test_three_portfolios_side_by_side(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        book, moment = Ledger(Path(tmp.name) / "t.db"), [NOW]
        class Broker:
            def quotes(self, tickers): return {t: {"price": 100.0, "stamp": moment[0].timestamp(), "volume": 1} for t in tickers}
            def depth(self, ticker): return {"bid": 99.9, "ask": 100.0, "lower": 90.0, "upper": 110.0, "bids": [[99.9, 5000]], "asks": [[100.0, 5000]]}
        book.control("start", NOW)
        for name in momentum.BOOKS:
            momentum.start(book, 100_000.0, NOW, book=name)
        fleet = Fleet(book, Broker(), clock=lambda: moment[0])
        def rank(held=None, now=None, careful=False, book="momentum", opened=None, by_risk=False):
            if book == "leader":
                raise ValueError("no prices")                                          # its trouble is its own
            return ranking("2026-12-01", [("SAME", "X", 100.0), (book.upper(), "Y", 100.0)])
        with patch.object(momentum, "rank", rank):
            for _ in range(3):
                moment[0] += timedelta(seconds=11)
                asyncio.run(fleet.bus.send(Event("Poll", "", {})))
        self.assertEqual([sorted(momentum.wallet(book, name)["lots"]) for name in momentum.BOOKS], [["MOMENTUM", "SAME"], [], ["QUIET", "SAME"]])
        self.assertEqual(book.report()["funnel"]["SystemAlert"], 1)
        self.assertEqual([momentum.view(book, name)["book"] for name in momentum.BOOKS], list(momentum.BOOKS))

    def test_portfolios_share_the_order_books_of_a_round_and_wait_for_the_main_account(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        book, moment, read = Ledger(Path(tmp.name) / "t.db"), [NOW], []
        class Broker:
            def quotes(self, tickers): return {t: {"price": 100.0, "stamp": moment[0].timestamp(), "volume": 1} for t in tickers}
            def depth(self, ticker):
                read.append(ticker)
                return {"bid": 99.9, "ask": 100.0, "lower": 90.0, "upper": 110.0, "bids": [[99.9, 5000]], "asks": [[100.0, 5000]]}
        book.control("start", NOW)
        for name in momentum.BOOKS:
            momentum.start(book, 1_000_000.0, NOW, book=name)
        fleet, order = Fleet(book, Broker(), clock=lambda: moment[0]), []
        exits, trades = fleet.exits, fleet.portfolio_trades
        async def seen_exits(*a): order.append("main"); return await exits(*a)
        async def seen_trades(*a): order.append("portfolios"); return await trades(*a)
        fleet.exits, fleet.portfolio_trades = seen_exits, seen_trades
        rank = lambda held=None, now=None, careful=False, book="momentum", opened=None, by_risk=False: ranking("2026-12-01", [(f"{book[0].upper()}{k}", f"{k}", 100.0) for k in range(6)])
        with patch.object(momentum, "rank", rank):
            for _ in range(5):
                before = len(read)
                moment[0] += timedelta(seconds=11)
                asyncio.run(fleet.bus.send(Event("Poll", "", {})))
                self.assertLessEqual(len(read) - before, 2 * fleet.BOOKS_A_POLL)
        self.assertEqual(order[:2], ["main", "portfolios"])
        self.assertEqual([len(momentum.wallet(book, name)["lots"]) for name in momentum.BOOKS], [6, 6, 6])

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
