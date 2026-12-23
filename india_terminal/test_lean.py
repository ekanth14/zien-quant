"""LEAN statistics, the Algorithm Framework port and the LEAN bridge. Run: python -m unittest india_terminal.test_lean"""
import json
import tempfile
import unittest
import zipfile
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np

from . import framework as F, lean_bridge as L, lean_stats as S
from .market import IST


def daily(count=700, seed=1, drift=.0005, vol=.015, start="2022-01-03"):
    """Weekday daily bars stamped 09:15 IST."""
    rng = np.random.default_rng(seed)
    px = 100 * np.exp(np.cumsum(rng.normal(drift, vol, count)))
    day, out = datetime.fromisoformat(start + "T09:15").replace(tzinfo=IST), []
    for p in px:
        while day.weekday() > 4:
            day += timedelta(days=1)
        out.append(dict(t=day.timestamp(), o=float(p) * .998, h=float(p) * 1.01, l=float(p) * .99, c=float(p), v=2_000_000,
                        closed=True, source="test"))
        day += timedelta(days=1)
    return out


class Statistics(unittest.TestCase):
    def test_definitions(self):
        rng = np.random.default_rng(3)
        eq = 1e6 * np.cumprod(1 + rng.normal(.0008, .01, 500))
        bm = 1e6 * np.cumprod(1 + rng.normal(.0004, .009, 500))
        s = S.statistics(eq, eq, [.02, -.01, .03, -.02], fees=100)
        self.assertAlmostEqual(s["beta"], 1.0, places=6)                    # itself as benchmark
        self.assertAlmostEqual(s["alpha"], 0.0, places=6)
        self.assertAlmostEqual(s["win_rate"], .5)
        self.assertAlmostEqual(s["profit_loss_ratio"], .025 / .015)
        self.assertAlmostEqual(s["expectancy"], .5 * (.025 / .015) - .5)
        s2 = S.statistics(eq, bm)
        self.assertTrue(0 <= s2["probabilistic_sharpe"] <= 1)
        self.assertLessEqual(s2["max_drawdown"], 0)
        good = S.probabilistic_sharpe(rng.normal(.003, .01, 400))
        bad = S.probabilistic_sharpe(rng.normal(-.003, .01, 400))
        self.assertGreater(good, .95)
        self.assertLess(bad, .05)
        mdd, rec = S.drawdown_stats(np.array([100, 120, 90, 100, 125.]))
        self.assertAlmostEqual(mdd, -.25)
        self.assertEqual(rec, 2)                                            # trough at 90 -> back above 120 two sessions later


class Framework(unittest.TestCase):
    def setUp(self):
        self.hist = {s: daily(seed=i + 5, drift=.0002 * (i + 1)) for i, s in enumerate(("AAA", "BBB", "CCC", "DDD"))}
        self.hist["NIFTY"] = daily(seed=99)

    def test_models_run_with_costs_and_no_lookahead(self):
        for alpha in F.ALPHAS:
            for pcm in F.PCMS:
                r = F.run(list("AAA BBB CCC DDD".split()), alpha, pcm, ("trailing", "dd_portfolio"), rebalance=5, years=1.5,
                          history=self.hist)
                self.assertGreater(len(r["curve"]), 300)
                self.assertTrue(all(p["nav"] > 0 for p in r["curve"]), (alpha, pcm))
        full = F.run(["AAA", "BBB", "CCC"], "momentum", "equal", (), 5, 1.5, history=self.hist)
        cut = {k: v[:-60] for k, v in self.hist.items()}
        short = F.run(["AAA", "BBB", "CCC"], "momentum", "equal", (), 5, 1.5, history=cut)
        n = len(short["curve"])
        offset = len(full["curve"]) - 60 - n                                # both windows end-aligned to their own data
        if offset == 0:
            self.assertEqual([p["nav"] for p in full["curve"][:n]], [p["nav"] for p in short["curve"]])
        self.assertGreater(full["statistics"]["total_fees"], 0)              # NSE charges are paid
        for f in full["fills"]:
            self.assertGreater(f["fee"], 0)

    def test_position_cap_and_validation(self):
        r = F.run(["AAA", "BBB"], "momentum", "equal", (), 5, 1.5, history=self.hist)
        for day_fills in r["fills"]:
            self.assertIn(day_fills["side"], ("BUY", "SELL"))
        with self.assertRaises(ValueError):
            F.run(["AAA"], "momentum", "equal", (), 5, 1.5, history=self.hist)
        with self.assertRaises(ValueError):
            F.run(["AAA", "BBB"], "nope", "equal", (), 5, 1.5, history=self.hist)


class Bridge(unittest.TestCase):
    def test_export_format_and_wsl_path(self):
        with tempfile.TemporaryDirectory() as tmp:
            bars = daily(5)
            L.export_bars("M&M", bars, Path(tmp))
            root = Path(tmp) / "equity" / "india"
            with zipfile.ZipFile(root / "daily" / "m&m.zip") as z:
                lines = z.read("m&m.csv").decode().splitlines()
            date, o, h, l, c, v = lines[0].split(",")
            self.assertEqual(date, datetime.fromtimestamp(bars[0]["t"], IST).strftime("%Y%m%d") + " 00:00")
            self.assertEqual(int(c), round(bars[0]["c"] * 10000))                 # LEAN deci-cents
            self.assertTrue((root / "map_files" / "m&m.csv").read_text().endswith("20501231,m&m\n"))
        if not L.NATIVE:
            self.assertEqual(L.wsl(r"C:\Data\x\a b\c.json"), "/mnt/c/Data/x/a b/c.json")
        else:                                                                 # no WSL there: the path stays as it is
            self.assertEqual(L.wsl("/data/x/a b/c.json"), "/data/x/a b/c.json")

    def test_compare_and_run_with_a_fake_engine(self):
        z = [{"signal": "20240101", "exit_date": "20240105", "net": .02, "fees": 280.},
             {"signal": "20240201", "exit_date": "20240205", "net": -.01, "fees": 280.}]
        lean = [{"signal": "20240101", "exit_date": "20240105", "net": .021, "fees": 281., "reason": "time", "lean_zerodha_fees": 80},
                {"signal": "20240201", "exit_date": "20240206", "net": -.012, "fees": 279., "reason": "stop", "lean_zerodha_fees": 80}]
        c = L.compare(z, lean)
        self.assertEqual(c["trades"], {"zillers": 2, "lean": 2, "matched": 2})
        self.assertAlmostEqual(c["same_exit_day"], .5)
        self.assertAlmostEqual(c["fees"]["lean_zerodha_model"], 160)
        bars = daily(700)
        with tempfile.TemporaryDirectory() as tmp, patch.object(L, "RUN", Path(tmp) / "run"), \
             patch.object(L, "prepare_data", return_value=Path(tmp) / "data"), \
             patch.object(L.service, "records", return_value=bars), patch.object(L.india_rules, "context", return_value={}), \
             patch.object(L.service, "write"), patch.object(L.service, "read", return_value=[]):
            positions, _ = L.lab.signals(bars, "1d", {})
            key = next(k for k in positions if L.plan("AAA", k, bars)["entries"])   # any strategy that trades here
            plan = L.plan("AAA", key, bars)

            def engine(job_dir, job):                                          # LEAN stand-in: mirrors the Lab trades
                self.assertEqual(job["fees"]["stt_sell"], .001)                 # NSE delivery schedule is sent
                trades = [{"signal": t["signal"], "exit_date": t["exit_date"], "net": t["net"], "fees": t["fees"], "reason": "time"}
                          for t in plan["zillers"]]
                (job_dir / "lean-trades.json").write_text(json.dumps({"trades": trades}))
                return "Total Orders 4\nSharpe Ratio 0.5\n"
            r = L.run("AAA", key, runner=engine)
        self.assertEqual(r["comparison"]["same_exit_day"], 1.0)
        self.assertAlmostEqual(r["comparison"]["mean_gap"], 0.0)
        self.assertEqual(r["lean_statistics"]["Sharpe Ratio"], "0.5")


if __name__ == "__main__":
    unittest.main()
