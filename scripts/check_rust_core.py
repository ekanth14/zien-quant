"""Compare the Rust core with the Python reference on the current archive, at fixed moments.

    python scripts/check_rust_core.py --at now 2026-12-01T10:30
    python scripts/check_rust_core.py --at now --candles 300
    python scripts/check_rust_core.py --lab RELIANCE INFY

Text, order, flags and dates must be equal; numbers may differ by one part in 10^12. Exits 1 on any difference.
"""
from __future__ import annotations

import argparse
import json
import math
import sys
import time
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from india_terminal import data, india_rules, intraday, lab, momentum, moneyflow, peakwatch, potential, radar, rustcore, service, swing_lab, universe  # noqa: E402
from india_terminal.quant_api import clean  # noqa: E402
from india_terminal.market import CONFIG, INTERVALS, IST, RUNTIME  # noqa: E402

TOLERANCE = 1e-12


def differences(rust, python, where=""):
    """Every place where the two results differ, as readable lines."""
    if isinstance(python, dict) and isinstance(rust, dict):
        if list(rust) != list(python):
            yield f"{where}: keys {list(rust)} != {list(python)}"
        for key in python.keys() & rust.keys():
            yield from differences(rust[key], python[key], f"{where}.{key}")
    elif isinstance(python, list) and isinstance(rust, list):
        if len(rust) != len(python):
            yield f"{where}: {len(rust)} entries != {len(python)}"
        for i, (a, b) in enumerate(zip(rust, python)):
            name = b.get("symbol", i) if isinstance(b, dict) else i
            yield from differences(a, b, f"{where}[{name}]")
    elif {type(python), type(rust)} <= {int, float}:          # 5 and 5.0 are the same JSON number
        if not math.isclose(rust, python, rel_tol=TOLERANCE, abs_tol=TOLERANCE):
            yield f"{where}: {rust!r} != {python!r}"
    elif type(rust) is not type(python) or rust != python:
        yield f"{where}: {rust!r} != {python!r}"


def timed(work):
    start = time.perf_counter()
    out = work()
    return out, time.perf_counter() - start


def compare(name, rust, python, show=8):
    (a, fast), (b, slow) = timed(rust), timed(python)
    found = list(differences(a, b))
    size = len(b.get("rows", b.get("rules", b)) if isinstance(b, dict) else b)
    print(f"  {name:<10} {size:>7} rows   Rust {fast * 1000:7.0f} ms   Python {slow * 1000:7.0f} ms   "
          + (f"{len(found)} DIFFERENCES" if found else "identical"), flush=True)
    for line in found[:show]:
        print("     ", line)
    return len(found)


def check(moment, candles):
    now = datetime.now(IST) if moment == "now" else datetime.fromisoformat(moment).replace(tzinfo=IST)
    stamp = now.timestamp()
    print(f"{now:%a %d %b %Y %H:%M:%S} IST", flush=True)
    bad = compare("markets", lambda: rustcore.call("markets", stamp), lambda: service.python_markets(now))

    def reference():
        out = service.python_scan(now)
        picks = out.pop("picks")
        assert picks == [r for r in out["rows"] if not r["reasons"]][:5]
        return out
    bad += compare("scan", lambda: rustcore.call("scan", stamp), reference)
    bad += compare("potential", lambda: rustcore.call("potential", stamp), lambda: potential.python_rank(now))
    sectors = moneyflow.sector_map()
    bad += compare("swing", lambda: rustcore.call("swing", stamp, sectors=sectors, cost=swing_lab.COST),
                   lambda: plain(clean(swing_lab.python_study(lambda done, total: None, None, None, sectors, now))))
    held = dict.fromkeys([*universe.members()[:3], "UNKNOWN"], (now - timedelta(days=30)).date().isoformat())
    bad += compare("momentum", lambda: rustcore.call("momentum", stamp, held=held, rules=CONFIG["momentum"]), lambda: momentum.python_rank(held, now))
    bad += compare("careful", lambda: rustcore.call("momentum", stamp, held=held, rules=momentum.rules_for(True)),
                   lambda: momentum.python_rank(held, now, True))
    for book in ("leader", "quiet"):
        bad += compare(book, lambda: rustcore.call("momentum", stamp, held=held, opened=held, rules=momentum.rules_for(False, book)),
                       lambda: momentum.python_rank(held, now, book=book, opened=held))
    alerts = lambda found: {"rows": found["alerts"], **found}
    bad += compare("radar", lambda: alerts(rustcore.call("radar", stamp, live={}, rules=CONFIG["radar"])), lambda: alerts(radar.python_scan({}, now)))
    names, day = universe.members(), now.date().isoformat()
    bad += compare("peaks", lambda: rustcore.call("peaks", stamp, symbols=names, day=day, early=peakwatch.EARLY, strict=peakwatch.STRICT),
                   lambda: peakwatch.python_cards(names, day))
    bad += check_orders(names, now)
    if candles and (RUNTIME / "candles.db").exists():
        with data.readonly(RUNTIME / "candles.db") as db:
            names = [r[0] for r in db.execute("SELECT DISTINCT symbol FROM candles ORDER BY symbol")]
            acted = [s for s in service.read("corporate_actions.json", {}) if s in set(names)]
            names = sorted({*names[::max(1, len(names) // candles)], *acted})
            for interval in INTERVALS:
                bad += compare(interval, lambda: [b for s in names for b in rustcore.call("candles", stamp, symbol=s, interval=interval, limit=500)],
                               lambda: [b for s in names for b in service.records(s, interval, limit=500, db=db, now=now)])
    return bad


def check_orders(names, now):
    """The intraday book's orders for every share, as if its last bar had just closed and buyers were ahead, then sellers."""
    cases = []
    if not (RUNTIME / "candles.db").exists():
        return 0
    with data.readonly(RUNTIME / "candles.db") as db:
        for symbol in names:
            bars, daily = (service.records(symbol, interval, limit=120, db=db, now=now) for interval in ("15m", "1d"))
            if bars and daily:
                last = bars[-1]["c"]
                cases += [(bars, daily[:-1], last - .05, last + .05, lean, None) for lean in (.4, -.4)]
    rules, floor = CONFIG["intraday"], CONFIG["risk"]["stop_floor"]
    keys = ("bars", "daily", "bid", "ask", "imbalance", "ex_date")
    return compare("intraday", lambda: [rustcore.call("intraday_orders", **dict(zip(keys, c)), at=now.isoformat(), rules=rules, stop_floor=floor) for c in cases],
                   lambda: [intraday.python_orders(*c, now) for c in cases])


def plain(value):
    """What the browser would get: numpy numbers as JSON numbers, tuples as lists."""
    return json.loads(json.dumps(value))


def check_lab(symbol, limit=4000):
    """Every rule's positions and the whole Strategy Lab for one stock, at every bar size it has enough bars of."""
    print(f"Strategy Lab, {symbol}", flush=True)
    bad = 0
    for interval in INTERVALS:
        bars = service.records(symbol, interval, limit=limit)
        if not bars:
            continue
        context = india_rules.context(symbol) if interval == "1d" else None
        rows = lambda got: [[k, name, list(pos)] for k, (name, pos) in got[0].items()]
        bad += compare(f"{interval} rules", lambda: plain(rows(lab.signals(bars, interval, context))),
                       lambda: plain(rows(lab.python_signals(bars, interval, context))))
        for product in ("CNC", "MIS") if interval in ("5m", "15m") else ("CNC",):
            if len(bars) >= 400:
                bad += compare(f"{interval} {product}", lambda: lab.run(bars, interval, product, verified=True, symbol=symbol) | {"catalog": None},
                               lambda: plain(python_lab(bars, interval, product, context)))
    if rustcore.status() != "loaded":
        print("  ", rustcore.status())
        bad += 1
    return bad


def python_lab(bars, interval, product, context):
    found = lab.python_run(bars, interval, product, context)
    return {"rows": found["rows"], "pbo": found["pbo"], "splits": found["splits"], "missing": lab.missing_rules(), "timing": found["timing"],
            "promoted": found["promoted"], "catalog": None, "product": product, "interval": interval, "as_of": bars[-1]["t"],
            "source": bars[-1].get("source", "supplied history")}


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--at", nargs="+", default=["now"], metavar="TIME", help="'now' or an IST time such as 2026-12-01T10:30")
    parser.add_argument("--lab", nargs="+", default=[], metavar="SYMBOL", help="compare the Strategy Lab for these stocks instead")
    parser.add_argument("--candles", type=int, default=0, metavar="N", help="also compare the bars of about N symbols, every interval")
    args = parser.parse_args()
    if not rustcore.ready():
        raise SystemExit(f"Rust core: {rustcore.status()}")
    bad = sum(check_lab(s) for s in args.lab) if args.lab else sum(check(moment, args.candles) for moment in args.at)
    print(f"{bad} differences" if bad else "Rust and Python agree")
    return bool(bad)


if __name__ == "__main__":
    sys.exit(main())
