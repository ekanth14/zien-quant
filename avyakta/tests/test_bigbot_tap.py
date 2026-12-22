"""The one-way recorder between the radar's feed and the paper bot (bigbot_tap.py): what it keeps, what it never changes,
and that the radar works the same with the recorder on, off or broken. No network and no real file of the site."""
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from contextlib import closing
from datetime import datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import bigbot_tap as tap      # noqa: E402
from india_terminal import bigplayer, radarfeed   # noqa: E402
from india_terminal.market import IST             # noqa: E402

DAY = "2026-12-23"


def at(h, m, s=0, day=DAY):
    return datetime.fromisoformat(f"{day}T{h:02d}:{m:02d}:{s:02d}").replace(tzinfo=IST).timestamp()


def quote(px, t, traded=1.0, vwap=99.5):
    return {"received_at": t + 1, "exchange_trade_at": t + 1 - traded, "exchange_feed_at": t, "ltp": px, "bids": [(px - .02, 900), (px - .03, 100)], "asks": [(px + .02, 800)],
            "lower": 80.0, "upper": 120.0, "tick": .01, "cumulative_volume": 1e6, "source": "UPSTOX", "provider_meta": {"average_price": vwap, "day_open": 97.0}}


def got(t, **prices):
    return {f"NSE:{s}-EQ": quote(p, t) for s, p in prices.items()}


def card(symbol="AAA", strength="big", h=10, m=15, day=DAY, **kw):
    start = int(at(h, m, day=day))
    return {"event_id": f"{symbol}:{start}", "symbol": symbol, "bar_start": start, "first_seen": start + 904, "direction": "UP", "strength": strength, "residual_bps": 150.0, "z": 9.0,
            "rvol": 7.0, "open": 98.0, "high": 100.5, "close": 100.0, "prior_sessions": 30, "flow_confirmed": False, "book": {"mean": .1}, **kw}


class Base(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.rt = Path(folder.name)
        tap.set_enabled(True, self.rt)
        self.now = at(10, 30, 5)
        p = mock.patch.object(tap.time, "time", lambda: self.now)
        p.start()
        self.addCleanup(p.stop)

    def rows(self, sql, *args, name="bigbot_stream.db"):
        with closing(sqlite3.connect(self.rt / name)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, args)]

    def scan(self, *cards, t=None, **prices):
        t = t or at(10, 30, 2)
        return tap.events({"alerts": list(cards), "rules": {"z": 6}}, got(t, **(prices or {"AAA": 100, "BBB": 50})), t, self.rt)


class Events(Base):
    def test_the_first_strength_is_final(self):
        """The archive keeps growing, so the same bar can score higher later. An alert that was WATCH when it was seen never
        becomes tradable, and one that was BIG never stops being so."""
        self.scan(card("AAA", "watch"), card("BBB", "big"))
        self.now += 900
        out = self.scan(card("AAA", "big", z=8.4), card("BBB", "watch", z=7.9), t=at(10, 45, 2))
        self.assertEqual((out["ok"], out["new"], out["big"]), (True, 0, 1))
        self.assertEqual([(r["symbol"], r["tier"], r["z"]) for r in self.rows("SELECT * FROM events ORDER BY seq")], [("AAA", "watch", 9.0), ("BBB", "big", 9.0)])
        self.assertEqual([(r["event_id"][:3], r["tier"], r["z"]) for r in self.rows("SELECT * FROM revisions ORDER BY 1")], [("AAA", "big", 8.4), ("BBB", "watch", 7.9)])

    def test_it_says_when_it_was_seen_copied_and_by_which_scanner(self):
        self.scan(card())
        r = self.rows("SELECT * FROM events")[0]
        self.assertEqual((r["first_seen"], r["captured_at"], r["snapshot_t"], r["bar_end"] - r["bar_start"], r["day"]), (at(10, 30, 4), self.now, at(10, 30, 2), 900, DAY))
        self.assertRegex(r["model"], r"^bigplayer-[0-9a-f]{10}/[0-9a-f]{6}$")
        self.assertNotEqual(tap.model_version({"z": 6}), tap.model_version({"z": 8}))

    def test_only_todays_alerts(self):
        out = self.scan(card(day="2026-12-22"), card("BBB"))
        self.assertEqual((out["new"], [r["symbol"] for r in self.rows("SELECT * FROM events")]), (1, ["BBB"]))

    def test_the_same_scan_twice_adds_nothing_even_after_a_restart(self):
        self.scan(card())
        tap._STATE.clear()                                                  # a new process knows only the file
        self.assertEqual(self.scan(card())["new"], 0)
        self.assertEqual(len(self.rows("SELECT * FROM events")), 1)
        tap._STATE.clear()
        tap.quotes(got(at(10, 30, 32), AAA=101, BBB=50), at(10, 30, 32), 2, self.rt)
        self.assertEqual([r["t"] for r in self.rows("SELECT * FROM quotes WHERE symbol='AAA' ORDER BY t")], [at(10, 30, 2), at(10, 30, 32)])


class Clues(Base):
    def archive(self, days, today_bar=False):
        """days: (date, high, low, close), oldest first."""
        with closing(sqlite3.connect(self.rt / "candles.db")) as db, db:
            db.execute("CREATE TABLE candles(symbol TEXT, timeframe INTEGER, ts INTEGER, o REAL, h REAL, l REAL, c REAL, v REAL)")
            db.executemany("INSERT INTO candles VALUES('AAA',1440,?,100,?,?,?,1)", [(int(at(0, 0, day=d)), h, l, c) for d, h, l, c in days])
            if today_bar:
                db.execute("INSERT INTO candles VALUES('AAA',15,?,98,101,97,100,1)", (int(at(10, 15)),))

    def clues(self):
        self.scan(card())
        r = self.rows("SELECT clues, source FROM events")[0]
        return json.loads(r["clues"]), r["source"]

    def test_the_usual_daily_range_comes_from_days_before_today(self):
        days = [(f"2026-12-{d:02d}", 102, 98, 100) for d in range(8, 23)] + [(DAY, 160, 40, 100)]       # today's wild bar must not count
        self.archive(days, today_bar=True)
        c, source = self.clues()
        self.assertAlmostEqual(c["atr"], .04)
        self.assertEqual((c["atr_until"], c["prev_close"], c["vwap"], c["open"], c["close"], c["day_open"]), ("2026-12-22", 100, 99.5, 98.0, 100.0, 97.0))
        self.assertEqual(source, "15-minute bar from the candle archive")

    def test_what_happened_inside_the_candle(self):
        """From the feed's own 30-second prices before the bar's end; nothing later counts, and no prices means unknown."""
        c, _ = self.clues()
        self.assertEqual((c["smooth"], c["buying"]), (None, None))
        self.assertFalse((self.rt / "radar_live.db").exists())              # reading never creates it
        start = at(10, 15)
        rows = [("AAA", start + 2 + 30 * i, 100 + i / 30, 1000 * (i + 1)) for i in range(-2, 30)]        # a straight way up
        with closing(sqlite3.connect(self.rt / "radar_live.db")) as db, db:
            db.execute("CREATE TABLE ticks(symbol TEXT, t REAL, ltp REAL, vol REAL)")
            db.executemany("INSERT INTO ticks VALUES(?,?,?,?)", rows)
        first = tap._inside("AAA", int(start), self.rt)
        self.assertEqual(first, {"smooth": 1.0, "buying": 1.0})
        with closing(sqlite3.connect(self.rt / "radar_live.db")) as db, db:
            db.executemany("INSERT INTO ticks VALUES(?,?,?,?)", [("AAA", start + 902 + 30 * i, 50 - i, 1e6 * i) for i in range(20)] + [("BBB", start + 32, 7, 1)])
        self.assertEqual(tap._inside("AAA", int(start), self.rt), first)
        self.assertEqual(tap._inside("BBB", int(start), self.rt), {"smooth": None, "buying": None})
        self.scan(card("BBB"), card("AAA", h=10, m=15), BBB=50, AAA=100, t=at(10, 30, 2))
        with closing(sqlite3.connect(tap.path(self.rt))) as db:
            saved = {r[0]: json.loads(r[1]) for r in db.execute("SELECT symbol, clues FROM events")}
        self.assertEqual((saved["BBB"]["smooth"], set(saved["AAA"]) >= {"smooth", "buying", "vwap", "atr"}), (None, True))

    def test_an_old_or_missing_archive_gives_no_range(self):
        self.archive([(f"2026-11-{d:02d}", 102, 98, 100) for d in range(2, 20)])
        c, source = self.clues()
        self.assertIsNone(c["atr"])
        self.assertEqual(source, "15-minute bar from the radar's Upstox snapshots")
        (self.rt / "candles.db").unlink()
        self.assertEqual(tap._archive("AAA", int(at(10, 15)), self.rt), {"source": "15-minute bar, origin not recorded"})
        self.assertFalse((self.rt / "candles.db").exists())                 # reading never creates it


class Quotes(Base):
    def test_only_stocks_with_a_big_alert_from_that_alert_on(self):
        first = tap.quotes(got(at(10, 30, 2), AAA=100, BBB=50, CCC=9), at(10, 30, 2), 5, self.rt)
        self.assertEqual((first["ok"], first["quotes"]), (True, 0))
        self.scan(card("AAA"), card("BBB", "watch"))
        t = at(10, 30, 32)
        self.assertEqual(tap.quotes(got(t, AAA=101, BBB=50, CCC=9), t, 5, self.rt)["quotes"], 1)
        tap.quotes(got(t, AAA=999), t, 5, self.rt)                          # the same snapshot again: the first copy stays
        rows = self.rows("SELECT * FROM quotes ORDER BY t")
        self.assertEqual([(r["symbol"], r["t"], r["ltp"]) for r in rows], [("AAA", at(10, 30, 2), 100), ("AAA", t, 101)])
        self.assertEqual((json.loads(rows[1]["bids"])[0], rows[1]["upper"], rows[1]["tick"], rows[1]["vwap"], rows[1]["trade_at"], rows[1]["received_at"]), ([100.98, 900], 120, .01, 99.5, t, t + 1))

    def test_the_summary_counts_stocks_that_still_trade(self):
        t = at(11, 0, 2)
        some = {**got(t, AAA=100, BBB=50), "NSE:CCC-EQ": quote(9, t, traded=400)}
        tap.quotes(some, t, 5, self.rt)
        s = self.rows("SELECT * FROM snaps")[0]
        self.assertEqual((s["asked"], s["got"], s["active"], s["received_at"]), (5, 3, 2, t + 1))

    def test_old_quotes_go_and_alerts_stay(self):
        self.scan(card())
        with closing(sqlite3.connect(tap.path(self.rt))) as db, db:
            db.execute("UPDATE quotes SET t=t-?", (181 * 86400,))
        tap._STATE.clear()
        tap.quotes(got(at(10, 30, 32), AAA=100), at(10, 30, 32), 1, self.rt)
        self.assertEqual((len(self.rows("SELECT * FROM events")), [r["t"] for r in self.rows("SELECT t FROM quotes")]), (1, [at(10, 30, 32)]))


class NeverInTheWay(Base):
    def test_while_it_is_off_it_writes_nothing(self):
        with tempfile.TemporaryDirectory() as fresh:
            self.assertFalse(tap.enabled(Path(fresh)))
            self.assertEqual(tap.quotes({}, 0, 0, Path(fresh)), {"on": False})
            self.assertEqual(list(Path(fresh).iterdir()), [])
        self.assertFalse(tap.set_enabled(False, self.rt))
        self.assertEqual((self.scan(card()), tap.quotes({}, 0, 0, self.rt)), ({"on": False}, {"on": False}))
        self.assertFalse(tap.path(self.rt).exists())
        self.assertTrue(tap.set_enabled(True, self.rt))
        self.assertTrue(self.scan(card())["ok"])

    def test_nothing_it_is_given_can_make_it_raise(self):
        for doc in (None, {"alerts": [{}]}, {"alerts": [{**card(), "first_seen": None}, card("BBB")]}, {"alerts": 5}):
            self.assertFalse(tap.events(doc, {}, at(10, 30, 2), self.rt)["ok"], doc)
        for given in (None, {"NSE:AAA-EQ": None}):
            self.assertFalse(tap.quotes(given, at(10, 30, 2), 1, self.rt)["ok"], given)
        self.assertTrue(self.scan(card())["ok"])                            # and it works again afterwards

    def test_a_locked_file_is_given_up_after_two_seconds(self):
        self.scan(card())
        with closing(sqlite3.connect(tap.path(self.rt), isolation_level=None)) as other:
            other.execute("BEGIN EXCLUSIVE")
            began = time.perf_counter()
            out = tap.quotes(got(at(10, 30, 32), AAA=100), at(10, 30, 32), 1, self.rt)
            self.assertLess(time.perf_counter() - began, 5)
            other.execute("ROLLBACK")
        self.assertEqual((out["ok"], "locked" in out["error"]), (False, True))
        self.assertTrue(tap.quotes(got(at(10, 31, 2), AAA=100), at(10, 31, 2), 1, self.rt)["ok"])


class RadarFeed(Base):
    """radarfeed.step with the recorder on, off, broken and absent: same radar data, same status, same scan."""

    def run_step(self, recorder):
        with tempfile.TemporaryDirectory() as folder:
            rt, prov = Path(folder), mock.Mock()
            prov.snapshot.return_value = got(at(10, 30, 2), AAA=100, BBB=50)
            if recorder != "off":
                tap.set_enabled(True, rt)
            if recorder == "broken":
                (rt / "bigbot_stream.db").mkdir()
            with mock.patch.object(bigplayer, "radar", return_value={"alerts": [card()], "rules": {}}) as scan, \
                    mock.patch.object(radarfeed, "bigbot_tap", None if recorder == "absent" else tap):
                st = radarfeed.step(prov, ["AAA", "BBB"], at(10, 30, 2), {}, rt)
            note = st.pop("bot_recorder", None)
            with closing(sqlite3.connect(rt / "radar_live.db")) as db:
                dump = list(db.iterdump())
            tap._STATE.clear()
            return st, scan.call_count, dump, note

    def test_the_radar_does_not_notice_it(self):
        on, off, broken, absent = (self.run_step(k) for k in ("on", "off", "broken", "absent"))
        self.assertEqual((on[0]["last_count"], on[0]["error"], on[0]["big"], on[1]), (2, None, 1, 1))
        for other in (off, broken, absent):
            self.assertEqual(other[:3], on[:3])
        self.assertEqual((on[3]["ok"], on[3]["big"], off[3], broken[3]["ok"], absent[3]), (True, 1, {"on": False}, False, None))

    def test_a_failed_snapshot_hands_nothing_over(self):
        prov = mock.Mock()
        prov.snapshot.side_effect = OSError("down")
        with mock.patch.object(tap, "quotes") as q, mock.patch.object(tap, "events") as e:
            radarfeed.step(prov, ["AAA"], at(10, 30, 2), {}, self.rt)
        self.assertEqual((q.call_count, e.call_count), (0, 0))


if __name__ == "__main__":
    unittest.main()
