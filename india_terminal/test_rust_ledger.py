"""The Rust ledger, bots and fleet rules against their Python originals. Run: python -m unittest india_terminal.test_rust_ledger

The replay sends the same random operations to two ledgers and compares every row after every step. For a longer one:
ZIEN_REPLAY_OPS=5000 ZIEN_REPLAY_SEED=7 python -m unittest india_terminal.test_rust_ledger.Replay"""
import json
import math
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import controls, fleet, paperbots, risk_gate, rustcore
from .ledger import Ledger
from .market import CONFIG, IST, RUNTIME
from .tests import clock

REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
OPS = int(os.environ.get("ZIEN_REPLAY_OPS", "500"))
SEED = int(os.environ.get("ZIEN_REPLAY_SEED", "1"))
APPEND_ONLY = ("events", "fills", "closed", "seen")
TABLES = APPEND_ONLY + ("controls", "positions", "equity", "robots", "bot_wallets")
YEARS = {**CONFIG["calendar"], "years": [2025, 2026]}


def dump(path, start=None):
    """Every value with its type, from the given rowids on for tables that only grow."""
    start = start or {}
    with closing(sqlite3.connect(path)) as db:
        out = {}
        for table in TABLES:
            columns = [r[1] for r in db.execute(f"PRAGMA table_info({table})")]
            if columns:
                typed = ",".join(f"typeof({c}),{c}" for c in columns)
                out[table] = db.execute(f"SELECT rowid,{typed} FROM {table} WHERE rowid>? ORDER BY rowid", (start.get(table, 0),)).fetchall()
        return out


def outcome(fn):
    try:
        return "value", json.dumps(fn())
    except (ValueError, KeyError, TypeError, AttributeError) as exc:
        return type(exc).__name__, str(exc)


class Pair:
    """One ledger run by Python and one by Rust."""
    def __init__(self, folder):
        self.python, self.rust = Ledger(Path(folder) / "python.db"), Ledger(Path(folder) / "rust.db")
        for book in (self.python, self.rust):
            with book.tx() as db:
                paperbots.schema(db)
        self.seen, self.orders = {}, []

    def both(self, name, *args, **kwargs):
        if name in ("create", "advance", "snapshot"):
            return (lambda: getattr(paperbots, "python_" + name)(self.python, *args),
                    lambda: getattr(paperbots, name)(self.rust, *args))
        python = getattr(self.python, "python_" + name)
        return lambda: python(*args, **kwargs), lambda: getattr(self.rust, name)(*args, **kwargs)

    def check(self, test, name, *args, rust_answers=True, **kwargs):
        python, rust = self.both(name, *args, **kwargs)
        rustcore._failure = None
        # The OCaml gate sees all approved orders at the end; its part in an entry is tested below.
        with patch.object(risk_gate, "check_orders", lambda orders, limits: self.orders.extend(orders) or [None]):
            expected, got = outcome(python), outcome(rust)
        test.assertEqual(expected, got, (name, args, kwargs))
        if rust_answers:
            test.assertEqual(rustcore.status(), "loaded", (name, args, kwargs))
        a, b = dump(self.python.path, self.seen), dump(self.rust.path, self.seen)
        test.assertEqual(a, b, (name, args, kwargs))
        self.seen.update({t: a[t][-1][0] for t in APPEND_ONLY if a[t]})
        return expected


class Market:
    """Random but plausible prices, proposals and clock."""
    def __init__(self, seed):
        self.rng = random.Random(seed)
        self.now = datetime(2025, 3, 3, 9, 20, tzinfo=IST)
        self.price = {f"S{i}": self.rng.uniform(20, 4000) for i in range(8)} | {"M&M": 3000.0, "नमस्ते": 77.05}
        self.bars = 0

    def tick(self):
        rng = self.rng
        self.now += timedelta(seconds=rng.choice([5, 40, 300, 1800, 5400]), microseconds=rng.choice([0, 0, 1, 250_000]))
        if self.now.hour >= 15 or rng.random() < .02:
            self.now = (self.now + timedelta(days=rng.choice([1, 1, 1, 2, 7, 30]))).replace(hour=9, minute=rng.randint(10, 40))
        for s in self.price:
            self.price[s] = max(5.0, self.price[s] * math.exp(rng.gauss(0, .006)))

    def amount(self, x):
        return self.rng.choice([round(x, 2), round(x, 2), x, max(1, round(x))])            # paise, any float, whole rupees

    def entry(self):
        rng, symbol = self.rng, self.rng.choice(list(self.price))
        price = self.amount(self.price[symbol])
        gap = rng.choice([.004, .0061, .01, .01, .015, .02, .02, .04])
        self.bars += rng.random() > .05                                                    # now and then the same bar twice
        proposal = dict(symbol=symbol, entry=price, stop=self.amount(price * (1 - gap)), target=self.amount(price * (1 + gap * rng.choice([.2, 2, 2, 2, 3]))),
                        product=rng.choice(["CNC", "MIS"]), expires=(self.now + timedelta(days=rng.choice([0, 3, 400]), hours=2)).isoformat(),
                        tier=rng.choice(["TREND", "SHORT_TERM"]), strategy="EMA 9/21", confidence=.65,
                        features={"vpin": rng.random(), "multiplier": 1.0}, bar_time=rng.choice([self.bars, f"manual-{self.bars}", self.bars + .5]))
        if rng.random() < .2:
            proposal["manual_inr"] = rng.choice([0, 5000, 25_000.5, 1e9])
        decision = rng.choice([{"verdict": "APPROVE", "conviction": rng.choice([5, 6, 6, 7, 8.5, 9, 10, 10]), "meta": {"p": rng.random()}, "bull": "é😀\n\"x\""}] * 25
                              + [{}, {"verdict": "REJECT"}, {"verdict": "APPROVE"}, {"verdict": "APPROVE", "conviction": 9, "meta_veto": True}])
        market = dict(ask=price, lower=rng.choice([1, price * .9]), upper=rng.choice([1e6, price * 1.1]), fresh=rng.random() > .03,
                      exclusions=rng.choice([[]] * 20 + [["ASM"]]), halted=rng.choice([False] * 20 + [True, None]),
                      sector=rng.choice(["Energy", "Banks", "IT", "Autos", "Pharma", "General", None]),
                      max_correlation=rng.choice([0, .2, .5, .84, .85, None]), multiplier=rng.choice([1, 1.0, .75, .5, .25, 0]),
                      adv=rng.choice([3e6, 1e8, 5e9]))
        if rng.random() < .6:
            market["asks"] = self.levels(price, 1)
        return proposal, decision, market

    def levels(self, best, way):
        """One side of an order book: up to five levels, each a little worse. Sometimes empty."""
        rng, out = self.rng, []
        for _ in range(rng.choice([0, 1, 3, 5, 5, 5, 5, 5])):
            out.append([best, rng.choice([0, 1, 7, 60, 400, 2500, 90_000])])
            best = self.amount(best * (1 + way * rng.choice([.0002, .0005, .001, .004])))
        return out

    def bids(self, symbol):
        return self.levels(self.amount(self.price[symbol] * .9995), -1) if self.rng.random() < .6 else None

    def bar(self, symbol):
        rng, c = self.rng, self.price[symbol]
        o = c * math.exp(rng.gauss(0, .004))
        h, l = max(o, c) * (1 + abs(rng.gauss(0, .008))), min(o, c) * (1 - abs(rng.gauss(0, .008)))
        if rng.random() < .3:
            o = h = l = c = self.amount(c)
        return dict(t=rng.choice([int(self.now.timestamp()), self.now.timestamp()]), o=o, h=h, l=l, c=c)


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Replay(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name)
        # limits small enough to reach
        calendar = patch.dict(CONFIG, calendar=YEARS, risk={**CONFIG["risk"], "open_cap": 4, "sector_cap": 2, "daily_cap": 8})
        calendar.start()
        self.addCleanup(calendar.stop)

    def replay(self, seed, ops):
        pair, market, tally = Pair(self.dir), Market(seed), {}
        rng, check = market.rng, lambda *a, **k: pair.check(self, *a, **k)
        check("control", "start", market.now)
        for _ in range(ops):
            market.tick()
            now = market.now
            held = [p["symbol"] for p in pair.python.python_positions()]
            symbol = rng.choice(held) if held and rng.random() < .9 else rng.choice(list(market.price))
            kind = rng.choices(["entry", "quote", "close_now", "modify", "control", "bot", "advance", "read"], [30, 34, 4, 5, 7, 2, 12, 6])[0]
            if kind == "entry":
                proposal, decision, facts = market.entry()
                kind = check("entry", proposal, decision, facts, now)[1].strip('"').split(",")[0]
            elif kind == "quote":
                bar = market.bar(symbol)
                locked = rng.random() < .05
                check("quote", symbol, bar, now, lower=bar["c"] if locked else 1, upper=1e7, bids=market.bids(symbol))
            elif kind == "close_now":
                check("close_now", symbol, market.amount(market.price[symbol]) * rng.choice([1, 1, 1, 0]), now, "manual_close", "admin",
                      market.bids(symbol))
            elif kind == "modify":
                price = market.price[symbol]
                check("modify", symbol, market.amount(price * rng.choice([.97, .99, 1.01])), market.amount(price * 1.03), now, "admin")
            elif kind == "control":
                action = rng.choice(["start", "start", "start", "release", "halt", "stop", "restart"])
                check("control", action, now, mode=rng.choice(["PAPER"] * 6 + ["OBSERVE", "LIVE"]), expected_generation=rng.choice([None] * 6 + [3]))
            elif kind == "bot":
                check("create", symbol, rng.choice(["SIP", "GRID", "DCA"]), rng.choice([500, 10_000, 90_000.5]), rng.choice([.01, .03, .5]), now, rng.random() > .1)
            elif kind == "advance":
                for bot in paperbots.python_snapshot(pair.python):
                    stamp = rng.choice([int(now.timestamp()), now.timestamp() - 3, now.timestamp() - 31])
                    check("advance", bot["id"], market.amount(market.price.get(bot["symbol"], 250.0)), stamp, now)
            else:
                for name in ("report", "controls", "positions", "snapshot"):
                    check(name)
            if kind in ("LOSS_BREAKER", "INACTIVE") or rng.random() < .1:                 # get going again after a halt
                check("control", "release", now)
                check("control", "start", now)
            tally[kind] = tally.get(kind, 0) + 1
        self.assertEqual(dump(pair.python.path), dump(pair.rust.path))
        return pair, tally

    def test_the_same_database_after_every_step(self):
        pair, tally = self.replay(SEED, OPS)
        report = pair.rust.report()
        if risk_gate.binary():
            verdicts = risk_gate.check_orders(pair.orders, CONFIG["risk"], timeout=30)
            self.assertEqual({v["status"] for v in verdicts}, {"agree"}, verdicts)
        self.assertTrue(all(type(year) is int for year in report["tax_years"]))
        if OPS >= 500:
            self.assertGreater(tally.get("APPROVED", 0), 10, tally)
            self.assertGreater(len(report["trades"]), 5)
        if os.environ.get("ZIEN_REPLAY_OPS"):
            print(f"\nseed {SEED}: {tally}\n  exits {report['by']['reason']}\n  tax {report['tax_years']}")

    def test_rules_a_random_history_rarely_reaches(self):
        pair, at = Pair(self.dir), lambda day, hm: datetime.fromisoformat(f"{day}T{hm}:00+05:30")
        check, bar_time = lambda *a, **k: pair.check(self, *a, **k), iter(range(1000))
        def buy(symbol, now, product="CNC", sector="Energy", **change):
            proposal = dict(symbol=symbol, entry=100, stop=98, target=106, product=product, tier="TREND", bar_time=next(bar_time),
                            expires=(now + timedelta(days=900)).isoformat())
            market = dict(fresh=True, exclusions=[], halted=False, lower=1, upper=1000, sector=sector, adv=1e9, multiplier=1, max_correlation=.1)
            return json.loads(check("entry", {**proposal, **change}, {"verdict": "APPROVE", "conviction": 9}, market, now)[1])
        def quote(symbol, price, now):
            check("quote", symbol, dict(t=now.timestamp(), **dict.fromkeys("ohlc", price)), now, lower=1, upper=1000)
        reasons = lambda: [t["reason"] for t in pair.rust.report()["trades"]]
        first = at("2025-03-05", "10:00")
        check("control", "start", first)
        self.assertEqual([buy(s, first, sector=x) for s, x in (("A", "IT"), ("B", "IT"), ("C", "Auto"), ("D", "Auto"))], ["APPROVED"] * 4)
        self.assertEqual(buy("E", first), "OPEN_CAP")
        for symbol, day in (("A", "2026-03-05"), ("B", "2026-03-06"), ("C", "2026-03-30"), ("D", "2026-04-01")):
            check("close_now", symbol, 250.55, at(day, "10:00"))                            # short-term on the anniversary, then long-term
        tax = pair.rust.report()["tax_years"]
        self.assertTrue(tax[2025]["short"] > 0 and tax[2025]["long"] > 125_000 and tax[2026]["long"] > 0, tax)
        day = "2026-04-06"
        self.assertEqual(buy("M", at(day, "14:30"), "MIS", target=103), "APPROVED")
        quote("M", 100.5, at(day, "14:59"))
        quote("M", 100.6, at(day, "15:00"))
        self.assertEqual(buy("N", at(day, "14:45"), "MIS"), "SESSION")
        day = "2026-04-07"
        for i, symbol in enumerate("PQR"):
            self.assertEqual(buy(symbol, at(day, f"10:{i}0")), "APPROVED")
            quote(symbol, 97.9, at(day, f"10:{i}5"))
        self.assertEqual(buy("R", at(day, "10:30")), "LOSS_COOLDOWN,STOP_GUARD")
        self.assertEqual(buy("OLD", at("2026-04-07", "10:40"), sector="Paper"), "STOP_GUARD")
        for i, symbol in enumerate("STUVW"):
            self.assertEqual(buy(symbol, at(day, f"14:{i}5"), sector=symbol, expires=at(day, "14:00").isoformat()), "APPROVED")
            quote(symbol, 100.4, at(day, f"14:{i}8"))
        self.assertEqual(buy("X", at(day, "14:50")), "DAILY_CAP")
        day = "2026-04-08"
        self.assertEqual(buy("Y", at(day, "10:00")), "APPROVED")
        quote("Y", 60, at(day, "10:05"))
        self.assertEqual((pair.rust.controls()["halted"], pair.rust.controls()["reason"]), (1, "Loss breaker"))
        self.assertEqual(buy("Z", at(day, "10:10")), "INACTIVE,LOSS_BREAKER")
        self.assertEqual(reasons(), ["manual_close"] * 4 + ["square_off"] + ["gap_stop"] * 3 + ["time"] * 5 + ["gap_stop"])
        for name in ("report", "controls", "positions"):
            check(name)

    def test_stops_of_older_positions_do_not_pause_purchases(self):
        pair, at = Pair(self.dir), lambda day, hm: datetime.fromisoformat(f"{day}T{hm}:00+05:30")
        bar_time = iter(range(1000))
        def buy(symbol, now):
            proposal = dict(symbol=symbol, entry=100, stop=98, target=106, product="CNC", tier="TREND", bar_time=next(bar_time), expires=(now + timedelta(days=9)).isoformat())
            market = dict(fresh=True, exclusions=[], halted=False, lower=1, upper=1000, sector=symbol, adv=1e9, multiplier=1, max_correlation=.1)
            return json.loads(pair.check(self, "entry", proposal, {"verdict": "APPROVE", "conviction": 9}, market, now)[1])
        def quote(symbol, price, now):
            pair.check(self, "quote", symbol, dict(t=now.timestamp(), **dict.fromkeys("ohlc", price)), now, lower=1, upper=1000)
        pair.check(self, "control", "start", at("2026-04-06", "10:00"))
        self.assertEqual([buy(s, at("2026-04-06", "10:00")) for s in "ABC"], ["APPROVED"] * 3)
        for symbol in "ABC":
            quote(symbol, 97.9, at("2026-04-07", "09:16"))                                  # all three fell overnight
        self.assertEqual([t["reason"] for t in pair.rust.report()["trades"]], ["gap_stop"] * 3)
        self.assertEqual(buy("NEW", at("2026-04-07", "10:00")), "APPROVED")
        for symbol in "DEF":                                                                # today's own stops still do
            self.assertEqual(buy(symbol, at("2026-04-08", "10:00")), "APPROVED")
            quote(symbol, 97.9, at("2026-04-08", "10:05"))
        self.assertEqual(buy("LATE", at("2026-04-08", "10:10")), "STOP_GUARD")

    def test_a_copy_of_the_real_ledger(self):
        source = RUNTIME / "india_terminal.db"
        if not source.exists():
            self.skipTest("no ledger in the runtime folder")
        for name in ("python.db", "rust.db"):
            with closing(sqlite3.connect(source.resolve().as_uri() + "?mode=ro", uri=True)) as a, closing(sqlite3.connect(self.dir / name)) as b:
                a.backup(b)
        self.replay(5, 60)

    def test_wrong_input_fails_the_same_way_and_writes_nothing(self):
        pair, now = Pair(self.dir), datetime(2026, 11, 20, 10, 30, tzinfo=IST)
        check = lambda *a, **k: pair.check(self, *a, rust_answers=False, **k)
        check("control", "start", now)
        proposal, decision, market = Market(3).entry()
        proposal.update(entry=100, stop=98, target=106, expires=now.isoformat(), bar_time=1)
        market.update(fresh=True, exclusions=[], halted=False, sector="Energy", lower=90, upper=110, multiplier=1)
        decision = {"verdict": "APPROVE", "conviction": 9}
        for wrong in ({"entry": None}, {"entry": math.nan}, {"stop": "98"}, {"bar_time": None}, {"product": "NRML"}):
            check("entry", {**proposal, **wrong}, decision, market, now)
        for wrong in ({"adv": None}, {"lower": None}, {"max_correlation": "high"}, {"adv": {1, 2}}):
            check("entry", proposal, decision, {**market, **wrong}, now)
        check("entry", proposal, decision, market, now.replace(tzinfo=None))
        for price in (math.nan, math.inf, None, "9"):
            check("close_now", proposal["symbol"], price, now)
        check("modify", proposal["symbol"], None, 5, now)
        check("advance", 99, 100.0, now.timestamp(), now)
        check("advance", 99, math.nan, now.timestamp(), now)

    def test_text_is_what_python_writes(self):
        """100,000 random values through the journal."""
        pair, rng, now = Pair(self.dir), random.Random(4), datetime(2026, 11, 20, 10, 30, tzinfo=IST)
        def value(depth=0):
            k = rng.randrange(9 if depth < 3 else 6)
            return (rng.choice([None, True, False]) if k == 0 else rng.randint(-10**rng.randint(1, 18), 10**18) if k == 1
                    else rng.choice([-1, 1]) * rng.random() * 10.0**rng.randint(-320, 300) if k == 2 else round(rng.uniform(0, 1e5), rng.randint(0, 6)) if k == 3
                    else float(rng.randint(-10**17, 10**17)) if k == 4 else "".join(chr(rng.choice([rng.randrange(0xD800), rng.randrange(0xE000, 0x110000), rng.randrange(128)])) for _ in range(4)) if k == 5
                    else [value(depth + 1) for _ in range(4)] if k in (6, 7) else {f"k{rng.random()}": value(depth + 1) for _ in range(4)})
        for i in range(5):
            decision = {"verdict": "REJECT", "values": [value() for _ in range(8000)]}
            proposal = {"symbol": "ACME", "bar_time": i, "product": "CNC", "entry": 100, "stop": 98, "target": 106, "expires": now.isoformat()}
            pair.check(self, "entry", proposal, decision, {}, now)


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Failures(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.book, self.now = Ledger(Path(temp.name) / "j.db"), clock()
        self.book.control("start", self.now)
        self.order = ({"symbol": "ACME", "product": "CNC", "entry": 100, "stop": 98, "target": 106, "tier": "TREND", "bar_time": 1,
                       "expires": clock(at="15:00").isoformat()}, {"verdict": "APPROVE", "conviction": 9},
                      {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": "Energy", "adv": 1e9, "multiplier": 1})

    def details(self, kind):
        with self.book.tx() as db:
            return [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind=?", (kind,))]

    def test_an_error_halfway_leaves_nothing_behind(self):
        with self.book.tx() as db:
            db.execute("INSERT INTO closed(data) VALUES('damaged')")
        before = dump(self.book.path)
        proposal, decision, market = self.order
        with self.assertRaises(rustcore.CoreError):                                        # after `seen` and an event were written
            rustcore.call("ledger", op="entry", path=str(self.book.path), at=self.now.isoformat(), risk=CONFIG["risk"], fees=CONFIG["fees"],
                          proposal=proposal, decision=decision, market=market)
        self.assertEqual(dump(self.book.path), before)

    def test_an_approval_waits_for_the_second_gate(self):
        before = dump(self.book.path)
        proposal, decision, market = self.order
        answer = self.book._core("propose", None, self.now, proposal=proposal, decision=decision, market=market)
        self.assertEqual((answer["result"], answer["order"]["qty"]), ("APPROVED", 1500))
        self.assertEqual(dump(self.book.path), before)

    def test_waits_for_another_writer(self):
        held = sqlite3.connect(self.book.path, isolation_level=None, check_same_thread=False)
        held.execute("BEGIN IMMEDIATE")
        threading.Timer(.7, lambda: (held.commit(), held.close())).start()
        start = time.monotonic()
        self.book.control("stop", self.now)
        self.assertGreater(time.monotonic() - start, .4)
        self.assertEqual((self.book.controls()["running"], rustcore.status()), (0, "loaded"))

    def test_two_processes_lose_nothing(self):
        script = ("import sys\nfrom datetime import datetime\nfrom pathlib import Path\nfrom india_terminal.ledger import Ledger\nfrom india_terminal import rustcore\n"
                  "from india_terminal.market import IST\nbook = Ledger(Path(sys.argv[1]))\n"
                  "for i in range(60):\n    book.control('stop', datetime.now(IST))\n    book.report()\n"
                  "    with book.tx() as db:\n        book.event(db, datetime.now(IST), 'Note')\nprint(rustcore.status())")
        run = lambda: subprocess.Popen([sys.executable, "-c", script, str(self.book.path)], stdout=subprocess.PIPE, text=True, cwd=rustcore.ROOT)
        workers = [run() for _ in range(3)]
        self.assertEqual([w.communicate(timeout=100)[0].strip() for w in workers], ["loaded"] * 3)
        self.assertEqual((len(self.details("STOP")), len(self.details("Note"))), (180, 180))

    def test_the_helper_process(self):
        with patch.object(rustcore, "_helper", rustcore._Helper()) as helper:
            self.addCleanup(helper.end)
            self.assertEqual((self.book.controls()["running"], rustcore.status()), (1, "loaded"))
            helper.process.kill()                                                          # between two requests: a new one starts
            helper.process.wait()
            self.assertEqual((self.book.controls()["running"], rustcore.status()), (1, "loaded"))
            helper.process.stdin.close()                                                   # it ends when the terminal does
            self.assertEqual(helper.process.wait(timeout=20), 0)

    def test_an_unknown_outcome_is_not_repeated(self):
        dying = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.readline()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        with patch.object(rustcore, "_helper", rustcore._Helper()) as helper, patch.object(self.book, "python_control") as python:
            helper.process = dying
            with self.assertRaises(rustcore.CoreLost):
                self.book.control("halt", self.now)
            python.assert_not_called()
            helper.process = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.buffer.readline()"], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
            self.assertEqual(self.book.controls()["running"], 1)                           # reading twice is harmless
        rustcore._failure = None

    def test_ocaml_can_only_block(self):
        def bought(status, qty=1500, **change):
            self.order[0]["bar_time"] += 1
            proposal, decision, market = self.order
            verdict = {"status": status, "qty": qty, "detail": ""}
            with patch.object(risk_gate, "check_orders", return_value=[verdict]) as check:
                result = self.book.entry(proposal, decision, {**market, **change}, self.now)
            if self.book.positions():
                self.book.close_now("ACME", 101, self.now)
            return result, self.details("RiskDecision")[-1], check.called
        self.assertEqual(bought("blocked"), ("OCAML_GATE", {"vetoes": ["OCAML_GATE"], "qty": 0, "ocaml": "blocked"}, True))
        self.assertEqual(bought("agree", halted=True), ("MARKET_CONTROLS", {"vetoes": ["MARKET_CONTROLS"], "qty": 0}, False))
        self.assertEqual(bought("agree"), ("APPROVED", {"vetoes": [], "qty": 1500, "ocaml": "agree"}, True))
        self.assertEqual(bought("unavailable")[1]["ocaml"], "unavailable")
        self.assertEqual(bought("agree", qty=7)[1]["ocaml"], "outdated")


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class FleetRules(unittest.TestCase):
    def near(self, a, b):
        if isinstance(a, float) and isinstance(b, float):
            self.assertTrue(math.isclose(a, b, rel_tol=1e-12, abs_tol=1e-12), (a, b))
        elif isinstance(a, dict):
            self.assertEqual(list(a), list(b))
            for k in a:
                self.near(a[k], b[k])
        else:
            self.assertEqual(a, b)

    def test_signals_and_brackets(self):
        rng, fired = random.Random(8), {"trend": 0, "breakout": 0, "toxic": 0, "wild": 0}
        for case in range(400):
            n, price, bars, noise = rng.choice([10, 21, 22, 49, 50, 60, 200, 300]), rng.uniform(20, 3000), [], rng.choice([.001, .003, .01])
            for i in range(n):
                sigma = noise * (.4 if n - 12 < i < n - 1 else rng.choice([6, 9]) if case % 5 == 0 and i > n - 20 else 1)
                move, volume = rng.gauss(0, sigma) + (3 * noise if i == n - 1 else 0), rng.randint(1000, 10**6)
                if case % 5 == 1 and i > n - 20:                                           # all the volume on a few large moves
                    move, volume = (rng.choice([-4, 4]) * noise, 10**6) if i % 4 == 0 else (0., 100)
                o, price = price, price * math.exp(move)
                bars.append(dict(t=1_796_097_600 + 900 * i, o=o, h=max(o, price) * (1 + rng.random() * sigma), l=min(o, price) * (1 - rng.random() * sigma),
                                 c=price, v=rng.choice([0, rng.randint(100, 10**6)]) if case % 7 == 0 else volume))
            imbalance, now = rng.choice([-.1, 0, .2, .2]), clock(at="10:30") + timedelta(days=rng.randint(0, 25))
            for rule, python in (("EMA 9/21", fleet.trend), ("Volatility breakout", fleet.breakout)):
                expected = python(bars, imbalance)
                fired[python.__name__] += expected is not None
                self.assertEqual(rustcore.call("fleet_signal", rule=rule, bars=bars, imbalance=imbalance), expected)
            if n > 14:
                product, sized = rng.choice(["CNC", "MIS"]), rng.choice([None, bars[:-1]])
                expected = fleet.python_bracket_plan(product, 101.35, bars, sized, now)
                rustcore._failure = None
                self.near(expected, fleet.bracket_plan(product, 101.35, bars, sized, now))
                self.assertEqual(rustcore.status(), "loaded")
                fired["toxic"] += expected["features"]["toxic"]
                fired["wild"] += expected["features"]["multiplier"] == .25
        self.assertTrue(all(count >= 5 for count in fired.values()), fired)

    def test_correlation_on_the_archive(self):
        path = RUNTIME / "candles.db"
        if not path.exists():
            self.skipTest("no price archive")
        with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            symbols = [r[0] for r in db.execute("SELECT DISTINCT symbol FROM candles WHERE timeframe=1440 ORDER BY symbol")]
        rng, known = random.Random(2), 0
        for held in (0, 1, 1, 1, 2, 3, 4, 4, 4, 4):
            symbol, *others = rng.sample(symbols, held + 1)
            expected = controls.python_max_correlation(symbol, others)
            got = rustcore.call("correlation", symbol=symbol, held=others)
            known += bool(expected)
            self.near(expected, got)
        self.assertIsNone(rustcore.call("correlation", symbol="NOPE", held=["ALSO_NOPE"]))
        self.assertGreater(known, 3)


class FirstDay(unittest.TestCase):
    """The option to keep delivery shares on the day they were bought. It is off unless the configuration says otherwise."""
    def test_a_stop_on_the_first_day_sells_on_the_next(self):
        day = datetime(2026, 12, 2, 10, 0, tzinfo=IST)
        proposal = {"symbol": "A", "entry": 100.0, "stop": 98.0, "target": 106.0, "product": "CNC", "tier": "TREND", "strategy": "x",
                    "confidence": 1.0, "expires": (day + timedelta(days=9)).isoformat(), "features": {}, "bar_time": 1}
        facts = {"fresh": True, "exclusions": [], "halted": False, "lower": 90, "upper": 110, "sector": "IT", "adv": 1e9, "multiplier": 1.0,
                 "max_correlation": 0.}
        for keep in (False, True):
            results = []
            for rust in ("0", "1"):
                with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp, patch.dict(os.environ, {"INDIA_RUST": rust}), \
                        patch.dict(CONFIG, risk={**CONFIG["risk"], "hold_first_day": keep}):
                    book = Ledger(Path(tmp) / "t.db")
                    book.control("start", day)
                    self.assertEqual(book.entry(proposal, {"verdict": "APPROVE", "conviction": 9}, facts, day), "APPROVED")
                    held = []
                    for later, price in ((timedelta(minutes=5), 97.0), (timedelta(minutes=6), 107.0), (timedelta(days=1), 101.0)):
                        now = day + later
                        book.quote("A", {"t": now.timestamp(), **dict.fromkeys("ohlc", price)}, now, lower=90, upper=110)
                        held.append(len(book.positions()))
                    trade = book.report()["trades"][0]
                    results.append((held, trade["reason"], trade["exit"]))
            self.assertEqual(*results)
            self.assertEqual(results[0], ([1, 1, 0], "stop", 101.0) if keep else ([0, 0, 0], "gap_stop", 97.0))


if __name__ == "__main__":
    unittest.main()
