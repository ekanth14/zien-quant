"""Pre-market catch-up: when the evening backfill failed (e.g. the internet was down), the daily history is brought up
to the last close between 07:30 and 08:50 once FYERS is logged in, so the scanner is not left with stale data."""
import sys
import time
import unittest
from datetime import datetime, timedelta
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
from india_terminal import __main__ as M                                     # noqa: E402
from india_terminal import live_trading, universe                            # noqa: E402
from india_terminal.market import IST                                        # noqa: E402

MONDAY = datetime(2026, 11, 30, tzinfo=IST)


class MorningCatchUp(unittest.TestCase):
    def run_at(self, at, done, token_ok=True, behind=True):
        started = []
        exp = time.time() + (3600 if token_ok else -10)
        with mock.patch.object(live_trading, "token_expiry_from_env", lambda: exp), \
                mock.patch.object(M, "daily_history_behind", lambda now: behind):
            ran = M.morning_catch_up(at, done, start=lambda **kw: started.append(kw))
        return ran, started

    def test_runs_once_after_login_when_history_is_behind(self):
        done = {}
        self.assertEqual(self.run_at(MONDAY.replace(hour=7), done), (False, []))                   # too early
        self.assertEqual(self.run_at(MONDAY.replace(hour=8), done, token_ok=False), (False, []))   # not logged in yet
        self.assertEqual(self.run_at(MONDAY.replace(hour=8, minute=5), done), (True, [{"catch_up": True}]))
        self.assertEqual(self.run_at(MONDAY.replace(hour=8, minute=20), done), (False, []))        # once a day

    def test_nothing_when_current_or_not_a_session_day_or_too_late(self):
        self.assertEqual(self.run_at(MONDAY.replace(hour=8), {}, behind=False), (False, []))
        self.assertEqual(self.run_at(MONDAY.replace(hour=8) - timedelta(days=1), {}), (False, []))  # Sunday
        self.assertEqual(self.run_at(MONDAY.replace(hour=14, minute=30), {}), (False, []))

    def test_a_late_login_still_catches_up(self):
        self.assertEqual(self.run_at(MONDAY.replace(hour=9, minute=34), {}), (True, [{"catch_up": True}]))


class CatchUpBackfill(unittest.TestCase):
    def test_catch_up_only_tops_up_deep_histories(self):
        calls = []

        class P:
            name = "FYERS"

            def history(self, sym, tf, days, fresh=False):
                calls.append((sym, tf, days))
        last = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
        deep = [{"t": int((last - timedelta(days=4 + i)).timestamp())} for i in range(1200)][::-1]      # ends 23 Nov
        short = deep[-50:]
        bars = {"DEEP": deep, "SHORT": short}
        with mock.patch.object(universe, "members", lambda: ["DEEP", "SHORT"]), \
                mock.patch.object(universe, "sessions", lambda n, end=None: [last.date()]), \
                mock.patch.object(universe, "settings", lambda: {"intraday_top": 0}), \
                mock.patch("india_terminal.data.candles", lambda sym, iv: bars[sym] if iv == "1d" else []):
            state = universe.backfill(P(), progress=lambda d: None, catch_up=True)
        self.assertEqual([c for c in calls if not c[0].startswith("NSE:")], [("DEEP", 1440, 15)])
        self.assertEqual((state["done"], state["later"], state["catch_up"]), (2, 1, True))

    def test_history_back_to_may_2023_counts_as_complete(self):
        """FYERS keeps daily bars only from May 2023 (under 1,000 bars): such a stock needs one short request, not a
        full re-download; a stock with little history still gets its full download (in the evening run)."""
        calls = []

        class P:
            name = "FYERS"

            def history(self, sym, tf, days, fresh=False):
                calls.append((sym, tf, days))
        last = datetime(2026, 11, 27, 9, 15, tzinfo=IST)
        start = datetime(2023, 5, 8, 9, 15, tzinfo=IST)
        full = [{"t": int((start + timedelta(days=i)).timestamp())} for i in range(0, 1300, 1)][:850]
        full.append({"t": int(datetime(2026, 11, 23, 9, 15, tzinfo=IST).timestamp())})
        young = [{"t": int((last - timedelta(days=60 - i)).timestamp())} for i in range(50)]
        bars = {"FULL": full, "YOUNG": young}
        for catch_up, expect in ((True, [("FULL", 1440, 15)]), (False, [("FULL", 1440, 15), ("YOUNG", 1440, None)])):
            calls.clear()
            with mock.patch.object(universe, "members", lambda: ["FULL", "YOUNG"]), \
                    mock.patch.object(universe, "sessions", lambda n, end=None: [last.date()]), \
                    mock.patch.object(universe, "settings", lambda: {"intraday_top": 0}), \
                    mock.patch("india_terminal.data.candles", lambda sym, iv: bars[sym] if iv == "1d" else []):
                universe.backfill(P(), progress=lambda d: None, catch_up=catch_up)
            got = [(s, tf, d if s == "FULL" else None) for s, tf, d in calls if not s.startswith("NSE:")]
            self.assertEqual(got, expect)


if __name__ == "__main__":
    unittest.main()
