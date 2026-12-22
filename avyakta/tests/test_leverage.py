"""Intraday leverage (Zerodha's published MIS margin): at 5x, ₹20,000 of money buys ₹1,00,000 of shares. It lowers the
money blocked, never the size: a company is at most 15% of NAV in shares (₹1,50,000 of ₹10 lakh), so at 5x it blocks
₹30,000 and the free money buys more companies (owner's rule, 1 Dec 2026). Paper ledger and fleet here; the real-money
mirror's leverage is tested in test_live_trading.py. No broker, no network."""
import json
import os
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))



def _stub_missing(*names):
    """The app's own venv has the numeric libraries; a bare test box gets stubs (the code under test never calls them)."""
    import importlib
    for name in names:
        try:
            importlib.import_module(name)
        except ImportError:
            sys.modules[name] = mock.MagicMock()


_stub_missing("numpy", "pandas", "scipy", "scipy.stats", "scipy.optimize", "sklearn")
import test_paper_directions as T                                          # noqa: E402
from india_terminal import leverage                                        # noqa: E402
from india_terminal.market import CONFIG                                   # noqa: E402

NAV0 = CONFIG["risk"]["initial_nav"]


from feature_switches import single_pot                                # noqa: E402

setUpModule, tearDownModule = single_pot()   # one account for every position; the two books are tested in test_books

class PaperLedger(T.Base):
    def pos(self):
        return self.report()["positions"][0]

    def test_intraday_long_buys_a_company_s_share_and_blocks_a_fifth(self):
        self.assertEqual(self.enter(T.long_proposal(), mkt=T.market(leverage=5.0)), "APPROVED")
        p, r = self.pos(), self.report()
        self.assertEqual((p["qty"], p["leverage"]), (150, 5.0))                  # ₹1,50,000 of shares, not ₹7,50,000
        self.assertAlmostEqual(p["margin"], 30_000)                              # only ₹30,000 is blocked
        self.assertAlmostEqual(r["cash"], NAV0 - 30_000 - p["entry_fee"])
        self.assertAlmostEqual(r["nav"], NAV0 - p["entry_fee"])
        self.assertAlmostEqual(r["margin_used"], 30_000)
        self.assertAlmostEqual(r["exposure"], 150_000)

    def test_the_free_money_buys_more_companies(self):
        # The money rule on its own: the open-risk cap (1 Dec 2026, tested in test_brackets) is switched off here.
        held = []
        with mock.patch.dict(CONFIG["brackets"], {"open_risk_cap": None}):
            for i in range(40):
                res = self.enter(T.long_proposal(symbol=f"S{i:02d}", bar_time=i),
                                 mkt=T.market(leverage=5.0, sector=f"X{i}", max_correlation=0.1))
                if res != "APPROVED":
                    break
                held.append(f"S{i:02d}")
        r = self.report()
        self.assertGreaterEqual(len(held), 33)                                   # far more than 7: ₹10 lakh / ₹30,000
        self.assertTrue(set(res.split(",")) & {"MARGIN", "OPEN_CAP"})           # stopped by the money, not by a count of 7
        self.assertLessEqual(r["margin_used"] + sum(p["entry_fee"] for p in r["positions"]), NAV0)
        self.assertTrue(all(p["qty"] * p["entry"] <= 150_000 for p in r["positions"]))

    def test_free_money_never_forces_a_buy(self):
        reject = {"verdict": "REJECT", "conviction": 2}
        self.assertIn("DEBATE", self.enter(T.long_proposal(), decision=reject, mkt=T.market(leverage=5.0)))
        self.assertIn("MARKET_CONTROLS", self.enter(T.long_proposal(bar_time=2), mkt=T.market(leverage=5.0, exclusions=["stale_daily_history"])))
        self.assertEqual(self.report()["positions"], [])                         # ₹10 lakh free, nothing bought

    def test_without_leverage_the_position_cap_binds_on_the_full_value(self):
        self.assertEqual(self.enter(T.long_proposal()), "APPROVED")
        p, r = self.pos(), self.report()
        self.assertEqual((p["qty"], p["leverage"]), (150, 1.0))                  # 15 % of ₹10 lakh at ₹1,000
        self.assertAlmostEqual(r["cash"], NAV0 - 150_000 - p["entry_fee"])

    def test_delivery_is_never_leveraged(self):
        self.assertEqual(self.enter(T.long_proposal(product="CNC"), mkt=T.market(leverage=5.0)), "APPROVED")
        self.assertEqual((self.pos()["qty"], self.pos()["leverage"]), (150, 1.0))

    def test_profit_and_loss_are_on_the_whole_position(self):
        self.enter(T.long_proposal(), mkt=T.market(leverage=5.0))
        fee = self.pos()["entry_fee"]
        self.tick(1005, 1035, 1004, 1030)                                        # target 1030 reached
        r = self.report()
        self.assertEqual(r["positions"], [])
        t = r["trades"][0]
        self.assertAlmostEqual(t["gross"], 30.0 * 150)
        self.assertAlmostEqual(r["cash"], NAV0 + t["net"])
        self.assertAlmostEqual(t["charges"] - fee, t["exit_fee"])

    def test_short_blocks_its_margin_and_marks_correctly(self):
        self.assertEqual(self.enter(T.short_proposal(), mkt=T.market(leverage=5.0)), "APPROVED")
        p = self.pos()
        self.tick(1000, 1002, 995, 996)                                          # price falls ₹4: a short gains
        r = self.report()
        self.assertAlmostEqual(r["cash"], NAV0 - p["qty"] * 1000.0 / 5 - p["entry_fee"])
        self.assertAlmostEqual(r["nav"], NAV0 - p["entry_fee"] + 4.0 * p["qty"])

    def test_twenty_thousand_rupees_buys_a_lakh_at_5x(self):
        p = T.long_proposal(manual_inr=20_000.0)
        self.assertEqual(self.enter(p, mkt=T.market(leverage=5.0)), "APPROVED")
        self.assertEqual(self.pos()["qty"], 100)                                 # ₹1,00,000 of a ₹1,000 share
        self.assertAlmostEqual(self.pos()["margin"], 20_000.0)

    def test_impossible_leverage_is_capped_or_ignored(self):
        from india_terminal.ledger import intraday_leverage
        self.assertEqual(intraday_leverage("MIS", 7), 5.0)
        for bad in (None, "x", 0.5, float("nan"), -3):
            self.assertEqual(intraday_leverage("MIS", bad), 1.0)
        self.assertEqual(intraday_leverage("CNC", 5), 1.0)

    def test_older_positions_without_leverage_keep_their_accounting(self):
        self.enter(T.long_proposal())
        with self.ledger.tx() as db:
            rec = json.loads(db.execute("SELECT data FROM positions").fetchone()[0])
            for k in ("leverage", "margin"):
                rec.pop(k)
            db.execute("UPDATE positions SET data=?", (json.dumps(rec),))
        r = self.report()
        self.assertAlmostEqual(r["cash"], NAV0 - 150_000 - rec["entry_fee"])
        self.assertEqual(r["positions"][0]["leverage"], 1.0)


class ZerodhaList(unittest.TestCase):
    def write(self, checked, records):
        doc = {"provider": "Zerodha", "product": "MIS", "source_url": leverage.SOURCE_URL, "checked_at": checked.isoformat(),
               "records": records}
        self.path.write_text(json.dumps(doc))

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "m.json"
        self.env = mock.patch.dict(os.environ, {"ZILLERS_MARGIN_CACHE": str(self.path)})
        self.env.start()

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def test_leverage_per_stock_from_a_fresh_list(self):
        self.write(datetime.now(timezone.utc), {"SBIN": {"margin_percent": 20, "leverage": 5},
                                               "ABC": {"margin_percent": 22.98, "leverage": 4.35},
                                               "LOW": {"margin_percent": 50, "leverage": 2}})
        self.assertEqual(leverage.intraday("SBIN"), 5.0)
        self.assertEqual(leverage.intraday("abc"), 4.35)
        self.assertEqual(leverage.intraday("LOW"), 1.0)                          # 3x or less: not on the intraday list
        self.assertEqual(leverage.intraday("NOPE"), 1.0)

    def test_stale_list_means_no_leverage(self):
        self.write(datetime.now(timezone.utc) - timedelta(hours=30), {"SBIN": {"margin_percent": 20, "leverage": 5}})
        self.assertEqual(leverage.intraday("SBIN"), 1.0)


class FleetUse(unittest.TestCase):
    def test_switch_and_affordable_picks(self):
        from india_terminal import fleet
        store = {"entries.json": {}, "live_trading.json": {"capital_inr": 500, "slots": 2, "affordable_picks": 5}}
        rows = [{"symbol": "MID", "price": 1000, "tier": "POTENTIAL"}, {"symbol": "BIG", "price": 1300, "tier": "POTENTIAL"},
                {"symbol": "CHEAP", "price": 200, "tier": "POTENTIAL"}]
        with mock.patch.object(fleet.service, "read", lambda name, default=None: store.get(name, default)), \
                mock.patch.object(fleet.leverage, "table", lambda st=None: {"MID": 5.0, "BIG": 5.0, "CHEAP": 5.0}):
            self.assertEqual(fleet.paper_leverage("MID"), 5.0)
            self.assertEqual([r["symbol"] for r in fleet.affordable_picks(rows, set())], ["MID", "CHEAP"])   # ₹250 x 5
            store["live_trading.json"]["max_leverage"] = 2
            self.assertEqual([r["symbol"] for r in fleet.affordable_picks(rows, set())], ["CHEAP"])
            store["live_trading.json"]["leverage"] = False
            self.assertEqual([r["symbol"] for r in fleet.affordable_picks(rows, set())], ["CHEAP"])
            store["entries.json"] = {"leverage": False}
            self.assertEqual(fleet.paper_leverage("MID"), 1.0)


if __name__ == "__main__":
    unittest.main()
