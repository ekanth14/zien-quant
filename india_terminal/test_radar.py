"""The radar for unusual buying and selling. Run: python -m unittest india_terminal.test_radar"""
import json
import math
import os
import random
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import data, peakwatch, radar, rustcore, service
from .market import CONFIG, IST
from .test_rustcore import sessions, stamp

RULES = CONFIG["radar"]
REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
DAYS = sessions(24, date(2026, 12, 1))
SLOTS = range(9 * 60 + 15, 15 * 60 + 30, 15)


def at(day, clock):
    return stamp(day, *map(int, clock.split(":")))


def quiet(symbols=36, days=DAYS, seed=1):
    """Bars of about 0.1 % and equal volume: (time, open, close, volume) by stock."""
    rng, out = random.Random(seed), {}
    for k in range(symbols):
        close, rows = 100.0 + 10 * k, []
        for day in days:
            for minute in SLOTS:
                o, close = close, close * math.exp(rng.gauss(0, .0008))
                rows.append((stamp(day, *divmod(minute, 60)), o, close, 1000.0 * rng.uniform(.8, 1.25)))
        out[f"Q{k:02}"] = rows
    return out


def change(rows, t, move, volume):
    """One bar moves by `move` on `volume` times its shares, and later prices stay there."""
    i = next(i for i, r in enumerate(rows) if r[0] == t)
    rows[i] = (t, rows[i][1], rows[i][1] * (1 + move), rows[i][3] * volume)
    for j in range(i + 1, len(rows)):
        rows[j] = (rows[j][0], rows[j][1] * (1 + move), rows[j][2] * (1 + move), rows[j][3])


class Rules(unittest.TestCase):
    def test_what_stands_out(self):
        bars, last = quiet(), DAYS[-1]
        change(bars["Q01"], at(last, "10:30"), .005, 4)
        change(bars["Q02"], at(last, "11:00"), -.02, 10)
        change(bars["Q03"], at(last, "11:30"), .02, 1.5)                               # no more volume than usual
        change(bars["Q04"], at(last, "11:30"), .0005, 50)                              # hardly a move
        change(bars["Q05"], at(DAYS[10], "11:30"), .02, 10)                            # too few sessions to judge by
        found = [(a["symbol"], a["side"], a["tier"]) for a in radar.alerts(bars, RULES)[0] if a["symbol"] in ("Q01", "Q02", "Q03", "Q04", "Q05")]
        self.assertEqual(found, [("Q01", "buying", "watch"), ("Q02", "selling", "big")])

    def test_a_move_of_the_whole_market_is_no_alert(self):
        bars = quiet()
        for rows in bars.values():
            change(rows, at(DAYS[-1], "12:00"), -.02, 5)
        self.assertEqual([a for a in radar.alerts(bars, RULES)[0] if a["t"] == at(DAYS[-1], "12:00")], [])

    def test_an_alert_never_changes_with_later_bars(self):
        bars = quiet()
        for k in range(20):
            change(bars[f"Q{k:02}"], at(DAYS[16 + k % 7], f"{10 + k % 5}:15"), .01 * (-1) ** k, 6)
        everything = radar.alerts(bars, RULES)[0]
        self.assertGreater(len(everything), 15)
        until = at(DAYS[20], "12:00")
        early = radar.alerts({s: [r for r in rows if r[0] <= until] for s, rows in bars.items()}, RULES)[0]
        strip = lambda rows: [{k: v for k, v in a.items() if k not in ("after", "reach", "turn")} for a in rows]
        self.assertEqual(strip(early), strip([a for a in everything if a["t"] <= until]))

    def test_what_came_after_is_measured_against_the_market(self):
        bars = quiet()
        change(bars["Q01"], at(DAYS[-2], "11:00"), .015, 8)
        change(bars["Q01"], at(DAYS[-2], "11:15"), .02, 1)
        change(bars["Q06"], at(DAYS[-2], "15:15"), .015, 8)
        a, b = (next(a for a in radar.alerts(bars, RULES)[0] if a["symbol"] == s and a["day"] == DAYS[-2].isoformat() and a["tier"] == "big") for s in ("Q01", "Q06"))
        self.assertAlmostEqual(a["after"][0], 1e4 * math.log(1.02), delta=30)
        self.assertEqual(b["after"], [None, None, None])                               # the day was over


class Turns(unittest.TestCase):
    """A rise from 100 to 102 whose highest price was 102.2, and its mirror image."""
    def turn(self, *later, sign=1, first="10:30", day="2026-12-01"):
        t, rows = at(date.fromisoformat(day), first), []
        for k, (close, high, low) in enumerate([(102.0, 102.2, 99.9), *later]):
            o = rows[-1][2] if rows else 100.0
            if sign < 0:
                close, high, low = 200 - close, 200 - low, 200 - high
            rows.append((t + 900 * k, o, close, 1000.0, high, low))
        return radar._turn(rows, 0, sign, {}, RULES["turn"])

    def test_states(self):
        for sign in (1, -1):
            self.assertEqual(self.turn(sign=sign), {"state": "watching"})
            turned = self.turn((101.9, 102.1, 101.5), (101.2, 102.0, 101.0), (100.5, 101, 100.2), sign=sign)
            self.assertEqual((turned["state"], turned["t"]), ("turned", at(date(2026, 12, 1), "11:00")))
            self.assertAlmostEqual(turned["back"], 1 / 2.2)
            self.assertLess(sign * turned["after"][0], 0)                                # what followed is measured from the turn
            self.assertIsNone(turned["after"][1])
            self.assertEqual(self.turn((101.0, 102.3, 100.9), sign=sign)["state"], "went on")
            self.assertEqual(self.turn((99.5, 102.0, 99.0), sign=sign)["state"], "watching")       # fell through the start at once: no turn to speak of
            self.assertEqual(self.turn(*[(101.9, 102.0, 101.6)] * 4, (101, 101.9, 100.9), sign=sign)["state"], "no turn")
        self.assertEqual(self.turn((101.8, 102.0, 101.5), first="15:00")["state"], "no turn")      # the day is over

    def test_what_the_order_books_say(self):
        says = lambda lean, flow, sign=1: radar._says((30, lean, flow), sign, RULES["book"])["says"]
        self.assertEqual([says(.3, 0), says(0, .7), says(-.3, 0), says(0, -.5), says(.3, -.5), says(.1, .1)], ["with", "with", "against", "against", "unclear", "unclear"])
        self.assertEqual([says(.3, 0, -1), says(-.3, 0, -1)], ["against", "with"])
        self.assertIsNone(radar._says(None, 1, RULES["book"]))


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class SameInRust(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        (self.home / "india").mkdir()
        for target, name, value in ((data, "RUNTIME", self.home), (service, "STATE", self.home / "india")):
            replaced = patch.object(target, name, value)
            replaced.start()
            self.addCleanup(replaced.stop)

    def archive(self, bars):
        with closing(sqlite3.connect(self.home / "candles.db")) as db, db:
            db.execute("CREATE TABLE candles (symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, "
                       "source TEXT, PRIMARY KEY (symbol, timeframe, ts))")
            for s, rows in bars.items():
                db.executemany("INSERT INTO candles VALUES (?,15,?,?,?,?,?,?,'FYERS')", [(s, t, o, max(o, c) * 1.001, min(o, c), c, v) for t, o, c, v in rows])
        (self.home / "india" / "universe.json").write_text(json.dumps({"symbols": [{"symbol": s} for s in [*bars, "NOBARS"]]}))

    def scan(self, now, live=None, **rules):
        rules = {**RULES, **rules}
        with patch.dict(CONFIG, radar=rules):
            python = radar.python_scan(live, now)
        rust = rustcore.call("radar", now.timestamp(), runtime=str(self.home), live=live or {}, rules=rules)
        self.assertEqual(json.dumps(python), json.dumps(rust))
        return rust

    def test_the_same_alerts(self):
        self.assertEqual(self.scan(datetime(2026, 12, 1, 12, tzinfo=IST))["alerts"], [])                                     # no archive
        rng, bars = random.Random(2), quiet()
        for k in range(120):
            rows = bars[f"Q{rng.randrange(36):02}"]
            i, move = rng.randrange(len(rows) - 2), rng.choice([-1, 1]) * rng.uniform(.002, .04)
            change(rows, rows[i][0], move, rng.uniform(1, 12))
            change(rows, rows[i + 1 + k % 2][0], -move * rng.uniform(0, .9), 1)        # some of them turn
        for rows in bars.values():                                                     # holes, bars without trades and after the close
            for i in sorted(rng.sample(range(len(rows)), 12), reverse=True):
                del rows[i]
            rows[5] = (*rows[5][:3], 0.0)
            rows.append((at(DAYS[-1], "15:30"), rows[-1][2], rows[-1][2] * 1.05, 9e6))
        self.archive(bars)
        known = [(s, r[0], rng.randint(10, 30), rng.uniform(-1, 1), rng.gauss(0, 1)) for s, rows in bars.items() for r in rows if rng.random() < .8]
        peakwatch.store_books(known)
        found = self.scan(datetime(2026, 12, 1, 15, 50, tzinfo=IST))
        self.assertGreater(min(b["alerts"] for b in found["books"]), 0)
        self.assertGreater(sum(b["alerts"] for b in found["books"]), 20)
        self.assertGreater(sum(b["turned"] for b in found["turns"]), 5)
        self.assertEqual((found["day"], found["stocks"], found["sessions"] > 3), ("2026-12-01", 36, True))
        self.assertGreater(sum(h["alerts"] for h in found["history"] if h["tier"] == "all"), 20)
        with patch.object(radar, "LEAST", 5):
            python = radar.python_scan(None, datetime(2026, 11, 30, 15, 50, tzinfo=IST))
        self.assertLess(sum(h["alerts"] for h in python["history"] if h["tier"] == "big"), radar.LEAST)
        self.scan(datetime(2026, 11, 27, 11, 5, tzinfo=IST))
        self.scan(datetime(2026, 12, 1, 15, 50, tzinfo=IST), least_sessions=5, most_sessions=6, watch={"move": 5, "unusual": 1, "volume": 1})
        self.assertIsNone(self.scan(datetime(2026, 12, 1, 15, 50, tzinfo=IST), min_stocks=60)["day"])

    def test_todays_live_bars_join_the_archive(self):
        today = date(2026, 12, 2)
        bars = quiet()
        self.archive(bars)
        price = {s: rows[-1][2] for s, rows in bars.items()}
        live = {s: [[at(today, "09:15"), p, p * (1.03 if s == "Q07" else 1), 1000.0 * (9 if s == "Q07" else 1)]] for s, p in price.items()}
        live["Q08"].append([bars["Q08"][-1][0], 1.0, 2.0, 1.0])                        # the archive's own bar wins
        live["NEW"] = live["Q01"]
        found = self.scan(datetime(2026, 12, 2, 9, 31, tzinfo=IST), live)
        self.assertEqual([(a["symbol"], a["tier"]) for a in found["alerts"]], [("Q07", "big")])
        self.assertEqual((found["day"], found["stocks"]), ("2026-12-02", 36))

    def test_live_bars_from_quotes(self):
        self.archive(quiet(4))
        clock, price, total, calls = [datetime(2026, 12, 2, 9, 15, 5, tzinfo=IST)], {}, {}, []
        class Broker:
            quote_batch = 3
            def quotes(self, tickers):
                calls.append(len(tickers))
                stale = clock[0].timestamp() - 5000
                return {t: {"price": price.get(t, 100.0), "volume": total.get(t, 500), "stamp": stale if "Q03" in t else clock[0].timestamp()} for t in tickers}
        watch = radar.Watch()
        def tick(hour, minute, second=5):
            clock[0] = clock[0].replace(hour=hour, minute=minute, second=second)
            if watch.due(clock[0]):
                watch.step(Broker(), clock[0])
        tick(9, 15)
        tick(9, 15, 25)                                                                # once a quarter hour
        self.assertEqual(calls, [3, 1])
        price["NSE:Q00-EQ"], total["NSE:Q00-EQ"] = 101.0, 700
        tick(9, 30)
        tick(9, 47)                                                                    # too late for 9:45
        tick(10, 0)
        total["NSE:Q01-EQ"] = 900
        tick(10, 15)
        saved = service.read(radar.LIVE, {})
        self.assertEqual(saved["day"], "2026-12-02")
        first, later = at(date(2026, 12, 2), "09:15"), at(date(2026, 12, 2), "10:00")
        self.assertEqual(saved["bars"], {"Q00": [[first, 100.0, 101.0, 700.0, 101.0, 100.0]], "Q01": [[first, 100.0, 100.0, 500.0, 100.0, 100.0], [later, 100.0, 100.0, 400.0, 100.0, 100.0]],
                                         "Q02": [[first, 100.0, 100.0, 500.0, 100.0, 100.0]]})
        clock[0] += timedelta(days=1)
        tick(9, 30)                                                                    # a new day starts empty
        self.assertEqual(service.read(radar.LIVE, {})["bars"], {})


if __name__ == "__main__":
    unittest.main()
