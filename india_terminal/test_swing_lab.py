"""Swing Lab study (page /swing). Run: python -m unittest india_terminal.test_swing_lab"""
import json
import math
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

import numpy as np

from . import swing_lab as S
from .market import IST
from .quant_api import clean

START = datetime(2025, 1, 1, 9, 15, tzinfo=IST)


def days(n, start=START):
    out, d = [], start
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += timedelta(days=1)
    return out


def make(closes, spread=0.005, vol=None, start=START):
    """Daily bars: open at the previous close, high / low `spread` outside the body."""
    out, prev = [], closes[0]
    for k, (d, c) in enumerate(zip(days(len(closes), start), closes)):
        out.append({"t": d.timestamp(), "o": prev, "h": max(prev, c) * (1 + spread), "l": min(prev, c) * (1 - spread), "c": c,
                    "v": float(vol[k] if vol is not None else 1e5)})
        prev = c
    return out


def trend(n, rate=0.003, base=100.0):
    return [base * (1 + rate) ** k for k in range(n)]


def walk_closes(n, seed, drift=0.0004, sd=0.018):
    rng, c, out = random.Random(seed), 100.0, []
    for _ in range(n):
        c *= math.exp(rng.gauss(drift, sd))
        out.append(c)
    return out


def frame(o, h, l, c, atr=1.0):
    """A minimal feature dict for `follow`."""
    n = len(c)
    f = {"n": n, "o": np.array(o, float), "h": np.array(h, float), "l": np.array(l, float), "c": np.array(c, float),
         "atr": np.full(n, atr), "sma5": np.full(n, 1e9), "ema20": np.full(n, 0.0)}
    return f


class Costs(unittest.TestCase):
    def test_round_trip_cost_is_plausible(self):
        self.assertGreater(S.COST, 0.002)                                    # STT alone is 0.2% round trip
        self.assertLess(S.COST, 0.006)
        self.assertAlmostEqual(S.cost_fraction(), S.COST)


class Follow(unittest.TestCase):
    def test_intrabar_stop_fills_at_the_stop(self):
        f = frame([100, 100], [101, 101], [94, 99], [99, 100])
        self.assertEqual(S.follow(f, 0, 95.0, "time10"), (0, 95.0, "stop"))

    def test_gap_through_the_stop_fills_at_the_open(self):
        f = frame([100, 90, 91], [101, 92, 92], [99, 89, 90], [100, 91, 91])
        self.assertEqual(S.follow(f, 0, 95.0, "time10"), (1, 90, "gap stop"))

    def test_target_fills_at_target_or_a_better_open(self):
        f = frame([100, 105, 106], [104, 111, 107], [99, 104, 105], [103, 106, 106])
        self.assertEqual(S.follow(f, 0, 95.0, "rr2_20"), (1, 110.0, "target"))
        f = frame([100, 112, 113], [104, 113, 114], [99, 111, 112], [103, 112, 113])
        self.assertEqual(S.follow(f, 0, 95.0, "rr2_20"), (1, 112, "target"))

    def test_time_exit_and_open_trade(self):
        flat = frame([100] * 12, [101] * 12, [99] * 12, [100 + k * .1 for k in range(12)])
        j, px, why = S.follow(flat, 1, 90.0, "time5")
        self.assertEqual((j, why), (5, "time"))
        self.assertAlmostEqual(px, 100.5)
        j, px, why = S.follow(flat, 8, 90.0, "time10")
        self.assertEqual((j, why), (11, "open"))

    def test_trailing_stop_moves_up(self):
        c = [100, 104, 108, 112, 116, 120, 111]
        f = frame([100] + c[:-1], [x + 1 for x in c], [x - 1 for x in c[:-1]] + [110], c, atr=2.0)
        j, px, why = S.follow(f, 0, 96.0, "trail3")
        self.assertEqual((j, why), (6, "stop"))
        self.assertAlmostEqual(px, 120 - 3 * 2.0)                             # peak close minus 3 ATR, not the first stop


class Features(unittest.TestCase):
    def test_no_look_ahead(self):
        bars = make(walk_closes(320, 3), spread=0.01, vol=[1e5 + 1e3 * (k % 7) for k in range(320)])
        full = S.features(bars)
        for k in (210, 260, 300):
            part = S.features(bars[:k])
            for key in ("atr", "sma20", "ema50", "rsi14", "hh20", "hh252", "bbu", "macd", "adx", "st", "roc63", "vavg", "uptrend"):
                self.assertTrue(np.allclose(part[key][-1], full[key][k - 1], equal_nan=True), f"{key} at {k}")

    def test_every_rule_returns_a_signal_and_a_stop_per_bar(self):
        bars = make(walk_closes(300, 5), spread=0.012)
        f = S.features(bars, S.regime_table(make(walk_closes(300, 6))))
        self.assertEqual(len(S.RULES), 23)
        for name, (fn, kind) in S.RULES.items():
            sig, stop = fn(f)
            self.assertEqual(np.asarray(sig).dtype, bool, name)
            self.assertEqual((len(sig), len(stop)), (300, 300), name)
            self.assertIn(kind, ("trend", "mr"))
            self.assertTrue(fn.__doc__)
        self.assertIn("mr5", S.exits_for("RSI(2) dip"))
        self.assertNotIn("mr5", S.exits_for("20-day breakout"))

    def test_regime_alignment(self):
        nifty = make(trend(260, 0.001))
        reg = S.regime_table(nifty)
        self.assertFalse(reg["up"][100])                                      # no 200-day average yet
        self.assertTrue(reg["up"][-1])
        stock = make(trend(30), start=datetime.fromtimestamp(nifty[-1]["t"], IST) + timedelta(days=1))
        f = S.features(stock, reg)
        self.assertTrue(f["mkt_up"].all())                                    # carries the last known value forward


def vcp_bars():
    """A steady uptrend, ten tight sessions just under the high, then a close above them on heavy volume."""
    closes = trend(270, 0.003)
    top = closes[-1]
    closes += [top * (1 + 0.002 * ((k % 3) - 1)) for k in range(10)]
    closes.append(top * 1.03)
    vol = [1e5] * 280 + [3e5]
    return make(closes, spread=0.006, vol=vol)


class Signals(unittest.TestCase):
    def test_vcp_fires_on_the_breakout_and_forms_before_it(self):
        bars = vcp_bars()
        f = S.features(bars)
        sig, stop = S.r_vcp(f)
        self.assertTrue(sig[-1])
        self.assertFalse(sig[-5:-1].any())
        self.assertLess(stop[-1], min(b["l"] for b in bars[-11:-1]))
        trades = S.walk(f, "VCP tightening break", "rr3_40")
        self.assertEqual(trades[-1]["status"], "SIGNAL")
        self.assertAlmostEqual(trades[-1]["target"], trades[-1]["entry"] + 3 * (trades[-1]["entry"] - trades[-1]["stop"]))
        before = S.setup_state(S.features(bars[:-1]))
        self.assertEqual(before["state"], "FORMING")
        self.assertGreater(before["trigger"], before["close"])
        self.assertGreater(before["target"], before["trigger"])
        self.assertGreater(before["trigger"], before["stop"])

    def test_chart_state_of_a_fired_signal_uses_the_trade_levels(self):
        out = S.trades_for("X", bars=vcp_bars(), nifty=[])
        sv = out["state"]
        self.assertEqual(sv["state"], "SIGNAL")
        self.assertNotIn("trigger", sv)
        self.assertAlmostEqual(sv["risk_pct"], (sv["entry"] - sv["stop"]) / sv["entry"] * 100)

    def test_walk_buys_next_open_and_skips_while_busy(self):
        f = S.features(make(trend(300, 0.003)))
        sig = np.zeros(f["n"], bool)
        sig[[150, 210, 212, 240]] = True                                     # 150 is before START
        stop = f["c"] - 2 * f["atr"]
        trades = S.walk(f, "20-day breakout", "time10", signals=(sig, stop))
        self.assertEqual([t["i"] for t in trades], [210, 240])
        t = trades[0]
        self.assertEqual((t["ie"], t["j"], t["days"], t["why"]), (211, 220, 10, "time"))
        self.assertAlmostEqual(t["entry"], f["o"][211])
        self.assertAlmostEqual(t["net"], t["gross"] - S.COST * 100)
        self.assertAlmostEqual(t["R"], (t["gross"] / 100 - S.COST) * t["entry"] / (t["entry"] - t["stop"]))

    def test_walk_drops_trades_through_a_bad_print(self):
        f = S.features(make(trend(300, 0.003)))
        f["chg"][215] = 50.0
        sig = np.zeros(f["n"], bool)
        sig[[210, 212, 240]] = True
        trades = S.walk(f, "20-day breakout", "time10", signals=(sig, f["c"] - 2 * f["atr"]))
        self.assertEqual([t["i"] for t in trades], [240])


def trade(rule, mode, d_in, gross, days_held=10, status="CLOSED", sym="X"):
    t_in = datetime(d_in.year, d_in.month, d_in.day, 9, 15, tzinfo=IST).timestamp()
    net = gross - S.COST * 100
    return {"status": status, "rule": rule, "exit": mode, "t_in": t_in, "t_out": t_in + days_held * 86400, "gross": gross,
            "net": net, "R": net / 5, "days": days_held, "sym": sym, "mkt_up": True, "rs63": 10.0, "risk": 5.0}


class Scorecard(unittest.TestCase):
    def setUp(self):
        self.ew_days = [date(2024, 1, 1) + timedelta(days=k) for k in range(900)]
        self.ew = [1.0] * 900                                                # flat benchmark: excess = gross

    def test_summarize_marks_a_rule_that_works(self):
        book = S.Book(self.ew_days, self.ew)
        for k in range(45):
            book.add(trade("VCP tightening break", "rr3_40", date(2024, 2, 1) + timedelta(days=12 * k), 3.0))
        for k in range(25):
            book.add(trade("20-day breakout", "trail3", date(2024, 2, 1) + timedelta(days=20 * k), -2.0))
        book.add(trade("20-day breakout", "trail3", date(2024, 3, 1), 9.0, status="OPEN"))
        self.assertEqual((book.count, book.open), (70, 1))
        self.assertEqual(book.first(), "2024-02-01")
        out = S.summarize(book)
        self.assertEqual(len(out["rules"]), 23)
        top = out["rules"][0]
        self.assertEqual((top["rule"], top["working"], top["best"]["exit"]), ("VCP tightening break", True, "rr3_40"))
        self.assertAlmostEqual(top["best"]["excess"], 3.0)
        self.assertTrue(0 < top["best"]["n_oos"] < 45)                        # the cut is two thirds of all entries
        self.assertGreater(top["best"]["oos_excess"], 0)
        brk = next(r for r in out["rules"] if r["rule"] == "20-day breakout")
        self.assertFalse(brk["working"])
        self.assertEqual(brk["best"]["win"], 0.0)
        empty = next(r for r in out["rules"] if r["rule"] == "Golden cross")
        self.assertEqual((empty["best"], empty["exits"]), (None, []))
        json.dumps(clean(out), allow_nan=False)

    def test_portfolio_fills_slots_strongest_first(self):
        ds = [d.date() for d in days(30)]
        trades = []
        for sym, rs in (("A", 30.0), ("B", 20.0), ("C", 10.0)):
            t = trade("VCP tightening break", "rr3_40", ds[2], 10.0, sym=sym)
            t.update(rs63=rs, t_out=datetime.combine(ds[10], datetime.min.time(), IST).timestamp() + 33300)
            trades.append(t)
        opens = {s: {d: 100.0 for d in ds} for s in "ABC"}
        closes = {s: {d: (110.0 if k >= 10 else 100.0) for k, d in enumerate(ds)} for s in "ABC"}
        nifty = {d: 100.0 for d in ds}
        out = S.portfolio(trades, opens, closes, nifty, ds, [1.0] * 30, slots=2, capital=1_000_000)
        self.assertEqual((out["trades"], out["open"], out["win"]), (2, 0, 100.0))
        self.assertAlmostEqual(out["metrics"]["total"], 10.0 - 100 * S.COST, places=6)
        self.assertEqual(out["start"], ds[2].isoformat())
        self.assertAlmostEqual(out["nifty"]["total"], 0.0)
        self.assertEqual(S.portfolio([], {}, {}, {}, ds, [1.0] * 30)["trades"], 0)

    def test_metrics(self):
        ds = [date(2024, 1, 1) + timedelta(days=k) for k in range(400)]
        m = S.metrics([100 * 1.001 ** k for k in range(400)], ds)
        self.assertAlmostEqual(m["total"], (1.001 ** 399 - 1) * 100)
        self.assertEqual(m["max_dd"], 0.0)
        self.assertIsNotNone(m["cagr"])
        self.assertIsNone(S.metrics([100, 101], ds[:2])["cagr"])               # under half a year: no annualising


class Study(unittest.TestCase):
    def test_run_on_injected_bars(self):
        names = [f"S{k}" for k in range(6)]
        bars = {s: make(walk_closes(320, 10 + k, drift=0.0008), spread=0.012) for k, s in enumerate(names)}
        bars["SHORT"] = make(walk_closes(100, 99))
        bars[S.NIFTY] = make(walk_closes(320, 1, drift=0.0005, sd=0.009))
        rows = [{"symbol": s, "rank": k + 1, "median_turnover": 5e8} for k, s in enumerate(names + ["SHORT"])]
        seen = []
        with mock.patch.object(S, "universe", return_value=rows):
            out = S.run(lambda done, total: seen.append((done, total)), bars=bars, sectors={s: "IT" for s in names})
        self.assertEqual((out["stocks"], out["universe"]), (6, 7))
        self.assertGreater(out["trades"], 0)
        self.assertEqual(seen[-1], (6, 6))
        self.assertEqual(len(out["rules"]), 23)
        self.assertEqual(set(out["radar"]), {"forming", "signals", "open", "recent"})
        self.assertEqual(out["list"], list(S.RULES))
        json.dumps(clean(out), allow_nan=False)

    def test_worker_gives_the_same_study_on_one_and_on_several_processes(self):
        names = [f"S{k}" for k in range(S.CHUNK + 5)]                          # two slices
        with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
            jobs = []
            for n in ("1", "3"):
                home = Path(tmp) / n
                (home / "india").mkdir(parents=True)
                (home / "india" / "universe.json").write_text(json.dumps(
                    {"symbols": [{"symbol": s, "rank": k + 1, "median_turnover": 5e8} for k, s in enumerate(names)]}), encoding="utf8")
                with closing(sqlite3.connect(home / "candles.db")) as db, db:
                    db.execute("CREATE TABLE candles (symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, "
                               "v REAL, source TEXT, PRIMARY KEY (symbol, timeframe, ts))")
                    for k, s in enumerate(names + [S.NIFTY]):
                        size = 100 if k == 3 else 300                          # one stock is too short to test
                        db.executemany("INSERT INTO candles VALUES (?,1440,?,?,?,?,?,?,'FYERS')",
                                       [(s, *(b[x] for x in "tohlcv")) for b in make(walk_closes(size, 50 + k, drift=0.0008), spread=0.012)])
                jobs.append((home, subprocess.Popen([sys.executable, "-m", "india_terminal.swing_lab"], cwd=S.ROOT, stdin=subprocess.DEVNULL,
                                                    stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                                    env={**os.environ, "INDIA_RUNTIME": str(home), "INDIA_SWING_WORKERS": n})))
            out = []
            for home, proc in jobs:
                err = proc.communicate(timeout=120)[1]
                self.assertEqual(proc.returncode, 0, err.decode(errors="replace"))
                doc = json.loads((home / "india" / S.RESULT).read_text(encoding="utf8"))
                out.append({k: v for k, v in doc.items() if k not in ("built", "seconds")})
                self.assertFalse(json.loads((home / "india" / S.STATUS).read_text(encoding="utf8"))["running"])
        self.assertEqual((out[0]["stocks"], out[0]["universe"]), (S.CHUNK + 4, S.CHUNK + 5))
        self.assertGreater(out[0]["trades"], 1000)
        self.assertEqual(out[0], out[1])

    def test_trades_for_one_stock(self):
        bars = make(walk_closes(400, 21, drift=0.0008), spread=0.012)
        out = S.trades_for("TEST", "20-day breakout", "trail3", bars=bars, nifty=make(walk_closes(400, 2)))
        self.assertEqual((out["rule"], out["exit"], len(out["bars"])), ("20-day breakout", "trail3", 320))
        for t in out["trades"]:
            if "ie" in t:
                self.assertEqual(t["ie_chart"], t["ie"] - 80)
        fallback = S.trades_for("TEST", "nope", "nope", bars=bars, nifty=[])
        self.assertEqual((fallback["rule"], fallback["exit"]), (S.CANDIDATE["rule"], S.CANDIDATE["exit"]))
        with self.assertRaises(ValueError):
            S.trades_for("TEST", bars=bars[:100], nifty=[])


class Background(unittest.TestCase):
    def summary(self, stored, refresh=False, newest=None):
        files = dict(stored)
        with mock.patch.object(S.service, "read", side_effect=lambda name, default=None: files.get(name, default)), \
                mock.patch.object(S, "latest_bar", return_value=newest), mock.patch.object(S, "running", return_value=False), \
                mock.patch.object(S, "start", return_value=True) as start:
            out = S.summary(refresh)
        return out, start

    def test_first_visit_starts_a_run(self):
        out, start = self.summary({})
        start.assert_called_once_with("stale")
        self.assertTrue(out["status"]["started_now"])
        self.assertFalse(out["available"])

    def test_fresh_study_is_served_as_is(self):
        newest = datetime(2026, 12, 1, 9, 15, tzinfo=IST).timestamp()
        doc = {"session": "2026-12-01", "built": 0, "stocks": 5}
        out, start = self.summary({S.RESULT: doc}, newest=newest)
        start.assert_not_called()
        self.assertTrue(out["available"])
        self.assertEqual(out["stocks"], 5)

    def test_a_newer_session_restarts_unless_the_last_run_failed(self):
        newest = datetime(2026, 12, 2, 9, 15, tzinfo=IST).timestamp()
        doc = {"session": "2026-12-01", "built": 0}
        _, start = self.summary({S.RESULT: doc}, newest=newest)
        start.assert_called_once_with("stale")
        _, start = self.summary({S.RESULT: doc, S.STATUS: {"error": "boom"}}, newest=newest)
        start.assert_not_called()

    def test_refresh_is_limited_to_every_ten_minutes(self):
        import time
        doc = {"session": "2026-12-01", "built": time.time() - 60}
        out, start = self.summary({S.RESULT: doc}, refresh=True)
        start.assert_not_called()
        self.assertIn("10 minutes", out["status"]["note"])
        out, start = self.summary({S.RESULT: {**doc, "built": time.time() - 3600}}, refresh=True)
        start.assert_called_once_with("refresh")


if __name__ == "__main__":
    unittest.main()
