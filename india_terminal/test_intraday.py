"""The intraday book: its signals in both directions, its wallet with margins and short sales, and Zerodha's margin list.
Run: python -m unittest india_terminal.test_intraday

Every step runs in Python and in Rust and must leave the same wallet."""
import asyncio
import json
import os
import random
import tempfile
import time
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import intraday, intraday_desk, margins, rustcore, service
from .fleet import Event, Fleet, manual_intraday
from .ledger import Ledger
from .market import CONFIG, IST
from .test_rustcore import bars_for, sessions, stamp

RULES = CONFIG["intraday"]
REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
NOW = datetime(2026, 12, 2, 10, 0, 5, tzinfo=IST)
OPEN = datetime(2026, 12, 2, 9, 15, tzinfo=IST)
APPROVE = {"verdict": "APPROVE", "conviction": 8, "bull": "a", "bear": "b", "risk": "c"}


def bar(k, o, h, l, c, v=1000, day=OPEN):
    return {"t": int(day.timestamp()) + 900 * k, "o": o, "h": h, "l": l, "c": c, "v": v}


def month(volume=900, close=100.0):
    """The first bar of 20 earlier sessions, and their last one."""
    out = []
    for d in sessions(20, date(2026, 12, 1)):
        start = datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST)
        out += [bar(0, 100, 101, 99, 100, volume, start), bar(24, 100, 101, 99, close, 500, start)]
    return out


DAILY = [{"t": stamp(d), "o": 100, "h": 102, "l": 98, "c": 100, "v": 1e6} for d in sessions(30, date(2026, 12, 1))]


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Orders(unittest.TestCase):
    def orders(self, bars, daily=DAILY, bid=99.95, ask=100.0, imbalance=0.0, ex_date=False, now=NOW, **morning):
        rules = {**RULES, "morning": {**RULES["morning"], **morning}}
        with patch.dict(CONFIG, intraday=rules):
            python, turned = (intraday.python_orders(bars, daily, bid, ask, imbalance, ex_date, now, flip) for flip in (False, True))
            rust = [rustcore.call("intraday_orders", now.timestamp(), bars=bars, daily=daily, bid=bid, ask=ask, imbalance=imbalance, flip=flip,
                                  ex_date=ex_date, at=now.isoformat(), rules=rules, stop_floor=CONFIG["risk"]["stop_floor"]) for flip in (False, True)]
        self.assertEqual(json.dumps([python, turned]), json.dumps(rust))
        for o, other in zip(python, turned, strict=True):                              # the mirror image: the other side, stop and target swapped
            self.assertEqual({o["side"], other["side"]}, {"LONG", "SHORT"})
            self.assertEqual((other["stop"], other["target"], other["entry"]), (o["target"], o["stop"], bid if o["side"] == "LONG" else ask))
            self.assertEqual(other["strategy"], o["strategy"] + ", reversed")
        return python

    def names(self, *args, **kw):
        return [(o["strategy"], o["side"]) for o in self.orders(*args, **kw)]

    def test_a_falling_first_bar_and_a_close_below_it(self):
        today = [bar(0, 100, 100.5, 99, 99.2, 2000), bar(1, 99.2, 99.6, 99.1, 99.5), bar(2, 99.5, 99.5, 98, 98.4)]
        found = self.orders(month() + today, bid=98.4, ask=98.45)
        first = found[0]
        self.assertEqual((first["strategy"], first["side"], first["cover"]), ("Short ORB 15m", "SHORT", "11:00"))
        self.assertEqual((first["stop"], first["target"]), (99.0, 97.22))              # at least 0.6 %, and twice that as the target
        for wrong in (month(2500) + today, month()[:20] + today,                       # little volume; too little history
                      month() + [bar(0, 99, 100.5, 99, 99.2, 2000)] + today[1:],       # a rising first bar
                      month() + today + [bar(3, 98.4, 98.5, 97, 97.5)],                # not the first close below it
                      month() + [today[0], today[2]]):                                 # a bar is missing
            self.assertNotIn(("Short ORB 15m", "SHORT"), self.names(wrong))
        self.assertNotIn(("Short ORB 15m", "SHORT"), self.names(month() + today, orb=False))

    def test_a_rally_that_fails(self):
        today = [bar(0, 100, 100.2, 99.8, 100, 5000), bar(1, 100, 102.6, 99.9, 102.5), bar(2, 102.4, 102.5, 100.9, 101)]
        self.assertNotIn(("Short failed rally", "SHORT"), self.names(month() + today, bid=101.0))
        today[2] = bar(2, 102.4, 102.7, 99.5, 99.8)
        self.assertNotIn(("Short failed rally", "SHORT"), self.names(month() + today, bid=99.8))        # already below the average
        today[1] = bar(1, 101, 102.6, 101.5, 102.5)
        today[2] = bar(2, 102.4, 102.7, 101, 101.3)
        order = next(o for o in self.orders(month() + today, bid=101.3) if o["strategy"] == "Short failed rally")
        self.assertEqual(order["stop"], 102.71)                                        # one tick above the high
        self.assertLess(order["target"], 101)
        self.assertNotIn(("Short failed rally", "SHORT"), self.names(month() + today, bid=101.3, now=NOW + timedelta(days=3)))

    def test_the_two_that_are_switched_off(self):
        gap = [bar(0, 101, 101.2, 100.6, 100.7, 2000), bar(1, 100.7, 100.8, 100.2, 100.3)]
        self.assertNotIn(("Short gap fade", "SHORT"), self.names(month() + gap, bid=100.9))
        self.assertIn(("Short gap fade", "SHORT"), self.names(month() + gap, bid=100.9, gap_fade=True))
        self.assertNotIn(("Short gap fade", "SHORT"), self.names(month() + gap, bid=100.9, gap_fade=True, ex_date=True))
        high = [bar(0, 101, 102.5, 100.6, 102.3), bar(1, 102.3, 102.4, 101, 101.5)]
        self.assertIn(("Short failed high", "SHORT"), self.names(month() + high, bid=101.5, failed_high=True))
        self.assertNotIn(("Short failed high", "SHORT"), self.names(month() + high, bid=101.5))

    def test_the_fleets_signals_in_both_directions(self):
        seen, stamps = set(), [int(OPEN.timestamp()) - 900 * k for k in range(80, 0, -1)]
        for seed in range(300):
            keys = ("t", "o", "h", "l", "c", "v")
            swing = .0005 if seed % 3 else .004
            bars = [dict(zip(keys, b)) for b in bars_for(stamps, seed, drift=(seed % 7 - 3) * .0004, swing=swing)]
            if seed % 3 == 1:                                                          # a jump out of a quiet stretch
                jump = 1.02 if seed % 2 else .98
                bars[-1]["c"] *= jump
                bars[-1]["h"], bars[-1]["l"] = max(bars[-1]["h"], bars[-1]["c"]), min(bars[-1]["l"], bars[-1]["c"])
                for b in bars[-11:-1]:
                    b.update(h=max(b["o"], b["c"]), l=min(b["o"], b["c"]))
            price = bars[-1]["c"]
            for o in self.orders(bars, bid=price * .9999, ask=price, imbalance=random.Random(seed).uniform(-1, 1)):
                sign = 1 if o["side"] == "LONG" else -1
                self.assertTrue(sign * o["stop"] < sign * o["entry"] < sign * o["target"])
                self.assertGreaterEqual(sign * (o["entry"] - o["stop"]), o["entry"] * CONFIG["risk"]["stop_floor"] - 1e-9)
                seen.add((o["strategy"], o["side"]))
        self.assertEqual(seen, {(s, d) for s in ("EMA 9/21", "Volatility breakout") for d in ("LONG", "SHORT")})

    def test_prices_nse_accepts(self):
        for price, down, up in ((99.996, 99.99, 100.0), (640.02, 640.0, 640.05), (1626.83, 1626.8, 1626.9), (7000.2, 7000.0, 7000.5),
                                (12000.4, 12000.0, 12001.0), (45002.0, 45000.0, 45005.0), (1626.8, 1626.8, 1626.8)):
            self.assertEqual((intraday.grid(price, False), intraday.grid(price, True)), (down, up))

    def test_nothing_to_go_by(self):
        self.assertEqual(self.orders([]), [])
        self.assertEqual(self.orders(month()[:5], daily=[]), [])


def order(symbol="A", side="SHORT", entry=100.0, stop=None, target=None, bar=1, **more):
    sign = 1 if side == "LONG" else -1
    return {"symbol": symbol, "side": side, "entry": entry, "stop": stop or entry * (1 - sign * .01), "target": target or entry * (1 + sign * .02),
            "strategy": "test", "bar": bar, "cover": NOW.replace(hour=15, minute=0, second=0).isoformat(), **more}


def market(price=100.0, size=100_000, **more):
    return {"bids": [[price, size], [price * .999, size]], "asks": [[price, size], [price * 1.001, size]], "lower": price * .8,
            "upper": price * 1.2, "fresh": True, "exclusions": [], "halted": False, "sector": "Banks", "max_correlation": .1,
            "multiplier": 1.0, "adv": 1e9, "leverage": 5.0, **more}


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Wallet(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.books = [Ledger(Path(tmp.name) / name) for name in ("python.db", "rust.db")]
        self.now = NOW
        for book in self.books:
            book.control("start", NOW)
        self.do("start", 200_000, True)

    def do(self, name, *args):
        """The operation in Python on one ledger and in Rust on the other. Their answers and files must be equal."""
        def outcome(book, off):
            with patch.dict(os.environ, {"INDIA_RUST": "0"} if off else {}):
                try:
                    return json.dumps(getattr(intraday, name)(book, *args, self.now))
                except ValueError as exc:
                    return "refused: " + str(exc)
        python, rust = outcome(self.books[0], True), outcome(self.books[1], False)
        self.assertEqual(python, rust)
        dumps = []
        for book in self.books:
            with book.tx() as db:
                rows = [tuple(r) for t in ("intraday", "intraday_trades", "seen") for r in db.execute(f"SELECT * FROM {t}")]
                kept = [(r[0], r[1], {k: v for k, v in json.loads(r[2]).items() if k != "ocaml"})
                        for r in db.execute("SELECT kind,symbol,detail FROM events ORDER BY id")]
                dumps.append((rows, kept))
        self.assertEqual(*dumps)
        return python if python.startswith("refused") else json.loads(python)

    def enter(self, o=None, m=None, decision=APPROVE):
        return self.do("enter", o or order(), m or market(), decision)

    def trade(self, prices, size=100_000, seconds=10, books=True):
        self.now += timedelta(seconds=seconds)
        quotes = {s: {"price": p, "stamp": self.now.timestamp() - 1} for s, p in prices.items()}
        depth = {s: {"bids": [[p, size]], "asks": [[p, size]]} for s, p in prices.items()} if books else {}
        return self.do("trade", quotes, depth)

    @property
    def wallet(self):
        return intraday.wallet(self.books[1])

    def closed(self):
        return intraday.trades(self.books[1])

    def test_a_short_sale_that_pays(self):
        self.assertEqual(self.enter(), "APPROVED")
        lot = self.wallet["held"]["A"]
        self.assertEqual((lot["qty"], lot["margin"], lot["leverage"]), (1000, 20_000.0, 5.0))          # Rs 1,000 at risk, 1 % away
        self.assertEqual(self.trade({"A": 99.0}), 0)
        self.assertAlmostEqual(intraday.worth(self.wallet), 201_000 - lot["fee"])
        self.assertEqual(self.trade({"A": 97.9}), 1)                                                   # below the target of 98
        done, w = self.closed()[0], self.wallet
        self.assertEqual((done["why"], done["exit"], done["gross"]), ("target", 97.9, 1000 * (100 - 97.9)))
        self.assertAlmostEqual(w["cash"], 200_000 + done["net"])
        self.assertAlmostEqual(w["charges"], done["charges"])
        self.assertEqual(w["held"], {})

    def test_the_stop_costs_what_was_risked(self):
        for side, price in (("SHORT", 101.0), ("LONG", 99.0)):
            symbol = side[0]
            self.assertEqual(self.enter(order(symbol, side)), "APPROVED")
            self.assertEqual(self.trade({symbol: price}), 1)
            done = self.closed()[-1]
            self.assertEqual(done["why"], "stop")
            self.assertAlmostEqual(done["gross"], -1000, delta=10)

    def test_what_refuses_an_order(self):
        off = {"verdict": "REJECT", "conviction": 0}
        for wanted, o, m, decision in (
                ("DEBATE", None, None, off), ("SECTOR_CAP", None, market(sector="General"), APPROVE),
                ("SHORT_NOT_ALLOWED", None, market(leverage=None), APPROVE), ("MARKET_CONTROLS", None, market(halted=None), APPROVE),
                ("BAND_OR_BRACKET", None, market(upper=100.5), APPROVE), ("STOP_FLOOR", order(stop=100.2), None, APPROVE),
                ("REWARD_RISK", order(side="LONG", target=101.1), None, APPROVE), ("META_LABEL_SKIP", None, None, {**APPROVE, "meta_veto": True}),
                ("ORDER_BOOK", None, market(bids=[[99.0, 1000]]), APPROVE), ("MARGIN", None, market(multiplier=0), APPROVE),
                ("TARGET_BELOW_COSTS", order(target=99.9), None, APPROVE)):
            with self.subTest(wanted):
                o = {**(o or order()), "bar": wanted}
                self.assertEqual(self.enter(o, m, decision), wanted)
                self.assertEqual(self.enter(o, m, decision), "DUPLICATE")
        self.assertEqual(self.wallet["held"], {})

    def test_a_reversed_order_is_judged_by_what_the_signal_asked_for(self):
        bought = order(side="SHORT", stop=102.0, target=99.0, flipped=True)                 # was: buy at 100, stop 99, target 102
        sold = order(side="LONG", stop=98.0, target=101.0, flipped=True)                    # was: sell at 100, stop 101, target 98
        self.assertEqual(self.enter({**bought, "stop": 101.1, "bar": 1}), "REWARD_RISK")
        self.assertEqual(self.enter({**sold, "bar": 2}), "APPROVED")                        # the same figures refuse an ordinary purchase
        self.assertEqual(self.enter(order("B", "LONG", stop=98.0, target=101.0, bar=3)), "REWARD_RISK")
        self.assertEqual(self.enter({**bought, "symbol": "B", "bar": 4}), "APPROVED")
        self.now = NOW.replace(hour=13, minute=5)
        self.assertEqual(self.enter({**bought, "symbol": "C", "bar": 5}, market(sector="Oil")), "LATE_LONG")
        self.assertEqual(self.enter({**sold, "symbol": "C", "bar": 6}, market(sector="Oil")), "APPROVED")

    def test_asking_first_writes_nothing(self):
        self.assertEqual(self.enter(decision=None), "")
        self.do("switch", "shorts", False)
        self.assertEqual(self.enter(decision=None), "SHORTS_OFF")
        self.assertEqual(self.enter(order(side="LONG"), decision=None), "")
        self.now = NOW.replace(hour=13)
        self.assertEqual(self.enter(order(side="LONG"), decision=None), "LATE_LONG")
        self.assertEqual(self.enter(order(side="LONG", inr=50_000.0), decision=None), "")
        self.now = NOW.replace(hour=14, minute=45)
        self.assertEqual(self.enter(decision=None), "SESSION,SHORTS_OFF")
        with self.books[1].tx() as db:
            self.assertEqual(db.execute("SELECT count(*) FROM seen").fetchone()[0], 0)

    def test_leverage_makes_positions_larger_but_not_the_loss(self):
        for symbol, shares in (("A", 1666), ("B", 333)):                              # Rs 1,000 at risk; then what is left
            self.assertEqual(self.enter(order(symbol, stop=100.6), market(leverage=1.0, sector=symbol)), "APPROVED")
            self.assertEqual(self.wallet["held"][symbol]["qty"], shares)
        self.assertLess(intraday.free(self.wallet), 100)
        self.assertEqual(self.enter(order("C", stop=100.6), market(leverage=1.0, sector="C")), "MARGIN")
        self.do("switch", "stop", True)
        self.assertEqual(self.trade({"A": 100.0, "B": 100.0}), 2)
        self.assertEqual(self.closed()[0]["why"], "stopped")
        self.do("start", 200_000, True)
        for k, symbol in enumerate("CDEFGHI"):
            result = self.enter(order(symbol, stop=100.6, bar=symbol), market(sector=f"Sector {k}"))
            self.assertEqual(result, "APPROVED" if k < 5 else "MARGIN")                # four times its worth at most
        self.assertLessEqual(intraday.exposure(self.wallet), 4 * 200_000)

    def test_the_limits_on_positions_and_sectors(self):
        for k in range(6):
            self.assertEqual(self.enter(order(f"S{k}", stop=104, target=92), market(sector=f"Sector {k // 2}")), "APPROVED")
        self.assertEqual(self.enter(order("S0", bar=8), decision=None), "ALREADY_HELD,OPEN_CAP")
        self.assertEqual(self.enter(order("S7"), market(sector="Sector 1"), None), "OPEN_CAP,SECTOR_CAP")
        self.assertEqual(self.enter(order("S7", bar=9), market(sector="New", max_correlation=.9)), "OPEN_CAP,CORRELATION")

    def test_three_stops_pause_the_book_until_the_guard_is_switched_off(self):
        for symbol in "ABC":
            self.enter(order(symbol))
            self.trade({symbol: 101.0})
        self.assertEqual(self.enter(order("D"), decision=None), "STOP_GUARD")
        self.assertEqual(self.enter(order("A", bar=2), decision=None), "LOSS_COOLDOWN,STOP_GUARD")
        self.do("switch", "guard", False)
        self.assertEqual(self.enter(order("D"), decision=None), "")
        self.now += timedelta(minutes=61)
        self.assertEqual(self.enter(order("A", bar=2), decision=None), "")

    def test_a_bad_day_and_a_deep_fall_pause_it(self):
        self.enter(order(stop=104, target=80), market(sector="Banks"))
        self.assertEqual(self.wallet["held"]["A"]["qty"], 250)
        self.enter(order("B", stop=100.6), market(sector="IT"))
        self.trade({"A": 100.0, "B": 106.0}, books=False)                              # nobody sells: the loss grows
        self.assertIn("DAY_LOSS", self.enter(order("C"), decision=None))
        self.assertEqual(self.wallet["held"]["B"]["why"], "stop")
        self.trade({"A": 100.0, "B": 112.0}, books=False)
        self.assertIn("DAY_LOSS,DRAWDOWN", self.enter(order("C"), decision=None))
        self.trade({"A": 100.0, "B": 99.0})                                            # still due, although the price came back
        self.assertEqual((self.closed()[0]["symbol"], self.closed()[0]["why"], self.closed()[0]["exit"]), ("B", "stop", 99.0))
        self.do("switch", "resume", True)
        self.assertEqual(self.wallet["peak"], intraday.worth(self.wallet))

    def test_a_thin_book_fills_a_part_and_the_rest_stays_due(self):
        self.enter()
        self.assertEqual(self.trade({"A": 101.5}, size=300), 1)
        lot = self.wallet["held"]["A"]
        self.assertEqual((lot["qty"], lot["why"]), (700, "stop"))
        self.assertAlmostEqual(lot["margin"], 14_000)
        self.assertEqual(self.trade({"A": 100.5}), 1)
        self.assertEqual([(t["qty"], t["exit"]) for t in self.closed()], [(300, 101.5), (700, 100.5)])
        self.assertAlmostEqual(self.wallet["cash"], 200_000 + sum(t["net"] for t in self.closed()))

    def test_flat_before_the_close(self):
        morning = NOW.replace(hour=11, minute=0, second=0)
        self.enter({**order(), "cover": morning.isoformat()})
        self.enter(order("B"), market(sector="IT"))
        self.now = morning - timedelta(seconds=20)
        self.assertEqual(self.trade({"A": 100.0, "B": 100.0}), 0)
        self.assertEqual(self.trade({"A": 100.0, "B": 100.0}), 1)
        self.now = NOW.replace(hour=15, minute=0, second=0)
        self.assertEqual(self.trade({"A": 100.0, "B": 100.0}, seconds=0), 1)
        self.assertEqual([t["why"] for t in self.closed()], ["time", "square_off"])

    def test_what_could_not_be_closed_goes_first_the_next_day(self):
        self.enter()
        self.now += timedelta(days=1)
        self.assertEqual(self.trade({"A": 100.0}), 1)
        self.assertEqual(self.closed()[0]["why"], "square_off")
        self.assertEqual([d[0] for d in self.wallet["days"]], ["2026-12-03"])

    def test_old_prices_and_a_stopped_fleet_change_nothing(self):
        self.enter()
        self.now += timedelta(seconds=40)
        old = {"A": {"price": 101.5, "stamp": self.now.timestamp() - 31}}
        self.assertEqual(self.do("trade", old, {"A": {"asks": [[101.5, 5000]]}}), 0)
        for book in self.books:
            book.control("halt", self.now)
        self.assertEqual(self.trade({"A": 101.5}), 0)
        self.assertEqual(self.enter(order("B"), decision=None), "INACTIVE")

    def test_closing_by_hand(self):
        self.enter()
        self.assertIn("not in the intraday book", self.do("close", "B"))
        self.do("close", "A")
        self.assertEqual(self.trade({"A": 100.0}), 1)
        self.assertEqual(self.closed()[0]["why"], "manual")

    def test_starting_and_switching(self):
        self.assertIn("already running", self.do("start", 200_000, True))
        self.assertIn("Unknown switch", self.do("switch", "nonsense", True))
        self.assertFalse(self.wallet.get("flip"))
        seen = lambda: [intraday.view(book)["wallet"]["flip"] for book in self.books]  # what the Bots page shows
        self.assertEqual(seen(), [False, False])
        self.do("switch", "flip", True)
        self.assertTrue(self.wallet["flip"])
        self.assertEqual(seen(), [True, True])
        self.do("switch", "stop", True)
        self.assertIn("needs between", self.do("start", 10_000, True))
        self.assertIn("needs between", self.do("start", 1e9, True))
        self.do("start", 100_000, False)
        self.assertEqual((self.wallet["budget"], self.wallet["shorts"]), (100_000, False))

    def test_the_ocaml_gate_has_the_last_word(self):
        gate = "india_terminal.intraday.risk_gate.check_orders"
        with patch(gate, return_value=[{"status": "blocked", "qty": 1000}]):
            self.assertEqual(intraday.enter(self.books[1], order(), market(), APPROVE, self.now), "OCAML_GATE")
        self.assertEqual(self.wallet["held"], {})
        with patch(gate, side_effect=lambda orders, limits: [{"status": "agree", "qty": orders[0]["qty"]}]) as asked:
            self.assertEqual(intraday.enter(self.books[1], order(bar=2), market(), APPROVE, self.now), "APPROVED")
        mirror = asked.call_args[0][0][0]
        self.assertEqual((mirror["stop"], mirror["target"]), (99.0, 102.0))            # a short sale, seen in the mirror

    def test_any_day_leaves_the_same_wallet(self):
        rng, taken = random.Random(7), 0
        prices = {f"S{k}": 80.0 + 37 * k for k in range(9)}
        for step in range(260):
            self.now += timedelta(seconds=rng.randint(20, 110))
            for symbol in prices:
                prices[symbol] *= 1 + rng.gauss(0, .003)
            symbol = rng.choice(list(prices))
            price, side = round(prices[symbol], 2), rng.choice(("LONG", "SHORT"))
            sign, away = 1 if side == "LONG" else -1, rng.uniform(.004, .02)
            o = order(symbol, side, price, price * (1 - sign * away), price * (1 + sign * away * rng.uniform(1, 3)), step)
            m = market(price, rng.choice((40, 400, 100_000)), sector=f"X{int(symbol[1]) // 2}", leverage=rng.choice((None, 1.0, 2.0, 5.0)),
                       multiplier=rng.choice((1.0, .5)), max_correlation=rng.choice((None, .2, .2, .2)))
            taken += self.enter(o, m) == "APPROVED"
            self.trade({s: round(p, 2) for s, p in prices.items()}, rng.choice((70, 900, 100_000)), 5, rng.random() < .8)
            if step % 60 == 59:
                self.do("switch", "guard", False)
        self.assertGreater(taken, 15)
        self.assertGreater(len(self.closed()), 15)
        w = self.wallet
        paid = sum(lot["fee"] for lot in w["held"].values())
        self.assertAlmostEqual(w["cash"], 200_000 + sum(t["net"] for t in self.closed()) - paid, places=4)


def scan_row(symbol, week=.01, reasons=(), sector="Banks", **more):
    return {"symbol": symbol, "sector": sector, "tier": None, "reasons": list(reasons), "week": week, "log_turnover": 20.7, **more}


class WatchList(unittest.TestCase):
    def watch(self, rows, chosen=(), shorts=True, listed="ABCDEFGH"):
        with patch.object(intraday_desk.moneyflow, "risk_sector", side_effect=lambda s, sector: sector):
            found = intraday_desk.watch_list(rows, list(chosen), shorts, set(listed), {**RULES, "short_watch": 1, "sector_watch": 1})
        return {s: sides for s, (_, sides) in found.items()}

    def test_who_may_be_sold_short(self):
        rows = [scan_row("A"), scan_row("B", reasons=["risk_off"]), scan_row("C", reasons=["risk_off"]), scan_row("D", -.09), scan_row("E", -.02),
                scan_row("F", -.2, ["surveillance"]), scan_row("X", -.3), scan_row("G", -.5, sector=None), scan_row("H", None)]
        both, short = ("LONG", "SHORT"), ("SHORT",)
        self.assertEqual(self.watch(rows, rows[:1]), {"A": both, "B": short, "D": short})      # X is not on Zerodha's list, G has no sector
        self.assertEqual(self.watch(rows, rows[:1], shorts=False), {"A": ("LONG",)})
        self.assertEqual(self.watch(rows, [rows[6]], listed=""), {"X": ("LONG",)})


class InTheFleet(unittest.TestCase):
    """From a closed bar to a filled order and back, with a fake broker."""
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        home, self.now, self.prices = Path(tmp.name), datetime(2026, 12, 2, 10, 0, 20, tzinfo=IST), {"A": 98.4, "M": 100.0}
        self.asked, test = [], self
        (home / "scanner_tiers.jsonl").touch()
        today = [bar(0, 100, 100.5, 99, 99.2, 2000), bar(1, 99.2, 99.6, 99.1, 99.5), bar(2, 99.5, 99.5, 98, 98.4)]

        class Broker:
            def quotes(self, tickers):
                return {t: {"price": test.prices[t[4:-3]], "stamp": test.now.timestamp() - 1} for t in tickers if t[4:-3] in test.prices}

            def depth(self, ticker):
                price = test.prices[ticker[4:-3]]
                return {"bid": price, "ask": price + .05, "spread": .0005, "depth": 1e8, "lower": price * .8, "upper": price * 1.2, "imbalance": 0,
                        "bids": [[price, 90_000]], "asks": [[price + .05, 90_000]]}

            def history(self, symbol, minutes, days):
                test.asked.append(symbol)
                return [b for b in month() + today if b["t"] >= test.now.timestamp() - days * 86400]

            def halted(self): return False
        self.book = Ledger(home / "t.db")
        self.book.control("start", self.now)
        intraday.start(self.book, 200_000, True, self.now)
        found = {"rows": [scan_row("A", reasons=["risk_off"]), scan_row("M")]}
        controls = {"session_date": "2026-12-02", "symbols": {s: {"surveillance": False, "circuit_locked": False} for s in "AM"}}
        state = {"controls.json": controls, "margins.json": {"read": self.now.timestamp() - 60, "leverage": {"A": 5.0}}}
        for change in (patch.object(service, "STATE", home), patch.object(service, "scan", return_value=found),
                       patch.object(service, "scan_cached", return_value=found), patch.object(service, "records", return_value=DAILY),
                       patch.object(service, "read", side_effect=lambda name, default=None: state.get(name, default)),
                       patch.object(intraday_desk.moneyflow, "risk_sector", side_effect=lambda s, sector: sector)):
            change.start()
            self.addCleanup(change.stop)
        self.cases = []
        self.fleet = Fleet(self.book, Broker(), judge=lambda case: self.cases.append(case) or APPROVE, clock=lambda: self.now)

    def poll(self, seconds=11):
        self.now += timedelta(seconds=seconds)
        asyncio.run(self.fleet.bus.send(Event("Poll", "", {})))

    def events(self, kind):
        with self.book.tx() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind=? ORDER BY id", (kind,))]

    def test_from_a_signal_to_the_target(self):
        self.poll()
        self.assertEqual(self.events("SystemAlert"), [])
        lot = intraday.wallet(self.book)["held"]["A"]
        self.assertEqual((lot["side"], lot["strategy"], lot["entry"], lot["cover"][11:16]), ("SHORT", "Short ORB 15m", 98.4, "11:00"))
        self.assertEqual([(c["side"], c["product"], c["stop"]) for c in self.cases], [("SHORT", "MIS", 99.0)])
        self.poll()
        self.assertEqual((len(self.cases), self.asked), (1, ["A"]))                    # one bar, one look
        self.prices["A"] = 97.1
        self.poll()
        self.assertEqual([t["why"] for t in intraday.trades(self.book)], ["target"])
        self.assertFalse(self.book.positions())
        self.assertEqual(self.book.report()["nav"], CONFIG["risk"]["initial_nav"])     # the main account is untouched

    def test_a_price_that_ran_away_during_the_debate(self):
        def judge(case):
            self.prices["A"] = 98.0
            return APPROVE
        self.fleet.judge = judge
        self.poll()
        self.assertEqual(self.events("IntradayDecision")[0]["vetoes"], ["MARKET_CONTROLS"])

    def test_stops_are_watched_while_the_ai_thinks(self):
        proposal = {"symbol": "M", "entry": 100.0, "stop": 98.0, "target": 106.0, "product": "CNC", "tier": "TREND", "strategy": "x", "confidence": 1.0,
                    "expires": (self.now + timedelta(days=9)).isoformat(), "features": {}, "bar_time": 1}
        facts = {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": "IT", "adv": 1e9, "multiplier": 1.0,
                 "max_correlation": 0.}
        self.assertEqual(self.book.entry(proposal, APPROVE, facts, self.now), "APPROVED")
        m = {**market(), "sector": "Pharma"}
        self.assertEqual(intraday.enter(self.book, order("M"), m, APPROVE, self.now), "APPROVED")

        def judge(case):                                                               # both stops are passed while it thinks
            self.prices["M"], self.now = 97.0, self.now + timedelta(seconds=10)
            time.sleep(.15)
            done = [t["reason"] for t in self.book.report()["trades"]]
            self.prices["M"], self.now = 101.5, self.now + timedelta(seconds=10)
            time.sleep(.15)
            seen.append((done, [t["why"] for t in intraday.trades(self.book)]))
            return APPROVE
        seen, self.fleet.judge, self.fleet.POLL_EVERY = [], judge, .02
        self.poll()
        self.assertEqual(seen, [(["gap_stop"], ["target"])])                           # 97 is the short sale's target of 98

    def test_its_problems_never_hold_up_the_others(self):
        for broken in ("wallet", "orders"):
            with self.subTest(broken), patch.object(intraday, broken, side_effect=RuntimeError("disk image is malformed")):
                self.poll()
                self.poll()
        self.assertEqual(len([e for e in self.events("SystemAlert") if "malformed" in e["detail"]]), 3)     # watch, missed square-off, signals

    def test_open_positions_are_watched_when_the_scan_fails(self):
        self.poll()
        self.prices["A"], self.fleet.desk.slot = 99.5, None
        with patch.object(service, "scan", side_effect=RuntimeError("no scan")):
            self.poll()
        self.assertEqual([t["why"] for t in intraday.trades(self.book)], ["stop"])

    def test_an_order_by_hand(self):
        def ask(**more):
            payload = {"symbol": "A", "side": "SHORT", "inr": 50_000.0, "stop_pct": .02, "target_pct": .04, **more}
            return asyncio.run(manual_intraday(self.fleet, {"id": len(self.cases), "payload": payload, "actor": "admin"}))
        self.assertIn("not in the scanner universe", ask(symbol="Z"))
        self.assertEqual(ask(), "Sold short 507 A @ 98.40 (intraday book, paper)")
        self.assertEqual(self.cases, [])                                               # no AI
        self.cases.append(1)
        self.assertIn("SHORT_NOT_ALLOWED", ask(symbol="M"))
        intraday.switch(self.book, "stop", True, self.now)
        self.assertIn("Start the intraday book", ask(symbol="M"))


class Margins(unittest.TestCase):
    ROWS = [{"tradingsymbol": f"S{k}", "mis_margin": 20.0, "mis_multiplier": 5.0} for k in range(600)]

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        for change in (patch.object(service, "STATE", Path(tmp.name)),):
            change.start()
            self.addCleanup(change.stop)

    def test_only_rows_that_agree_count(self):
        rows = [{"tradingsymbol": "A", "mis_margin": 20, "mis_multiplier": 5}, {"tradingsymbol": "B", "mis_margin": 50, "mis_multiplier": 2},
                {"tradingsymbol": "C", "mis_margin": 100, "mis_multiplier": 1}, {"tradingsymbol": "D", "mis_margin": 20, "mis_multiplier": 4},
                {"tradingsymbol": "E", "mis_margin": 5, "mis_multiplier": 20}, {"tradingsymbol": "F", "mis_margin": None, "mis_multiplier": 5}, {}]
        self.assertEqual(margins.parse(json.dumps(rows)), {"A": 5.0, "B": 2.0})

    def test_a_bad_answer_never_replaces_the_list(self):
        self.assertEqual(margins.table(1e9), {})
        self.assertEqual(margins.refresh(1e9, lambda url: json.dumps(self.ROWS)), 600)
        self.assertIsNone(margins.refresh(1e9 + 3600, lambda url: self.fail("asked too often")))
        later = 1e9 + 21 * 3600
        self.assertIn("only 1", margins.refresh(later, lambda url: json.dumps(self.ROWS[:1])))
        self.assertEqual(margins.refresh(later + 3601, lambda url: "<html>"), "JSONDecodeError")
        self.assertEqual(len(margins.table(later)), 600)
        self.assertEqual(margins.table(1e9 + 5 * 86400), {})


if __name__ == "__main__":
    unittest.main()
