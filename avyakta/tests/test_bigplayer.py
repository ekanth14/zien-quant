"""Big-player radar (owner, 7 Dec 2026): unusual pressure alerts on 15-minute bars, the short-reversal watch, NSE's
named bulk/block deals, and the guarantee that paper trading never reads any of it. Synthetic data, no network."""
import json
import math
import re
import sqlite3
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
from india_terminal import bigplayer as bp                          # noqa: E402
from india_terminal.market import IST                               # noqa: E402

DAY0 = datetime(2026, 10, 1, 9, 15, tzinfo=IST)


def wiggle(i):
    """Deterministic small moves (bp) so every stock has an ordinary spread of returns."""
    return 12 * math.sin(i * 1.7) + 7 * math.cos(i * 0.9)


def archive(sessions=20, stocks=40, shock=None, market_move=0.0, after=None):
    """{symbol: bars}: `stocks` stocks x `sessions` days x 25 bars. shock = (stock, day, bar) gets +150 bp vs the
    market and 10x volume; `after` (list of (o, h, l, c) multipliers on the shock close) follows it."""
    out = {}
    for k in range(stocks):
        sym, rows, price = f"S{k:02d}", [], 100.0 + k
        for d in range(sessions):
            start = DAY0 + timedelta(days=d)
            for b in range(25):
                ts = int((start + timedelta(minutes=15 * b)).timestamp())
                r = (wiggle(k * 1000 + d * 25 + b) + market_move) / 1e4
                vol = 10_000.0
                o = price
                if shock and (sym, d, b) == shock:
                    r, vol = 0.015 + market_move / 1e4, 100_000.0
                c = o * math.exp(r)
                if after and shock and sym == shock[0] and d == shock[1] and shock[2] < b <= shock[2] + len(after):
                    mo, mh, ml, mc = after[b - shock[2] - 1]
                    o, c = rows[-1][4] * mo, rows[-1][4] * mc
                    rows.append((ts, o, max(o, c) * mh, min(o, c) * ml, c, vol))
                else:
                    rows.append((ts, o, max(o, c) * 1.0005, min(o, c) * 0.9995, c, vol))
                price = c
        out[sym] = rows
    return out


class Detector(unittest.TestCase):
    def test_a_stock_jumping_on_heavy_volume_is_a_big_alert(self):
        found = bp.scan(archive(shock=("S05", 18, 10)))["shocks"]
        mine = [s for s in found if s["symbol"] == "S05" and s["residual_bps"] > 100]
        self.assertTrue(mine)
        s = mine[0]
        self.assertEqual((s["sign"], s["strength"]), (1, "big"))
        self.assertGreaterEqual(s["rvol"], 6)
        self.assertGreaterEqual(s["prior_sessions"], bp.MIN_SESSIONS)

    def test_the_whole_market_rising_is_not_a_big_player(self):
        bars = archive(shock=None, market_move=40.0)
        self.assertFalse([s for s in bp.scan(bars)["shocks"] if s["strength"] == "big"])

    def test_no_alert_without_fifteen_earlier_sessions(self):
        self.assertFalse([s for s in bp.scan(archive(sessions=12, shock=("S05", 11, 10)))["shocks"] if s["symbol"] == "S05"])

    def test_reversal_watch_confirms_a_fade_and_ends_through_the_anchor(self):
        # next bars: a lower high, then a close giving back half the rise (still above the pre-shock price)
        fade = [(0.999, 1.0005, 0.999, 0.996), (0.997, 1.0005, 0.999, 0.9935)]
        s = next(x for x in bp.scan(archive(shock=("S05", 18, 10), after=fade))["shocks"] if x["symbol"] == "S05" and x["sign"] > 0)
        self.assertEqual(s["watch"]["state"], "confirmed")
        self.assertEqual(s["watch"]["confirmation"], "price only (no order-book data)")
        crash = [(0.98, 1.0, 0.98, 0.97)]
        s = next(x for x in bp.scan(archive(shock=("S05", 18, 10), after=crash))["shocks"] if x["symbol"] == "S05" and x["sign"] > 0)
        self.assertEqual(s["watch"]["state"], "ran through the pre-shock price")

    def test_history_check_uses_only_earlier_days(self):
        found = bp.scan(archive(shock=("S05", 18, 10)))["shocks"]
        day = next(s["day"] for s in found if s["symbol"] == "S05" and s["residual_bps"] > 100)
        self.assertEqual(bp.history_check(found, day, "big")["up_shocks"], 0)
        later = (datetime.fromisoformat(day) + timedelta(days=1)).date().isoformat()
        self.assertEqual(bp.history_check(found, later, "big")["up_shocks"], 1)


class OrderFlow(unittest.TestCase):
    def test_ofi_counts_bid_growth_as_buying_and_ask_growth_as_selling(self):
        a = {"bid": 100.0, "ask": 100.1, "bq": 500, "aq": 500}
        self.assertEqual(bp.ofi_step(a, {**a, "bq": 900}), 400)            # bids added at the same price
        self.assertEqual(bp.ofi_step(a, {**a, "aq": 900}), -400)           # offers added
        self.assertGreater(bp.ofi_step(a, {"bid": 100.1, "ask": 100.2, "bq": 300, "aq": 500}), 0)   # price lifted

    def test_a_thin_or_wide_minute_is_not_used(self):
        rows = [{"bid": 100.0, "ask": 100.1, "bq": 1000, "aq": 1000}] * 5
        self.assertIsNotNone(bp.minute_ofi(rows))
        self.assertIsNone(bp.minute_ofi(rows[:3]))                          # too few samples
        self.assertIsNone(bp.minute_ofi([{**r, "ask": 101.0} for r in rows]))   # 99 bp spread
        self.assertIsNone(bp.minute_ofi([{**r, "bq": 10, "aq": 10} for r in rows]))  # Rs 1,000 at the best price


NSE_CSV = """Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,Trade Price / Wght. Avg. Price,Remarks
07-DEC-2026,APEX,Apex Frozen Foods Limited,ALGOCORE TRADING LLP,BUY,174460,336.62,-
07-DEC-2026,APEX,Apex Frozen Foods Limited,ALGOCORE TRADING LLP,SELL,"174,460",337.10,-
07-DEC-2026,ABC,Abc Ltd,SOME FUND,BUY,1000000,50.00,-
"""


class Deals(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.db = Path(self.dir.name) / "nse.db"

    def tearDown(self):
        self.dir.cleanup()

    def test_nse_files_are_read_with_names_and_both_sides_marked(self):
        rows = bp.parse_deals(NSE_CSV, "BULK")
        self.assertEqual(len(rows), 3)
        self.assertEqual(rows[1]["qty"], 174460)
        self.assertEqual(bp.parse_deals("Date,Symbol,Security Name,Client Name,Buy/Sell,Quantity Traded,"
                                        "Trade Price / Wght. Avg. Price\nNO RECORDS,,,,,,\n", "BLOCK"), [])
        self.assertEqual(bp.store_deals(rows, 1.0, self.db), 3)
        d = bp.deals(path=self.db)
        self.assertEqual(d["day"], "2026-12-07")
        self.assertEqual(d["rows"][0]["symbol"], "APEX")                    # biggest value first
        self.assertTrue(all(r["both_sides"] for r in d["rows"] if r["symbol"] == "APEX"))
        self.assertFalse(next(r for r in d["rows"] if r["symbol"] == "ABC")["both_sides"])

    def test_a_changed_report_is_kept_as_a_revision(self):
        rows = bp.parse_deals(NSE_CSV, "BULK")
        bp.store_deals(rows, 1.0, self.db)
        self.assertEqual(bp.store_deals([{**rows[2], "qty": 1_100_000}], 2.0, self.db), 0)
        r = next(x for x in bp.deals(path=self.db)["rows"] if x["symbol"] == "ABC")
        self.assertEqual((r["qty"], r["revised"]), (1_100_000, 1))

    def test_collection_is_paced_and_survives_nse_being_down(self):
        bp._DEALS["at"] = 0.0
        boom = mock.Mock(side_effect=OSError("down"))
        with mock.patch.object(bp, "store_deals"):
            out = bp.collect_deals(datetime(2026, 12, 7, 18, 0, tzinfo=IST), opener=boom)
        self.assertIn("could not fetch", out["error"])
        self.assertTrue(bp.collect_deals(datetime(2026, 12, 7, 18, 5, tzinfo=IST), opener=boom)["skipped"])


class Radar(unittest.TestCase):
    def test_end_to_end_records_first_seen_and_links_deals(self):
        with tempfile.TemporaryDirectory() as d:
            rt = Path(d)
            bars = archive(shock=("S05", 18, 10), sessions=19)
            with sqlite3.connect(rt / "candles.db") as db:
                db.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, "
                           "c REAL, v REAL, source TEXT, PRIMARY KEY(symbol, timeframe, ts))")
                for sym, rows in bars.items():
                    db.executemany("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?,?)", [(sym, 15, *r, "TEST") for r in rows])
            day = bp.ist_day(bars["S05"][-1][0])
            bp.store_deals([{"day": day, "symbol": "S05", "kind": "BULK", "client": "A FUND", "side": "BUY",
                             "qty": 10, "price": 1.0, "name": "", "remarks": ""}], 1.0, rt / "nse.db")
            bp._CACHE.update(key=None, value=None)
            with mock.patch.object(bp, "load_bars", lambda runtime=None: bars), mock.patch.object(bp, "archive_stamp", lambda runtime=None: (1, 1)):
                doc = bp.radar(runtime=rt, path=rt / "nse.db")
                again = bp.radar(runtime=rt, path=rt / "nse.db")
        alert = next(a for a in doc["alerts"] if a["symbol"] == "S05")
        self.assertEqual(alert["strength"], "big")
        self.assertIn("participant unknown", alert["label"])
        self.assertFalse(alert["flow_confirmed"])                         # no order-book samples
        self.assertEqual(alert["first_seen"], next(a for a in again["alerts"] if a["symbol"] == "S05")["first_seen"])
        self.assertEqual(doc["deals"]["rows"][0]["earlier_alert"]["direction"], "UP")
        self.assertTrue(doc["not_traded"])


LIVE_DAY = datetime(2026, 12, 8, tzinfo=IST)


def at(hh, mm, ss=2):
    return LIVE_DAY.replace(hour=hh, minute=mm, second=ss).timestamp()


def obs(ltp, vol, day=(100.0, 101.0, 99.0), bids=1000, asks=1000):
    return {"ltp": ltp, "cumulative_volume": vol, "bids": [(ltp - 0.05, bids)], "asks": [(ltp + 0.05, asks)],
            "provider_meta": {"day_open": day[0], "day_high": day[1], "day_low": day[2]}}


class LiveBars(unittest.TestCase):
    """Today's 15-minute bars from the radar feed's twice-a-minute Upstox snapshots."""

    def setUp(self):
        self.dir = tempfile.TemporaryDirectory()
        self.rt = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def snap(self, t, **stocks):
        bp.record_snapshot({f"NSE:{k}-EQ": v for k, v in stocks.items()}, t, self.rt)

    def test_bars_open_close_volume_and_the_days_extremes(self):
        self.snap(at(9, 15), AAA=obs(100.5, 50_000, (100.0, 100.8, 99.9)))
        self.snap(at(9, 22, 32), AAA=obs(101.0, 80_000, (100.0, 101.2, 99.9)))
        self.snap(at(9, 30), AAA=obs(100.9, 90_000, (100.0, 101.2, 99.9)))
        self.snap(at(9, 37, 32), AAA=obs(101.4, 95_000, (100.0, 102.0, 99.9)))     # a new day high printed
        self.snap(at(9, 45), AAA=obs(101.1, 120_000, (100.0, 102.0, 99.9)))
        bars = bp.live_bars(self.rt, now=at(9, 50))["AAA"]
        first, second = bars
        self.assertEqual(first, (int(at(9, 15, 0)), 100.0, 101.2, 99.9, 100.9, 90_000.0))   # official open, all volume
        self.assertEqual(second[1:], (100.9, 102.0, 100.9, 101.1, 30_000.0))           # high widened to the day high
        self.assertEqual(len(bp.live_bars(self.rt, now=at(9, 44))["AAA"]), 1)          # 09:30 bar not closed yet

    def test_a_missing_edge_snapshot_skips_the_bar(self):
        self.snap(at(9, 30), AAA=obs(100.0, 1000))
        self.snap(at(9, 46, 32), AAA=obs(100.0, 2000))                                  # 09:45:02 never arrived
        self.assertEqual(bp.live_bars(self.rt, now=at(10, 0)), {})

    def test_archive_bars_win_and_unknown_stocks_are_ignored(self):
        with sqlite3.connect(self.rt / "candles.db") as db:
            db.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, "
                       "c REAL, v REAL, source TEXT, PRIMARY KEY(symbol, timeframe, ts))")
            db.execute("INSERT INTO candles VALUES('AAA',15,?,1,1,1,1,5,'UPSTOX')", (int(at(9, 15, 0)),))
        for t, p, v in ((at(9, 15), 100.0, 10.0), (at(9, 30), 101.0, 20.0), (at(9, 45), 102.0, 30.0)):
            self.snap(t, AAA=obs(p, v), ZZZ=obs(p, v))
        with mock.patch.object(bp.time, "time", return_value=at(9, 50)):
            bars = bp.load_bars(self.rt)
            self.assertEqual(bp.archive_stamp(self.rt)[2], int(at(9, 45) // 900))
        self.assertEqual([b[0] for b in bars["AAA"]], [int(at(9, 15, 0)), int(at(9, 30, 0))])
        self.assertEqual(bars["AAA"][0][1:], (1, 1, 1, 1, 5))                            # the exchange's bar kept
        self.assertNotIn("ZZZ", bars)

    def test_book_lean_needs_enough_snapshots(self):
        for k in range(12):
            self.snap(at(10, 0) + 30 * k, AAA=obs(100.0, 1000 + k, bids=3000, asks=1000))
        self.assertEqual(bp.live_lean("AAA", int(at(10, 0, 0)), self.rt)["lean"], 0.5)
        self.assertIsNone(bp.live_lean("AAA", int(at(10, 15, 0)), self.rt)["lean"])


class Feed(unittest.TestCase):
    def test_snapshots_at_02_and_32_and_the_bar_closing_one(self):
        from india_terminal import radarfeed
        self.assertEqual(radarfeed.next_sample(at(9, 15, 0)), at(9, 15, 2))
        self.assertEqual(radarfeed.next_sample(at(9, 15, 2)), at(9, 15, 32))
        self.assertTrue(radarfeed.closes_bar(at(9, 30, 2)))
        self.assertTrue(radarfeed.closes_bar(at(15, 30, 2)))
        self.assertFalse(radarfeed.closes_bar(at(9, 15, 2)))                              # opens the first bar
        self.assertFalse(radarfeed.closes_bar(at(9, 30, 32)))

    def test_a_step_records_then_scans_and_survives_upstox_errors(self):
        from india_terminal import radarfeed
        with tempfile.TemporaryDirectory() as d:
            rt = Path(d)
            prov = mock.Mock()
            prov.snapshot.return_value = {"NSE:AAA-EQ": obs(100.0, 10.0)}
            with mock.patch.object(bp, "radar", return_value={"alerts": [{"strength": "big"}]}) as scan:
                st = radarfeed.step(prov, ["AAA"], at(9, 30, 2), {}, rt)
                self.assertEqual((st["last_count"], st["big"], scan.call_count), (1, 1, 1))
                radarfeed.step(prov, ["AAA"], at(9, 30, 32), st, rt)
                self.assertEqual(scan.call_count, 1)                                     # mid-bar: no scan
                prov.snapshot.side_effect = OSError("down")
                st = radarfeed.step(prov, ["AAA"], at(9, 31, 2), st, rt)
            self.assertEqual(st["error"], "OSError")
            self.assertEqual(prov.snapshot.call_args.kwargs["priority"], "scanner")

    def test_a_full_upstox_allowance_skips_the_snapshot_instead_of_waiting(self):
        # 16 Dec 2026: a full hourly allowance held snapshots back about 16 minutes and the late prices were stored
        # under the earlier time. A slot further than SNAPSHOT_WAIT away now skips the snapshot (nothing reserved).
        from india_terminal import fyers_limits, quota, radarfeed
        seen = []

        def busy(tickers, priority=None):
            seen.append(fyers_limits.MAX_WAIT.get())
            raise quota.QuotaBusy("UPSTOX quote: hour window full for 952 s", retry_at=at(9, 46, 0))
        with tempfile.TemporaryDirectory() as d:
            rt = Path(d)
            prov = mock.Mock()
            prov.snapshot.side_effect = busy
            with mock.patch.object(bp, "radar") as scan:
                st = radarfeed.step(prov, ["AAA"], at(9, 30, 2), {}, rt)
            self.assertEqual(seen, [radarfeed.SNAPSHOT_WAIT])
            self.assertIn("snapshot skipped", st["error"])
            self.assertEqual((st["skipped"], st.get("samples"), scan.call_count), (1, None, 0))
            self.assertIsNone(fyers_limits.MAX_WAIT.get())                  # the limit stays with the snapshot
            self.assertEqual(bp.live_bars(rt, now=at(9, 31, 0)), {})       # nothing stored


class NotTraded(unittest.TestCase):
    def test_no_trading_module_imports_the_radar(self):
        pkg = Path(__file__).resolve().parent.parent / "india_terminal"
        for name in ("fleet.py", "ledger.py", "execution.py", "brackets.py", "paperbots.py", "decision.py",
                     "live_trading.py", "short_rules.py", "cnc.py", "cnc_target.py", "models.py", "scanner.py"):
            text = (pkg / name).read_text()
            self.assertFalse(re.search(r"\b(bigplayer|radarfeed|radar_live)\b", text), name)

    def test_the_live_feed_never_writes_the_candle_archive(self):
        pkg = Path(__file__).resolve().parent.parent / "india_terminal"
        for name in ("radarfeed.py", "bigplayer.py"):
            text = (pkg / name).read_text()
            self.assertNotIn("archive_closed_candles", text)
            self.assertNotRegex(text, r"INSERT[^\n]*candles\b")


if __name__ == "__main__":
    unittest.main()
