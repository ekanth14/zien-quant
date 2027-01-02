"""The peak watch and the further-rise estimate of the radar. Run: python -m unittest india_terminal.test_peakwatch"""
import json
import os
import random
import tempfile
import unittest
from datetime import date, datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import data, peakwatch, radar, rustcore, service
from .market import CONFIG, IST
from .test_radar import DAYS, RULES, at, change, quiet

REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
DAY = date(2026, 12, 7)


def bars(closes, volumes=None, start="09:30"):
    """A minute for each close; highs and lows are the bar's ends."""
    out, before = [], closes[0]
    for i, c in enumerate(closes):
        out.append([at(DAY, start) + 60 * i, before, max(before, c), min(before, c), c, (volumes or [100] * len(closes))[i]])
        before = c
    return out


# 100 to 104 in ten minutes on heavy volume, then a slow fall on light volume.
UP = [100, 100, 100.5, 101, 101.5, 102, 102.5, 103, 103.5, 104]
BUSY = [100, 100, 900, 900, 900, 900, 900, 900, 900, 900]


class Rules(unittest.TestCase):
    def test_the_early_call_waits_for_time_give_back_and_quiet(self):
        down = [103.5, 103, 102.6, 102.55, 102.5]
        for volumes, calls in (([50] * 5, [102.6]), ([900] * 5, [])):
            found = peakwatch.card(bars(UP + down, BUSY + volumes))
            self.assertEqual((found["state"], found["base"], found["top"]), ("called" if calls else "rising", 100, 104))
            self.assertEqual([found["early"]["price"]] if found["early"] else [], calls)
        self.assertIsNone(peakwatch.card(bars([100, 101, 102, 102.9, 102])))             # under 3 %

    def test_a_call_is_right_at_half_way_and_wrong_at_a_new_high(self):
        start = UP + [103.5, 103, 102.6]
        right = peakwatch.card(bars(start + [102.2, 101.9], BUSY + [50] * 5))
        self.assertEqual((right["state"], right["early"]["outcome"], right["early"]["half"]), ("held", "held", 102))
        wrong = peakwatch.card(bars(start + [103, 104.5], BUSY + [50] * 5))
        self.assertEqual((wrong["state"], wrong["early"]["outcome"], wrong["wrong"], wrong["dip"]), ("rising", "new high", 1, None))
        over = peakwatch.card(bars(start + [101, 99.9], BUSY + [50] * 5))
        self.assertEqual(over["state"], "back at the start")

    def test_the_strict_call_needs_a_failed_bounce_below_the_average_price(self):
        slide = [103, 101.8, 101.5, 102.4, 102.2, 101.6]
        strict = lambda closes, start="09:30": peakwatch.card(bars(closes, BUSY + [900] * (len(closes) - 10), start))["strict"]
        self.assertEqual(strict(UP + slide)["price"], 101.6)
        self.assertIsNone(strict(UP + [103, 102.8, 102.4, 102.2, 101.9, 101.6]))         # no bounce
        self.assertIsNone(strict(UP + slide, "12:20"))                                   # after 12:30

    def test_a_card_rests_after_a_quiet_hour(self):
        found = peakwatch.card(bars(UP + [103.5] * 65, BUSY + [50] * 65))
        self.assertEqual((found["state"], found["paused"]), ("rising", found["top_t"] + 3600))

    def test_a_call_never_changes_with_later_minutes(self):
        rng, closes = random.Random(5), [100.0]
        for _ in range(8):                                                               # eight rises of 5 %, each half given back
            closes += [closes[-1] * (1 + .005 * i) for i in range(1, 11)]
            closes += [closes[-1] * (1 - .003 * i + rng.gauss(0, .0004)) for i in range(1, 13)]
        day = bars(closes, [900 if i % 22 < 11 else 100 for i in range(len(closes))])
        whole = [c for s in peakwatch.spikes(day, peakwatch.EARLY) for c in s["calls"]]
        self.assertGreater(len(whole), 2)
        for call in whole:
            known = [c for s in peakwatch.spikes([b for b in day if b[0] <= call["t"]], peakwatch.EARLY) for c in s["calls"]]
            self.assertEqual((known[-1]["t"], known[-1]["price"], known[-1]["outcome"]), (call["t"], call["price"], None))

    def test_minutes_from_samples(self):
        t = at(DAY, "10:00")
        got = peakwatch.minutes([(t + 5, 100, 1000, 101, 99), (t + 35, 100.5, 1100, 102, 99), (t + 65, 100.2, 1150, 102, 98.5), (t + 95, None, 1, 1, 1),
                                 (t + 125, 100.3, None, None, None)])
        self.assertEqual(got, [[t, 100, 102, 100, 100.5, 100.0], [t + 60, 100.2, 100.2, 98.5, 100.2, 50.0], [t + 120, 100.3, 100.3, 100.3, 100.3, 0.0]])

    def test_the_study_figure_of_a_group_needs_30_calls(self):
        spike = lambda run, clock: {"base_t": at(DAY, clock) - 60 * run, "top_t": at(DAY, clock)}
        self.assertEqual(peakwatch.past(spike(10, "10:00"))["early"], {"kind": "fast/morning", "calls": 445, "held": .672})
        self.assertIsNone(peakwatch.past(spike(90, "14:00"))["strict"]["kind"])


class Collected(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        for target, name, value in ((data, "RUNTIME", self.home), (service, "STATE", self.home / "india")):
            replaced = patch.object(target, name, value)
            replaced.start()
            self.addCleanup(replaced.stop)

    def test_the_watch_samples_while_the_market_is_open(self):
        class Broker:
            quote_batch, asked = 2, []
            def ohlc_rows(self, tickers):
                self.asked.append(len(tickers))
                return {t: [100.0, 99.0, 101.0, 98.0, 99.5, 100.1, 5000] for t in tickers if "GONE" not in t}
        watch, broker = peakwatch.Watch(), Broker()
        clock = lambda h, m, s=0: datetime(2026, 12, 7, h, m, s, tzinfo=IST)
        self.assertFalse(watch.due(clock(9, 14)) or watch.due(clock(15, 30)))
        with patch.object(radar, "watched", return_value=["AAA", "BBB", "GONE"]):
            watch.step(broker, clock(9, 15))
            self.assertFalse(watch.due(clock(9, 15, 45)))                              # two requests: once a minute
            self.assertTrue(watch.due(clock(9, 16)))
            watch.step(broker, clock(9, 16))
        self.assertEqual(broker.asked, [2, 1, 2, 1])
        start = clock(9, 15).timestamp()
        self.assertEqual(peakwatch.extremes(start, start + 900), {"AAA": (100.0, 100.0), "BBB": (100.0, 100.0)})
        peakwatch.store([("AAA", start + 90, 100.5, 5100, 103.0, 98.0)])               # the day's high rose to 103 in between
        self.assertEqual(peakwatch.extremes(start, start + 900)["AAA"], (103.0, 100.0))         # its low of 98 is older
        peakwatch.store([("AAA", start + 120, 100.2, 5200, 103.0, 97.5)])
        self.assertEqual(peakwatch.extremes(start, start + 900)["AAA"], (103.0, 97.5))

    def test_order_books_of_a_quarter_hour(self):
        rules = {"samples": 10, "spread": .0018, "depth": 40000}
        row = lambda i, bid=100.0, wanted=1000, ask=100.1, offered=1000, bids=3e5, asks=1e5: (900 + 30 * i, bid, wanted, ask, offered, bids, asks)
        calm = [row(i) for i in range(30)]
        self.assertEqual(peakwatch.book_facts(calm, rules), (30, .5, 0.0))
        rising = [row(i, bid=100 + .1 * i, ask=100.1 + .1 * i) for i in range(30)]       # each step: a new best bid, and the old best offer is gone
        self.assertAlmostEqual(peakwatch.book_facts(rising, rules)[2], 4.0)              # 2,000 shares in 30 seconds, the usual level is 1,000
        growing = [row(i, wanted=1000 + 100 * i) for i in range(20)]
        self.assertAlmostEqual(peakwatch.book_facts(growing, rules)[2], 1900 / ((1950 + 1000) / 2) / 9.5)
        self.assertIsNone(peakwatch.book_facts(calm[:9], rules))
        for bad in ({"ask": 100.5}, {"wanted": 100}, {"ask": 99.0}):                     # wide, thin, crossed
            self.assertIsNone(peakwatch.book_facts([row(i, **bad) for i in range(30)], rules), bad)

    def test_the_books_come_with_the_prices(self):
        """One call for both, one row a share once the quarter hour is over. A share nobody sells has none."""
        asked = []
        class Broker:
            quote_batch = 500
            def rows_and_books(self, tickers):
                asked.append(len(tickers))
                side = lambda p: [(p, 1000), (p - .1, 500)]
                return ({t: [100.0, 99.0, 101.0, 98.0, 99.5, 100.0, 5000] for t in tickers},
                        {"NSE:AAA-EQ": {"bids": side(100.0), "asks": [(100.1, 800)]}, "NSE:BBB-EQ": {"bids": side(100.0), "asks": []}})
        watch, start = peakwatch.Watch(), datetime(2026, 12, 7, 10, 0, 5, tzinfo=IST)
        with patch.object(radar, "watched", return_value=["AAA", "BBB"]):
            for k in range(31):
                watch.step(Broker(), start + timedelta(seconds=30 * k))
        self.assertEqual(asked, [2] * 31)
        bar = int(start.timestamp() // 900 * 900)
        found = peakwatch.books()
        self.assertEqual(list(found), [("AAA", bar)])
        self.assertEqual(found["AAA", bar][0], 30)
        self.assertAlmostEqual(found["AAA", bar][1], (149950 - 80080) / (149950 + 80080))

    @unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
    def test_the_same_cards_in_rust(self):
        def both(symbols, day):
            python = peakwatch.python_cards(symbols, day)
            rust = rustcore.call("peaks", None, runtime=str(self.home), symbols=symbols, day=day, early=peakwatch.EARLY, strict=peakwatch.STRICT)
            self.assertEqual(python, rust)
            self.assertEqual(json.dumps(python), json.dumps(rust))
            return python
        self.assertEqual(both(["R0"], "2026-12-07"), {})                                 # nothing collected yet
        rng, rows = random.Random(11), []
        for k in range(60):
            price, total, high, low = 100.0, 0, 0.0, 1e9
            for i in range(750):
                price *= 1 + rng.gauss(.00002, .0016) + (rng.random() < .004) * rng.uniform(-.02, .03)
                total += rng.randrange(0, 5000)
                high, low = max(high, price * (1 + rng.random() * .001)), min(low, price * (1 - rng.random() * .001))
                if rng.random() < .97:
                    full = rng.random() < .98
                    rows.append((f"R{k}", at(DAY, "09:15") + 30 * i + 1.5, round(price, 2), total if full else None, high if full else None, low if full else None))
        rows += [("NEXT", at(DAY + timedelta(days=1), "09:15"), 100.0, 1, 1, 1)]
        peakwatch.store(rows)
        found = both([f"R{k}" for k in range(60)] + ["NEXT", "NONE"], "2026-12-07")
        self.assertGreater(len(found), 30)
        states = {c["state"] for c in found.values()}
        self.assertTrue({"rising", "session over"} & states and sum(c["calls"] for c in found.values()) > 30 and any(c["strict"] for c in found.values()), states)


class Further(unittest.TestCase):
    def test_how_far_earlier_alerts_went(self):
        prices = quiet()
        day = DAYS[-3]
        for k in range(36):                                                             # each rises 2 %, then half as much again within the hour
            change(prices[f"Q{k:02}"], at(DAYS[17 + k % 4], f"{10 + k % 4}:15"), .02, 9)
            change(prices[f"Q{k:02}"], at(DAYS[17 + k % 4], f"{10 + k % 4}:45"), .01, 1)
        change(prices["Q01"], at(DAYS[-1], "10:00"), .03, 9)
        change(prices["Q01"], at(DAYS[-1], "11:00"), .03, 9)
        change(prices["Q02"], at(DAYS[-1], "14:30"), .03, 9)
        found = radar.alerts(prices, RULES)[0]
        with patch.object(radar, "LEAST", 30):
            radar._further(found, DAYS[-1].isoformat())
        today = {(a["symbol"], a["t"]): a["further"] for a in found if a["day"] == DAYS[-1].isoformat() and a["tier"] == "big" and a["side"] == "buying"}
        first, second, late = (today[k] for k in (("Q01", at(DAYS[-1], "10:00")), ("Q01", at(DAYS[-1], "11:00")), ("Q02", at(DAYS[-1], "14:30"))))
        self.assertEqual((first["count"] >= 30, first["again"], second["again"], late), (True, False, True, None))
        self.assertAlmostEqual(first["middle"], .015, delta=.002)
        self.assertGreater(first["one"], .8)
        self.assertLess(first["two"], .2)
        radar._further(found, DAYS[-1].isoformat())                                     # too few to say anything
        self.assertTrue(all(a["further"] is None for a in found))


if __name__ == "__main__":
    unittest.main()
