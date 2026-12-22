"""Peak watch (owner, 8 Dec 2026): a notify-only call on the radar card once a spike's top has most likely been made.
Synthetic minute bars and a temporary snapshot database; no network. Nothing here may be read by a trading module."""
import re
import sqlite3
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import bigplayer as bp                              # noqa: E402
from india_terminal import peakwatch as pw                              # noqa: E402
from india_terminal.market import IST                                   # noqa: E402

DAY = datetime(2026, 12, 8, tzinfo=IST)


def t(hh, mm):
    return int(DAY.replace(hour=hh, minute=mm).timestamp())


def path(points, start=(9, 15), vol=1000.0, vols=None):
    """Minute bars through the given closes; each bar spans its open (the previous close) and its close."""
    out, prev = [], points[0]
    for k, c in enumerate(points):
        hh, mm = divmod(start[0] * 60 + start[1] + k, 60)
        v = (vols or {}).get(k, vol)
        out.append((t(hh, mm), prev, max(prev, c), min(prev, c), c, v))
        prev = c
    return out


def spike(after):
    """Flat at 100 until 09:40, a 6 % run to 106 on heavy volume by 09:52, then `after` (closes)."""
    flat = [100.0] * 25
    run = [100 + 0.5 * k for k in range(1, 13)]
    vols = {25 + k: 8000.0 for k in range(12)}
    return path(flat + run + after, vols=vols)


class Episodes(unittest.TestCase):
    def test_a_spike_that_fails_gets_a_peak_call_after_a_third_is_given_back(self):
        bars = spike([105.6, 105.0, 104.4, 103.8, 103.5, 103.0, 102.5, 102.0, 101.5])
        eps = pw.episodes(bars)
        self.assertEqual(len(eps), 1)
        e = eps[0]
        self.assertEqual((e["base"], e["top"]), (100.0, 106.0))
        call = e["calls"][0]
        self.assertGreaterEqual(call["giveback"], 0.33)
        self.assertGreaterEqual(call["minutes_since_top"], 3)
        self.assertLessEqual(call["vol_fade"], 0.6)                   # the heavy buying has dried up
        self.assertEqual(call["outcome"], "held")                      # it fell halfway (103) before a new high

    def test_a_new_high_cancels_the_call_and_the_watch_starts_again(self):
        bars = spike([105.5, 104.5, 103.9, 103.8, 103.7, 103.6, 105.0, 106.5, 107.0, 107.2])
        e = pw.episodes(bars)[0]
        self.assertEqual(e["calls"][0]["outcome"], "new high")
        self.assertEqual(e["state"], "rising")
        self.assertEqual(e["top"], 107.2)

    def test_no_call_while_it_is_still_rising_or_only_pausing(self):
        e = pw.episodes(spike([105.8, 105.6, 105.9, 106.0, 106.3]))[0]
        self.assertEqual(e["calls"], [])
        self.assertEqual(e["state"], "rising")

    def test_a_slow_drift_is_not_a_spike(self):
        self.assertEqual(pw.episodes(path([100 + 0.02 * k for k in range(120)])), [])

    def test_no_call_without_the_volume_drying_up(self):
        flat, run = [100.0] * 25, [100 + 0.5 * k for k in range(1, 13)]
        after = [105.6, 105.0, 104.4, 103.8, 103.5, 103.0]
        bars = path(flat + run + after, vol=8000.0)                    # the selling is as heavy as the buying was
        self.assertEqual(pw.episodes(bars)[0]["calls"], [])
        self.assertTrue(pw.episodes(bars, {"vol_fade": None})[0]["calls"])

    def test_card_view_reports_the_call_and_the_halfway_level(self):
        v = pw.card_view(pw.episodes(spike([105.6, 105.0, 104.4, 103.8, 103.5])))
        self.assertEqual(v["state"], "peak likely")
        self.assertEqual(v["call"]["halfway"], 103.0)
        self.assertIsNone(v["call"]["outcome"])
        self.assertAlmostEqual(v["rise_pct"], 6.0)
        self.assertIsNone(pw.card_view([]))


class Confirmed(unittest.TestCase):
    """PEAK CONFIRMED (owner, 8 Dec): below the day's VWAP, after a failed bounce,
    before 12:30. The study: 79 % right over 670 calls, against 58 % for the early call."""
    # pullback to 102 (a new low, no bounce yet), bounce to 103.4 (23 % of the 6-rupee rise), then 102.4: below the
    # day's VWAP (~102.6) and under the bounce: the bounce has failed
    AFTER = [105.0, 104.0, 103.0, 102.0, 102.8, 103.4, 102.4]

    def test_a_failed_bounce_below_vwap_confirms_the_peak(self):
        bars = spike(self.AFTER)
        v = pw.watch(bars)
        self.assertEqual(v["state"], "peak confirmed")
        self.assertEqual(v["confirmed"]["at"], bars[-1][0])
        self.assertIsNone(v["confirmed"]["outcome"])
        self.assertEqual(v["call"]["outcome"], "held")              # the early call came first and already fell halfway
        self.assertLess(v["call"]["at"], v["confirmed"]["at"])
        self.assertEqual(v["confirmed_today"], 1)
        self.assertEqual(v["confirmed"]["history"]["held_share"], pw.STATS["confirmed"]["groups"]["fast/morning"]["held_share"])

    def test_no_confirmation_without_a_failed_bounce(self):
        v = pw.watch(spike([105.6, 105.0, 104.4, 103.8, 103.5, 103.0, 102.5, 102.0, 101.5]))   # a straight slide
        self.assertNotIn("confirmed", v)
        self.assertEqual(v["confirmed_today"], 0)

    def test_no_confirmation_after_1230(self):
        bars = spike(self.AFTER)
        late = [(b[0] + 3 * 3600, *b[1:]) for b in bars]                # the same shape three hours later
        self.assertNotIn("confirmed", pw.watch(late))

    def test_a_new_high_cancels_the_confirmed_call_too(self):
        v = pw.watch(spike(self.AFTER + [104.0, 105.5, 106.4]))
        self.assertEqual(v["state"], "rising")
        self.assertEqual(v["confirmed"]["outcome"], "new high")

    def test_the_study_figures_for_the_confirmed_call_ship_with_the_code(self):
        c = pw.STATS["confirmed"]
        self.assertGreaterEqual(c["calls"], 500)
        self.assertGreater(c["held_share"], pw.STATS["held_share"])
        self.assertGreater(c["second_half"]["held_share"], 0.7)


class Paused(unittest.TestCase):
    """Owner, 9 Dec 2026 (DMART, SAMMAANCAP): stop watching a share that has fallen after its
    peak. No new high and no new call for QUIET_MINUTES: the card pauses; a new high or a new call reopens it."""
    QUIET = [105.0 + 0.2 * (-1) ** k for k in range(70)]          # off the 106 top, a fifth of the rise given back

    def test_an_hour_with_no_new_high_and_no_call_pauses_the_card(self):
        v = pw.watch(spike(self.QUIET))
        self.assertEqual(v["state"], "paused")
        self.assertEqual(v["paused"]["was"], "rising")
        self.assertEqual(v["paused"]["at"], v["top_t"] + 60 * pw.QUIET_MINUTES)
        self.assertGreaterEqual(v["paused"]["quiet_minutes"], pw.QUIET_MINUTES)
        self.assertNotIn("call", v)

    def test_not_paused_before_the_hour_is_up(self):
        self.assertEqual(pw.watch(spike(self.QUIET[:50]))["state"], "rising")

    def test_an_open_call_with_nothing_new_for_an_hour_pauses_too(self):
        # the early call at 103.8 (a third given back), then the price sits above halfway (103) for over an hour
        v = pw.watch(spike([105.6, 105.0, 104.4, 103.8, 103.5] + [103.7 + 0.1 * (-1) ** k for k in range(65)]))
        self.assertEqual(v["state"], "paused")
        self.assertEqual(v["paused"]["was"], "peak likely")
        self.assertIsNone(v["call"]["outcome"])
        self.assertEqual(v["paused"]["at"], v["call"]["at"] + 60 * pw.QUIET_MINUTES)

    def test_a_new_high_after_the_pause_reopens_the_card(self):
        v = pw.watch(spike(self.QUIET + [105.6, 106.4]))
        self.assertEqual(v["state"], "rising")
        self.assertNotIn("paused", v)
        self.assertEqual(v["top"], 106.4)

    def test_a_fresh_call_keeps_the_card_open_long_after_the_top(self):
        late = self.QUIET[:55] + [104.2, 103.9, 103.8] + [103.9] * 12     # called ~57 min after the top
        v = pw.watch(spike(late))
        self.assertEqual(v["state"], "peak likely")
        self.assertNotIn("paused", v)
        self.assertGreaterEqual(v["minutes_since_top"], pw.QUIET_MINUTES)

    def test_a_spike_back_at_its_base_is_over_not_paused(self):
        v = pw.watch(spike(self.QUIET + [103.0, 101.0, 99.9]))
        self.assertEqual(v["state"], "back at base")


class Snapshots(unittest.TestCase):
    def test_minute_bars_from_30_second_snapshots(self):
        ticks = [(t(10, 0) + 2, 100.0, 1000, 101.0, 99.0), (t(10, 0) + 32, 100.5, 1600, 101.0, 99.0),
                 (t(10, 1) + 2, 101.8, 2600, 102.0, 99.0), (t(10, 1) + 32, 101.2, 3000, 102.0, 99.0)]
        bars = pw.minute_bars(ticks)
        self.assertEqual(bars[0], (t(10, 0), 100.0, 100.5, 100.0, 100.5, 600.0))
        self.assertEqual(bars[1][2], 102.0)                            # the day's high moved inside the minute
        self.assertEqual(bars[1][5], 1400.0)

    def test_the_radar_card_carries_the_peak_watch_from_the_snapshot_store(self):
        with tempfile.TemporaryDirectory() as d:
            rt = Path(d)
            db = sqlite3.connect(bp.live_path(rt))
            db.execute("CREATE TABLE IF NOT EXISTS ticks(symbol TEXT, t INTEGER, ltp REAL, vol REAL, day_open REAL, "
                       "day_high REAL, day_low REAL, b5 REAL, a5 REAL, PRIMARY KEY(symbol, t))")
            cum, hi = 0.0, 0.0
            for b in spike([105.6, 105.0, 104.4, 103.8, 103.5, 103.0]):
                for half in (2, 32):
                    cum += b[5] / 2
                    hi = max(hi, b[4])
                    db.execute("INSERT INTO ticks VALUES(?,?,?,?,?,?,?,?,?)", ("AAA", b[0] + half, b[4], cum, 100.0, hi, 99.0, 100.0, 300.0))
            db.commit()
            db.close()
            v = bp.peak_view("AAA", "2026-12-08", rt)
        self.assertEqual(v["state"], "peak likely")
        self.assertLess(v["lean"], 0)                                  # more offered than bid in the book
        self.assertIsNone(bp.peak_view("BBB", "2026-12-08", Path(d)))


class Calibration(unittest.TestCase):
    def test_the_study_figures_ship_with_the_code_and_grade_each_call(self):
        self.assertGreaterEqual(pw.STATS["calls"], 1000)
        self.assertTrue(0.3 < pw.STATS["held_share"] < 0.9)
        v = pw.card_view(pw.episodes(spike([105.6, 105.0, 104.4, 103.8, 103.5])))
        self.assertEqual(v["group"], "fast/morning")                  # base 09:39, top 09:52
        self.assertIn(v["history"]["confidence"], ("HIGH", "MEDIUM", "LOW"))
        self.assertEqual(v["dip"]["history"], v["history"]["dip"])
        self.assertTrue(v["dip"]["in_zone"])


class NotTraded(unittest.TestCase):
    def test_no_trading_module_reads_the_peak_watch(self):
        pkg = Path(__file__).resolve().parent.parent / "india_terminal"
        for name in ("fleet.py", "ledger.py", "execution.py", "brackets.py", "paperbots.py", "decision.py",
                     "live_trading.py", "short_rules.py", "cnc.py", "cnc_target.py", "models.py", "scanner.py",
                     "long_rules.py", "startup.py"):
            self.assertFalse(re.search(r"\bpeakwatch\b", (pkg / name).read_text()), name)

    def test_snapshots_are_kept_long_enough_to_study(self):
        self.assertGreaterEqual(bp.LIVE_KEEP_DAYS, 30)


if __name__ == "__main__":
    unittest.main()
