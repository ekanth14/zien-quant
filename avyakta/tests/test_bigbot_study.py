"""Scoring past alerts (bigbot_research.py): separate samples, no use of later data, honest gaps, 15-minute bars that touch
both levels, and the replay through the real engine. Every test builds its own small databases."""
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing
from datetime import datetime
from decimal import Decimal as D
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import bigbot_ideas as I         # noqa: E402
from india_terminal import bigbot_research as S      # noqa: E402
from india_terminal import bigbot_rules as R         # noqa: E402
from india_terminal import bigbot_tap as tap         # noqa: E402
from india_terminal.market import IST                # noqa: E402

A, B_ = R.STRATEGIES["follow_a"], R.STRATEGIES["follow_b"]
FRESH, FADE = R.STRATEGIES["fresh_run"], R.STRATEGIES["fade_stretch"]


def ts(day, h, m, s=0):
    return datetime.fromisoformat(f"{day}T{h:02d}:{m:02d}:{s:02d}").replace(tzinfo=IST).timestamp()


def case(day="2026-12-18", h=10, m=30, prices=None, direction="UP", proven=False, seen=5, nth=1, clues=None, symbol="AAA"):
    """An alert whose bar closed at h:m, with one price every 30 s from :02 after it (prices: a function of the snapshot number)."""
    end = ts(day, h, m)
    path = [(end + 2 + 30 * i, D(str(prices(i) if prices else 100))) for i in range(600) if end + 2 + 30 * i <= ts(day, 15, 30, 2) and (prices is None or prices(i) is not None)]
    return S.Case(event_id=f"{symbol}:{int(end - 900)}", symbol=symbol, day=day, direction=direction, first_seen=end + seen, bar_end=end, clues=clues or {}, proven=proven, nth=nth, path=path,
                  slot=h * 60 + m, inputs={"residual_bps": 150.0, "z": 9.0, "rvol": 7.0})


def item(day="2026-10-05", direction="UP", bars=(), clues=None, start=(10, 15), symbol="AAA", nth=1, how=None):
    """An alert with its later 15-minute candles (open, high, low, close); the rest of the day repeats the last close."""
    first = int(ts(day, *start)) + 900
    out = [(first + 900 * i, *b, 1000) for i, b in enumerate(bars)]
    while out and out[-1][0] + 900 < ts(day, 15, 0):
        last = out[-1][4]
        out.append((out[-1][0] + 900, last, last, last, last, 1000))
    return {"symbol": symbol, "day": day, "direction": direction, "bar_start": first - 900, "nth": nth, "after": out, "bars": out, "how": how or {},
            "clues": {"open": 98.0, "close": 100.0, "high": 100.5, "low": 97.5, "vwap": 99.5, "atr": .02, "rvol": 7.0, "z": 9.0, **(clues or {})}}


class OneAlert(unittest.TestCase):
    def test_the_reference_is_the_first_price_after_it_was_seen(self):
        c = case(prices=lambda i: 100 + i)
        self.assertEqual(c.path[S.reference(c.path, c.first_seen)][1], 101)          # :02 is before 10:30:05, so :32
        self.assertEqual(S.reference([(10.0, D(1)), (55.0, D(1))], 10.0), 1)          # strictly later, 45 s still counts
        self.assertIsNone(S.reference([(10.0, D(1)), (55.1, D(1))], 10.0))
        self.assertIsNone(S.reference([], 10.0))

    def test_only_a_complete_hour_is_scored(self):
        self.assertEqual(S.outcome(case(prices=lambda i: 100 if i < 40 else 101.5), A)[0].exit, "target")
        self.assertEqual(S.outcome(case(), A)[0].exit, "time")
        self.assertEqual(S.outcome(case(prices=lambda i: None if 20 <= i < 24 else 100), A), (None, "prices missing in the hold"))
        self.assertEqual(S.outcome(case(prices=lambda i: None if i < 3 else 100), A), (None, "no price within 45 s"))
        self.assertEqual(S.outcome(case(h=14, m=45), A), (None, "less than an hour before the close"))

    def test_a_later_entry_starts_from_the_later_price(self):
        rising = case(prices=lambda i: 100 if i < 2 else 100.8 if i < 5 else 101.0)
        self.assertEqual(S.outcome(rising, A)[0].exit, "target")
        self.assertEqual(S.outcome(rising, A, 1)[0].exit, "time")                    # in at 100.8: +1 % is never reached

    def test_the_research_rules_need_their_clues(self):
        near = {"open": 98.0, "close": 100.0, "vwap": 99.5, "atr": .03}
        self.assertEqual(S.outcome(case(clues=near), FRESH)[0].exit, "time")
        self.assertEqual(S.outcome(case(clues={**near, "vwap": 95.0}), FRESH), (None, "clue not met"))
        self.assertEqual(S.outcome(case(clues={**near, "vwap": None}), FRESH), (None, "clue unknown"))
        self.assertEqual(S.outcome(case(clues={**near, "atr": None}), FRESH), (None, "daily range unknown"))
        self.assertEqual(S.outcome(case(clues=near, h=14, m=15), FRESH), (None, "less than an hour before the square-off"))
        self.assertEqual(S.outcome(case(clues=near, direction="DOWN"), FADE), (None, "not its side"))


    def test_half_the_prices_can_hide_a_touch(self):
        """A stop that only one of the even snapshots shows is missed when every other price is left out; the last one never is."""
        dip = case(prices=lambda i: 99.6 if i == 4 else 100)                          # entry at snapshot 1, so 4 is the third after it
        self.assertEqual((S.outcome(dip, A)[0].exit, S.outcome(dip, A, 0, 2)[0].exit), ("stop", "time"))
        dip = case(prices=lambda i: 99.6 if i == 5 else 100)
        self.assertEqual(S.outcome(dip, A, 0, 2)[0].exit, "stop")
        late = case(prices=lambda i: 99.6 if i == 121 else 100)                       # the price at exactly 60 minutes
        self.assertEqual((S.outcome(late, A)[0].exit, S.outcome(late, A, 0, 2)[0].exit), ("stop", "stop"))
        self.assertEqual(S.outcome(case(prices=lambda i: 100 if i % 2 else None), A, 0, 2), (None, "prices missing in the hold"))

    def test_one_line_of_the_file(self):
        c = case(prices=lambda i: 100 if i < 40 else 101.5)
        c.doubt = c.overlap = False
        row = S._single("later", c, A, 17.0)
        self.assertEqual((row["sample"], row["rule"], row["side"], row["reference_price"], row["result"], row["result_price"], row["move_pct"], row["after_costs_bps"], row["strength"], row["not_scored"]),
                         ("later", "follow_a", 1, "100", "target", "101.5", 1.5, 133.0, "rebuilt", None))
        self.assertEqual((row["reference_at"], row["result_at"] - row["reference_at"]), (c.path[1][0], 39 * 30))
        c.doubt = True
        self.assertEqual(S._single("later", c, A, 17.0)["strength"], "rebuilt, on a limit: unverified")
        row = S._single("later", c, FRESH, 17.0)
        self.assertEqual((row["result"], row["after_costs_bps"], row["not_scored"]), (None, None, "daily range unknown"))


    def test_a_locked_stock_has_nobody_on_the_other_side(self):
        c = case(prices=lambda i: 100)                                              # entry at snapshot 1, over at snapshot 121
        t0, end = c.path[1][0], c.path[121][0]
        long_, short = A, R.STRATEGIES["reverse_a"]
        check = lambda strat: S.nobody(c, strat, S.outcome(c, strat)[0])
        self.assertEqual((check(long_), check(short)), (None, None))
        c.no_bids = {t0}                                                            # no buyers: a purchase works, a short sale does not
        self.assertEqual((check(long_), check(short)), (None, "entry"))
        c.no_bids, c.no_asks = {end}, frozenset()
        self.assertEqual((check(long_), check(short)), ("exit", None))              # the purchase could not be sold again
        c.no_bids, c.no_asks = frozenset(), {t0, end}
        self.assertEqual((check(long_), check(short)), ("entry", "exit"))
        up = case(prices=lambda i: 100 if i < 40 else 101.5)
        up.no_bids = {up.path[40][0]}
        c.doubt = up.doubt = False
        self.assertIsNone(S.nobody(up, A, S.outcome(up, A)[0]))                     # the target was a resting order: somebody traded through it
        self.assertEqual((S._single("later", c, A, 17.0)["nobody_on_the_other_side"], S._single("later", up, A, 17.0)["nobody_on_the_other_side"]), ("entry", None))


class Samples(unittest.TestCase):
    """A small copy of the site's three databases and the recorder's file."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rt = Path(folder.name)
        self.alerts, self.seq = [], 0
        with closing(sqlite3.connect(self.rt / "candles.db")) as db, db:
            db.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL)")
        with closing(sqlite3.connect(self.rt / "radar_live.db")) as db, db:
            db.execute("CREATE TABLE ticks(symbol TEXT, t REAL, ltp REAL, vol REAL, day_open REAL, day_high REAL, day_low REAL, b5 REAL, a5 REAL, PRIMARY KEY(symbol, t))")
        with closing(sqlite3.connect(self.rt / "nse_daily.db")) as db, db:
            db.execute("CREATE TABLE bigplayer_alerts(event_id TEXT PRIMARY KEY, day TEXT, symbol TEXT, direction TEXT, bar_start INTEGER, first_seen REAL, data TEXT)")

    def alert(self, day, h, m, symbol="AAA", z=9.0, seen=5, direction="UP"):
        end = ts(day, h, m)
        with closing(sqlite3.connect(self.rt / "nse_daily.db")) as db, db:
            db.execute("INSERT INTO bigplayer_alerts VALUES(?,?,?,?,?,?,?)", (f"{symbol}:{int(end - 900)}", day, symbol, direction, int(end - 900), end + seen,
                                                                             json.dumps({"residual_bps": 150.0, "z": z, "rvol": 7.0})))

    def prices(self, day, f=lambda t: 100.0, symbol="AAA", start=(9, 30), end=(15, 30)):
        t, out = ts(day, *start) + 2, []
        while t <= ts(day, *end) + 2:
            out.append((symbol, t, f(t), 1000 * (t - ts(day, 9, 0)), 100, 101, 99, 90000, 90000))
            t += 30
        with closing(sqlite3.connect(self.rt / "radar_live.db")) as db, db:
            db.executemany("INSERT INTO ticks VALUES(?,?,?,?,?,?,?,?,?)", out)

    def test_every_alert_belongs_to_one_sample_and_they_are_never_pooled(self):
        for day in ("2026-12-15", "2026-12-16", "2026-12-17", "2026-12-21", "2026-12-23"):
            self.prices(day)
        self.alert("2026-12-15", 10, 30)
        self.alert("2026-12-16", 10, 30)                                      # the day the radar was minutes late
        self.alert("2026-12-17", 10, 30)
        self.alert("2026-12-17", 11, 0, "BBB", z=7.0)                         # WATCH
        self.alert("2026-12-17", 11, 30, seen=61)                             # seen too late
        self.alert("2026-12-21", 11, 0)                                       # its hour ends 12:00, inside the original cut-off
        self.alert("2026-12-21", 11, 15)                                      # its hour ends 12:15, after it
        every, meta = S.cases(self.rt)
        self.assertEqual([(c.day[8:], S.sample_of(c), c.nth) for c in every], [("15", "earlier", 1), ("17", "original", 1), ("21", "original", 1), ("21", "later", 2)])
        self.assertEqual(meta["left_out"], {"on a day with a timing fault": 1, "seen too late": 1})
        doc = S.study(self.rt)
        self.assertEqual({s["key"]: s["alerts"] for s in doc["samples"]}, {"original": 2, "earlier": 1, "later": 1})
        self.assertEqual({r["rule"] for r in doc["samples"][0]["rows"]}, set(R.STRATEGIES))

    def test_what_the_study_says_about_each_rule(self):
        for day in ("2026-12-17", "2026-12-18"):
            self.prices(day, lambda t: 100.0 if t < ts(day, 10, 40) else 101.5)
        self.alert("2026-12-17", 10, 30)
        self.alert("2026-12-17", 11, 0)                                       # 30 minutes after the first: they share prices
        self.alert("2026-12-18", 10, 30, z=8.0)                               # exactly on the limit
        every, meta = S.cases(self.rt)
        self.assertEqual(([(c.overlap, c.doubt) for c in every], meta["strength_in_doubt"]), ([(False, False), (True, False), (False, True)], 1))
        doc = S.study(self.rt)
        row = doc["samples"][0]["rows"][0]
        self.assertEqual((row["rule"], row["n"], row["target"], row["time"], row["time_gain"], row["time_loss"]), ("follow_a", 3, 2, 1, 0, 0))
        self.assertEqual({k: v["n"] for k, v in row["by_day"].items()}, {"2026-12-17": 2, "2026-12-18": 1})
        self.assertEqual((row["by_symbol"]["AAA"]["n"], row["without_best_stock_bps"], row["parts"]["no overlap with an earlier alert"]["n"], row["parts"]["repeated alert"]["n"]), (3, None, 2, 1))
        self.assertEqual((row["half_the_prices"]["n"], row["half_the_prices"]["all_prices_bps"]), (3, row["net_bps"]))
        self.assertEqual((len(doc["scored"]), {r["rule"] for r in doc["scored"]}), (3 * len(R.STRATEGIES), set(R.STRATEGIES)))
        self.assertEqual(row["nobody"], {"n": 0, "net_bps": row["net_bps"]})
        with closing(sqlite3.connect(self.rt / "radar_live.db")) as db, db:                # no sellers in the minute of the last alert's entry
            db.execute("UPDATE ticks SET a5=0 WHERE t>=? AND t<?", (ts("2026-12-18", 10, 30), ts("2026-12-18", 10, 31)))
        rows = {r["rule"]: r for r in S.study(self.rt)["samples"][0]["rows"]}
        self.assertEqual([(rows[k]["n"], rows[k]["nobody"]["n"]) for k in ("follow_a", "reverse_a")], [(3, 1), (3, 0)])     # still scored, but shown apart
        self.assertAlmostEqual(doc["cost_bps"] - doc["fees_bps"], 9, places=2)

    def test_with_the_recorder_the_strength_at_detection_counts(self):
        """An alert that was WATCH when seen stays out, whatever the radar's table says later."""
        day = "2026-12-23"
        self.prices(day)
        self.alert(day, 10, 30, z=12.0)
        self.alert(day, 11, 0, z=5.0)
        for h, m, tier in ((10, 30, "watch"), (11, 0, "big")):
            start = int(ts(day, h, m)) - 900
            with closing(tap._open(self.rt)) as db, db:
                db.execute("INSERT INTO events(event_id, day, symbol, direction, tier, bar_start, bar_end, first_seen, captured_at, residual_bps, z, rvol, clues) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (f"AAA:{start}", day, "AAA", "UP", tier, start, start + 900, start + 905, start + 906, 150, 9, 7, json.dumps({"atr": .02, "vwap": 99, "open": 98, "close": 100})))
        every, _ = S.cases(self.rt)
        self.assertEqual([(c.slot, S.sample_of(c), c.clues["atr"]) for c in every], [(660, "recorded", .02)])

    def test_a_recorder_switched_on_during_the_day_loses_no_alert(self):
        """What came before it, or was copied too late to prove its strength, is rebuilt from the radar's own table."""
        day = "2026-12-23"
        self.prices(day)
        for h, m in ((10, 0), (10, 30), (11, 0), (12, 0)):
            self.alert(day, h, m)
        for h, m, late in ((10, 30, 1500), (11, 0, 1)):
            start = int(ts(day, h, m)) - 900
            with closing(tap._open(self.rt)) as db, db:
                db.execute("INSERT INTO events(event_id, day, symbol, direction, tier, bar_start, bar_end, first_seen, captured_at, residual_bps, z, rvol, clues) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)",
                           (f"AAA:{start}", day, "AAA", "UP", "big", start, start + 900, start + 905, start + 905 + late, 150, 9, 7, "{}"))
        every, _ = S.cases(self.rt)
        self.assertEqual([(c.slot, S.sample_of(c), c.nth) for c in every], [(600, "later", 1), (630, "later", 2), (660, "recorded", 3), (720, "later", 4)])

    def test_clues_never_see_the_future(self):
        day, bar = "2026-12-18", int(ts("2026-12-18", 10, 15))
        rows = [("AAA", 1440, int(ts(f"2026-12-{d:02d}", 0, 0)), 100, 102, 98, 100, 1) for d in range(1, 18)]
        rows += [("AAA", 15, int(ts(day, 9, 15)) + 900 * i, 98, 101, 97, 99 + i, 1000) for i in range(5)]
        with closing(sqlite3.connect(self.rt / "candles.db")) as db, db:
            db.executemany("INSERT INTO candles VALUES(?,?,?,?,?,?,?,?)", rows)
        with closing(S._ro(self.rt, "candles.db")) as db:
            before = S._clues(db, "AAA", bar)
        self.assertEqual((before["open"], before["close"]), (98, 103))
        self.assertAlmostEqual(float(before["atr"]), .04)
        with closing(sqlite3.connect(self.rt / "candles.db")) as db, db:      # everything after the alert's own bar changes
            db.execute("UPDATE candles SET h=h*3, c=c*3, v=v*9 WHERE timeframe=15 AND ts>?", (bar,))
            db.execute("INSERT INTO candles VALUES('AAA',1440,?,100,300,10,200,1)", (int(ts(day, 0, 0)),))
        with closing(S._ro(self.rt, "candles.db")) as db:
            self.assertEqual(S._clues(db, "AAA", bar), before)
            db.close()
        with closing(sqlite3.connect(self.rt / "candles.db")) as db, db:
            db.execute("DELETE FROM candles WHERE timeframe=15 AND ts=?", (bar,))
        with closing(S._ro(self.rt, "candles.db")) as db:                     # without the alert's own bar the clues are unknown
            self.assertEqual(set(S._clues(db, "AAA", bar)), {"atr"})

    def test_a_recorded_day_through_the_engine_is_repeatable_and_leaves_no_trace(self):
        day = "2026-12-18"
        self.prices(day, lambda t: 100.0 if t < ts(day, 10, 40) else 101.5)
        self.alert(day, 10, 30)
        every, _ = S.cases(self.rt)
        before = {p.name for p in self.rt.iterdir()}
        one, two = (S.replay(day, S.example_settings(), every, self.rt) for _ in range(2))
        self.assertEqual({t["experiment"]: t["trigger_kind"] for t in one["trades"]}, {"follow_a": "target", "follow_b": "target", "reverse_a": "stop", "reverse_b": "stop"})
        self.assertEqual([(t["entry"], t["exit_price"], t["net"]) for t in one["trades"]], [(t["entry"], t["exit_price"], t["net"]) for t in two["trades"]])
        self.assertEqual({p.name for p in self.rt.iterdir()}, before)
        doc = S.replays(S.example_settings(), self.rt)
        self.assertEqual((doc["days"], doc["days_with_gaps"], {r["rule"]: r["trades"] for r in doc["rows"]}),
                         ([day], [], {"follow_a": 1, "follow_b": 1, "reverse_a": 1, "reverse_b": 1, "fresh_run": 0, "fade_stretch": 0, "smooth_run": 0}))

    def test_a_day_with_a_hole_in_its_prices_is_not_replayed(self):
        day = "2026-12-18"
        self.prices(day, end=(11, 0))
        self.prices(day, start=(11, 5))
        self.alert(day, 10, 30)
        doc = S.replays(S.example_settings(), self.rt)
        self.assertEqual((doc["days"], doc["days_with_gaps"]), ([], [day]))


class Bars(unittest.TestCase):
    """15-minute bars: in at the next bar's open. A bar that reaches both levels counts as the stop."""
    day = "2026-12-18"

    def run_bars(self, *bars, d=1, strat=A, atr=.02, start=(10, 15), fill=True):
        first = int(ts(self.day, *start)) + 900
        out = [(first + 900 * i, *b, 1000) for i, b in enumerate(bars)]
        last = out[-1][4]
        while fill and out[-1][0] + 900 < ts(self.day, 15, 0):
            out.append((out[-1][0] + 900, last, last, last, last, 1000))
        got = S.bars_trade(out, first - 900, d, strat, atr, ts(self.day, 15, 0))
        return got and (round(got[0], 4), *got[1:])

    def test_levels(self):
        self.assertEqual(self.run_bars((100, 101.2, 99.9, 101)), (1.0, "target", False))
        self.assertEqual(self.run_bars((100, 100.2, 99.6, 100)), (-.3, "stop", False))
        self.assertEqual(self.run_bars((100, 101.2, 99.6, 100)), (-.3, "stop", True))          # the order inside the bar is unknown
        self.assertEqual(self.run_bars((100, 100.2, 98.9, 99), d=-1), (1.0, "target", False))
        self.assertEqual(self.run_bars((100, 100.4, 98.9, 99), d=-1), (-.3, "stop", True))
        self.assertEqual(self.run_bars((100, 100.1, 99.9, 100)), (0.0, "time", False))

    def test_a_gap_fills_at_the_open(self):
        self.assertEqual(self.run_bars((100, 100.1, 99.9, 100), (98, 98.5, 97, 98)), (-2.0, "stop", False))

    def test_the_hour_is_four_bars_and_the_research_rule_runs_to_the_square_off(self):
        quiet = (100, 100.1, 99.9, 100)
        self.assertEqual(self.run_bars(quiet, quiet, quiet, (100, 100.2, 99.9, 100.15), (100.15, 101.5, 100.1, 101.4)), (.15, "time", False))
        self.assertEqual(self.run_bars(quiet, quiet, quiet, quiet, (100, 101.5, 99.9, 101.4), strat=FRESH), (1.4, "time", False))

    def test_missing_bars_or_less_than_an_hour(self):
        self.assertIsNone(self.run_bars((100, 101, 99, 100), fill=False))
        self.assertIsNone(self.run_bars((100, 101, 99, 100), start=(14, 0)))                  # in at 14:15, out by 15:00
        self.assertIsNone(S.bars_trade([], 0, 1, A, .02, 1e9))


    def test_one_minute_candles_and_a_trailing_stop(self):
        first, square = int(ts(self.day, 10, 30)), ts(self.day, 15, 0)
        flat = [(first + 60 * i, 100, 100.1, 99.9, 100, 10) for i in range(270)]
        go = lambda bars, d=1, **kw: S.bars_trade(bars, first - 900, d, A, .02, square, step=60, wait=60, slack=120, **kw)
        self.assertEqual(go(flat), (0.0, "time", False))
        moved = flat[:3] + [(b[0], 100, 100.1, 99.6, 100, 10) for b in flat[3:4]] + flat[4:]
        self.assertEqual(go(moved)[1], "stop")
        self.assertEqual(go(moved[:3] + moved[5:])[1], "time")                                # two missing minutes are allowed
        self.assertIsNone(go(flat[:3] + flat[7:]))                                            # four are not
        self.assertIsNone(go(flat[5:]))                                                       # no price in the first minutes
        rise = [(first + 60 * i, 100 + i / 10, 100.1 + i / 10, 99.95 + i / 10, 100.1 + i / 10, 10) for i in range(6)] + [(first + 60 * i, 100.5, 100.55, 100.0, 100.0, 10) for i in range(6, 270)]
        self.assertEqual(round(go(rise, trail=.003)[0], 3), round(100 * (100.6 * .997 / 100.1 - 1), 3))      # 0.3 % under the best price of the finished candles
        self.assertEqual(go(rise)[1], "time")                                                 # the plain stop is not reached
        fall = [(b[0], 200 - b[1], 200 - b[3], 200 - b[2], 200 - b[4], 10) for b in rise]     # the mirror image, sold short
        self.assertEqual(round(go(fall, -1, trail=.003)[0], 3), round(-100 * (99.4 * 1.003 / 99.9 - 1), 3))


class Ideas(unittest.TestCase):
    """Research beside the rules (bigbot_ideas.py)."""

    def test_a_clue_splits_the_alerts_and_only_the_first_period_sets_the_cut(self):
        up, down = [(100, 101, 100, 101)] + [(101, 101, 101, 101)] * 3, [(100, 100, 99, 99)] + [(99, 99, 99, 99)] * 3
        items = [item(f"2026-{m}-{d:02d}", bars=up if d % 2 else down, clues={"rvol": 10.0 if d % 2 else 5.0}, symbol=f"S{d}")
                 for m, days in (("10", range(1, 25)), ("11", range(1, 25)), ("12", range(1, 25))) for d in days]
        clue = [("Relative volume", "more", lambda x: x["clues"]["rvol"], None)]
        one = I.clue_rows(items, clue, I.PERIODS, "x")[0]
        self.assertEqual((one["cut"], one["held"], [(p["low_n"], p["high_n"], p["low_bps"], p["high_bps"], p["difference_bps"]) for p in one["periods"]]), (7.5, True, [(12, 12, -100.0, 100.0, 200.0)] * 3))
        for x in items:                                                       # later periods may change as they like: the cut stays
            if x["day"] >= "2026-11-01":
                x["clues"]["rvol"] = 15.0 - x["clues"]["rvol"]
        two = I.clue_rows(items, clue, I.PERIODS, "x")[0]
        self.assertEqual((two["cut"], two["held"], [p["difference_bps"] for p in two["periods"]]), (7.5, False, [200.0, -200.0, -200.0]))
        self.assertIsNone(I.clue_rows(items[:30], clue, I.PERIODS, "x")[0]["held"])                          # a period is missing: no answer
        self.assertEqual(I.clue_rows([item(clues={"atr": None}, bars=up)], clue, I.PERIODS, "x"), [])

    def test_the_clues_point_in_the_alerts_direction(self):
        x, y = item(direction="UP", clues={"buying": .4, "smooth": .5}), item(direction="DOWN", clues={"buying": .4, "smooth": .5})
        for value in (I._along("buying"), I._clue("smooth"), I._clue("move_atr"), I._clue("vwap_atr")):
            self.assertEqual(value(x), -value(y))
        self.assertAlmostEqual(I._near_end(x) + I._near_end(y), 1)
        self.assertEqual([v(item(clues={"buying": None, "smooth": None, "vwap": None, "high": None})) for v in (I._along("buying"), I._clue("smooth"), I._clue("vwap_atr"), I._near_end)], [None] * 4)

    def test_a_reversal_is_traded_only_after_a_candle_has_closed_beyond_the_middle(self):
        back = item(bars=[(100, 100.2, 99.4, 99.6), (99.5, 99.6, 98.5, 98.9), (98.9, 99, 97.5, 98)], clues={"atr": .04})        # the middle is 99: confirmed by the second candle
        move, how, _ = I.confirmed_reversal(back)
        self.assertEqual((round(move, 3), how), (round(-100 * (98 / 98.9 - 1), 3), "time"))                  # sold at the open of the third
        self.assertIsNone(I.confirmed_reversal(item(bars=[(100, 100.2, 99.4, 99.6)] * 4)))
        late = item(bars=[(100, 100.2, 99.4, 99.6)] * 4 + [(99.5, 99.6, 98.5, 98.0)])
        self.assertIsNone(I.confirmed_reversal(late))                                                        # not within the hour
        mirror = item(direction="DOWN", bars=[(98, 98.2, 97.9, 98.1), (98.2, 99.5, 98.1, 99.2), (99.2, 100, 99.1, 100)], clues={"open": 100.0, "close": 98.0, "atr": .04})
        self.assertGreater(I.confirmed_reversal(mirror)[0], 0)                                               # after a BIG DOWN it buys

    def test_a_peak_call_is_traded_after_the_minute_it_came_in(self):
        from unittest import mock
        from india_terminal import peakwatch
        start = (10, 15)
        x = item(start=start, how=I.MINUTE, clues={"atr": .04})
        first = x["bar_start"] + 900
        x["bars"] = [(first + 60 * i, 100 - i / 100, 100, 99 - i / 100, 100 - i / 100, 5) for i in range(-15, 270)]
        with mock.patch.object(peakwatch, "episodes", return_value=[{"calls": [{"at": first - 300}, {"at": first + 600}]}]) as asked:
            move, how, _ = I.peak_short(True)(x)                              # the call before the alert does not count
            self.assertEqual(asked.call_args.args[1], peakwatch.CONFIRM)
            self.assertIsNone(I.peak_short(False)({**x, "direction": "DOWN"}))
        at_open, out = 100 - 11 / 100, 100 - 70 / 100
        self.assertEqual((round(move, 4), how), (round(-100 * (out / at_open - 1), 4), "time"))              # in at the open of the minute after the call's
        with mock.patch.object(peakwatch, "episodes", return_value=[{"calls": [{"at": first + I.PEAK_WITHIN}]}]):
            self.assertIsNone(I.peak_short(False)(x))

    def test_the_high_half_is_cut_on_the_first_period_only(self):
        items = [item(f"2026-10-{d:02d}", clues={"rvol": float(d)}) for d in range(1, 12)] + [item("2026-12-01", clues={"rvol": 1e9})]
        taken = I._only_upper(items, lambda x: x["clues"]["rvol"], "2026-11-01", lambda x: x["day"])
        self.assertEqual([taken(x) for x in items if taken(x)], [f"2026-10-{d:02d}" for d in range(6, 12)] + ["2026-12-01"])

    def test_the_practice_days_and_the_recorded_days_become_minutes(self):
        with tempfile.TemporaryDirectory() as folder:
            rt, day = Path(folder), "2026-10-05"
            start = int(ts(day, 10, 15))
            self.assertEqual(I._practice(rt), [])                             # without the practice file there is nothing to add
            with closing(sqlite3.connect(rt / "candles.db")) as db, db:
                db.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL)")
                db.executemany("INSERT INTO candles VALUES('AAA',1440,?,100,102,98,100,1)", [(int(ts(f"2026-09-{d:02d}", 0, 0)),) for d in range(10, 30)])
                db.executemany("INSERT INTO candles VALUES('AAA',15,?,98,101,97,100,1000)", [(start - 900,), (start,)])
            with closing(sqlite3.connect(rt / "practice.db")) as db, db:
                db.execute("CREATE TABLE stocks(day TEXT, symbol TEXT, interval INTEGER)")
                db.execute("CREATE TABLE bars(day TEXT, symbol TEXT, t INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL)")
                db.execute("CREATE TABLE alerts(day TEXT, symbol TEXT, at REAL, data TEXT)")
                db.executemany("INSERT INTO stocks VALUES(?,?,?)", [(day, "AAA", 60), (day, "BBB", 900)])
                db.executemany("INSERT INTO bars VALUES(?,'AAA',?,?,?,?,?,10)", [(day, start - 300 + 60 * i, 100 + i, 101 + i, 99 + i, 100 + i) for i in range(295)])
                shock = {"kind": "shock", "tier": "BIG", "sign": 1, "bar_start": start, "rvol": 8, "z": 9}
                db.executemany("INSERT INTO alerts VALUES(?,'AAA',?,?)", [(day, 1, json.dumps(shock)), (day, 2, json.dumps({**shock, "tier": "WATCH"})), (day, 3, json.dumps({**shock, "kind": "peak"})),
                                                                          (day, 4, json.dumps({**shock, "bar_start": start + 1800, "sign": -1}))])
            one, two = I._practice(rt)
            self.assertEqual((one["direction"], one["nth"], one["clues"]["smooth"], one["clues"]["buying"], one["after"][0][0], two["direction"], two["nth"]), ("UP", 1, 1.0, 1.0, start + 900, "DOWN", 2))
            self.assertAlmostEqual(float(one["clues"]["atr"]), .04)
            table = I.minutes([one])
            self.assertEqual((table["alerts"], table["company_days"], {r["rule"]: r["periods"][0]["n"] for r in table["rows"]}["smooth_run"]), (1, 1, 1))
            self.assertIsNone(I.minutes([]))

    def test_the_whole_table_of_ideas(self):
        items = [item(f"2026-{m}-{d:02d}", bars=[(100, 100.2, 99.9, 100.1)] * 4, symbol=f"S{d}", clues={"buying": d / 30}) for m in ("08", "10", "12") for d in range(1, 13)]
        doc = I.idea_table(items, [])
        self.assertEqual((len(doc), {i["data"] for i in doc}), (7, {"15-minute candles"}))                   # without minute candles those ideas have no line
        self.assertTrue(all(len(i["periods"]) == 3 for i in doc))
        full = I.run(items, items)
        self.assertEqual((len(full["ideas"]), len(full["clues"]), full["minutes"]["alerts"]), (10, 8, 36))   # the order book was never recorded here

    def test_its_sentences_follow_the_numbers(self):
        def row(rule, nets):
            return {"rule": rule, "periods": [{"period": "p", "n": 20, "net_bps": n} for n in nets]}

        def clue(held, difference):
            return {"held": held, "more": "a steady way", "all": {"difference_bps": difference}}
        share = lambda bp: f"{bp / 100:.2f} %"
        doc = {"minutes": {"rows": [row("fresh_run", (-50, 40, 70)), row("smooth_run", (5, 6, 7))]}, "clues": [clue(True, 50), clue(False, 1), clue(None, 1)] * 2,
               "ideas": [{"idea": "Good", "periods": row("x", (1, 2, 3))["periods"]}, {"idea": "Bad", "periods": row("x", (1, -2, 3))["periods"]}]}
        text = " ".join(I.reading(doc, share))
        for part in ("Fresh run made -0.50 %, 0.40 %, 0.70 % per trade (60 trades). So it did not hold", "far too few to trust", "4 clues were tested and 2 pointed", "a steady way (carried on more)", "By luck alone about 1", "every period: Good."):
            self.assertIn(part, text)
        self.assertIn("none pointed the same way", " ".join(I.reading({"clues": [clue(False, 1)]}, share)))
        self.assertIn("None made money", " ".join(I.reading({"ideas": doc["ideas"][1:]}, share)))
        self.assertEqual(I.reading({}, share), [])


class Numbers(unittest.TestCase):
    def test_statistics_by_hand(self):
        s = S.stats([.5, -.3, .2, -.1], ["a", "a", "b", "c"], 10)              # net bp: 40, -40, 10, -20
        self.assertEqual((s["n"], s["gross_bps"], s["net_bps"], s["median_net_bps"], s["win_pct"], s["profit_factor"], s["net_double_cost_bps"], s["largest_loss_bps"], s["drawdown_bps"]),
                         (4, 7.5, -2.5, -5.0, 50.0, .83, -12.5, -40.0, 50.0))   # the sum runs 40, 0, 10, -10: 50 below its top
        self.assertIsNone(s["t"])                                             # under five days there is no t
        self.assertEqual(S.stats([], [], 10), {"n": 0})
        self.assertAlmostEqual(S.stats([.5], ["a"], 10, [.5])["net_r"], .8)

    def test_the_cost_is_the_sites_own_charges_plus_spread_and_slippage(self):
        from india_terminal.market import charges_inr
        fees = sum(charges_inr("MIS", side, D(100), 1000)["total"] for side in ("BUY", "SELL"))
        self.assertAlmostEqual(S.cost_bps(), float(fees) / 10 + 9)
        self.assertGreater(S.cost_bps(spread=10), S.cost_bps())

    def test_the_sentences_follow_the_numbers(self):
        def row(rule, nets, t, best3=5.0):
            return {"rule": rule, "periods": [{"period": p, "n": 100, "net_bps": n, "t": t, "without_best_3_bps": best3} for p, n in zip(("chosen on", "checked on", "final check"), nets)]}
        lost = [row(k, (-20, -25, -30), -4) for k in R.BASELINE]
        text = " ".join(S.reading({"history": {"rows": [*lost, row("fresh_run", (18, 2, 23), 1.0, -3), row("fade_stretch", (21, -22, 15), 1.0)]}}))
        for part in ("Follow A, Follow B, Reverse A and Reverse B lost money", "−0.20 % and −0.30 %", "more than bad luck", "Fresh run stayed above zero", "can be luck: without its three best trades",
                     "Fade stretch did not hold up"):
            self.assertIn(part, text)
        text = " ".join(S.reading({"history": {"rows": [row(k, (5, 6, 7), 3) for k in R.STRATEGIES]}}))
        self.assertNotIn("lost money after costs in every", text)
        self.assertNotIn("luck", text)
        self.assertEqual(len(S.reading({})), 1)


if __name__ == "__main__":
    unittest.main()
