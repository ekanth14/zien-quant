"""The last check of an order (rust/src/limits.rs): its Rattle crate, its promises, exact fractions and OCaml.
Run: python -m unittest india_terminal.test_rust_limits

Rattle proves the promises for every order. These tests try them on many, and need no Rattle."""
import importlib.util
import math
import os
import random
import re
import tempfile
import unittest
from datetime import datetime
from fractions import Fraction
from pathlib import Path
from unittest.mock import patch

from . import risk_gate, rustcore
from .ledger import Ledger
from .market import CONFIG, IST

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "rust" / "src" / "limits.rs"
REQUIRE = os.environ.get("ZIEN_REQUIRE_RUST") == "1"
RISK = {**CONFIG["risk"], "open_cap": 4, "sector_cap": 2, "daily_cap": 8}      # small enough to reach
RULES = {"size": "LIMIT_SIZE", "bracket": "LIMIT_BRACKET", "stop_floor": "LIMIT_STOP", "risk": "LIMIT_RISK", "position": "LIMIT_POSITION",
         "liquidity": "LIMIT_LIQUIDITY", "cash": "LIMIT_CASH", "counts": "LIMIT_COUNTS"}
PAISA = Fraction(1, 100)


def builder():
    spec = importlib.util.spec_from_file_location("build_rattle", ROOT / "scripts" / "build_rattle.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def promises():
    """{function: its clauses}, as the source has them."""
    found, clauses = {}, []
    for line in SOURCE.read_text(encoding="utf-8").splitlines():
        if line.startswith("//@ "):
            clauses.append(line[4:])
        elif name := re.match(r"(?:pub )?fn (\w+)", line):
            found[name[1]], clauses = clauses, []
    return found


def orders(count, seed=1):
    """Orders close to their limits, on both sides, with now and then something absurd."""
    rng = random.Random(seed)
    near = lambda: rng.choice([1, 1, 1, .5, .9999999, 1.0000001, 1.001, 1.5])
    out = []
    for _ in range(count):
        price = rng.choice([round(rng.uniform(1, 5000), 2), rng.uniform(1, 150_000), float(rng.randint(1, 3000))])
        gap = price * rng.choice([RISK["stop_floor"], .006, .01, .02, .05]) * near()
        stop, target = price - gap, price + gap * rng.choice([.5, 2, 3])
        if rng.random() < .5:
            stop, target = round(stop, 2), round(target, 2)
        nav = rng.choice([1e6, round(rng.uniform(1e4, 1e8), 2), rng.uniform(1e4, 1e9)])
        cash, adv = nav * rng.choice([1, .5, .05]), rng.choice([3e6, 1e8, 5e9, 3e10]) * near()
        distance = max(price - stop, 1e-6)
        fits = min(nav * RISK["risk_fraction"] / distance, nav * RISK["position_cap"] / price, adv * RISK["participation"] / price, cash / price)
        order = dict(entry=price, stop=stop, target=target, qty=max(0, math.floor(fits * near()) + rng.choice([-1, 0, 0, 0, 1])),
                     fee=rng.choice([0, 0, round(rng.uniform(0, 60), 2)]), nav=nav, cash=cash, adv=adv, open=rng.choice([0, 1, 3, 3, 4]),
                     sector=rng.choice([0, 1, 1, 2, None]), today=rng.choice([0, 7, 8]))
        if rng.random() < .05:
            order[rng.choice(["entry", "stop", "target", "nav", "cash", "adv", "fee"])] = rng.choice([None, -1.0, 0.0, 1e300, 1e-12])
        out.append(order)
    return out


def broken(batch):
    return rustcore.call("limits", orders=batch, limits=RISK)


class Crate(unittest.TestCase):
    def test_only_the_promises_differ(self):
        source = SOURCE.read_text(encoding="utf-8")
        with tempfile.TemporaryDirectory() as folder:
            crate = builder().write(Path(folder))
            made = (crate / "src" / "lib.rt").read_text(encoding="utf-8")
            self.assertTrue(all((crate / name).is_file() for name in ("BUILD.bazel", "specs/Lib.antt", "proofs/Lib.antt", "lemmas/Lib.antt")))
        rust = re.sub(r"\n    (?:ensures|requires) .*", "", made.replace("\n#![dialect(Rust)]\n", "", 1)).replace("#[total]\n", "")
        plain = "".join(line for line in source.splitlines(True) if not line.startswith("//@"))
        self.assertEqual(re.sub(r"\n\{", " {", rust), plain)

    def test_the_verdict_states_every_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            builder().write(Path(folder))
            program = (Path(folder) / "verdict" / "src" / "main.rt").read_text(encoding="utf-8")
        named = lambda text: re.findall(r"ensures (\w+) \{", text)
        self.assertEqual(named(program), named("\n".join(promises()["allowed"])))

    def test_every_function_promises_something(self):
        for name, clauses in promises().items():
            self.assertEqual(clauses[0], "#[total]", name)
            self.assertTrue(all(c.startswith("ensures") for c in clauses[1:]) and len(clauses) > 1, name)
        self.assertEqual(set(promises()) - {"share", "value", "allowed"}, set(RULES))

    def test_the_source_stays_shared(self):
        code = "\n".join(line for line in SOURCE.read_text(encoding="utf-8").splitlines() if not line.startswith("//"))
        self.assertEqual(re.findall(r"\b(?:f32|f64|cfg|unsafe|usize|use|mod)\b", code), [])

    def test_a_wrong_promise_is_an_error(self):
        build = builder()
        for text in ("//@ promise { true }\nfn f() {\n}\n", "//@ ensures { result ≡ 1\nfn f() {\n}\n", "//@ ensures { true }\n"):
            with self.assertRaises(ValueError):
                build.contracts(text)


def whole(x, unit):
    """What `gate.rs` makes of a float: the nearest whole number that fits in 64 bits."""
    if x is None or x <= 0:
        return 0
    x *= unit
    if x >= 2 ** 64:
        return 2 ** 64 - 1
    low = math.floor(x)
    return low + (x - low >= .5)


class Figures:
    """Gives a promise the names that it uses."""
    def __init__(self, **figures):
        self.__dict__.update(figures)


def figures(o):
    money = lambda key: whole(o[key], 1e9)
    share = lambda key: whole(RISK[key], 1e12)
    order = Figures(shares=o["qty"], price=money("entry"), stop=money("stop"), target=money("target"), fee=2 ** 64 - 1 if o["fee"] is None else money("fee"),
                    account=money("nav"), cash=money("cash"), turnover=money("adv"), open=o["open"],
                    in_sector=2 ** 64 - 1 if o["sector"] is None else o["sector"], bought_today=o["today"])
    caps = Figures(risk=share("risk_fraction"), position=share("position_cap"), participation=share("participation"), stop_floor=share("stop_floor"),
                   open=RISK["open_cap"], in_sector=RISK["sector_cap"], a_day=RISK["daily_cap"])
    return order, caps


# As in rattle/limits/specs/Lib.antt
SPECS = {"Within": lambda amount, all_, part: amount * 10 ** 12 <= all_ * part + 10 ** 7 * 10 ** 12,
         "AtLeast": lambda amount, all_, part: all_ * part < (amount + 1) * 10 ** 12}


def readable(clause):
    """A promise about a `true` as a Python condition."""
    text = re.fullmatch(r"ensures (?:\w+ )?\{ result ≡ true → (.*) \}", clause)[1]
    text = re.sub(r"specs\.(\w+) \((.*)\) (\S+) (\S+)$", r"\1(\2, \3, \4)", text)
    return compile(text.replace("×", "and").replace("≤", "<=").replace("/", "//"), clause, "eval")


@unittest.skipUnless(rustcore.ready() or REQUIRE, "Rust core not built")
class Rules(unittest.TestCase):
    def test_the_promises_hold(self):
        batch, clauses = orders(20_000), {name: [readable(c) for c in found[1:]] for name, found in promises().items() if name not in ("share", "value")}
        passed, blocked = 0, dict.fromkeys(RULES, 0)
        for o, names in zip(batch, broken(batch), strict=True):
            order, caps = figures(o)
            holds = lambda name: all(eval(c, SPECS, {"order": order, "caps": caps}) for c in clauses[name])
            for name, veto in RULES.items():
                if veto not in names:
                    self.assertTrue(holds(name), (name, o))
                elif order.stop <= order.price:                      # the promise is no weaker than the rule
                    self.assertFalse(holds(name), (name, o))
                blocked[name] += veto in names
            if not names:
                passed += 1
                self.assertTrue(holds("allowed"), o)
        self.assertGreater(min(passed, *blocked.values()), 100, (passed, blocked))

    def test_exact_fractions(self):
        """The floats themselves, not rounded: what is within a limit passes, and what is over by more than a paisa
        does not. Written from the settings, not from the promises, so that a changed promise shows here."""
        batch = [o for o in orders(20_000, seed=2) if all(o[k] is not None and 1e-3 < o[k] < 1e11 for k in ("entry", "stop", "nav", "cash", "adv")) and o["fee"] is not None]
        cap = {k: Fraction(str(RISK[k])) for k in ("risk_fraction", "position_cap", "participation")}
        for o, names in zip(batch, broken(batch), strict=True):
            f = {k: Fraction(o[k]) for k in ("entry", "stop", "nav", "cash", "adv", "qty", "fee")}
            value, rounding = f["qty"] * f["entry"], (f["qty"] + 2) / 10 ** 9 + f["nav"] / 10 ** 12
            over = {"LIMIT_RISK": f["qty"] * (f["entry"] - f["stop"]) - f["nav"] * cap["risk_fraction"], "LIMIT_POSITION": value - f["nav"] * cap["position_cap"],
                    "LIMIT_CASH": value + f["fee"] - f["cash"]}
            if o["adv"] < 1.8e10:                                    # a larger turnover counts as 18 thousand million rupees
                over["LIMIT_LIQUIDITY"] = value - f["adv"] * cap["participation"]
            for name, excess in over.items():
                if excess <= 0:
                    self.assertNotIn(name, names, o)
                elif excess > PAISA + rounding:
                    self.assertIn(name, names, o)
            counts = o["open"] < RISK["open_cap"] and o["sector"] is not None and o["sector"] < RISK["sector_cap"] and o["today"] < RISK["daily_cap"]
            self.assertEqual("LIMIT_COUNTS" not in names, counts, o)
            self.assertEqual("LIMIT_SIZE" not in names, o["qty"] >= 1, o)
            if o["target"] is not None and min(abs(o["entry"] - o["stop"]), abs(o["target"] - o["entry"])) > 1e-6:
                self.assertEqual("LIMIT_BRACKET" not in names, o["stop"] < o["entry"] < o["target"], o)
            spare = f["entry"] - f["stop"] - f["entry"] * Fraction(str(RISK["stop_floor"]))
            if abs(spare) > Fraction(1, 10 ** 8):
                self.assertEqual("LIMIT_STOP" not in names, spare > 0, o)

    @unittest.skipUnless(risk_gate.binary(), "OCaml gate not built")
    def test_ocaml_blocks_the_same_orders(self):
        names = {"QUANTITY": "LIMIT_SIZE", "BRACKET": "LIMIT_BRACKET", "RISK": "LIMIT_RISK", "POSITION_CAP": "LIMIT_POSITION",
                 "LIQUIDITY": "LIMIT_LIQUIDITY", "CASH": "LIMIT_CASH", "OPEN_CAP": "LIMIT_COUNTS"}
        batch = [{**o, "fee": 0, "sector": 0, "today": 0} for o in orders(6000, seed=3) if None not in (o["entry"], o["stop"], o["target"], o["nav"], o["cash"], o["adv"])]
        # The two tolerances differ: a paisa here, a billionth of the limit there. So no order between a hair and two paise over.
        def clear(o):
            value, limits = o["qty"] * o["entry"], [(o["nav"], "position_cap"), (o["adv"], "participation")]
            gaps = [value - whole_ * RISK[k] for whole_, k in limits] + [value - o["cash"], o["qty"] * (o["entry"] - o["stop"]) - o["nav"] * RISK["risk_fraction"]]
            floor = o["entry"] - o["stop"] - o["entry"] * RISK["stop_floor"]
            tiny = any(0 < o[k] < 1e-6 for k in ("entry", "stop", "target"))
            return all(g <= 0 or g > .02 + 2e-9 * abs(value) for g in gaps) and abs(floor) > 1e-6 and max(value, o["nav"], o["cash"], o["adv"]) < 1.8e10 and not tiny
        batch = [o for o in batch if clear(o)]
        answers = risk_gate.check_orders(batch, RISK, timeout=30)
        agreed = {True: 0, False: 0}
        for o, rust, ocaml in zip(batch, broken(batch), answers, strict=True):
            self.assertIn(ocaml["status"], ("agree", "blocked"), ocaml)
            theirs = {names.get(r, "LIMIT_STOP") for r in ocaml["detail"].split(",")} if ocaml["status"] == "blocked" else set()
            if o["stop"] > o["entry"]:                               # no distance to the stop: here two more rules fail, there one
                self.assertIn("LIMIT_BRACKET", theirs & set(rust), o)
            else:
                self.assertEqual(set(rust), theirs, o)
            agreed[not rust] += 1
        self.assertGreater(min(agreed.values()), 300, agreed)

    def test_an_order_over_a_limit_is_not_written(self):
        """The gate and these limits agree on every ordinary order. An account too large for 64 bits shows what a disagreement does."""
        now = datetime(2026, 12, 21, 11, 0, tzinfo=IST)
        proposal = dict(symbol="ACME", entry=100.0, stop=99.0, target=104.0, product="CNC", expires="2026-12-24T15:00:00+05:30", tier="TREND",
                        strategy="EMA 9/21", confidence=.65, features={}, bar_time=1)
        market = dict(ask=100.0, lower=1, upper=1e6, fresh=True, exclusions=[], halted=False, sector="IT", max_correlation=0, multiplier=1, adv=1e15)
        def entry(nav):
            with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as folder, patch.dict(CONFIG["risk"], initial_nav=nav), \
                    patch.object(risk_gate, "check_orders", return_value=[{"status": "agree", "qty": 0, "detail": ""}]):
                book = Ledger(Path(folder) / "ledger.db")
                with book.tx() as db:
                    db.execute("UPDATE controls SET running=1")
                return book.entry(proposal, {"verdict": "APPROVE", "conviction": 9}, market, now), len(book.positions())
        self.assertEqual(entry(1_000_000), ("APPROVED", 1))
        self.assertEqual(entry(1e13), ("LIMIT_RISK,LIMIT_POSITION,LIMIT_LIQUIDITY,LIMIT_CASH", 0))


if __name__ == "__main__":
    unittest.main()
