"""The switched-off experiments, and what refused signals would have made. Run: python -m unittest india_terminal.test_experiments"""
import asyncio
import json
import random
import tempfile
import unittest
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import patch

from . import experiments, fleet as fleet_module, review, service
from .fleet import Event, Fleet
from .ledger import Ledger
from .market import CONFIG, IST, charges_inr

NOW = datetime(2026, 12, 22, 12, 0, 5, tzinfo=IST)
RULES = CONFIG["experiments"]
APPROVE = {"verdict": "APPROVE", "conviction": 9}
MARKET = {"fresh": True, "exclusions": [], "halted": False, "lower": 80, "upper": 130, "sector": "Energy", "adv": 1e9, "multiplier": 1.0, "max_correlation": 0.0}


def bars(closes, width=.5, end=NOW, volume=1000, minutes=15):
    """Bars that end with the last closed one before `end`, inside one session as far as they fit."""
    last = int(end.timestamp())//900*900-900
    return [{"t": last-60*minutes*(len(closes)-1-k), "o": c, "h": c+width, "l": c-width, "c": c, "v": volume} for k, c in enumerate(closes)]


def order(**more):
    return {"symbol": "ACME", "product": "CNC", "entry": 100.0, "stop": 98.0, "target": 104.0, "tier": "TREND", "strategy": "EMA 9/21", "confidence": .8, "bar_time": 1,
            "features": {"multiplier": 1.0}, "expires": (NOW+timedelta(days=7)).isoformat(), **more}


class Home(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(tmp.cleanup)
        self.state = {}
        for patcher in (patch.object(service, "read", lambda name, default=None: self.state.get(name, default)), patch.object(service, "write", self.state.__setitem__)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.ledger = Ledger(Path(tmp.name)/"t.db")
        self.ledger.control("start", NOW)


class Entries(Home):
    def test_all_are_off_until_somebody_switches_one_on(self):
        self.assertEqual(experiments.on(), set())
        experiments.switch("trail", True)
        experiments.switch("net_reward", True)
        experiments.switch("trail", False)
        self.assertEqual(experiments.on(), {"net_reward"})
        for name, value in (("other", True), ("trail", 1), (None, True)):
            with self.assertRaises(ValueError):
                experiments.switch(name, value)
        self.assertEqual(sorted(experiments.view()["on"]), sorted(experiments.NAMES))

    def test_reward_after_charges(self):
        fees = lambda price, side: charges_inr("MIS", side, price, 1000)["total"]
        expected = (1000-fees(100, "BUY")-fees(101, "SELL"))/(1000+fees(100, "BUY")+fees(99, "SELL"))
        self.assertAlmostEqual(experiments.net_reward("MIS", 100, 99, 101, 1000), expected)
        self.assertLess(expected, 1)
        plan = {"stop": 99.0, "target": 101.0}
        self.assertEqual(experiments.refusal("MIS", plan, 100, [], 1e6, {"net_reward"}, NOW), "REWARD_AFTER_CHARGES")
        self.assertIsNone(experiments.refusal("MIS", plan, 100, [], 1e6, {"open_risk"}, NOW))
        self.assertIsNone(experiments.refusal("MIS", {"stop": 99.0, "target": 103.0}, 100, [], 1e6, {"net_reward"}, NOW))

    def test_the_limit_for_all_open_trades(self):
        held = lambda *risks: [{"entry": 100.0, "stop": 98.0, "qty": r/2} for r in risks]        # rupees lost at the stop
        self.assertEqual(experiments.room(held(5000, 5000), 1e6), 1)                             # 15,000 allowed, 5,000 a trade
        self.assertAlmostEqual(experiments.room(held(5000, 7500), 1e6), .5)
        self.assertEqual(experiments.room(held(5000, 9900), 1e6), 0)                             # too little left to be worth it
        self.assertEqual(experiments.room([{"entry": 100.0, "stop": 101.0, "qty": 999}], 1e6), 1)   # its stop lies above the price paid
        self.assertEqual(experiments.refusal("CNC", {"stop": 98.0, "target": 104.0}, 100, held(15000), 1e6, {"open_risk"}, NOW), "OPEN_RISK")

    def test_early_only(self):
        ask = lambda product, target, now=NOW, chosen=("early_only",): experiments.refusal(product, {"stop": 99.0, "target": target}, 100, [], 1e6, set(chosen), now)
        self.assertIsNone(ask("MIS", 101.2))
        self.assertEqual(ask("MIS", 101.1), "LOW_REWARD")
        self.assertIsNone(ask("CNC", 101.1))                                                     # only intraday trades need it
        for product in ("MIS", "CNC"):
            self.assertIsNone(ask(product, 102, NOW.replace(hour=12, minute=59)))
            self.assertEqual(ask(product, 102, NOW.replace(hour=13, minute=0)), "LATE_IN_THE_DAY")
            self.assertIsNone(ask(product, 102, NOW.replace(hour=14), ("trail",)))

    def test_levels_from_the_range(self):
        stop, target = experiments.own_levels(100.0, bars([100.0]*30), .02)
        self.assertEqual((stop, target), (98.8, 102.4))                                          # 1.2 times a range of 1
        falling = bars([100.0]*24+[96.0]+[100.0]*5)
        self.assertEqual(experiments.own_levels(100.0, falling, .02)[0], 95.45 if experiments._step(100.0) == .05 else 95.49)
        self.assertLessEqual(experiments.own_levels(100.0, bars([100.0]*30, width=.001), .02)[0], 100*(1-CONFIG["risk"]["stop_floor"]))
        self.assertIsNone(experiments.own_levels(100.0, bars([100.0]*10), .02))


class Exits(Home):
    def test_the_stop_follows_only_after_the_first_risk(self):
        opened = lambda rows, n: rows[-n]["t"]
        rows = bars([100.0]*20+[100.5, 101, 101.5, 101.8, 101.9])
        self.assertIsNone(experiments.trailed(100.0, 98.0, rows, opened(rows, 5)))
        rows = bars([100.0]*20+[101, 102, 103, 103.5, 104])
        level = experiments.trailed(100.0, 98.0, rows, opened(rows, 5))
        spread = experiments.indicators.atr(rows, 14, wilder=True)[-1]
        self.assertTrue(104.5-2.5*spread-.05 < level <= 104.5-2.5*spread)
        self.assertIsNone(experiments.trailed(100.0, 98.0, rows, opened(rows, 4)))                # fewer than five bars since
        crash = bars([100.0]*20+[101, 103, 104, 104.5, 99])
        self.assertIsNone(experiments.trailed(100.0, 98.0, crash, opened(crash, 5)))             # below the last price only

    def riser(self, **last):
        """Five quiet sessions and a strong morning whose last bar has more volume."""
        rows = []
        for back in range(8, 0, -1):
            rows += bars([100.0]*25, end=(NOW-timedelta(days=back)).replace(hour=15, minute=30))
        rows += bars([100.4+.25*k for k in range(11)], width=.1)
        rows[-1].update(v=5000, **last)
        return rows

    def test_a_target_is_raised_for_a_strong_riser_only(self):
        p = {"entry": 100.0, "stop": 98.0, "target": 103.1}
        rows = self.riser()
        self.assertAlmostEqual(rows[-1]["c"], 102.9)
        stop, target = experiments.raised(p, p, rows, 130)
        spread = experiments.indicators.atr(rows, 14, wilder=True)[-1]
        self.assertTrue(p["target"] < target <= p["target"]+.75*spread and stop <= rows[-1]["c"]-spread and stop > 98)
        self.assertIsNone(experiments.raised({**p, "target": 110.0}, p, rows, 130))               # far from its target
        self.assertIsNone(experiments.raised(p, p, rows, 103.15))                                 # the day's limit leaves no room
        self.assertIsNone(experiments.raised({**p, "target": 102.0}, p, rows, 130))               # already reached
        quiet = self.riser()
        quiet[-1]["v"] = 1000
        self.assertIsNone(experiments.raised(p, p, quiet, 130))
        self.assertIsNone(experiments.raised(p, p, rows[-30:], 130))

    def test_only_what_is_on_moves_a_position(self):
        self.assertEqual(self.ledger.entry(order(), APPROVE, MARKET, NOW-timedelta(minutes=80)), "APPROVED")
        rows = bars([100.0]*20+[101, 102, 103, 103.2, 103.4])
        self.ledger.quote("ACME", {"t": NOW.timestamp()-1, **dict.fromkeys("ohlc", 103.4)}, NOW, lower=80, upper=130)
        p = self.ledger.positions()[0]
        self.assertIsNone(experiments.adjust(self.ledger, p, rows, 130, set(), NOW))
        self.assertIsNone(experiments.adjust(self.ledger, p, rows, 130, {"raise_target"}, NOW))   # bought today
        stop, target = experiments.adjust(self.ledger, p, rows, 130, {"trail"}, NOW)
        p = self.ledger.positions()[0]
        self.assertEqual((p["stop"], p["target"]), (stop, target))
        self.assertTrue(98 < stop < 103.4 and target == 104)
        self.assertIsNone(experiments.adjust(self.ledger, p, rows, 130, {"trail"}, NOW))          # it never moves back or twice
        self.assertEqual(self.state["raised_targets.json"][f"ACME:{p['opened']}"]["stop"], 98)    # the first risk is remembered
        with self.ledger.tx() as db:
            self.assertIn("experiment: trail", db.execute("SELECT detail FROM events WHERE kind='ManualModify'").fetchone()[0])


    def test_a_strong_riser_rides_behind_its_highest_price(self):
        rows, first = self.riser(), {"stop": 98.0, "target": 103.1, "raised": 0}
        p, opened = {"entry": 100.0, "stop": 98.0, "target": 103.1, "product": "CNC"}, rows[0]["t"]
        go = lambda p, first, rows, overnight=True, chosen=("ride",): experiments.levels(p, first, rows, 130, set(chosen), opened, overnight)
        new, spread = go(p, first, rows), experiments.indicators.atr(rows, 14, wilder=True)[-1]
        self.assertEqual((new["who"], new["target"], new["first"]), ("ride", 107.1, {**first, "riding": rows[-1]["t"]}))      # the first target and twice the first risk
        self.assertTrue(rows[-1]["c"]-spread-.02 < new["stop"] <= rows[-1]["c"]-spread)
        self.assertIsNone(go(p, first, rows, overnight=False))                                    # a delivery share stays for its first day
        self.assertEqual(go({**p, "product": "MIS"}, first, rows, overnight=False)["who"], "ride")
        late = [{**b, "t": b["t"]+3*3600} for b in rows]
        self.assertIsNone(go({**p, "product": "MIS"}, first, late, overnight=False))              # less than an hour until 15:00
        on = {**p, "stop": new["stop"], "target": new["target"]}
        more = rows+[{"t": rows[-1]["t"]+900*(k+1), "o": 103+k, "h": 104.2+k, "l": 103+k, "c": 104+k, "v": 1000} for k in range(3)]
        followed = go(on, new["first"], more)
        spread = experiments.indicators.atr(more, 14, wilder=True)[-1]
        self.assertTrue(106.2-2.5*spread-.02 < followed["stop"] <= 106.2-2.5*spread and followed["target"] == 107.1)
        self.assertIsNone(go(on, new["first"], more, chosen=("raise_target",)))                   # once it rides, nothing else moves it
        self.assertIsNone(go({**on, "stop": followed["stop"]}, new["first"], more))

    @unittest.skipUnless(experiments.rustcore.ready(), "Rust core not built")
    def test_rust_sets_the_same_levels(self):
        rng, moved = random.Random(7), {}
        for k in range(600):
            rows = self.riser()
            for b in rows:
                shift = rng.gauss(0, .05)
                b.update({key: b[key]+shift for key in "ohlc"}, v=int(b["v"]*rng.uniform(.9, 1.1)))
            for step in range(rng.choice([0, 0, 2, 6])):
                last, c = rows[-1], rows[-1]["c"]+rng.gauss(.1, .2)
                rows.append({"t": last["t"]+900, "o": last["c"], "h": max(c, last["c"])+.1, "l": min(c, last["c"])-.1, "c": c, "v": rng.randint(900, 5000)})
            entry, stop = rng.uniform(99, 102), rng.uniform(97, 98.9)
            target = rows[-1]["c"]+rng.uniform(.01, .2)
            first = {"stop": stop, "target": rng.choice([target, target-.5]), "raised": rng.randint(0, 2), **({"riding": rng.choice(rows[-9:])["t"]} if k % 4 == 0 else {})}
            p = {"entry": entry, "stop": stop, "target": target, "product": rng.choice(["MIS", "CNC"])}
            args = p, first, rows, rng.choice([130, target+.3]), set(rng.sample(sorted(experiments.EXITS), rng.randint(1, 3))), float(rng.choice(rows[-12:])["t"]), rng.random() < .7
            expected = experiments.python_levels(*args)
            self.assertEqual(experiments.rustcore.call("experiment_levels", position=p, first=first, bars=rows, upper=args[3], chosen=sorted(args[4]), opened=args[5],
                                                       overnight=args[6], rules=RULES), expected)
            moved[expected and expected["who"]] = moved.get(expected and expected["who"], 0)+1
        self.assertGreater(min(moved.get(k, 0) for k in (None, *experiments.EXITS)), 15, moved)


class InTheFleet(Home):
    def go(self, chosen, **values):
        """One signal's way to its intent. (intents, refusals)"""
        self.state["experiments.json"] = dict.fromkeys(chosen, True)
        machine, sent = Fleet(self.ledger, None, clock=lambda: NOW), []

        async def send(event):
            sent.append(event)
        machine.bus.send = send
        machine.refusal = lambda *a: ""                                                           # the limits: test_delay.py
        plan = {"stop": 99.0, "target": 101.0, "expires": NOW.replace(hour=15).isoformat(), "features": {"multiplier": 1.0}}
        with patch.object(fleet_module, "bracket_plan", return_value=plan):
            asyncio.run(machine.intent(Event("Signal", "ACME", {"strategy": "EMA 9/21", "confidence": .8, "bars": bars([100.0]*30), "row": {"tier": "MIS"},
                                                                 "depth": {"ask": 100.0, "spread": .0002}, **values})))
        with self.ledger.tx() as db:
            refusals = [json.loads(r[0]) for r in db.execute("SELECT detail FROM events WHERE kind='RiskDecision'")]
        return [e.values["proposal"] for e in sent], refusals

    def test_off_changes_nothing(self):
        intents, refusals = self.go([])
        self.assertEqual(([(i["stop"], i["target"]) for i in intents], refusals), ([(99.0, 101.0)], []))

    def test_a_refusal_comes_before_the_ai_and_can_be_judged_later(self):
        intents, refusals = self.go(["net_reward"])
        self.assertEqual((intents, refusals[0]["vetoes"]), ([], ["REWARD_AFTER_CHARGES"]))
        row = review.signals(self.ledger)[-1]
        self.assertEqual((row["outcome"], row["why"], row["plan"]["stop"]), ("refused", "REWARD_AFTER_CHARGES", 99.0))

    def test_own_levels_replace_the_usual_ones(self):
        intents, refusals = self.go(["own_levels", "net_reward"])
        self.assertEqual(([(i["stop"], i["target"]) for i in intents], refusals), ([(98.8, 102.4)], []))


class Refused(Home):
    PLAN = {"entry": 100.0, "stop": 98.0, "target": 104.0, "product": "MIS", "expires": NOW.replace(hour=15, minute=0, second=0).isoformat()}

    def end(self, closes, now=NOW+timedelta(days=1), width=.5):
        rows = bars(closes, width=width, end=NOW.replace(hour=15, minute=15))
        return review.outcome(self.PLAN, rows, rows[0]["t"], now.timestamp())

    def test_how_it_would_have_ended(self):
        self.assertEqual([self.end(c)[0] for c in ([100, 97, 105], [100, 105, 97], [100]*8, [100, 101])], ["stop", "target", "time", "time"])
        rows = bars([100.0, 101.0], end=NOW)
        self.assertEqual(review.outcome(self.PLAN, rows, rows[0]["t"], NOW.timestamp())[0], "open")
        self.assertEqual(self.end([100, 101], width=9)[0], "stop")                               # both within one bar
        self.assertIsNone(review.outcome(self.PLAN, bars([100.0]*3), NOW.timestamp(), NOW.timestamp()))
        fees = sum(charges_inr("MIS", side, price, 1500)["total"] for side, price in (("BUY", 100.0), ("SELL", 105.0)))
        self.assertAlmostEqual(self.end([100, 105])[1], .05-fees/150000)                         # it opened beyond its target

    def test_a_summary_for_every_reason(self):
        with self.ledger.tx() as db:
            for symbol, vetoes in (("A", ["SECTOR_CAP", "SESSION"]), ("B", ["SECTOR_CAP"]), ("C", []), ("D", ["SESSION"])):
                self.ledger.event(db, NOW, "Signal", symbol, {"strategy": "x"})
                if symbol != "D":
                    self.ledger.event(db, NOW, "TradeIntent", symbol, self.PLAN)
                self.ledger.event(db, NOW, "RiskDecision", symbol, {"vetoes": vetoes, "qty": 0})
        ways = {"A": [100, 97], "B": [100, 105]}
        with patch.object(service, "records", lambda symbol, *a, **k: bars(ways[symbol], end=NOW+timedelta(minutes=45))):
            got = review.refused(self.ledger, NOW+timedelta(days=1))
        self.assertEqual([(g["why"], g["signals"], g["won"]) for g in got["by"]], [("SECTOR_CAP", 2, 1), ("SESSION", 1, 0)])
        self.assertEqual((got["all"]["signals"], got["all"]["ended"]), (2, 2))


if __name__ == "__main__":
    unittest.main()
