"""The Rust core must answer exactly like the Python reference. Run: python -m unittest india_terminal.test_rustcore

ZIEN_REQUIRE_RUST=1 makes a missing library a failure instead of a skip.
"""
import importlib.util
import json
import os
import random
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest import mock

from . import lab, rustcore
from .market import IST, ROOT, session

OPEN = "2026-12-01T10:30"
MOMENTS = [OPEN, "2026-12-01T15:44:59", "2026-12-01T15:45", "2026-12-05T12:00"]


def stamp(day, hour=9, minute=15):
    return int(datetime(day.year, day.month, day.day, hour, minute, tzinfo=IST).timestamp())


def sessions(count, last=date(2026, 12, 1)):
    """Weekdays up to `last`, without the holidays the calendar knows."""
    out = []
    while len(out) < count:
        info = session(datetime(last.year, last.month, last.day, 12, tzinfo=IST))
        if last.weekday() < 5 and info["status"] != "Holiday":
            out.append(last)
        last -= timedelta(days=1)
    return out[::-1]


def bars_for(times, seed, drift=0.0, swing=0.01, start=200.0, volume=5e6):
    rng, close = random.Random(seed), start
    for t in times:
        o, close = close, close * (1 + drift + rng.uniform(-swing, swing))
        yield t, o, max(o, close) * (1 + rng.uniform(0, swing / 2)), min(o, close) * (1 - rng.uniform(0, swing / 2)), close, volume * rng.uniform(.5, 1.5)


def make_archive(home, regime):
    days = sessions(270)
    daily = [stamp(d) for d in days]                                           # the last one is today's, still forming
    out = {}
    out["TREND", 1440] = bars_for(daily, 1, drift=.0015)
    out["SPIKE", 1440] = [(t, o, h * (1.4 if t == daily[-2] else 1), l, c * (1.35 if t == daily[-2] else 1), v)
                          for t, o, h, l, c, v in bars_for(daily, 2, swing=.002)]
    out["FALL", 1440] = [(t, o, h, l * (.8 if t == daily[-2] else 1), c * (.9 if t == daily[-2] else 1), v)
                         for t, o, h, l, c, v in bars_for(daily, 3, swing=.002)]
    for k in range(12):
        out[f"POOL{k:02}", 1440] = bars_for(daily, 20 + k, drift=(k - 6) * .0003)
    out["THIN", 1440] = bars_for(daily, 4, volume=100)
    out["YOUNG", 1440] = bars_for(daily[-120:], 5)
    out["TODAY", 1440] = bars_for(daily[-1:], 6)
    out["OLD", 1440] = bars_for(daily[:-9], 7)                                     # stopped trading: stale
    split = stamp(days[150])
    out["RAWSPLIT", 1440] = [(t, *(x * (2 if t < split else 1) for x in p), v) for t, *p, v in bars_for(daily, 8, swing=.004)]
    out["ADJSPLIT", 1440] = bars_for(daily, 8, swing=.004)
    out["ODDSPLIT", 1440] = [(t, *(x * (1.7 if t < split else 1) for x in p), v) for t, *p, v in bars_for(daily, 8, swing=.004)]
    out["BADBARS", 1440] = [(t, o, h, h * 2 if k % 40 == 0 else l, c, -1 if k % 41 == 0 else v)
                            for k, (t, o, h, l, c, v) in enumerate(bars_for(daily, 9))]
    out["SERIESBE", 1440] = bars_for(daily, 10)
    out["GOLDFUND", 1440] = bars_for(daily, 11)
    grid = lambda ds, step: [stamp(d) + m * 60 for d in ds for m in range(0, 375, step)]
    for k in range(12):
        out[f"POOL{k:02}", 15] = bars_for(grid(days[-6:], 15), 40 + k, drift=.0002 * (k % 3), swing=.002)
    out["TREND", 5] = bars_for(grid(days[-8:], 5), 60, swing=.001)
    out["TREND", 1] = bars_for(grid(days[-2:], 1), 61, swing=.0005)
    holes = grid(days[-7:], 5)
    out["POOL00", 5] = [b for k, b in enumerate(bars_for(holes, 62, drift=.0001, swing=.001)) if k % 17]
    with closing(sqlite3.connect(home / "candles.db")) as db, db:
        db.execute("CREATE TABLE candles (symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, "
                   "source TEXT, PRIMARY KEY (symbol, timeframe, ts))")
        for (symbol, tf), rows in out.items():
            db.executemany("INSERT INTO candles VALUES (?,?,?,?,?,?,?,?,?)",
                           [(symbol, tf, *b, "Yahoo" if tf < 15 and k % 50 == 0 else "FYERS") for k, b in enumerate(rows)])
        db.execute("DELETE FROM candles WHERE symbol='POOL01' AND timeframe=15 AND ts % 7 = 0")
    names = sorted({s for s, _ in out} - {"GOLDFUND", "YOUNG"})
    with closing(sqlite3.connect(home / "stock_master.db")) as db, db:
        db.execute("CREATE TABLE stocks (symbol TEXT, name TEXT, series TEXT, sector TEXT, isin TEXT, exchange TEXT)")
        db.executemany("INSERT INTO stocks VALUES (?,?,?,?,?,?)",
                       [(s, s.title() + " Ltd", "BE" if s == "SERIESBE" else "EQ", None if s == "THIN" else "IT", "INE" + s,
                         "NSE/BSE" if s == "FALL" else "NSE") for s in names] + [("BSEONLY", "x", "EQ", None, None, "BSE")])
    (home / "fyers_nse_cm.csv").write_text(
        '1,"GOLD, ""BEES"" FUND",9,1,0.01,INF,x,2026-12-01,,NSE:GOLDFUND-EQ,10,10,1,GOLDFUND,1\n'
        "2,TREND LTD,0,1,0.05,INE,x,2026-12-01,,NSE:TREND-EQ,10,10,2,TREND,2\n3,F,14,1,1,x,x,x,,NSE:F26DECFUT,1,1,1,F\n", encoding="utf8")
    state = home / "india"
    state.mkdir()
    put = lambda name, value: (state / name).write_text(json.dumps(value), encoding="utf8")
    listed = [s for s in names if s not in ("SERIESBE", "BSEONLY")] + ["YOUNG", "UNKNOWN", "GOLDFUND"]
    put("universe.json", {"symbols": [{"symbol": s, "rank": k + 1} for k, s in enumerate(listed)]})
    put("corporate_actions.json", {s: {"events": [{"date": days[150].isoformat(), "kind": "split", "ratio": 2.0},
                                                  {"date": days[200].isoformat(), "kind": "dividend"},
                                                  {"date": "2027-01-15", "kind": "bonus", "ratio": 1.5}]}
                                   for s in ("RAWSPLIT", "ADJSPLIT", "ODDSPLIT")})
    good = {"surveillance": False, "circuit_locked": False, "spread": .0004, "depth": 9e6, "delivery_pct": 51.5, "turnover": 1e9}
    controls = {s: dict(good) for s in listed}
    controls["POOL02"]["surveillance"] = True
    controls["POOL03"]["circuit_locked"] = None
    controls["POOL04"].update(spread=.01, depth=10)
    del controls["POOL05"]["spread"], controls["POOL05"]["depth"]
    controls["POOL06"].update(event_risk=1, hour_return=-.03)
    put("controls.json", {"session_date": "2026-12-01", "regime": regime, "symbols": controls})
    put("exchange.json", {"session_date": "2026-11-30", "symbols": {
        s: {"price": 111.5, "change": None, "turnover": 5, "delivery_pct": 40.0, "series": "EQ", "source": "NSE", "as_of": stamp(days[-2], 15, 30)}
        for s in ("POOL07", "SERIESBE", "UNKNOWN")}})
    put("membership.json", {"date": "2026-11-30", "members": {"nifty_member": ["TREND"], "fo": ["TREND", "POOL01"]}})
    put("quotes.json", {"TREND": {"price": 300, "stamp": stamp(days[-1], 10, 29) + .5, "change": 1.25, "volume": 5, "provider": "FYERS"},
                        "POOL08": {"price": 210.5, "stamp": stamp(days[-1], 10, 29), "change": None},
                        "POOL09": {"price": 1, "stamp": stamp(days[0]), "change": 1}, "POOL10": {"price": 1, "stamp": None, "change": 1}})


def make_research_archive(home):
    """Two years of daily bars for the potential ranking and the Swing Lab: bases that tighten and break out, moves that
    look like bad prints, a split inside open trades, stocks around the shortest usable history."""
    days = sessions(520)
    daily = [stamp(d) for d in days]
    rng = random.Random(5)
    nifty = bars_for(daily, 100, drift=.0004, swing=.008, start=24000.0, volume=0)
    slump = [1 - .2 * max(0, 1 - abs(i - 380) / 40) for i in range(len(daily))]                               # below its 200-day average
    out = {"NSE:NIFTY50-INDEX": [(t, *(x * k for x in p), v) for (t, *p, v), k in zip(nifty, slump)]}
    for k in range(24):
        close, found = 80.0 + 40 * k, []
        for i, t in enumerate(daily):
            phase = (i + 11 * k + 8) % 60                                      # rise, rest in a narrowing range, break out
            swing = .012 if phase < 35 else .012 * (60 - phase) / 25 + .001
            drift = .004 if phase < 35 else 0 if phase < 58 else .03
            gap = 1.035 if phase == 58 and k % 4 == 0 else 1
            o, close = close * gap, close * gap * (1 + (drift if (i // 260 + k) % 5 else -.002) + rng.uniform(-swing, swing))
            wick, dip = rng.uniform(0, swing / 2), .97 if rng.random() < .05 else 1                      # a dip that was bought back
            found.append((t, o, max(o, close) * (1 + wick), min(o, close) * (1 - wick) * dip, close, 4e6 * (2.5 if phase >= 58 else rng.uniform(.6, 1.2))))
        out[f"BASE{k:02}"] = found
    split = daily[400]
    raw = list(out["BASE05"])
    out["RAWSPLIT"] = [(t, *(x * (5 if t < split else 1) for x in p), v / (5 if t < split else 1)) for t, *p, v in raw]
    out["ODDJUMP"] = [(t, *(x * (1.9 if t < split else 1) for x in p), v) for t, *p, v in raw]                # never adjusted: a bad move
    out["FLAT"] = [(t, 100.0, 100.0, 100.0, 100.0, 1e6) for t in daily]
    out["SILENT"] = [(*b[:5], 0.0) for b in out["BASE07"]]
    for size in (199, 249, 250, 251, 259, 260, 261):
        out[f"BARS{size}"] = out["BASE10"][-size:]
    out["GAPS"] = [b for i, b in enumerate(out["BASE01"]) if i % 9]
    with closing(sqlite3.connect(home / "candles.db")) as db, db:
        db.execute("CREATE TABLE candles (symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL, "
                   "source TEXT, PRIMARY KEY (symbol, timeframe, ts))")
        for symbol, found in out.items():
            db.executemany("INSERT INTO candles VALUES (?,1440,?,?,?,?,?,?,'FYERS')", [(symbol, *b) for b in found])
    listed = [s for s in out if not s.startswith("NSE:")] + ["UNKNOWN"]
    with closing(sqlite3.connect(home / "nse_daily.db")) as db, db:
        db.execute("CREATE TABLE daily (day TEXT, symbol TEXT, delivery_pct REAL, PRIMARY KEY (day, symbol))")
        db.executemany("INSERT INTO daily VALUES (?,?,?)", [(d.isoformat(), s, None if rng.random() < .1 else rng.uniform(20, 80))
                                                            for s in listed[::2] for d in days[-60:] if rng.random() > .2])
    (home / "india").mkdir()
    put = lambda name, value: (home / "india" / name).write_text(json.dumps(value), encoding="utf8")
    put("universe.json", {"symbols": [{"symbol": s, "rank": k + 1, "median_turnover": None if k % 7 == 0 else 3e7 * 1.2 ** k}
                                      for k, s in enumerate(listed)]})
    put("sectors.json", {"sectors": {s: ["IT", "Banks", "Metals", ""][k % 4] for k, s in enumerate(listed) if k % 5}})
    put("corporate_actions.json", {"RAWSPLIT": {"events": [{"date": days[400].isoformat(), "kind": "split", "ratio": 5.0}]}})


class Available(unittest.TestCase):
    def test_library_is_loaded_when_required(self):
        if os.environ.get("ZIEN_REQUIRE_RUST") == "1":
            self.assertTrue(rustcore.ready(), rustcore.status())


@unittest.skipUnless(rustcore.ready(), f"Rust core: {rustcore.status()}")
class Parity(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        cls.addClassCleanup(cls.tmp.cleanup)
        cls.homes = {name: Path(cls.tmp.name) / name for name in ("calm", "nervous", "blind", "bare", "empty", "research")}
        for home in cls.homes.values():
            home.mkdir()
        up = {"nifty": 26000, "sma50": 25000.5, "vix": 14.2, "breadth": 1.4, "nifty_return_63": .02}
        make_archive(cls.homes["calm"], up)
        make_archive(cls.homes["nervous"], {**up, "nifty": 24000, "vix": 27.5})
        make_archive(cls.homes["blind"], {"nifty": 26000})
        make_archive(cls.homes["bare"], up)
        make_research_archive(cls.homes["research"])
        for path in (cls.homes["bare"] / "india").iterdir():
            path.unlink()                                                      # prices, but no state files yet

    def scan(self, home, moment=OPEN):
        now = datetime.fromisoformat(moment).replace(tzinfo=IST).timestamp()
        out = rustcore.call("scan", now, runtime=str(self.homes[home]))
        return out, {r["symbol"]: r for r in out["rows"]}

    def test_same_answers_as_python(self):
        jobs = [(name, subprocess.Popen([sys.executable, "scripts/check_rust_core.py", "--candles", "99", "--at", *MOMENTS], cwd=ROOT,
                                        env={**os.environ, "INDIA_RUNTIME": str(home), "PYTHONUTF8": "1"},
                                        stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, encoding="utf8"))
                for name, home in self.homes.items()]
        for name, proc in jobs:
            with self.subTest(archive=name):
                text = proc.communicate(timeout=120)[0]
                self.assertEqual(proc.returncode, 0, text)
                self.assertIn("Rust and Python agree", text)

    def test_archive_covers_the_cases_that_matter(self):
        out, rows = self.scan("calm")
        self.assertIs(out["risk_off"], False)
        self.assertEqual({r["tier"] for r in rows.values()}, {"TREND", "SHORT_TERM", "POTENTIAL", None})
        self.assertGreater(len({r["score"] for r in rows.values()}), 5)
        self.assertEqual({x for r in rows.values() for x in r["reasons"]},
                         {"insufficient_history", "stale_daily_history", "illiquid", "spike_1d", "free_fall", "surveillance", "circuit_locked_unknown",
                          "wide_spread", "thin_book", "spread_unknown", "depth_unknown", "event_risk", "fund_outside_stock_universe"})
        self.assertNotIn("SERIESBE", rows)                                     # not in the universe
        self.assertEqual(rows["TODAY"].get("price"), None)                     # its only bar is still forming
        self.assertIn("risk_off", {x for r in self.scan("nervous")[1].values() for x in r["reasons"]})
        self.assertIn("regime_unavailable", {x for r in self.scan("blind")[1].values() for x in r["reasons"]})
        self.assertIn("trade_to_trade", {x for r in self.scan("bare")[1].values() for x in r["reasons"]})
        self.assertEqual(self.scan("empty")[0], {"risk_off": None, "rows": []})

    def test_research_archive_covers_the_cases_that_matter(self):
        now, home = datetime.fromisoformat(OPEN).replace(tzinfo=IST).timestamp(), str(self.homes["research"])
        ranked = rustcore.call("potential", now, runtime=home)
        self.assertEqual({len(r["z"]) for r in ranked["rows"]}, {3, 4, 5})     # without delivery data, or too short for residual momentum
        study = rustcore.call("swing", now, runtime=home, sectors={"BASE00": "IT"}, cost=.003)
        self.assertGreater(study["trades"], 5000)
        self.assertGreater(study["model"]["trades"], 20)
        self.assertGreater(study["model"]["skipped"]["n"], 0)                  # signals while NIFTY was weak
        self.assertTrue(all(study["radar_counts"].values()), study["radar_counts"])
        self.assertTrue(all(r["best"] for r in study["rules"]), [r["rule"] for r in study["rules"] if not r["best"]])
        self.assertTrue(all(study["profile"]["groups"].values()))

    def test_only_unadjusted_prices_are_adjusted_for_a_split(self):
        now = datetime.fromisoformat(OPEN).replace(tzinfo=IST).timestamp()
        first = {s: rustcore.call("candles", now, runtime=str(self.homes["calm"]), symbol=s, interval="1d")[0]["c"]
                 for s in ("RAWSPLIT", "ADJSPLIT", "ODDSPLIT")}
        self.assertAlmostEqual(first["RAWSPLIT"], first["ADJSPLIT"])
        self.assertAlmostEqual(first["ODDSPLIT"], first["ADJSPLIT"] * 1.7)     # unclear jump: left alone

    def test_archive_is_only_read(self):
        home = self.homes["calm"]
        before = {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in home.rglob("*") if p.is_file()}
        self.scan("calm")
        self.assertEqual(before, {p: (p.stat().st_size, p.stat().st_mtime_ns) for p in home.rglob("*") if p.is_file()})

    def test_errors_are_reported_not_raised_across_the_border(self):
        with self.assertRaisesRegex(rustcore.CoreError, "Unknown function"):
            rustcore.call("nope")
        with self.assertRaisesRegex(rustcore.CoreError, "Unknown interval"):
            rustcore.call("candles", runtime=str(self.homes["calm"]), symbol="TREND", interval="7m")
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            (Path(tmp) / "india").mkdir()
            (Path(tmp) / "india" / "controls.json").write_text('{"session_date": "2026-', encoding="utf8")
            with self.assertRaisesRegex(rustcore.CoreError, "controls.json is damaged"):
                rustcore.call("markets", runtime=tmp)


def checker():
    """scripts/check_rust_core.py, for its comparison."""
    spec = importlib.util.spec_from_file_location("check_rust_core", ROOT / "scripts" / "check_rust_core.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def rows(found):
    return [dict(zip(("t", "o", "h", "l", "c", "v"), b)) for b in found]


@unittest.skipUnless(rustcore.ready(), f"Rust core: {rustcore.status()}")
class StrategyLab(unittest.TestCase):
    """The Strategy Lab on bars that the archive hardly ever holds."""
    @classmethod
    def setUpClass(cls):
        cls.check = checker()
        cls.days = sessions(700, date(2026, 12, 18))
        cls.daily = [stamp(d) for d in cls.days]
        cls.grid = lambda self, days, step: [stamp(d) + m * 60 for d in days for m in range(0, 375, step)]

    def same(self, bars, interval, context=None, products=(), **options):
        plain = self.check.plain
        with mock.patch.object(rustcore, "_failure", None):
            got = lab.signals(bars, interval, context, options.get("extra"))[0]
            want = lab.python_signals(bars, interval, context, options.get("extra"))[0]
            self.assertEqual(list(self.check.differences(plain(got), plain(want))), [])
            for product in products:
                with mock.patch.object(lab.india_rules, "context", return_value=context or {}):
                    got = lab.run(bars, interval, product, symbol="X", **options)
                want = lab.python_run(bars, interval, product, context, "Unverified corporate-action coverage", **options)
                self.assertEqual(list(self.check.differences({k: got[k] for k in want}, plain(want))), [])
            self.assertEqual(rustcore.status(), "loaded")                      # Rust answered, not the fallback
        return got

    def test_ordinary_daily_bars_with_everything_the_rules_can_know(self):
        bars = rows(bars_for(self.daily, 1))
        index = rows(bars_for(self.daily[:-3], 2, start=25000.0))
        del index[300], index[500:503]                                         # sessions the index archive misses
        rng = random.Random(3)
        quarters = [date(y, m, d) for y in (2024, 2025, 2026) for m, d in ((3, 31), (6, 30), (9, 30), (12, 31))]
        results = [{"published": stamp(q + timedelta(days=30), 17), "period_end": q.isoformat(), "revenue": 100 * 1.06 ** k,
                    "profit": None if k == 5 else 10 * 1.09 ** k, "eps": 1.0} for k, q in enumerate(quarters)] + \
                  [{"published": None, "period_end": "2026-12-31", "revenue": 1.0, "profit": 1.0, "eps": None}]
        context = {"nifty": index, "sector": rows(bars_for(self.daily, 4, drift=.0006)), "results": results,
                   "delivery": {d.isoformat(): rng.uniform(20, 80) for d in self.days if rng.random() > .1}}
        got = self.same(bars, "1d", context, ("CNC",))
        self.assertGreater(sum(r["trades"] for r in got["rows"]), 200)
        self.assertTrue(any(r["oos_trades"] > 3 and 0 < r["dsr_p"] < 1 for r in got["rows"]))
        self.same(bars, "1d", None, ("CNC",))

    def test_prices_and_volumes_that_do_not_move(self):
        flat = [{"t": t, "o": 100.0, "h": 100.0, "l": 100.0, "c": 100.0, "v": 5e6} for t in self.daily[-450:]]
        self.same(flat, "1d", products=("CNC",))
        self.same(flat[:200] + rows(bars_for(self.daily[-250:], 5, start=100.0)), "1d", products=("CNC",))   # flat, then alive
        self.same([{**b, "v": 0.0} for b in rows(bars_for(self.daily[-450:], 6))], "1d", products=("CNC",))
        self.same([{**b, "v": 300.0} for b in rows(bars_for(self.daily[-450:], 7))], "1d", products=("CNC",))  # 3 shares at most

    def test_few_bars(self):
        for count in (1, 2, 3, 14, 15, 20, 27, 28, 30, 31, 56, 199, 201, 253, 380):
            with self.subTest(bars=count):
                self.same(rows(bars_for(self.daily[:count], count)), "1d")
                self.same(rows(bars_for(self.grid(self.days[-20:], 15)[:count], count)), "15m")

    def test_cheap_wild_and_split_prices(self):
        self.same(rows(bars_for(self.daily[-500:], 8, start=.35, swing=.05)), "1d", products=("CNC",))
        self.same(rows(bars_for(self.daily[-500:], 9, start=98000.0, swing=.02)), "1d", products=("CNC",))   # one share per order
        jump = rows(bars_for(self.daily[-500:], 10))
        self.same([{**b, **{k: b[k] / (1 if i < 430 else 5) for k in "ohlc"}} for i, b in enumerate(jump)], "1d", products=("CNC",))

    def test_sessions_with_holes_odd_minutes_holidays_and_special_hours(self):
        special = [stamp(date(2026, 11, 8), 14, 20) + 300 * k for k in range(14)]
        for step, interval, days in ((5, "5m", sessions(25, date(2026, 11, 13))), (15, "15m", sessions(60, date(2026, 11, 13)))):
            holiday = [stamp(date(2026, 11, 10)) + 60 * step * k for k in range(25)]
            times = sorted({*self.grid(days, step), *special, *holiday})
            whole = rows(bars_for(times, step, swing=.004))
            holes = [{**b, "t": b["t"] + (30 if k % 97 == 0 else 60 if k % 101 == 0 else 0)} for k, b in enumerate(whole) if k % 13]
            for bars in (whole, holes):
                with self.subTest(interval=interval, bars=len(bars)):
                    self.same(bars, interval, products=("CNC", "MIS"))
        self.same(rows(bars_for(self.grid(sessions(70, date(2025, 12, 30)), 15), 11)), "15m", products=("MIS",))  # no calendar

    def test_other_bar_sizes(self):
        self.same(rows(bars_for(self.grid(self.days[-3:], 1), 12, swing=.001)), "1m", products=("CNC",))
        self.same(rows(bars_for(self.grid(self.days[-70:], 60), 13)), "1h", products=("CNC",))
        self.same(rows(bars_for([self.daily[-1] - 7 * 86400 * k for k in range(420)][::-1], 14, swing=.04)), "1wk", products=("CNC",))

    def test_rules_from_python_and_rules_that_are_missing(self):
        bars = rows(bars_for(self.daily, 15))
        extra = {"disc_a": ("Discovered: a", [int(k % 9 < 4) for k in range(700)]), "ibs": ("Replaced", [0] * 700)}
        got = self.same(bars, "1d", products=("CNC",), extra=extra, dsr_trials=900)
        self.assertEqual(next(r for r in got["rows"] if r["key"] == "ibs")["name"], "Replaced")
        with mock.patch.object(lab.indicator_catalog, "available", return_value=False):
            got = self.same(bars, "1d", products=("CNC",))
        self.assertTrue(all("Candidate library incomplete" in r["reasons"] for r in got["rows"]))
        self.assertNotIn("aroon", {r["key"] for r in got["rows"]})

    def test_a_limited_number_of_timing_trials_stays_in_python(self):
        with mock.patch.object(rustcore, "call", side_effect=AssertionError("Rust was asked")):
            self.assertEqual(lab.run(rows(bars_for(self.daily[-400:], 16)), "1d", "CNC", trials=5)["timing"]["available"], 5)


class Fallback(unittest.TestCase):
    def test_python_answers_when_the_core_fails_and_the_status_says_so(self):
        with mock.patch.object(rustcore, "_lib", object()), mock.patch.object(rustcore, "_failure", None), \
                mock.patch.object(rustcore, "call", side_effect=[rustcore.CoreError("boom"), "rust"]):
            self.assertEqual(rustcore.run("scan", lambda: "python"), "python")
            self.assertIn("boom", rustcore.status())
            self.assertEqual(rustcore.run("scan", lambda: "python"), "rust")
            self.assertNotIn("boom", rustcore.status())

    def test_python_answers_without_the_library(self):
        with mock.patch.object(rustcore, "_lib", None):
            self.assertEqual(rustcore.run("scan", lambda: "python"), "python")


if __name__ == "__main__":
    unittest.main()
