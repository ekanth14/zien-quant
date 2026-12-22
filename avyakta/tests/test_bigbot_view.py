"""What the panel shows of simulated trades (bigbot_view.py): money, reasons, comparisons and one trade's chart. The trades
are made by the real engine in a temporary folder. No network and no real file of the site."""
import ast
import json
import sys
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_bigbot as T                             # noqa: E402
from india_terminal import bigbot as B              # noqa: E402,F401
from india_terminal import bigbot_rules as R        # noqa: E402
from india_terminal import bigbot_tap as tap        # noqa: E402
from india_terminal import bigbot_view as V         # noqa: E402

at = T.at


class Shown(T.Bench):
    def setUp(self):
        super().setUp()
        self.rt = Path(self.dir.name)

    def doc(self, now=None, **kw):
        return V.view(now or at(10, 32), self.rt, **kw)

    def account(self, rule="follow_a", **kw):
        return next(a for a in self.doc(**kw)["accounts"] if a["rule"] == rule)


class Money(Shown):
    def test_an_untouched_balance(self):
        a = self.account()
        self.assertEqual({k: D(a[k]) for k in ("equity", "available", "committed", "invested", "gross", "charges", "open_gross", "open_charges", "total", "fall")},
                         {"equity": D(500000), "available": D(500000), **{k: D(0) for k in ("committed", "invested", "gross", "charges", "open_gross", "open_charges", "total", "fall")}})
        self.assertEqual((a["return_pct"], a["open"], a["closed"]), (0.0, 0, 0))

    def test_open_and_closed_trades_add_up_to_the_balance(self):
        for name in ("AAA", "BBB"):
            self.event(name)
        self.snap(at(10, 30, 32), books={"AAA": 100, "BBB": 100})
        self.snap(at(10, 31, 2), books={"AAA": 99.5, "BBB": 100.5})          # the first is stopped, the second runs
        a, one, two = self.account(), self.pos(symbol="AAA"), self.pos(symbol="BBB")
        self.assertEqual((a["closed"], a["open"], one["status"], two["status"]), (1, 1, "closed", "open"))
        self.assertEqual((D(a["gross"]), D(a["charges"]), D(a["realised"])), (D(one["gross"]), D(json.loads(one["charges"])["total"]), D(one["net"])))
        self.assertEqual(D(a["open_gross"]), two["qty"] * (D("100.48") - D(two["entry"])))               # marked at the bid, the side it can be sold at
        self.assertEqual(D(a["open_gross"]) - D(a["open_charges"]), D(a["unrealised"]))
        self.assertEqual(D(a["total"]), D(a["realised"]) + D(a["unrealised"]))
        self.assertEqual(D(a["equity"]), 500000 + D(a["total"]))
        self.assertEqual(D(a["invested"]), two["qty"] * D(two["entry"]))
        self.assertEqual(D(a["available"]) + D(a["committed"]), 500000 + D(a["realised"]))
        self.assertAlmostEqual(a["return_pct"], float(D(a["total"]) / 5000), places=3)
        self.assertGreaterEqual(D(a["fall"]), -D(a["total"]))
        p = next(p for p in self.doc()["positions"] if p["rule"] == "follow_a")
        self.assertEqual((p["net_now"], p["gross_now"]), (a["unrealised"], a["open_gross"]))

    def test_without_a_price_the_result_is_unknown_and_not_zero(self):
        self.enter()
        self.snap(at(10, 31, 2), None)
        a, p = self.account(), next(p for p in self.doc()["positions"] if p["rule"] == "follow_a")
        self.assertEqual([a[k] for k in ("equity", "unrealised", "open_gross", "open_charges", "total", "return_pct")], [None] * 6)
        self.assertEqual((a["unmarked"], a["open"], p["mark_ok"], p["net_now"], p["gross_now"]), (1, 1, False, None, None))
        self.assertGreater(D(a["committed"]), 0)                             # what is set aside is known all the same

    def test_the_largest_fall_starts_at_the_highest_balance(self):
        self.assertEqual(V._fall(D(100), ["110", "95", "120", "101"]), D(19))
        self.assertEqual(V._fall(D(100), ["90"]), D(10))
        self.assertEqual(V._fall(D(100), []), D(0))


class Decisions(Shown):
    def test_what_became_of_each_alert_and_why(self):
        self.event("AAA")
        self.event("BBB")
        self.event("CCC", seen=61)
        self.event("DDD", tier="watch")
        self.snap(at(10, 30, 32), books={"AAA": 100, "BBB": None})
        self.engine.tick(at(10, 31, 20))
        c = self.doc()["comparison"]["judged"]
        self.assertEqual({k: c["follow_a"][k] for k in ("taken", "skipped", "waiting", "unresolved")}, {"taken": 1, "skipped": 2, "waiting": 0, "unresolved": 0})
        self.assertEqual(sorted(c["follow_a"]["why"]), [["no quote for the stock", 1], ["the alert came late", 1]])
        self.assertEqual(dict(c["smooth_run"]["why"]), {"a clue was missing": 2, "the alert came late": 1})
        self.assertEqual(set(c), set(R.STRATEGIES))

    def test_every_reason_the_bot_can_give_has_plain_words(self):
        codes = {"size_" + k for k in ("risk", "allocation", "exposure", "cash", "liquidity")} | {s.clue.name for s in R.STRATEGIES.values() if s.clue}
        for node in ast.walk(ast.parse((T.PKG / "bigbot.py").read_text())):
            if isinstance(node, ast.Call) and getattr(node.func, "id", "") == "Reason" and node.args and isinstance(node.args[0], ast.Constant):
                codes.add(node.args[0].value)
        self.assertGreater(len(codes), 30)
        self.assertEqual({c for c in codes if c not in V.WHY} - {"before_start", "waiting", "entered"}, set())      # the first is not shown, the others are no refusals

    def test_codes_with_the_same_words_are_counted_together(self):
        self.assertEqual(V._words({"no_row": 1, "depth": 5, "size_liquidity": 2, "new_code": 3}), [["too little in the order book", 7], ["new_code", 3], ["no quote for the stock", 1]])
        self.assertEqual(V._words({}), [])

    def test_alerts_from_before_the_start_are_not_part_of_the_session(self):
        self.event("OLD", captured_at=at(8, 0), first_seen=at(8, 0))
        self.event("AAA")
        doc = self.doc()
        self.assertEqual([a["symbol"] for a in doc["alerts"]], ["AAA"])
        self.assertEqual((doc["comparison"]["judged"]["follow_a"]["skipped"], doc["comparison"]["judged"]["follow_a"]["waiting"]), (0, 1))


class Trades(Shown):
    def trade(self, symbol="AAA", price=99.5, h=10, m=30):
        self.event(symbol, h=h, m=m)
        self.snap(at(h, m, 32), 100, symbol)
        self.snap(at(h, m + 1, 2), price, symbol)
        return self.pos(symbol=symbol)

    def test_a_closed_trade_shows_entry_trigger_and_exit_apart(self):
        p = self.trade()
        t = next(t for t in self.doc()["trades"] if t["rule"] == "follow_a")
        self.assertEqual((t["entry"], t["trigger_price"], t["exit"], t["how"]), ("100.05", "99.5", "99.46", "stop"))
        self.assertEqual((t["entry_at"], t["trigger_at"], t["exit_at"]), (p["entry_at"], p["trigger_at"], p["exit_at"]))
        self.assertTrue(p["entry_at"] < p["trigger_at"] <= p["exit_at"])
        self.assertAlmostEqual(float(D(t["gross"]) - D(str(t["charges"]["total"]))), float(D(t["net"])), places=2)
        self.assertAlmostEqual(sum(float(v) for k, v in t["charges"].items() if k != "total"), float(t["charges"]["total"]), delta=.01)       # rounded once per leg
        head, *lines = V.export("trades", self.rt)["csv"].splitlines()
        self.assertIn("trigger_at", head.split(","))
        self.assertEqual(len(lines), len(self.doc()["trades"]))

    def test_a_time_exit_is_counted_as_a_gain_or_a_loss(self):
        for name, last in (("UPP", 100.6), ("DNN", 100.0)):
            self.setUp()
            self.event(name)
            for k in range(0, 121):
                self.snap(at(10, 30, 32) + 30 * k, last if k > 1 else 100, name)
            r = self.doc(now=at(11, 31))["comparison"]["rules"]["follow_a"]
            self.assertEqual((r["exits"], r["time_gain"], r["time_loss"]), ({"time": 1}, int(last > 100.5), int(last < 100.5)), name)

    def test_the_table_over_all_sessions_notices_the_next_closed_trade(self):
        self.trade()
        first = self.doc()["all_sessions"]
        self.assertEqual((first["rules"]["follow_a"]["n"], first["sessions"]), (1, 1))
        with mock.patch.object(V, "_closed", side_effect=AssertionError("read again although nothing has closed")), self.store.reading() as db:
            self.assertEqual(V._all_sessions(db, self.rt)["rules"]["follow_a"]["n"], 1)
        self.trade("BBB", h=10, m=45)
        doc = self.doc(now=at(10, 47))["all_sessions"]
        self.assertEqual(doc["rules"]["follow_a"]["n"], 2)
        self.assertEqual([(x["name"], x["rules"]["follow_a"]["n"]) for x in doc["by_stock"]], [("AAA", 1), ("BBB", 1)])
        self.assertEqual([(x["name"], x["rules"]["follow_a"]["n"]) for x in doc["by_day"]], [(T.DAY, 2)])
        self.assertEqual(D(doc["by_day"][0]["rules"]["follow_a"]["net"]), sum(D(p["net"]) for p in self.rows("positions", "experiment='follow_a'")))

    def test_long_lists_are_cut_but_not_the_file(self):
        rows = [{"day": f"2026-12-{d:02d}", "symbol": f"S{d % 7}", "rule": "follow_a", "net": "1"} for d in range(1, 29)]
        self.assertEqual([x["name"] for x in V._split(rows, "day", 3)], ["2026-12-28", "2026-12-27", "2026-12-26"])        # the newest days
        self.assertEqual([x["rules"]["follow_a"] for x in V._split(rows, "symbol", 2)], [{"n": 4, "net": "4"}] * 2)

    def test_the_chart_tells_alert_trigger_and_fill_apart(self):
        p = self.trade()
        blank = V.trade_path(p["id"], self.rt)
        self.assertEqual((blank["points"], [m["kind"] for m in blank["marks"]]), ([], ["alert", "fill", "trigger", "fill"]))      # no recorder: the marks alone
        self.assertEqual([D(m["price"]) for m in blank["marks"]], [D(100), D("100.05"), D("99.5"), D("99.46")])
        self.assertEqual([m["at"] for m in blank["marks"]], [p["first_seen"], p["entry_at"], p["trigger_at"], p["exit_at"]])
        tap.set_enabled(True, self.rt)
        db = tap._open(self.rt)
        with db:
            for m, s, px in ((28, 2, 1), (30, 2, 100), (30, 32, 100), (31, 2, 99.5), (31, 32, 99), (40, 2, 5)):
                db.execute("INSERT INTO quotes(symbol,t,received_at,ltp,bids,asks) VALUES('AAA',?,?,?,?,?)",
                           (at(10, m, s), at(10, m, s) + 1.5, px, json.dumps([[px - .02, 9]]), json.dumps([[px + .02, 9]]) if px != 99 else "[]"))
            db.execute("INSERT INTO quotes(symbol,t,received_at,ltp,bids,asks) VALUES('BBB',?,?,7,'[]','[]')", (at(10, 30, 32), at(10, 30, 33)))
        db.close()
        path = V.trade_path(p["id"], self.rt)
        self.assertEqual([x[1] for x in path["points"]], [100.0, 100.0, 99.5, 99.0])                        # a minute before the alert to a minute after the exit, this stock only
        self.assertEqual((path["points"][1], path["points"][3][3]), ([at(10, 30, 32) + 1.5, 100.0, 99.98, 100.02], None))      # no seller: unknown, not zero
        self.assertEqual((path["stop"], path["target"], path["side"], path["rule"]), ("99.74", "101.06", 1, "follow_a"))
        for bad in (0, 10 ** 6):
            with self.assertRaises(ValueError):
                V.trade_path(bad, self.rt)

    def test_a_waiting_entry_has_no_chart(self):
        self.event()
        with self.assertRaises(ValueError):
            V.trade_path(self.pos()["id"], self.rt)


if __name__ == "__main__":
    unittest.main()
