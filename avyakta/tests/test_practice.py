"""Desk radar practice (owner, 9 Dec 2026): a replay of 1 Sep - 30 Nov 2026 with manual practice trades.
Synthetic data in a temporary practice.db; no network. The replay must never hand out anything later than the replay
clock, and no trading module may read the practice data. The practice trade engine itself (static/practice-engine.js)
is tested in Node by tests/practice_engine_test.cjs, run from EngineInNode below."""
import json
import random
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from contextlib import closing
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import market                                        # noqa: E402
from india_terminal import practice as px                                # noqa: E402
from india_terminal.market import IST                                   # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
DAY = "2026-09-01"


def T(hh, mm, ss=0, day=1, month=9):
    return int(datetime(2026, month, day, hh, mm, ss, tzinfo=IST).timestamp())


OPEN, ENTRY, TRADE_END, CLOSE = T(9, 15), T(15, 10), T(15, 15), T(15, 30)


def alert(sym, at, tier="BIG", kind="shock", sign=1):
    return {"at": at, "bar_start": at - 900, "kind": kind, "tier": tier, "sign": sign, "label": "test",
            "residual_bps": 120.0, "z": 9.1, "rvol": 7.0, "open": 100.0, "close": 101.0, "high": 101.5, "low": 99.9,
            "prior_sessions": 20}


def make_db(runtime: Path):
    """AAA: 1-minute candles, first alert 10:00 (and 11:30). BBB: 15-minute candles only, first alert 11:00."""
    with closing(sqlite3.connect(px.path(runtime))) as db:
        db.executescript(px._SCHEMA)
        db.execute("INSERT INTO meta VALUES('version', ?)", (json.dumps(px.VERSION),))
        db.execute("INSERT INTO meta VALUES('selection', ?)", (json.dumps("test"),))
        db.execute("INSERT INTO days VALUES(?,?,?,?,?,?,?,?,?,?)", (DAY, "regular", "partial", "1 of 2 on 15 minutes",
                                                                    OPEN, ENTRY, TRADE_END, CLOSE, 2, 1))
        db.execute("INSERT INTO days VALUES(?,?,?,?,?,?,?,?,?,?)", ("2026-09-14", "holiday", "holiday", "NSE holiday",
                                                                    None, None, None, None, 0, 0))
        checks = json.dumps({"candles": 375, "expected": 375, "missing": 0, "dropped": 0, "max_close_gap_bps": 3.0})
        db.execute("INSERT INTO stocks VALUES(?,?,?,?,?,?,?,?)", (DAY, "AAA", "Aaa Ltd", 60, "test 1m", T(10, 0), "BIG", checks))
        db.execute("INSERT INTO stocks VALUES(?,?,?,?,?,?,?,?)", (DAY, "BBB", "Bbb Ltd", 900, "test 15m", T(11, 0), "WATCH",
                                                                  json.dumps({"fallback": "no 1-minute candles"})))
        rows = []
        for i, t in enumerate(range(OPEN, CLOSE, 60)):
            o = 100 + i * 0.01
            rows.append((DAY, "AAA", t, o, o + 0.05, o - 0.05, o + 0.01, 1000 + i))
        for i, t in enumerate(range(OPEN, CLOSE, 900)):
            o = 50 + i * 0.1
            rows.append((DAY, "BBB", t, o, o + 0.3, o - 0.2, o + 0.1, 50000 + i))
        db.executemany("INSERT INTO bars VALUES(?,?,?,?,?,?,?,?)", rows)
        for sym, a in (("AAA", alert("AAA", T(10, 0))), ("AAA", alert("AAA", T(11, 30), "WATCH")),
                       ("BBB", alert("BBB", T(11, 0), "WATCH", sign=-1))):
            db.execute("INSERT INTO alerts VALUES(?,?,?,?)", (DAY, sym, a["at"], json.dumps(a)))
        db.executemany("INSERT INTO others VALUES(?,?,?,?,?)", [(DAY, T(9, 30), "CCC", "WATCH", 1), (DAY, T(12, 0), "DDD", "BIG", -1)])
        db.commit()


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime = Path(self.tmp.name)
        make_db(self.runtime)

    def tearDown(self):
        self.tmp.cleanup()

    def at(self, until, since=None, day=DAY):
        return px.replay(day, until, since, runtime=self.runtime)


def stamps(r):
    """Every time in a replay answer, with the rule it must obey."""
    for s in r["stocks"]:
        yield "unlock", s["unlocked_at"]
        for b in s["bars"]:
            yield "closed", b[0] + s["interval"]
        if s["forming"]:
            yield "forming", s["forming"][0]
    for a in r["alerts"]:
        yield "alert", a["at"]
    for o in r["others"]:
        yield "other", o["at"]


class Replay(Base):
    def test_no_company_before_its_first_alert(self):
        r = self.at(T(9, 59, 59))
        self.assertEqual(r["stocks"], [])
        self.assertEqual(r["alerts"], [])
        self.assertEqual([o["symbol"] for o in r["others"]], ["CCC"])

    def test_at_the_alert_the_whole_morning_of_closed_candles(self):
        r = self.at(T(10, 0))
        (aaa,) = r["stocks"]
        self.assertEqual(aaa["symbol"], "AAA")
        self.assertEqual(len(aaa["bars"]), 45)                          # 09:15 ... 09:59
        self.assertEqual(aaa["bars"][-1][0], T(9, 59))
        self.assertIsNone(aaa["forming"])                               # 10:00 has not traded yet at 10:00:00
        self.assertEqual([a["at"] for a in r["alerts"]], [T(10, 0)])
        self.assertEqual(r["alerts"][0]["origin"], "reconstructed")

    def test_the_minute_in_progress_shows_only_its_open(self):
        r = self.at(T(10, 0, 30))
        aaa = r["stocks"][0]
        self.assertEqual(aaa["forming"], [T(10, 0), aaa["forming"][1]])
        self.assertEqual(len(aaa["bars"]), 45)
        self.assertEqual(len(aaa["forming"]), 2)                         # time and open: no high, low, close or volume

    def test_since_returns_only_what_became_known(self):
        r = self.at(T(10, 5), since=T(10, 0))
        aaa = r["stocks"][0]
        self.assertFalse(aaa["full"])
        self.assertEqual([b[0] for b in aaa["bars"]], [T(10, m) for m in range(0, 5)])
        self.assertEqual(r["alerts"], [])

    def test_a_company_alerted_in_between_comes_with_its_whole_morning(self):
        r = self.at(T(11, 0), since=T(10, 59))
        bbb = next(s for s in r["stocks"] if s["symbol"] == "BBB")
        self.assertTrue(bbb["full"])
        self.assertEqual(bbb["interval"], 900)
        self.assertEqual(bbb["bars"][-1][0], T(10, 45))                  # the 10:45 bar closed at 11:00
        self.assertEqual(len(bbb["bars"]), 7)
        self.assertEqual(bbb["checks"]["fallback"], "no 1-minute candles")

    def test_nothing_later_than_the_clock_ever(self):
        rng = random.Random(7)
        for _ in range(300):
            until = rng.randint(OPEN, CLOSE)
            since = rng.choice([None, rng.randint(OPEN, until)])
            r = self.at(until, since)
            self.assertEqual(r["until"], until)
            for kind, t in stamps(r):
                if kind == "forming":
                    self.assertLess(t, until, kind)
                else:
                    self.assertLessEqual(t, until, kind)
                if since is not None and kind in ("alert", "other"):
                    self.assertGreater(t, since, kind)

    def test_the_clock_is_held_to_the_session(self):
        self.assertEqual(self.at(T(18, 0))["until"], CLOSE)
        self.assertEqual(self.at(T(8, 0))["until"], OPEN)
        self.assertEqual(self.at(None)["until"], OPEN)
        full = self.at(CLOSE)
        self.assertEqual(full["stocks"][0]["bars"][-1][0], T(15, 29))
        self.assertEqual(full["others_total"], 2)

    def test_bad_requests_are_refused(self):
        for day in ("2026-09-14", "2026-12-01", "yesterday", ""):
            with self.assertRaises(ValueError):
                self.at(T(10, 0), day=day)
        with self.assertRaises(ValueError):
            self.at("ten o'clock")

    def test_the_calendar_names_no_company(self):
        cal = px.calendar(runtime=self.runtime)
        text = json.dumps(cal)
        self.assertNotIn("AAA", text)
        self.assertNotIn("BBB", text)
        self.assertEqual([d["day"] for d in cal["days"]], [DAY, "2026-09-14"])
        self.assertEqual(cal["start_cash"], 250000)
        self.assertEqual(cal["fees"]["MIS"], market.CONFIG["fees"]["MIS"])

    def test_missing_or_old_data_says_how_to_build_it(self):
        with self.assertRaisesRegex(ValueError, "practice build"):
            px.calendar(runtime=self.runtime / "nowhere")
        with closing(sqlite3.connect(px.path(self.runtime))) as db:
            db.execute("UPDATE meta SET value='0' WHERE key='version'")
            db.commit()
        with self.assertRaisesRegex(ValueError, "Rebuild"):
            px.calendar(runtime=self.runtime)


class Picking(unittest.TestCase):
    def shock(self, sym, hh, mm, strength="big", z=9.0, sign=1):
        return {"symbol": sym, "bar_start": T(hh, mm), "strength": strength, "z": z, "sign": sign}

    def test_big_alerts_first_in_time_order_then_the_earliest_watch(self):
        shocks = [self.shock("W1", 9, 15, "watch"), self.shock("B1", 11, 0), self.shock("B2", 9, 45),
                  self.shock("W2", 9, 30, "watch"), self.shock("B3", 13, 0), self.shock("B2", 10, 0)]
        chosen = px.pick(shocks, {"W1", "W2", "B1", "B2", "B3"}, OPEN, TRADE_END)
        self.assertEqual(list(chosen), ["B2", "B1", "B3", "W1"])
        self.assertEqual(chosen["B2"]["bar_start"], T(9, 45))          # the company's first BIG alert

    def test_late_alerts_and_incomplete_charts_are_not_picked(self):
        shocks = [self.shock("LATE", 14, 30), self.shock("OK", 14, 15), self.shock("GAPPY", 9, 30)]
        chosen = px.pick(shocks, {"LATE", "OK"}, OPEN, TRADE_END)
        self.assertEqual(list(chosen), ["OK"])                          # 14:15 bar closes 14:30: 45 minutes left

    def test_never_more_than_four(self):
        shocks = [self.shock(f"S{i}", 9, 15 + i) for i in range(10)]
        self.assertEqual(len(px.pick(shocks, {f"S{i}" for i in range(10)}, OPEN, TRADE_END)), 4)

    def test_alerts_are_timed_at_the_close_of_their_bar(self):
        s = {**self.shock("X", 9, 45), "residual_bps": 150.0, "rvol": 8.0, "open": 10.0, "close": 10.2, "high": 10.3,
             "low": 9.9, "prior_sessions": 20, "watch": {"state": "confirmed", "at": T(10, 15), "price": 10.1, "peak": 10.3,
                                                        "retraced": 0.5}}
        out = px.alerts_for("X", [s, {**s, "symbol": "Y"}], CLOSE)
        self.assertEqual([(a["kind"], a["at"]) for a in out], [("shock", T(10, 0)), ("reversal", T(10, 30))])


class Checks(unittest.TestCase):
    def test_malformed_minutes_are_dropped_not_repaired(self):
        good = [[t, 10, 10.5, 9.5, 10.2, 100] for t in range(OPEN, OPEN + 600, 60)]
        bad = [[OPEN + 30, 10, 10.5, 9.5, 10, 1],                       # off the minute
               [OPEN - 60, 10, 10.5, 9.5, 10, 1],                       # before the open
               [OPEN + 600, 10, 9.0, 9.5, 10, 1],                       # high below low
               [OPEN + 660, float("nan"), 10, 9, 9.5, 1]]
        rows, checks = px.check_minutes(good + bad + [list(good[0])], OPEN, CLOSE)
        self.assertEqual([r[0] for r in rows], [r[0] for r in good])
        self.assertEqual(checks["dropped"], 5)                           # the four above and the duplicate
        self.assertEqual(checks["missing"], 375 - 10)

    def test_minutes_summed_to_fifteen_match_the_archive(self):
        minutes = [[t, 100, 101, 99, 100 + (t - OPEN) / 6000, 10] for t in range(OPEN, OPEN + 1800, 60)]
        fifteen = px.aggregate(minutes, OPEN, CLOSE, 900)
        self.assertEqual([b[0] for b in fifteen], [OPEN, OPEN + 900])
        self.assertEqual(fifteen[0][5], 150)
        self.assertEqual(fifteen[0][4], minutes[14][4])
        same = px.compare(minutes, [list(b) for b in fifteen], OPEN)
        self.assertEqual(same["max_close_gap_bps"], 0.0)
        off = px.compare(minutes, [[b[0], b[1], b[2], b[3], b[4] * 2, b[5]] for b in fifteen], OPEN)
        self.assertGreater(off["max_close_gap_bps"], px.MAX_CLOSE_GAP_BPS)


class Sessions(unittest.TestCase):
    def test_september_to_november(self):
        days = px.sessions()
        regular = [d for d in days if d["kind"] == "regular"]
        self.assertEqual(len(regular), 60)
        self.assertEqual([d["day"] for d in days if d["kind"] == "holiday"],
                         ["2026-09-14", "2026-10-02", "2026-10-20", "2026-11-10", "2026-11-24"])
        self.assertEqual([d["day"] for d in days if d["kind"] == "special"], ["2026-11-08"])
        d = regular[0]
        self.assertEqual((d["day"], d["open"], d["entry_end"], d["trade_end"], d["close"]), (DAY, OPEN, ENTRY, TRADE_END, CLOSE))


class Http(Base):
    """The two routes through the real web handler on a loopback port."""
    def setUp(self):
        super().setUp()
        from india_terminal.__main__ import Handler, Server
        self.old = px.RUNTIME
        px.RUNTIME = self.runtime
        self.server = Server(("127.0.0.1", 0), Handler)
        self.server.ledger, self.server.public, self.server.public_hosts = None, False, set()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.base = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()
        px.RUNTIME = self.old
        super().tearDown()

    def get(self, path):
        try:
            with urllib.request.urlopen(self.base + path, timeout=5) as r:
                return r.status, r.headers.get("Content-Type"), r.read()
        except urllib.error.HTTPError as e:
            return e.code, e.headers.get("Content-Type"), e.read()

    def test_routes(self):
        status, mime, body = self.get("/api/practice/days")
        self.assertEqual((status, mime), (200, "application/json"))
        self.assertEqual(json.loads(body)["days"][0]["day"], DAY)
        status, _, body = self.get(f"/api/practice/replay?day={DAY}&until={T(10, 0, 30)}")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["stocks"][0]["forming"][0], T(10, 0))
        status, _, body = self.get("/api/practice/replay?day=2026-09-14&until=1")
        self.assertEqual(status, 422)
        self.assertIn("holiday", json.loads(body)["error"])

    def test_the_desk_page_and_its_files(self):
        status, mime, body = self.get("/")
        self.assertEqual((status, mime), (200, "text/html; charset=utf-8"))
        for src in (b"/practice-engine.js", b"/practice.js", b"/practice.css", b'id="stockDetail"', b'id="pxCharts"'):
            self.assertIn(src, body)
        for n in (1, 2, 3, 4):                                       # 1, 2, 3 or 4 charts at once
            self.assertIn(f'data-layout="{n}"'.encode(), body)
        for path, kind in (("/practice.js", "text/javascript"), ("/practice-engine.js", "text/javascript"), ("/practice.css", "text/css"),
                           ("/desk.js", "text/javascript"), ("/chart-measure.js", "text/javascript")):
            self.assertEqual(self.get(path)[:2], (200, kind), path)


class NotTraded(unittest.TestCase):
    def test_no_trading_module_reads_the_practice(self):
        pkg = ROOT / "india_terminal"
        for name in ("fleet.py", "ledger.py", "execution.py", "brackets.py", "paperbots.py", "decision.py", "live_trading.py",
                     "short_rules.py", "long_rules.py", "cnc.py", "cnc_target.py", "models.py", "scanner.py", "startup.py",
                     "service.py", "broker.py", "books.py", "flip_mode.py"):
            self.assertFalse(re.search(r"\bpractice\b", (pkg / name).read_text()), name)

    def test_the_practice_page_only_reads_practice_data(self):
        static = ROOT / "india_terminal" / "static"
        page = (static / "practice.js").read_text()
        calls = re.findall(r"api\(\s*[`'\"]([^`'\"]+)", page)
        self.assertTrue(calls)
        self.assertTrue(all(c.startswith("practice/") for c in calls), calls)
        self.assertNotRegex(page, r"api\([^)]*,\s*\{")                  # no POST body: nothing is sent to the server
        self.assertNotRegex(page, r"\bfetch\(|XMLHttpRequest|sendBeacon")
        engine = re.sub(r"/\*.*?\*/|//[^\n]*", "", (static / "practice-engine.js").read_text(), flags=re.S)   # code only
        self.assertNotRegex(engine, r"\bfetch\(|XMLHttpRequest|sendBeacon|\bapi\(|localStorage|document\.")


class EngineInNode(unittest.TestCase):
    """static/practice-engine.js: long and short trades, partial exits, capital checks, charges (to the paisa against
    market.charges_inr), the 15:15 square-off, fill timing, no use of later candles, saving and CSV export."""
    def test_engine(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("Node.js is not installed")
        rng = random.Random(11)
        cases = [(side, price, qty) for side in ("BUY", "SELL") for price in (1.05, 33.95, 145.3, 999.99, 3590.9, 24500.0)
                 for qty in (1, 7, 10, 100, 1000, 25000)]
        cases += [(rng.choice(("BUY", "SELL")), round(rng.uniform(1, 5000), 2), rng.randint(1, 20000)) for _ in range(400)]
        fixtures = [[side, round(price * 100), qty, round(market.charges_inr("MIS", side, price, qty)["total"] * 100)]
                    for side, price, qty in cases]
        with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as f:
            json.dump({"fees": px.fee_schedule(), "charges": fixtures}, f)
        try:
            out = subprocess.run([node, str(ROOT / "tests" / "practice_engine_test.cjs"), f.name], capture_output=True,
                                 text=True, timeout=120)
        finally:
            Path(f.name).unlink()
        self.assertEqual(out.returncode, 0, out.stdout + out.stderr)
        self.assertIn("all passed", out.stdout)


@unittest.skipUnless(px.path().exists(), "the built practice data is not here")
class BuiltData(unittest.TestCase):
    """The real practice.db (on the installed terminal): coverage and no data after the clock on every day."""
    def test_coverage_and_clock(self):
        cal = px.calendar()
        days = {d["day"]: d for d in cal["days"]}
        playable = [d for d in cal["days"] if d["status"] in ("ready", "partial")]
        self.assertEqual(len(playable), 60)
        self.assertTrue(all(d["stocks"] == px.PICKS for d in playable))
        self.assertEqual(days["2026-11-08"]["status"], "unavailable")
        for d in playable:
            noon = px.replay(d["day"], d["open"] + 3 * 3600)
            for kind, t in stamps(noon):
                (self.assertLess if kind == "forming" else self.assertLessEqual)(t, noon["until"], (d["day"], kind))
            end = px.replay(d["day"], d["close"])
            self.assertEqual(len(end["stocks"]), px.PICKS, d["day"])
            for s in end["stocks"]:
                if s["interval"] == 60:
                    self.assertEqual(len(s["bars"]), 375, (d["day"], s["symbol"]))


if __name__ == "__main__":
    unittest.main()
