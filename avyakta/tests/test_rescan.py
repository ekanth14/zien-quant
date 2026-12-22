"""The fleet keeps choosing new stocks while it holds positions, until no more could be bought (no free position
slot, no entries left today or no free money). The market sweep runs beside the polling. No broker, no network."""
import asyncio
import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))


def _stub_missing(*names):
    import importlib
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock()


_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import fleet as fleetmod                              # noqa: E402
from india_terminal.fleet import Fleet                                    # noqa: E402
from india_terminal.ledger import Ledger                                  # noqa: E402
from india_terminal.market import CONFIG, IST                             # noqa: E402

DAY = datetime(2026, 11, 30, tzinfo=IST)
ROWS = [{"symbol": s, "tier": "POTENTIAL", "reasons": [], "sector": "X", "log_turnover": 22.0, "price": 100.0}
        for s in ("ICICIBANK", "AAA", "BBB")] + [{"symbol": "OLD", "tier": "POTENTIAL", "reasons": ["stale_daily_history"]}]


class Rescan(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.now = [DAY.replace(hour=10, minute=36)]
        self.ledger = Ledger(Path(self.tmp.name) / "p.db")
        self.fleet = Fleet(self.ledger, broker=None, judge=lambda p: {"verdict": "REJECT"}, clock=lambda: self.now[0])
        self.store = {"watchlist.json": {"pinned": [], "picks": 5}, "backfill.json": {}}
        self.positions, self.fills, self.cash = [{"symbol": "ICICIBANK"}], [], 850_000.0
        self.sweeps = []
        self.patches = [
            mock.patch.object(fleetmod.service, "read", lambda name, default=None: self.store.get(name, default)),
            mock.patch.object(fleetmod.service, "write", lambda name, value: None),
            mock.patch.object(fleetmod.service, "STATE", Path(self.tmp.name)),
            mock.patch.object(fleetmod.service, "scan", lambda: {"rows": ROWS}),
            mock.patch.object(fleetmod.service, "history_coverage", lambda now: {"ok": True}),   # candles up to date
            mock.patch.object(fleetmod.observations, "refresh", lambda broker, now, **kw: self.sweeps.append(now)),
            mock.patch.object(self.ledger, "report", lambda: {"positions": self.positions, "fills": self.fills,
                                                              "cash": self.cash, "nav": 1_000_000.0})]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        self.tmp.cleanup()

    def rotate(self, at=None):
        if at is not None:
            self.now[0] = at
        asyncio.run(self.fleet.rotate(None))
        return [r["symbol"] for r in self.fleet.selected]

    def test_keeps_choosing_new_stocks_while_holding_one(self):
        self.assertEqual(self.rotate(), ["AAA", "BBB"])                          # the held stock is not picked again
        self.assertEqual(len(self.sweeps), 1)
        self.rotate(DAY.replace(hour=10, minute=49))                              # same 30-minute slot: no new sweep
        self.assertEqual(len(self.sweeps), 1)
        self.rotate(DAY.replace(hour=10, minute=50))                              # next slot: chooses again
        self.assertEqual(len(self.sweeps), 2)

    def test_every_30_minutes_from_0920_to_1430(self):
        times = [DAY.replace(hour=h, minute=m) for h in range(9, 15) for m in range(0, 60, 5)]
        for at in times:
            self.rotate(at)
        starts = [f"{t:%H:%M}" for t in self.sweeps]
        self.assertEqual(starts, ["09:20", "09:50", "10:20", "10:50", "11:20", "11:50", "12:20", "12:50", "13:20",
                                  "13:50", "14:20"])

    def test_no_sweep_when_nothing_more_could_be_bought(self):
        today = DAY.date().isoformat()
        self.positions = [{"symbol": f"S{i}"} for i in range(CONFIG["risk"]["open_cap"])]   # every position slot used
        self.rotate()
        self.positions = [{"symbol": "A"}]
        self.fills = [{"day": today, "leg": "ENTRY"}] * CONFIG["risk"]["daily_cap"]
        self.rotate()
        self.fills, self.cash = [], 5_000.0                                       # under 1 % of the account free
        self.rotate()
        self.assertEqual(self.sweeps, [])
        self.cash = 400_000.0                                                     # a position closed: money is free
        self.assertEqual(self.rotate(), ["ICICIBANK", "AAA", "BBB"])              # only A is held now
        self.assertEqual(len(self.sweeps), 1)

    def test_chooses_again_once_after_a_history_refresh(self):
        self.rotate()                                                             # 10:36, slot 10:20-10:50
        self.fleet.last_scan_at -= 600                                            # that choice was 10 minutes ago
        self.store["backfill.json"] = {"running": False, "finished": time.time() - 5, "done": 800, "failed": 3}
        self.rotate(DAY.replace(hour=10, minute=40))
        self.assertEqual(len(self.sweeps), 2)
        self.rotate(DAY.replace(hour=10, minute=44))
        self.assertEqual(len(self.sweeps), 2)                                     # only once per refresh
        self.store["backfill.json"] = {"running": False, "finished": time.time() + 60, "done": 1, "failed": 1208}
        self.rotate(DAY.replace(hour=10, minute=48))
        self.assertEqual(len(self.sweeps), 2)                                     # a failed refresh changes nothing


class Background(unittest.TestCase):
    def test_the_sweep_runs_beside_the_polling_and_errors_are_reported(self):
        class F:
            def __init__(self):
                self.gate, self.bus = None, self

            def clock(self):
                return DAY.replace(hour=11)

            async def send(self, event):
                await self.gate.wait()
                raise ValueError("FYERS HTTP 503 on data/quotes")
        alerts = []

        async def scenario():
            f = F()
            f.gate = asyncio.Event()
            with mock.patch.object(fleetmod, "system_alert", lambda ledger, now, reason, quiet: alerts.append(reason)):
                task = await fleetmod.rotation_step(f, None, None, {})
                await asyncio.sleep(0)
                self.assertFalse(task.done())                                     # polling is not held up
                same = await fleetmod.rotation_step(f, task, None, {})
                self.assertIs(same, task)                                         # one sweep at a time
                f.gate.set()
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                self.assertTrue(task.done())
                nxt = await fleetmod.rotation_step(f, task, None, {})
                self.assertIsNot(nxt, task)
                self.assertEqual(alerts, [])                                      # one failure: retried, not alerted
                await asyncio.sleep(0)
                await asyncio.sleep(0)
                last = await fleetmod.rotation_step(f, nxt, None, {})            # the retry failed too: said
                last.cancel()
        asyncio.run(scenario())
        self.assertEqual(alerts, ["Stock choice failed twice in a row: ValueError: FYERS HTTP 503 on data/quotes"])


if __name__ == "__main__":
    unittest.main()
