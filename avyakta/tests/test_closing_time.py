"""Since 7 Dec 2026 every NSE stock trades until 15:30 and the closing auction follows (15:31 to 15:38-15:40). Until then
the auction stocks stopped at 15:15. Checked here: the site's clock on both sides of that day, the intraday book's own times
(unchanged), when held stocks get their closing value, and that NSE's official close replaces a broker's in the evening.
No broker, no network."""
import sys
import tempfile
import unittest
from datetime import date, datetime
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from india_terminal import data, fleet, keep_awake, telegram_bot, universe        # noqa: E402
from india_terminal.candle_archive import CandleArchive                            # noqa: E402
from india_terminal.market import IST, next_session_event, session                 # noqa: E402


def at(day, hhmm):
    return datetime.fromisoformat(f"2026-{day}T{hhmm}:00").replace(tzinfo=IST)


class Clock(unittest.TestCase):
    def test_the_old_times_end_on_4_december(self):
        for day, close in (("07-31", "15:30"), ("08-03", "15:15"), ("11-30", "15:15"), ("12-04", "15:15"),
                           ("12-07", "15:30"), ("12-22", "15:30"), ("12-31", "15:30")):
            self.assertEqual(session(at(day, "11:00"))["close"], close, day)
            self.assertEqual(session(at(day, "11:00"), cas=False)["close"], "15:30", day)
        self.assertEqual([session(at("12-04", t))["status"] for t in ("15:14", "15:15", "15:29")], ["Open", "Closed", "Closed"])
        self.assertEqual([session(at("12-23", t))["status"] for t in ("15:14", "15:15", "15:29", "15:30")],
                         ["Open", "Open", "Open", "Closed"])

    def test_the_intraday_book_keeps_its_own_times(self):
        for day in ("12-04", "12-23"):
            self.assertEqual([session(at(day, t))["mis_entry"] for t in ("14:44", "14:45", "15:20")], [True, False, False])
            self.assertEqual([session(at(day, t))["square_off"] for t in ("14:59", "15:00", "15:14")], [False, True, True])

    def test_the_next_event(self):
        ev = next_session_event(at("12-23", "15:20"))
        self.assertEqual((ev["label"], datetime.fromtimestamp(ev["at"], IST).strftime("%d %H:%M")), ("Closes", "23 15:30"))
        ev = next_session_event(at("12-23", "15:30"))
        self.assertEqual((ev["label"], datetime.fromtimestamp(ev["at"], IST).strftime("%d %H:%M")), ("Opens", "24 09:15"))

    def test_the_closing_value_comes_after_the_auction(self):
        self.assertGreaterEqual(fleet.CLOSE_MARK_AT, "15:41")
        hh, mm = map(int, fleet.CLOSE_MARK_AT.split(":"))
        self.assertGreater(telegram_bot.SUMMARY_AT, (hh, mm))                      # the summary shows the final values
        self.assertGreater(keep_awake.END, telegram_bot.SUMMARY_AT)                # and the Mac is still awake for it


HEAD = "SYMBOL, SERIES, DATE1, PREV_CLOSE, OPEN_PRICE, HIGH_PRICE, LOW_PRICE, LAST_PRICE, CLOSE_PRICE, AVG_PRICE, TTL_TRD_QNTY, TURNOVER_LACS, NO_OF_TRADES, DELIV_QTY, DELIV_PER\n"


def bhav(day, closes):
    return HEAD + "".join(f"{s}, EQ, {day:%d-%b-%Y}, 100, {c}, {c + 5}, {c - 5}, {c}, {c}, {c}, 1000, 1, 10, 500, 50\n" for s, c in closes.items())


class OfficialClose(unittest.TestCase):
    DAYS = [date(2026, 12, d) for d in (15, 16, 17, 18, 21, 22)]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.runtime = Path(self.tmp.name)
        self.archive = CandleArchive(str(self.runtime / "candles.db"))
        real = data.candles
        now = at("12-22", "18:20")
        self.patch = mock.patch.object(data, "candles", lambda s, i, runtime=self.runtime, **kw: real(s, i, runtime, **{"now": now, **kw}))
        self.patch.start()
        self.db = mock.patch.object(universe, "DB", self.runtime / "nse_daily.db")
        self.db.start()

    def tearDown(self):
        self.patch.stop()
        self.db.stop()
        self.tmp.cleanup()

    def store(self, sym, closes, source="NSE"):
        for d, c in closes.items():
            self.archive.archive_closed_candles(sym, 1440, [{"t": int(datetime(d.year, d.month, d.day, 9, 15, tzinfo=IST).timestamp()),
                "o": c, "h": c + 5, "l": c - 5, "c": c, "v": 10, "closed": True}], source=source)

    def run_topup(self, syms, closes, back=5):
        self.asked = []
        for d, per in closes.items():                                    # universe.build caches each day's file first
            universe.load_day(d, lambda url, d=d, per=per: bhav(d, per))

        def fetch(url):
            d = datetime.strptime(url[-12:-4], "%d%m%Y").date()
            self.asked.append(d)
            return bhav(d, closes[d])
        return universe.nse_topup(syms, self.DAYS[-1], fetch=fetch, archive=self.archive, back=back)

    def closes(self, sym):
        return {datetime.fromtimestamp(b["t"], IST).date(): (b["c"], b["source"]) for b in data.candles(sym, "1d")}

    def test_a_brokers_early_close_is_replaced(self):
        old, last = self.DAYS[:-1], self.DAYS[-1]
        for sym in ("HELD", "SAME", "SPLIT", "MISSING"):
            self.store(sym, {d: 100.0 for d in old})
        self.store("HELD", {last: 99.5}, "UPSTOX")                       # read at 15:35, before the auction ended
        self.store("SAME", {last: 100.0}, "UPSTOX")                      # already the official close
        self.store("SPLIT", {last: 50.0}, "UPSTOX")                      # half the price: not an auction difference
        got = self.run_topup(["HELD", "SAME", "SPLIT", "MISSING"], {last: {s: 100.0 for s in ("HELD", "SAME", "SPLIT", "MISSING")}})
        self.assertEqual(got, {"days": ["2026-12-22"], "added": {"MISSING": 1}, "fixed": {"HELD": 1}})
        self.assertEqual(self.asked, [last])                             # one file; the earlier days are NSE's already
        self.assertEqual(self.closes("HELD")[last], (100.0, "NSE"))
        self.assertEqual(self.closes("SAME")[last], (100.0, "UPSTOX"))
        self.assertEqual(self.closes("SPLIT")[last], (50.0, "UPSTOX"))
        self.assertEqual(self.closes("MISSING")[last], (100.0, "NSE"))
        self.assertEqual(self.run_topup(["HELD", "MISSING"], {last: {"HELD": 100.0, "MISSING": 100.0}})["fixed"], {})
        self.assertEqual(self.asked, [])                                 # nothing left to ask for

    def test_a_day_stored_wrong_earlier_is_corrected_once(self):
        """7 December 2026: every stock's bar came from the broker, some with the last trade as the close."""
        wrong, last = self.DAYS[2], self.DAYS[-1]
        for sym in ("AAA", "BBB"):
            self.store(sym, {d: 100.0 for d in self.DAYS})
            self.store(sym, {wrong: 99.8 if sym == "AAA" else 100.0}, "UPSTOX")
        closes = {wrong: {"AAA": 100.0, "BBB": 100.0}, last: {"AAA": 100.0, "BBB": 100.0}}
        self.assertEqual(self.run_topup(["AAA", "BBB"], closes)["fixed"], {"AAA": 1})
        self.assertEqual(self.asked, [wrong])
        self.assertEqual(self.closes("AAA")[wrong], (100.0, "NSE"))
        self.run_topup(["AAA", "BBB"], closes)
        self.assertEqual(self.asked, [])

    def test_nothing_to_do_and_no_file_yet(self):
        self.store("HELD", {d: 100.0 for d in self.DAYS})
        self.assertEqual(self.run_topup(["HELD"], {}), {"days": [], "added": {}, "fixed": {}})
        self.store("HELD", {self.DAYS[-1]: 99.0}, "UPSTOX")
        self.assertEqual(self.run_topup(["HELD"], {}), {"days": [], "added": {}, "fixed": {}})   # not published yet
        self.assertEqual(self.asked, [])
        self.assertEqual(self.closes("HELD")[self.DAYS[-1]], (99.0, "UPSTOX"))

    def test_an_unreadable_cache_never_stops_the_refresh(self):
        last = self.DAYS[-1]
        self.store("MISSING", {d: 100.0 for d in self.DAYS[:-1]})
        (self.runtime / "nse_daily.db").write_bytes(b"not a database, but the day file can still be downloaded")
        got = universe.nse_topup(["MISSING"], last, fetch=lambda url: bhav(last, {"MISSING": 100.0}), archive=self.archive)
        self.assertEqual(got, {"days": ["2026-12-22"], "added": {"MISSING": 1}, "fixed": {}})


if __name__ == "__main__":
    unittest.main()
