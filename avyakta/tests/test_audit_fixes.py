"""Fixes from the 2 Dec 2026 site audit: the Telegram bot survives a network outage at start-up, `zillers.sh stop`
stops the paper fleet and the data worker, only one data worker can run, the trailing stop uses every completed bar
(also one FYERS publishes late), the 2 % open-risk cap counts risk at the current stop and quantity, and a CNC lock
with no next-year calendar says so. No network."""
import asyncio
import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_fleet_directions import _stub_missing                     # noqa: E402

_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
from india_terminal import __main__ as main                         # noqa: E402
from india_terminal import cnc, datafeed, execution, ledger as ledgermod   # noqa: E402
from india_terminal import fleet as fleetmod                        # noqa: E402
from india_terminal import telegram_bot as tb                       # noqa: E402
from india_terminal.fleet import Fleet                              # noqa: E402
from india_terminal.ledger import Ledger, open_stressed_loss        # noqa: E402
from india_terminal.market import IST                               # noqa: E402

from feature_switches import module_patch                          # noqa: E402
setUpModule, tearDownModule = module_patch()   # the features these tests cover are paused in config since 7 Dec 2026


MON = datetime(2026, 11, 23, 10, 30, tzinfo=IST)
FRI = datetime(2026, 11, 20, 10, 30, tzinfo=IST)
APPROVE = {"verdict": "APPROVE", "conviction": 8}


class Stop(BaseException):
    """Ends Bot.run_forever in a test (it deliberately survives every Exception)."""


class TelegramStartup(unittest.TestCase):
    def test_no_internet_at_start_does_not_kill_the_bot(self):
        with tempfile.TemporaryDirectory() as d:
            sent, polls, tries = [], [], []

            def api(method, **kw):
                if method == "sendMessage":
                    tries.append(1)
                    if len(tries) == 1:                                   # offline for the first attempt
                        raise tb.TelegramError("Telegram sendMessage unreachable (URLError)")
                    if len(tries) > 5:
                        raise Stop()                                      # never loop forever in a test
                    sent.append(kw["text"])
                    return {}
                return []
            bot = tb.Bot(api, -100, {1}, ledger=Ledger(Path(d) / "p.db"), state_path=Path(d) / "s.json",
                         sleep=lambda s: None, token_expiry=lambda: None)

            def poll():
                polls.append(1)
                if len(polls) >= 3:
                    raise Stop()
            with mock.patch.object(bot, "poll", poll), mock.patch.object(bot, "alerts", lambda: None), \
                    mock.patch.object(bot, "live_alerts", lambda: None), mock.patch.object(bot, "health", lambda: None), \
                    mock.patch.object(bot, "scheduled", lambda: None):
                with self.assertRaises(Stop):
                    bot.run_forever()
            self.assertEqual(sent, [bot.ONLINE])                       # greeted once, after the network came back


class Shutdown(unittest.TestCase):
    def test_stop_records_the_fleet_stop_and_leaves_positions(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(Path(d) / "p.db")
            led.control("start", MON)
            with mock.patch.object(main, "Ledger", lambda: led), \
                    mock.patch.object(main.service, "read", lambda name, default=None: {} if name == "datafeed.json" else default):
                main.shutdown()
                self.assertFalse(led.controls()["running"])
                main.shutdown()                                          # already stopped: nothing more recorded
            with led.tx() as db:
                self.assertEqual(db.execute("SELECT count(*) FROM events WHERE kind='STOP'").fetchone()[0], 1)

    def test_one_data_worker_only(self):
        with tempfile.TemporaryDirectory() as d:
            first = datafeed.single_instance(Path(d) / "datafeed.lock")
            self.assertIsNotNone(first)
            self.assertIsNone(datafeed.single_instance(Path(d) / "datafeed.lock"))
            first.close()
            again = datafeed.single_instance(Path(d) / "datafeed.lock")
            self.assertIsNotNone(again)
            again.close()


class OpenRisk(unittest.TestCase):
    def base(self, **kw):
        p = {"symbol": "X", "direction": "LONG", "product": "CNC", "entry": 100.0, "stop": 98.0, "initial_stop": 98.0,
             "target": 104.0, "qty": 100, "initial_qty": 100, "stressed_loss_inr": 250.0, "entry_fee": 12.0}
        p.update(kw)
        return p

    def test_risk_follows_the_current_stop_and_quantity(self):
        self.assertEqual(open_stressed_loss(self.base()), 250.0)                     # unchanged: as planned
        self.assertEqual(open_stressed_loss(self.base(qty=40)), 100.0)               # after a partial exit
        tighter = open_stressed_loss(self.base(stop=99.0))
        self.assertTrue(0 < tighter < 250.0, tighter)                                  # tightened by hand
        self.assertEqual(open_stressed_loss(self.base(stop=102.5)), 0.0)            # trailing above entry: none
        short = self.base(direction="SHORT", entry=100.0, stop=101.0, initial_stop=102.0, target=96.0, product="MIS")
        self.assertTrue(0 < open_stressed_loss(short) < 250.0)
        legacy = self.base()
        legacy.pop("stressed_loss_inr")
        self.assertGreater(open_stressed_loss(legacy), 0)                             # older records still priced


class CalendarGap(unittest.TestCase):
    def test_lock_without_next_years_calendar_says_so(self):
        st = {"sellable": 0, "locked": 10, "release_date": None, "reason": cnc.LOCK_REASON}
        self.assertIn("next year's NSE holidays", cnc.lock_text(st))


def book(bids, asks, at):
    return execution.book({"bids": bids, "asks": asks, "received_at": at.timestamp(), "lower": 50.0, "upper": 200.0},
                          received_at=at.timestamp())


class TrailCatchUp(unittest.TestCase):
    def test_late_bars_are_not_skipped(self):
        with tempfile.TemporaryDirectory() as d:
            led = Ledger(Path(d) / "p.db")
            led.control("start", FRI - timedelta(days=1))
            p = dict(symbol="BBB", direction="LONG", entry=100.0, stop=98.0, target=104.0, product="CNC",
                     expires=(FRI + timedelta(days=7)).isoformat(), tier="TREND", strategy="EMA 9/21", confidence=.7,
                     features={}, bar_time=1)
            m = dict(fresh=True, exclusions=[], halted=False, lower=50.0, upper=200.0, sector="Energy", max_correlation=None,
                     adv=5e9, multiplier=1.0, short_ok=True, leverage=1.0, book=book([(99.95, 5000)], [(100.0, 5000)], FRI))
            self.assertEqual(led.entry(p, APPROVE, m, FRI), "APPROVED")
            rev = MON.replace(hour=11, minute=0)
            led.observe("BBB", {"price": 103.6, "bid": 103.55, "ask": 103.6, "stamp": rev.timestamp(), "source": "t"}, rev,
                        lower=50.0, upper=200.0)
            self.assertTrue(led.auto_revise("BBB", 108.0, 102.5, rev, expected_version=0,
                                            detail={"policy": "bounded_trail", "trail_k": 2.5, "atr": 1.0})["ok"])
            led.observe("BBB", {"price": 105.9, "bid": 105.85, "ask": 105.9, "stamp": rev.timestamp() + 1500, "source": "t"},
                        rev + timedelta(seconds=1500), lower=50.0, upper=200.0)
            t0 = int(MON.replace(hour=11, minute=0).timestamp())
            bars = [{"t": t0, "o": 103.6, "h": 106.0, "l": 103.5, "c": 105.8},          # high 106.0 (published late)
                    {"t": t0 + 900, "o": 105.8, "h": 105.9, "l": 105.5, "c": 105.7}]
            now = [MON.replace(hour=11, minute=30, second=8)]
            broker = mock.Mock()
            broker.history.return_value = bars
            f = Fleet(led, broker, judge=lambda p: APPROVE, clock=lambda: now[0])
            asyncio.run(f.adaptive_targets(now[0]))
            pos = led.positions()[0]
            self.assertEqual(pos["stop"], 103.5)                                       # 106.0 - 2.5 x 1.0, not 105.9 - 2.5
            self.assertEqual(pos["trail"]["last_bar_end"], t0 + 1800)
            broker.history.reset_mock()
            asyncio.run(f.adaptive_targets(now[0]))                                    # nothing new: no request
            broker.history.assert_not_called()


if __name__ == "__main__":
    unittest.main()
