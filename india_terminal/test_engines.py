"""Open-source engine bridge (VectorBT, NautilusTrader, TensorTrade, HftBacktest).
Run: python -m unittest india_terminal.test_engines

The bridge tests use a fake runner. The integration tests run the real workers in their own virtual environments on
deterministic fixture bars and are skipped when an environment is not installed.
"""
import ast
import json
import math
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from . import engines_bridge as E
from .market import charges_inr


def fixture_bars(n=420, start=1_683_517_500):
    """Deterministic test bars (never served by the app)."""
    out, p = [], 1000.0
    for i in range(n):
        o = p
        p = round(o * (1 + 0.012 * math.sin(i / 17) + 0.004 * math.cos(i / 5)), 2)
        out.append({"t": start + i * 86400, "o": o, "h": max(o, p) * 1.004, "l": min(o, p) * 0.996, "c": p, "v": 1e6 + i,
                    "source": "TEST"})
    return out


class Bridge(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.files = {}
        for p in (patch.object(E, "RUN", Path(self.tmp.name) / "runs"),
                  patch.object(E, "HFT_DATA", Path(self.tmp.name) / "hft"),
                  patch.object(E.service, "records", side_effect=lambda s, i: fixture_bars()),
                  patch.object(E.service, "read", side_effect=lambda n, d=None: self.files.get(n, d)),
                  patch.object(E.service, "write", side_effect=lambda n, v: self.files.__setitem__(n, v))):
            p.start()
            self.addCleanup(p.stop)

    def test_fee_rate_matches_nse_charge_schedule(self):
        price = 1360.0
        qty = int(E.NOTIONAL // price)
        total = float(charges_inr("CNC", "BUY", price, qty)["total"]) + float(charges_inr("CNC", "SELL", price, qty)["total"])
        self.assertAlmostEqual(E.fee_per_side(price), total / (2 * price * qty), places=12)
        self.assertTrue(0.0005 < E.fee_per_side(price) < 0.005)

    def test_job_validates_and_carries_only_bars(self):
        with self.assertRaises(ValueError):
            E.build_job("nope", "RELIANCE", {})
        with self.assertRaises(ValueError):
            E.build_job("vectorbt", "bad symbol", {})
        job = E.build_job("vectorbt", "RELIANCE", {"x": 1})
        self.assertEqual(set(job["bars"][0]), {"t", "o", "h", "l", "c", "v"})
        self.assertEqual(len(job["bars"]), 420)
        self.assertNotIn("token", json.dumps(job).lower())

    def test_short_history_is_refused(self):
        with patch.object(E.service, "records", side_effect=lambda s, i: fixture_bars(100)):
            with self.assertRaises(ValueError):
                E.build_job("nautilus", "RELIANCE", {})

    def test_hft_job_lists_tick_files(self):
        folder = E.HFT_DATA / "RELIANCE"
        folder.mkdir(parents=True)
        (folder / "day1.npz").write_bytes(b"x")
        job = E.build_job("hftbacktest", "RELIANCE", {})
        self.assertEqual([Path(f).name for f in job["tick_files"]], ["day1.npz"])

    def test_run_stores_result_and_surfaces_worker_errors(self):
        def ok(cmd, job_dir):
            job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
            Path(job["output"]).write_text(json.dumps({"engine": "VectorBT", "total_return": 0.1}), encoding="utf-8")
        r = E.run("vectorbt", "RELIANCE", {}, runner=ok)
        self.assertEqual(r["engine_key"], "vectorbt")
        self.assertIn("vectorbt", self.files["engines_last.json"])

        def bad(cmd, job_dir):
            job = json.loads((job_dir / "job.json").read_text(encoding="utf-8"))
            Path(job["output"]).write_text(json.dumps({"error": "ValueError: boom"}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "boom"):
            E.run("nautilus", "RELIANCE", {}, runner=bad)

    def test_worker_environment_drops_secrets(self):
        seen = {}

        def fake_run(cmd, **kw):
            seen.update(kw["env"])
            job = json.loads(Path(cmd[-1]).read_text(encoding="utf-8"))
            Path(job["output"]).write_text(json.dumps({"engine": "x"}), encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "", "")
        env = {"FYERS_ACCESS_TOKEN": "t", "INDIA_TELEGRAM_BOT_TOKEN": "b", "PATH": os.environ.get("PATH", "")}
        with patch.dict(os.environ, env), patch.object(E, "installed", return_value=True), \
                patch.object(E.subprocess, "run", side_effect=fake_run):
            E.run("nautilus", "RELIANCE", {})
        self.assertNotIn("FYERS_ACCESS_TOKEN", seen)
        self.assertNotIn("INDIA_TELEGRAM_BOT_TOKEN", seen)
        self.assertIn("PATH", seen)

    def test_status_reports_every_engine(self):
        s = E.status()
        self.assertEqual(set(s["engines"]), set(E.ENGINES))
        self.assertFalse(s["running"])


def _worker(engine, job, timeout=900):
    """Run a real worker in its environment on fixture bars; returns the result dict."""
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        job = {**job, "output": str(Path(tmp) / "result.json")}
        (Path(tmp) / "job.json").write_text(json.dumps(job), encoding="utf-8")
        env = {**os.environ, "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(E.HERE)}
        subprocess.run([str(E.python(engine)), str(E.HERE / E.ENGINES[engine]["worker"]), str(Path(tmp) / "job.json")],
                       capture_output=True, text=True, timeout=timeout, env=env, cwd=str(E.HERE))
        return json.loads((Path(tmp) / "result.json").read_text(encoding="utf-8"))


def _job(engine, params=None):
    return {"engine": engine, "symbol": "TEST", "interval": "1d", "params": params or {}, "fee_per_side": 0.0015,
            "notional": 100000.0, "bars": [{k: b[k] for k in ("t", "o", "h", "l", "c", "v")} for b in fixture_bars()]}


@unittest.skipUnless(E.installed("nautilus"), "NautilusTrader environment not installed")
class NautilusWorker(unittest.TestCase):
    def test_long_only_backtest_on_fixture(self):
        r = _worker("nautilus", _job("nautilus", {"fast": 10, "slow": 30}))
        self.assertNotIn("error", r, r.get("trace"))
        self.assertGreater(r["trade_count"], 0)
        self.assertGreater(r["commissions_inr"], 0)
        self.assertTrue(all(t["qty"] > 0 for t in r["trades"]))          # long only
        self.assertAlmostEqual(r["ending_balance"], 100000 * (1 + r["total_return"]), places=2)


@unittest.skipUnless(E.installed("vectorbt") and os.environ.get("ZILLERS_SLOW_TESTS") == "1",
                     "VectorBT run is slow (numba compile); set ZILLERS_SLOW_TESTS=1")
class VectorbtWorker(unittest.TestCase):
    def test_grid_has_every_pair_and_honest_split(self):
        r = _worker("vectorbt", _job("vectorbt"))
        self.assertNotIn("error", r, r.get("trace"))
        self.assertEqual(r["combinations"], len(r["windows"]) * (len(r["windows"]) - 1) // 2)
        self.assertTrue(all(g["fast"] < g["slow"] for g in r["grid"]))
        self.assertEqual(r["split_index"], int(420 * 0.7))


@unittest.skipUnless(E.installed("tensortrade"), "TensorTrade environment not installed")
class TensorTradeWorker(unittest.TestCase):
    def test_agent_trains_then_trades_unseen_bars(self):
        r = _worker("tensortrade", _job("tensortrade", {"timesteps": 512, "window": 5}))
        self.assertNotIn("error", r, r.get("trace"))
        self.assertGreater(r["split_at"], r["from"])
        self.assertLess(r["split_at"], r["to"])
        for k in ("train_return", "test_return", "test_buy_hold"):
            self.assertTrue(-1 < r[k] < 10, (k, r[k]))
        self.assertTrue(0 <= r["test_exposure"] <= 1)


@unittest.skipUnless(E.installed("hftbacktest"), "HftBacktest environment not installed")
class HftWorker(unittest.TestCase):
    def test_without_ticks_it_reports_what_is_missing(self):
        r = _worker("hftbacktest", {**_job("hftbacktest"), "tick_files": []})
        self.assertEqual(r["status"], "NEEDS_TICK_DATA")

    def test_engine_selftest_fills_and_bounds_inventory(self):
        done = subprocess.run([str(E.python("hftbacktest")), str(E.HERE / "hft_worker.py"), "--selftest"], capture_output=True,
                              text=True, timeout=600, env={**os.environ, "PYTHONIOENCODING": "utf-8"}, cwd=str(E.HERE))
        stats = ast.literal_eval(done.stdout.strip().splitlines()[-1])      # dict literal printed by the worker
        self.assertGreater(stats["fills"], 0)
        self.assertLessEqual(abs(stats["final_position"]), 10)


if __name__ == "__main__":
    unittest.main()
