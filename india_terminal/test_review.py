"""The review of closed trades and signals. Run: python -m unittest india_terminal.test_review"""
import json
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import intraday, review
from .ledger import Ledger
from .market import IST

T0 = datetime(2026, 12, 1, 10, 0, tzinfo=IST)


def trade(k=0, entry=100.0, exit=102.0, qty=10, charges=5.0, **more):
    opened = T0 + timedelta(days=k)
    sign = -1 if more.get("side") == "SHORT" else 1
    return {"symbol": f"S{k}", "strategy": "EMA 9/21", "product": "CNC", "qty": qty, "entry": entry, "exit": exit, "stop": 98.0, "target": 106.0,
            "opened": opened.isoformat(), "closed": (opened + timedelta(minutes=30)).isoformat(), "reason": "target", "charges": charges,
            "net": sign * (exit - entry) * qty - charges, **more}


class Review(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.ledger = Ledger(Path(tmp.name) / "t.db")

    def keep(self, *trades, book="closed"):
        with self.ledger.tx() as db:
            for t in trades:
                if book == "closed":
                    db.execute("INSERT INTO closed(data) VALUES(?)", (json.dumps(t),))
                else:
                    db.execute("INSERT INTO intraday_trades(run,data) VALUES('x',?)", (json.dumps(t),))

    def test_an_empty_account(self):
        got = review.review(self.ledger)
        self.assertEqual((got["of"], got["total"]["trades"], got["total"]["average"], got["costs"]["nothing_left"]), (0, 0, None, None))
        self.assertEqual(review.signals(self.ledger), [])

    def test_groups_filters_and_both_books(self):
        intraday.start(self.ledger, 200_000.0, True, T0)
        self.keep(trade(0), trade(1, exit=98.0, reason="stop"), trade(2, closed=(T0 + timedelta(days=5)).isoformat()))
        short = {**trade(3, side="SHORT", exit=97.0, stop=101.0, target=97.0), "why": "target"}
        del short["reason"], short["product"]
        self.keep(short, book="intraday")
        got = review.review(self.ledger)
        self.assertEqual((got["of"], got["total"]["trades"], got["total"]["won"], got["total"]["enough"]), (4, 4, 3, False))
        self.assertAlmostEqual(got["total"]["gross"], 20 - 20 + 20 + 30)
        self.assertAlmostEqual(got["total"]["net"], got["total"]["gross"] - 20)
        self.assertEqual([(g["value"], g["trades"]) for g in got["by"]["held"]], [("overnight", 1), ("same day", 3)])
        self.assertEqual([(g["value"], g["trades"]) for g in got["by"]["side"]], [("LONG", 3), ("SHORT", 1)])
        self.assertEqual(review.review(self.ledger, {"book": "Intraday book"})["total"]["trades"], 1)
        self.assertEqual(review.review(self.ledger, {"from": "2026-12-02", "to": "2026-12-04"})["total"]["trades"], 2)
        self.assertEqual(review.review(self.ledger, {"side": "SHORT"})["options"]["side"], ["LONG", "SHORT"])
        with self.assertRaisesRegex(ValueError, "Unknown filter"):
            review.review(self.ledger, {"colour": "red"})

    def test_the_planned_reward(self):
        # Rs 60 to gain and Rs 20 to lose, less and plus Rs 5 of charges
        self.assertEqual(review._reward(trade(), 1), "2 or more")
        self.assertEqual(review._reward(trade(charges=20.0), 1), "1 to 1.5")
        self.assertEqual(review._reward({**trade(), "stop": None}, 1), "unknown")

    def test_worse_prices(self):
        self.keep(trade(0, exit=110.0, charges=0.0))
        got = review.review(self.ledger)["costs"]
        self.assertAlmostEqual(dict(map(tuple, got["worse"]))[.001], 100 - 2.1)
        self.assertAlmostEqual(got["nothing_left"], 100 / 2100)

    def test_enough_needs_trades_and_days(self):
        self.keep(*(trade(0) for _ in range(25)))
        self.assertFalse(review.review(self.ledger)["total"]["enough"])
        self.keep(*(trade(k) for k in range(5)))
        self.assertTrue(review.review(self.ledger)["total"]["enough"])

    def test_the_largest_fall(self):
        self.assertEqual(review.fall([100, 120, 90, 130, 104]), {"amount": 30, "share": 30 / 120})
        self.keep(trade(0, exit=1100.0, charges=0.0), trade(1, exit=0.0, charges=0.0))
        self.assertAlmostEqual(review.review(self.ledger)["falls"]["closed_trades"]["amount"], 1000)

    def test_what_became_of_each_signal(self):
        steps = [("Signal", "A", {"strategy": "EMA 9/21"}), ("Signal", "B", {"strategy": "x"}), ("DebateResult", "A", {"conviction": 8}),
                 ("RiskDecision", "A", {"vetoes": [], "qty": 5}), ("EntryPaused", "B", {"strategy": "x"}), ("Signal", "A", {"strategy": "y"}),
                 ("IntradaySkipped", "C", {"EMA 9/21 short": "SECTOR_CAP,DAILY_CAP"}), ("IntradayDebate", "C", {"conviction": 3}),
                 ("IntradayDecision", "C", {"strategy": "Short failed rally", "side": "SHORT", "vetoes": ["AI"], "qty": 0})]
        with self.ledger.tx() as db:
            for kind, symbol, detail in steps:
                self.ledger.event(db, T0, kind, symbol, detail)
        got = [(r["symbol"], r["strategy"], r["side"], r["outcome"], r["why"], r["ai"]) for r in review.signals(self.ledger)]
        self.assertEqual(got, [("A", "EMA 9/21", "LONG", "traded", "", 8), ("B", "x", "LONG", "paused", "", None), ("A", "y", "LONG", "not finished", "", None),
                               ("C", "EMA 9/21", "SHORT", "refused", "SECTOR_CAP, DAILY_CAP", None), ("C", "Short failed rally", "SHORT", "refused", "AI", 3)])

    def test_the_ai_against_the_rules(self):
        """Both its yes and its no are followed as planned, whatever a limit said afterwards."""
        plan = {"entry": 100.0, "stop": 98.0, "target": 104.0, "product": "MIS", "expires": (T0 + timedelta(hours=3)).isoformat()}
        said = {"UP": ("APPROVE", 8, []), "DOWN": ("APPROVE", 7, ["SESSION"]), "NO": ("REJECT", 3, ["DEBATE"]), "UNSURE": ("APPROVE", 5, ["DEBATE"]), "EARLY": (None, 0, ["SECTOR_CAP"])}
        with self.ledger.tx() as db:
            for symbol, (verdict, conviction, vetoes) in said.items():
                self.ledger.event(db, T0, "Signal", symbol, {"strategy": "EMA 9/21"})
                self.ledger.event(db, T0, "TradeIntent", symbol, plan)
                if verdict:
                    self.ledger.event(db, T0, "DebateResult", symbol, {"verdict": verdict, "conviction": conviction})
                self.ledger.event(db, T0, "RiskDecision", symbol, {"vetoes": vetoes})
        ends = {"UP": 104.5, "DOWN": 97.0, "NO": 97.0, "UNSURE": 104.5, "EARLY": 97.0}
        t = T0.timestamp() + 60
        bars = lambda symbol, interval, limit: [{"t": t, "o": 100.0, "h": max(100.5, ends[symbol]), "l": min(99.5, ends[symbol]), "c": ends[symbol], "v": 1.0}]
        with patch("india_terminal.service.records", bars):
            found = review.refused(self.ledger, T0 + timedelta(days=1))
        self.assertEqual([(found["ai"][k]["ended"], found["ai"][k]["won"]) for k in ("approved", "rejected", "all")], [(2, 1), (2, 1), (4, 2)])
        self.assertFalse(found["ai"]["enough"])
        self.assertEqual(found["all"]["signals"], 4)         # everything refused, also what the AI never saw


if __name__ == "__main__":
    unittest.main()
