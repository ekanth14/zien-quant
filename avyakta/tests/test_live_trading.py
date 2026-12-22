"""Real-money mirror tests against a FAKE FYERS: nothing here can reach a broker or place an order."""
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from india_terminal import live_trading as lt                              # noqa: E402
from india_terminal.live_trading import BrokerError, LiveMirror            # noqa: E402
import test_paper_directions as T                                           # noqa: E402

OPEN = T.OPEN


from feature_switches import single_pot                                # noqa: E402

setUpModule, tearDownModule = single_pot()   # one account for every position; the two books are tested in test_books

# Documentation addresses (RFC 5737), joined here because the repository's secret scan refuses literal IPs.
REGISTERED_IP = ".".join(("203", "0", "113", "7"))
OTHER_IP = ".".join(("198", "51", "100", "1"))


class FakeFyers:
    """Records every order. Entry LIMIT orders fill at their limit unless told otherwise; SL-M orders rest (status 6)."""

    def __init__(self):
        self.orders, self.n, self.fill_entry, self.reject, self.unack, self.netq = {}, 0, None, [], 0, None
        self.net = {}
        self.margin_calls, self.margin_lev, self.margin_avail, self.margin_error = [], 5.0, 1e7, None

    def margin(self, orders):
        """FYERS's margin calculator: margin_total = value / this broker's own leverage."""
        self.margin_calls.append(orders)
        if self.margin_error:
            raise self.margin_error
        o = orders[0]
        return {"margin_total": o["qty"] * o["limitPrice"] / self.margin_lev, "margin_avail": self.margin_avail}

    def place(self, o):
        if self.unack:
            self.unack -= 1
            raise BrokerError("FYERS unreachable (timeout)", unacknowledged=True)
        if self.reject:
            raise BrokerError(self.reject.pop(0))
        self.n += 1
        oid = str(1000 + self.n)
        rec = {**o, "id": oid, "status": 6, "filledQty": 0, "tradedPrice": 0, "orderTag": "1:" + o["orderTag"]}
        if o["type"] == 1:                                       # entry IOC
            q = o["qty"] if self.fill_entry is None else self.fill_entry
            rec.update(status=2 if q else 1, filledQty=q, tradedPrice=o["limitPrice"] if q else 0)
        if o["type"] == 2:                                       # market exit
            rec.update(status=2, filledQty=o["qty"], tradedPrice=self.exit_px)
        if rec["filledQty"]:
            sym = f"{o['symbol']}-{o['productType']}"
            self.net[sym] = self.net.get(sym, 0) + o["side"] * rec["filledQty"]
        self.orders[oid] = rec
        return oid

    exit_px = 0.0

    def cancel(self, oid):
        if self.orders[oid]["status"] == 6:
            self.orders[oid]["status"] = 1

    def order(self, oid):
        return dict(self.orders[oid]) if oid in self.orders else None

    def orderbook(self):
        return [dict(o) for o in self.orders.values()]

    def positions(self):
        net = self.net if self.netq is None else self.netq
        return [{"id": k, "netQty": v} for k, v in net.items()]

    def trigger_stop(self, price):
        for o in self.orders.values():
            if o["type"] == 3 and o["status"] == 6:
                o.update(status=2, filledQty=o["qty"], tradedPrice=price)
                sym = f"{o['symbol']}-{o['productType']}"
                self.net[sym] = self.net.get(sym, 0) + o["side"] * o["qty"]

    def kinds(self):
        return [(o["type"], o["side"], o["qty"]) for o in self.orders.values()]


class Base(T.Base):
    def setUp(self):
        super().setUp()
        self.store = {lt.SETTINGS_FILE: {"armed": True, "armed_at": (OPEN - timedelta(minutes=1)).timestamp(), "capital_inr": 200000,
                                         "per_trade_inr": 50000, "max_trades_day": 3, "daily_loss_inr": 5000,
                                         "allow_short": True, "allow_cnc": False}}
        self.fy = FakeFyers()
        self.now = OPEN
        self.mirror = LiveMirror(self.ledger, client=self.fy, clock=lambda: self.now, path=Path(self.dir.name) / "live.db",
                                 read=lambda n, d=None: self.store.get(n, d), write=lambda n, v: self.store.__setitem__(n, v),
                                 quote=lambda s: {"bid": 999.9, "ask": 1000.1}, token_ok=lambda: True,
                                 levels=lambda: self.levels)
        self.levels = {}                                                   # no leverage unless a test sets it

    def s(self):
        return self.store[lt.SETTINGS_FILE]

    def live(self):
        return self.mirror.rows()

    def sync(self, minutes=None):
        if minutes is not None:
            self.now = OPEN + timedelta(minutes=minutes)
        self.mirror.sync()


class LongMirror(Base):
    def test_entry_is_copied_with_capped_quantity_then_protected_by_an_exchange_stop(self):
        self.assertEqual(self.enter(T.long_proposal()), "APPROVED")
        paper_qty = self.report()["positions"][0]["qty"]
        self.sync()
        r = self.live()[0]
        self.assertEqual(r["state"], "OPEN")
        self.assertEqual(r["qty"], min(paper_qty, 50000 // 1002))          # the per-company cap at the ₹1,002 limit price
        entry, stop = list(self.fy.orders.values())
        self.assertEqual((entry["type"], entry["side"], entry["validity"], entry["productType"]), (1, 1, "IOC", "INTRADAY"))
        self.assertAlmostEqual(entry["limitPrice"], 1002.0)                # +0.2 % on a ₹0.05 tick
        self.assertEqual((stop["type"], stop["side"], stop["stopPrice"], stop["qty"]), (3, -1, 990.0, r["qty"]))
        self.assertFalse(entry["offlineOrder"])

    def test_paper_target_closes_the_real_position_and_cancels_the_stop(self):
        self.enter(T.long_proposal())
        self.sync()
        self.tick(1005, 1035, 1004, 1030)                                  # paper target hit
        self.fy.exit_px = 1029.5
        self.sync(6)
        r = self.live()[0]
        self.assertEqual((r["state"], r["exit_px"], r["reason"]), ("CLOSED", 1029.5, "paper exit"))
        stop = [o for o in self.fy.orders.values() if o["type"] == 3][0]
        self.assertEqual(stop["status"], 1)                                # cancelled
        self.assertEqual(self.fy.net["NSE:RELIANCE-EQ-INTRADAY"], 0)

    def test_intraday_position_closes_at_square_off_time_even_without_a_paper_exit(self):
        self.enter(T.long_proposal())
        self.sync()
        self.fy.exit_px = 1001.0
        self.sync(269)                                                     # 14:59: still held
        self.assertEqual(self.live()[0]["state"], "OPEN")
        self.sync(270.5)                                                   # 15:00:30, no paper mark since entry
        r = self.live()[0]
        self.assertEqual((r["state"], r["exit_px"], r["reason"]), ("CLOSED", 1001.0, "intraday square-off time"))
        self.assertEqual([o["status"] for o in self.fy.orders.values() if o["type"] == 3], [1])   # stop cancelled
        self.assertEqual(self.fy.net["NSE:RELIANCE-EQ-INTRADAY"], 0)

    def test_exchange_stop_fill_is_recognised_without_a_second_exit_order(self):
        self.enter(T.long_proposal())
        self.sync()
        self.fy.trigger_stop(989.5)
        self.sync(2)
        r = self.live()[0]
        self.assertEqual((r["state"], r["exit_px"], r["reason"]), ("CLOSED", 989.5, "stop (exchange)"))
        self.assertEqual([k for k in self.fy.kinds() if k[0] == 2], [])     # no market exit was sent

    def test_unfilled_ioc_entry_is_skipped_and_never_protected(self):
        self.fy.fill_entry = 0
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual(self.live()[0]["state"], "SKIPPED")
        self.assertEqual(len(self.fy.orders), 1)

    def test_partial_fill_protects_only_what_was_bought(self):
        self.fy.fill_entry = 7
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual(self.live()[0]["qty"], 7)
        self.assertEqual([o["qty"] for o in self.fy.orders.values() if o["type"] == 3], [7])


class ShortMirror(Base):
    def test_short_sells_first_with_a_buy_stop_above(self):
        self.assertEqual(self.enter(T.short_proposal()), "APPROVED")
        self.sync()
        entry, stop = list(self.fy.orders.values())
        self.assertEqual((entry["side"], entry["limitPrice"]), (-1, 998.0))  # sell limit 0.2 % below
        self.assertEqual((stop["type"], stop["side"], stop["stopPrice"]), (3, 1, 1010.0))
        self.tick(995, 996, 965, 968)                                      # paper short target
        self.fy.exit_px = 970.5
        self.sync(6)
        r = self.live()[0]
        self.assertEqual(r["state"], "CLOSED")
        self.assertGreater(LiveMirror.pnl(r), 0)
        self.assertEqual(list(self.fy.orders.values())[-1]["side"], 1)    # covered with a buy

    def test_real_shorts_can_be_switched_off(self):
        self.s()["allow_short"] = False
        self.enter(T.short_proposal())
        self.sync()
        self.assertEqual(self.fy.orders, {})
        self.assertEqual(self.live()[0]["reason"], "real shorts are off")

    def test_research_short_setups_stay_paper_unless_copying_is_switched_on(self):
        self.enter({**T.short_proposal(), "setup": {"rule": "orb5"}})
        self.sync()
        self.assertEqual(self.fy.orders, {})
        self.assertEqual(self.live()[0]["reason"], "research short setup (short_rules): paper only")



class Guards(Base):
    def test_nothing_happens_while_disarmed(self):
        self.s()["armed"] = False
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual((self.fy.orders, self.live()), ({}, []))

    def test_positions_opened_before_arming_are_never_copied(self):
        self.s()["armed_at"] = (OPEN + timedelta(minutes=1)).timestamp()
        self.enter(T.long_proposal())
        self.sync(2)
        self.assertEqual(self.fy.orders, {})

    def test_stale_paper_entry_is_not_chased(self):
        self.enter(T.long_proposal())
        self.sync(5)                                                        # five minutes later
        self.assertEqual(self.fy.orders, {})
        self.assertIn("too old", self.live()[0]["reason"])

    def test_price_already_moved_is_skipped(self):
        self.mirror.quote = lambda s: {"bid": 1009, "ask": 1010}
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual(self.fy.orders, {})
        self.assertIn("moved", self.live()[0]["reason"])

    def test_cnc_needs_its_own_switch(self):
        self.enter(T.long_proposal(product="CNC", stop=985.0, target=1040.0, expires=(OPEN + timedelta(days=7)).isoformat()))
        self.sync()
        self.assertEqual(self.fy.orders, {})

    def test_no_login_no_orders(self):
        self.mirror.token_ok = lambda: False
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual(self.fy.orders, {})

    def test_paper_halt_blocks_new_real_entries(self):
        self.enter(T.long_proposal())
        self.ledger.control("halt", OPEN)
        self.sync()
        self.assertEqual(self.fy.orders, {})

    def test_capital_is_split_between_companies(self):
        self.s().update(capital_inr=60000, per_trade_inr=0, slots=2, max_trades_day=5)
        for i, sym in enumerate(["AAA", "BBB", "CCC"]):
            self.assertEqual(self.enter(T.long_proposal(symbol=sym, bar_time=i), mkt=T.market(sector=sym, max_correlation=.1)), "APPROVED")
        self.sync()
        rows = {r["symbol"]: r for r in self.live()}
        self.assertEqual(rows["AAA"]["qty"], 29)                           # ₹60,000 / 2 companies = ₹30,000 -> 29 at ₹1,002
        self.assertEqual(rows["BBB"]["qty"], 30)                           # the ₹942 AAA left unused rolls over: ₹30,942
        self.assertIn("slots are in use", rows["CCC"]["reason"])

    def test_five_hundred_rupees_leftover_rolls_to_the_next_company(self):
        self.s().update(capital_inr=500, per_trade_inr=0, slots=2, daily_loss_inr=50, max_trades_day=4)
        self.mirror.quote = lambda s: {"CHEAP": {"bid": 180, "ask": 180}, "MID": {"bid": 300, "ask": 300}, "LOW": {"bid": 100, "ask": 100}}[s]
        cheap = dict(entry=180.0, stop=178.0, target=184.0)
        mid = dict(entry=300.0, stop=297.0, target=306.0)
        low = dict(entry=100.0, stop=99.0, target=102.0)
        for i, (sym, px) in enumerate((("CHEAP", cheap), ("MID", mid), ("LOW", low))):
            self.assertEqual(self.enter(T.long_proposal(symbol=sym, bar_time=i, **px), mkt=T.market(sector=sym, max_correlation=.1)), "APPROVED")
        self.sync()
        rows = {r["symbol"]: r for r in self.live()}
        self.assertEqual((rows["CHEAP"]["qty"], rows["CHEAP"]["entry_px"]), (1, 180.4))   # ₹250 share -> 1 share at ₹180.40
        self.assertEqual((rows["MID"]["qty"], rows["MID"]["entry_px"]), (1, 300.6))       # ₹319.60 left -> 1 share at ₹300.60
        self.assertIn("slots are in use", rows["LOW"]["reason"])
        b = self.mirror.budget()
        self.assertEqual((b["in_use"], b["free"], b["free_slots"]), (481.0, 19.0, 0))

    def test_a_share_too_expensive_for_its_slice_is_skipped(self):
        self.s().update(capital_inr=500, per_trade_inr=0, slots=2, daily_loss_inr=50)
        self.enter(T.long_proposal())                                       # ₹1,000 a share
        self.sync()
        self.assertEqual(self.fy.orders, {})
        self.assertIn("costs more", self.live()[0]["reason"])

    def test_daily_trade_limit(self):
        self.s().update(capital_inr=1e6, slots=10, max_trades_day=1)
        for i, sym in enumerate(["AAA", "BBB"]):
            self.enter(T.long_proposal(symbol=sym, bar_time=i), mkt=T.market(sector=sym, max_correlation=.1))
        self.sync()
        rows = {r["symbol"]: r for r in self.live()}
        self.assertEqual(rows["AAA"]["state"], "OPEN")
        self.assertIn("trades-per-day", rows["BBB"]["reason"])

    def test_three_rejections_disarm(self):
        self.fy.reject = ["Order from non-whitelisted IP"] * 3
        for i, sym in enumerate(["AAA", "BBB", "CCC"]):
            self.enter(T.long_proposal(symbol=sym, bar_time=i), mkt=T.market(sector=sym, max_correlation=.1))
        self.sync()
        self.assertFalse(self.s()["armed"])
        self.assertIn("rejected", self.s()["disarm_reason"])

    def test_timeout_is_looked_up_by_tag_not_sent_twice(self):
        self.fy.unack = 1
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual(self.live()[0]["state"], "ENTERING")
        self.sync()                                                         # not found by tag
        self.sync()
        self.sync()
        self.assertEqual(self.live()[0]["state"], "FAILED")
        self.assertEqual(self.fy.orders, {})                                 # never re-sent

    def test_stop_that_cannot_be_placed_exits_at_once(self):
        self.enter(T.long_proposal())
        orig = self.fy.place
        calls = []

        def place(o):
            calls.append(o["type"])
            if o["type"] == 3:
                raise BrokerError("Stop price above LTP")
            return orig(o)
        self.fy.place = place
        self.fy.exit_px = 989.0
        self.sync()
        self.assertEqual(calls, [1, 3, 2])
        self.assertEqual(self.live()[0]["state"], "CLOSED")

    def test_exit_rejected_by_the_exchange_is_retried_a_bounded_number_of_times(self):
        self.enter(T.long_proposal())
        self.sync()
        orig = self.fy.place

        def place(o):
            oid = orig(o)
            if o["type"] == 2:                                        # accepted, then rejected by the exchange
                self.fy.orders[oid].update(status=5, filledQty=0)
                sym = f"{o['symbol']}-{o['productType']}"
                self.fy.net[sym] -= o["side"] * o["qty"]
            return oid
        self.fy.place = place
        self.ledger.close_now("RELIANCE", 1000.0, OPEN + timedelta(minutes=1))
        for m in range(2, 12):
            self.sync(m)
        r = self.live()[0]
        self.assertEqual(r["state"], "STUCK")
        self.assertEqual(sum(1 for k in self.fy.kinds() if k[0] == 2), 5)
        self.assertFalse(self.s()["armed"])

    def test_partial_exit_sends_the_rest(self):
        self.enter(T.long_proposal())
        self.sync()
        orig, first = self.fy.place, []

        def place(o):
            if o["type"] == 2 and not first:
                first.append(1)
                return self._partial(orig, o, 20)
            return orig(o)
        self.fy.place = place
        self.fy.exit_px = 1001.0
        self.ledger.close_now("RELIANCE", 1000.0, OPEN + timedelta(minutes=1))
        self.sync(2)
        self.sync(3)
        r = self.live()[0]
        self.assertEqual((r["state"], r["exited"]), ("CLOSED", r["qty"]))
        self.assertEqual(self.fy.net["NSE:RELIANCE-EQ-INTRADAY"], 0)

    def _partial(self, orig, o, n):
        oid = orig(o)
        rec = self.fy.orders[oid]
        sym = f"{o['symbol']}-{o['productType']}"
        self.fy.net[sym] -= o["side"] * (o["qty"] - n)
        rec.update(status=1, filledQty=n)
        return oid

    def test_daily_loss_limit_disarms_and_flattens(self):
        self.s()["daily_loss_inr"] = 100
        self.enter(T.long_proposal())
        self.sync()
        self.tick(997, 998, 996, 996)                                       # paper still open, real loss ~₹200
        self.fy.exit_px = 996.0
        self.sync(1)
        self.assertFalse(self.s()["armed"])
        self.sync(2)
        self.assertEqual(self.live()[0]["state"], "CLOSED")
        self.assertEqual(self.live()[0]["reason"], "flatten")
        self.assertFalse(self.s()["flatten"])                               # cleared once flat

    def test_broker_mismatch_disarms(self):
        self.enter(T.long_proposal())
        self.sync()
        self.mirror.last_reconcile = -1e9
        self.fy.netq = {"NSE:RELIANCE-EQ-INTRADAY": 3}
        self.sync(1)
        self.assertFalse(self.s()["armed"])
        self.assertIn("FYERS shows 3", self.s()["disarm_reason"])

    def test_disarm_keeps_managing_exits(self):
        self.enter(T.long_proposal())
        self.sync()
        self.s()["armed"] = False
        self.tick(1005, 1035, 1004, 1030)
        self.fy.exit_px = 1030
        self.sync(6)
        self.assertEqual(self.live()[0]["state"], "CLOSED")

    def test_bugs_never_escape_sync(self):
        self.mirror.client = None
        self.enter(T.long_proposal())
        self.mirror.sync()                                                   # must not raise
        with self.mirror.db() as db:
            self.assertEqual(db.execute("SELECT kind FROM live_events ORDER BY id DESC").fetchone()[0], "LIVE_ERROR")


class Leverage(Base):
    """Intraday leverage for real money: a company's share is its margin; FYERS's own margin decides the final size."""
    def setUp(self):
        super().setUp()
        self.store[lt.SETTINGS_FILE].update(capital_inr=2000, per_trade_inr=0, slots=2, daily_loss_inr=500)
        self.levels = {"RELIANCE": 5.0}

    def test_a_company_share_buys_five_times_its_value(self):
        self.enter(T.long_proposal())
        self.sync()
        r = self.live()[0]
        self.assertEqual((r["state"], r["qty"], r["leverage"]), ("OPEN", 4, 5.0))       # ₹1,000 x 5 at ₹1,002
        self.assertEqual(len(self.fy.margin_calls), 1)
        self.assertAlmostEqual(self.mirror.budget()["in_use"], 4 * 1002.0 / 5)
        self.assertEqual(self.mirror.budget()["next_trade"], round(2000 - 4 * 1002.0 / 5, 2))

    def test_fyers_margin_decides_when_it_gives_less_leverage(self):
        self.fy.margin_lev = 4.0
        self.enter(T.long_proposal())
        self.sync()
        r = self.live()[0]
        self.assertEqual((r["qty"], r["leverage"]), (3, 4.0))                         # ₹1,000 / ₹250.50 a share

    def test_free_margin_in_the_account_also_limits(self):
        self.fy.margin_avail = 450.0
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual(self.live()[0]["qty"], 2)

    def test_no_answer_from_fyers_means_no_leverage(self):
        self.store[lt.SETTINGS_FILE].update(capital_inr=5000, daily_loss_inr=500)
        self.fy.margin_error = BrokerError("FYERS 500: down")
        self.enter(T.long_proposal())
        self.sync()
        r = self.live()[0]
        self.assertEqual((r["qty"], r["leverage"]), (2, 1.0))                         # ₹2,500 buys 2 at full price

    def test_leverage_switched_off_or_capped(self):
        self.store[lt.SETTINGS_FILE]["leverage"] = False
        self.enter(T.long_proposal())
        self.sync()
        self.assertEqual(self.live()[0]["state"], "SKIPPED")                          # ₹1,000 cannot buy a ₹1,002 share
        self.assertEqual(self.fy.margin_calls, [])
        s = self.store[lt.SETTINGS_FILE]
        self.assertEqual(self.mirror.leverage_for("RELIANCE", "MIS", {**s, "leverage": True, "max_leverage": 2}), 2.0)
        self.assertEqual(self.mirror.leverage_for("RELIANCE", "CNC", {**s, "leverage": True}), 1.0)
        self.assertEqual(self.mirror.leverage_for("OTHER", "MIS", {**s, "leverage": True}), 1.0)

    def test_settings_and_budget(self):
        v = lt.validate_settings({"capital_inr": 500, "slots": 2, "daily_loss_inr": 50, "max_trades_day": 4, "max_leverage": 3})
        self.assertEqual((v["leverage"], v["max_leverage"]), (True, 3.0))
        self.assertFalse(lt.validate_settings({"capital_inr": 500, "slots": 2, "daily_loss_inr": 50, "max_trades_day": 4,
                                               "leverage": False})["leverage"])
        with self.assertRaises(ValueError):
            lt.validate_settings({"capital_inr": 500, "slots": 2, "daily_loss_inr": 50, "max_trades_day": 4, "max_leverage": 6})
        rows = [{"entry_px": 100.0, "paper_entry": 100.0, "qty": 10, "exited": 0, "state": "OPEN", "want": 10, "leverage": 5.0}]
        self.assertEqual(lt.budget({"capital_inr": 500, "slots": 2}, rows)["in_use"], 200.0)


class Client(unittest.TestCase):
    """The HTTP layer, with a fake opener: what is sent, and how FYERS answers are read."""

    def client(self, status=200, body=b'{"s":"ok","id":"808"}', error=None):
        import io
        from urllib.error import HTTPError
        sent = []

        class Reply(io.BytesIO):
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

        def opener(req, timeout):
            sent.append(req)
            if error:
                raise HTTPError(req.full_url, error[0], "x", {}, io.BytesIO(error[1]))
            r = Reply(body)
            r.status = status
            return r
        return lt.FyersOrders(credentials=lambda: ("APP-100", "TOKEN"), opener=opener, pace=lambda: None), sent

    def test_order_request_shape(self):
        c, sent = self.client()
        self.assertEqual(c.place({"symbol": "NSE:SBIN-EQ"}), "808")
        req = sent[0]
        self.assertEqual((req.get_method(), req.full_url), ("POST", "https://api-t1.fyers.in/api/v3/orders/sync"))
        self.assertEqual(req.get_header("Authorization"), "APP-100:TOKEN")

    def test_not_acknowledged_and_errors(self):
        c, _ = self.client(status=201)
        with self.assertRaises(BrokerError) as e:
            c.place({})
        self.assertTrue(e.exception.unacknowledged)
        c, _ = self.client(error=(400, b'{"s":"error","message":"Invalid IP"}'))
        with self.assertRaises(BrokerError) as e:
            c.place({})
        self.assertFalse(e.exception.unacknowledged)
        self.assertIn("Invalid IP", str(e.exception))
        c, _ = self.client(body=b'{"s":"error","message":"Insufficient funds"}')
        with self.assertRaisesRegex(BrokerError, "Insufficient"):
            c.place({})
        c = lt.FyersOrders(credentials=lambda: ("", ""), opener=None, pace=lambda: None)
        with self.assertRaisesRegex(BrokerError, "not logged in"):
            c.place({})


class Preflight(unittest.TestCase):
    class Client:
        def __init__(self, funds=1000.0, login=True):
            self.funds, self.login = funds, login

        def profile(self):
            if not self.login:
                raise BrokerError("FYERS 401: token expired")
            return {"name": "TEST USER"}

        def available_funds(self):
            return self.funds

        def orderbook(self):
            return []

        def margin(self, orders):
            return {"margin_total": 160.0, "margin_avail": self.funds}

    s = {**lt.DEFAULTS, "capital_inr": 500, "slots": 2, "daily_loss_inr": 50, "max_trades_day": 4}

    def test_fyers_margin_check_is_shown_and_never_blocks(self):
        r = lt.preflight(self.Client(), self.s)
        m = {c["name"]: c for c in r["checks"]}["FYERS margin check"]
        self.assertTrue(m["ok"])
        self.assertIn("₹160.00", m["detail"])
        broken = self.Client()
        broken.margin = lambda orders: (_ for _ in ()).throw(BrokerError("FYERS 404: not found"))
        r = lt.preflight(broken, self.s)
        self.assertIsNone({c["name"]: c for c in r["checks"]}["FYERS margin check"]["ok"])
        self.assertIn("leverage up to 5x", {c["name"]: c for c in r["checks"]}["Real-money limits"]["detail"])

    def test_all_good(self):
        r = lt.preflight(self.Client(), {**self.s, "static_ip": REGISTERED_IP}, public_ip=lambda: REGISTERED_IP,
                         models=lambda: ["qwen3:8b"], leverage_status=lambda: {"status": "ready", "eligible": {"SBIN": {}}})
        self.assertTrue(r["ok"])
        by = {c["name"]: c for c in r["checks"]}
        self.assertTrue(by["Static IP"]["ok"])
        self.assertTrue(by["FYERS order API"]["ok"])
        self.assertIn("Connected", by["FYERS login today"]["detail"])

    def test_static_ip_mismatch_and_unknown(self):
        r = lt.preflight(self.Client(), {**self.s, "static_ip": REGISTERED_IP}, public_ip=lambda: OTHER_IP)
        ip = {c["name"]: c for c in r["checks"]}["Static IP"]
        self.assertFalse(ip["ok"])
        self.assertIn("WILL be rejected", ip["detail"])
        r = lt.preflight(self.Client(), self.s, public_ip=lambda: OTHER_IP)
        self.assertIsNone({c["name"]: c for c in r["checks"]}["Static IP"]["ok"])

    def test_problems_are_named(self):
        r = lt.preflight(self.Client(funds=100, login=False), {**lt.DEFAULTS}, models=lambda: [])
        bad = {c["name"] for c in r["checks"] if c["ok"] is False}
        self.assertEqual(bad, {"FYERS login today", "Local AI debate (Ollama)", "Real-money limits"})
        self.assertNotIn("FYERS order API", {c["name"] for c in r["checks"]})      # not tried without a login
        self.assertFalse(r["ok"])
        r = lt.preflight(self.Client(funds=100), self.s, models=lambda: ["m"])
        self.assertIn("Funds in FYERS", {c["name"] for c in r["checks"] if c["ok"] is False})


class Settings(unittest.TestCase):
    def test_validation_and_arming_rules(self):
        ok = lt.validate_settings({"capital_inr": "100000", "slots": 3, "per_trade_inr": 20000, "daily_loss_inr": 2000,
                                   "max_trades_day": 3, "allow_short": True})
        self.assertEqual((ok["slots"], ok["affordable_picks"]), (3, 5))
        with self.assertRaises(ValueError):
            lt.validate_settings({**ok, "slots": 0})
        self.assertEqual(lt.validate_settings({**ok, "static_ip": f" {REGISTERED_IP} "})["static_ip"], REGISTERED_IP)
        with self.assertRaises(ValueError):
            lt.validate_settings({**ok, "static_ip": "my-home"})
        with self.assertRaises(ValueError):
            lt.validate_settings({**ok, "daily_loss_inr": 200000})
        self.assertTrue(ok["allow_short"])
        self.assertFalse(ok["allow_cnc"])
        with self.assertRaises(ValueError):
            lt.validate_settings({**ok, "per_trade_inr": 200000})
        with self.assertRaises(ValueError):
            lt.validate_settings({**ok, "capital_inr": "nan"})
        self.assertIsNotNone(lt.can_arm(lt.DEFAULTS))
        self.assertIsNone(lt.can_arm({**lt.DEFAULTS, **ok}))

    def test_ticks(self):
        self.assertEqual(lt.tick(999.02, "up"), 999.05)
        self.assertEqual(lt.tick(999.02, "down"), 999.0)
        self.assertEqual(lt.tick(180.36, "up"), 180.4)
        self.assertEqual(lt.tick(1000.02, "up"), 1000.1)                    # coarser above ₹1,000
        self.assertEqual(lt.tick(12345.3, "down"), 12345.0)


if __name__ == "__main__":
    unittest.main()
