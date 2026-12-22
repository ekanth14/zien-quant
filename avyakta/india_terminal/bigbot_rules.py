"""Arithmetic of the Big Player Paper Bot (paper only). Pure functions on Decimal: no clock, file, network or order code.
The paper engine (bigbot.py) and the study (bigbot_research.py) both take every level, first touch, size and rupee
result from here, so one set of tests covers both.

    d = +1 long, -1 short        E = entry (study: the reference price; paper: the simulated entry fill)
    s = 0.003 or 0.006           g = 0.010
    move %   = 100 x d x (P / E - 1)
    research rules only: s = k x ATR, the stock's own average daily range, and there may be no target
    stop     = E x (1 - d x s)            target = E x (1 + d x g)
    gross Rs = d x qty x (exit - entry)   net Rs = gross - charges

Touches are inclusive and compared as d x (P - E) against s x E and g x E: no division, so an exact touch is exact.
"""
from __future__ import annotations

from dataclasses import dataclass, replace
from decimal import ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, Decimal
from typing import Callable, Dict, Iterable, List, Optional, Sequence, Tuple

ENGINE_VERSION = "bigbot-1 (22 Dec 2026)"
TARGET = Decimal("0.010")
HOLD = 3600                 # seconds
MAX_GAP = 60                # study: the largest hole between two observations of a complete hour
ENTRY_WINDOW = 45           # seconds after first seen in which the entry quote must arrive
FIRST_SEEN_MAX = 60         # seconds after the bar closed in which the radar must have recorded the alert
BPS = Decimal(10000)
PAISA = Decimal("0.01")
LONG, SHORT = 1, -1


@dataclass(frozen=True)
class Clue:
    """A condition on the alert itself, using only what is known when it appears. Distances are measured in the stock's
    own average daily range (ATR), so a quiet and a wild stock are judged alike.
      vwap_atr   how far the alert bar closed beyond the day's volume-weighted average price, in the alert's direction
      move_atr   how far the alert bar itself moved, open to close, in the alert's direction
      smooth     how straight the way was inside the alert bar (inside_bar below), in the alert's direction: 1 = a line"""
    name: str
    below: Optional[Decimal] = None
    at_least: Optional[Decimal] = None

    def value(self, direction: str, clues: Dict[str, object]) -> Optional[Decimal]:
        """None when an input is missing: the bot then does not trade, it never guesses."""
        if self.name == "smooth":
            straight = clues.get("smooth")
            return None if straight is None else dec(straight) if direction == "UP" else -dec(straight)
        base, close, atr = clues.get("vwap" if self.name == "vwap_atr" else "open"), clues.get("close"), clues.get("atr")
        if not base or not close or not atr:
            return None
        move = (dec(close) / dec(base) - 1) / dec(atr)
        return move if direction == "UP" else -move

    def passes(self, value: Decimal) -> bool:
        return (self.below is None or value < self.below) and (self.at_least is None or value >= self.at_least)


@dataclass(frozen=True)
class Strategy:
    key: str
    name: str
    follow: bool                         # True: BIG UP long, BIG DOWN short; False: the opposite side
    stop: Decimal                        # part of the entry price, or with in_atr a multiple of the average daily range
    target: Optional[Decimal] = TARGET   # None: no target, a gain runs until the time exit
    hold: Optional[int] = HOLD           # seconds; None: until the session's square-off
    research: bool = False               # added after the original study; always reported apart from the baseline
    in_atr: bool = False
    only: Optional[str] = None           # the one alert direction it takes
    clue: Optional[Clue] = None
    words: str = ""

    def side(self, direction: str) -> int:
        """+1 (buy first) or -1 (sell first) for an alert that points UP or DOWN."""
        if direction not in ("UP", "DOWN"):
            raise ValueError("An alert points UP or DOWN")
        up = 1 if direction == "UP" else -1
        return up if self.follow else -up

    def fitted(self, atr: Optional[object]) -> "Strategy":
        """The same rule with its stop as a plain part of the entry price for one stock."""
        if not self.in_atr:
            return self
        if not atr or dec(atr) <= 0:
            raise ValueError("The stock's average daily range is unknown")
        return replace(self, stop=self.stop * dec(atr), in_atr=False)


STRATEGIES: Dict[str, Strategy] = {s.key: s for s in (
    Strategy("follow_a", "Follow A", True, Decimal("0.003"), words="With the alert. Stop 0.3 %, target 1 %, out after 60 minutes."),
    Strategy("follow_b", "Follow B", True, Decimal("0.006"), words="With the alert. Stop 0.6 %, target 1 %, out after 60 minutes."),
    Strategy("reverse_a", "Reverse A", False, Decimal("0.003"), words="Against the alert. Stop 0.3 %, target 1 %, out after 60 minutes."),
    Strategy("reverse_b", "Reverse B", False, Decimal("0.006"), words="Against the alert. Stop 0.6 %, target 1 %, out after 60 minutes."),
    Strategy("fresh_run", "Fresh run", True, Decimal("0.5"), None, None, True, True, None, Clue("vwap_atr", below=Decimal("0.4")),
             "With the alert, but only while the price is still near the day's average price (within 0.4 of the stock's usual daily "
             "range). Stop at half that range, no target, out at the square-off."),
    Strategy("fade_stretch", "Fade stretch", False, Decimal("1"), None, HOLD, True, True, "UP", Clue("move_atr", at_least=Decimal("0.7")),
             "Sell short after a BIG UP whose candle alone moved at least 0.7 of the stock's usual daily range. Stop at one full "
             "range, no target, out after 60 minutes."),
    Strategy("smooth_run", "Smooth run", True, Decimal("0.5"), None, None, True, True, None, Clue("smooth", at_least=Decimal("0.57")),
             "With the alert, but only when the price got there steadily: the candle's net change is at least 0.57 of all its "
             "one-minute changes added up. Stop at half the stock's usual daily range, no target, out at the square-off."))}
BASELINE = tuple(k for k, s in STRATEGIES.items() if not s.research)
RESEARCH = tuple(k for k, s in STRATEGIES.items() if s.research)
# What the owner may choose as the main rule. The reverse settings only ever run as shadows. Fade stretch lost money in its
# check period and Smooth run rests on fewer than 200 alerts, so both are compared but not offered.
SELECTABLE = ("follow_a", "follow_b", "fresh_run")


def dec(x) -> Decimal:
    """A Decimal from a stored number or text. Floats go through their shortest text, so 99.7 stays 99.7."""
    d = x if isinstance(x, Decimal) else Decimal(str(x))
    if not d.is_finite():
        raise ValueError("A finite number is needed")
    return d


def paise(x: Decimal) -> Decimal:
    return x.quantize(PAISA, rounding=ROUND_HALF_UP)


def average_range(days: Sequence[Tuple[Decimal, Decimal, Decimal]], n: int = 14) -> Optional[Decimal]:
    """The stock's usual daily range: the mean of the last n true ranges, each as a part of the close before it.
    days: (high, low, close) of finished sessions, oldest first. A day of 25 % or more is left out (a split or bonus
    that the archive has not adjusted). None with fewer than n + 1 days, or fewer than 10 usable ones."""
    rows = [tuple(dec(x) for x in r) for r in days[-(n + 1):]]
    if len(rows) < n + 1:
        return None
    ranges = [max(h - l, abs(h - c0), abs(l - c0)) / c0 for (_, _, c0), (h, l, _) in zip(rows, rows[1:]) if c0 > 0]
    ranges = [x for x in ranges if x < Decimal("0.25")]
    return sum(ranges, Decimal(0)) / len(ranges) if len(ranges) >= 10 else None


def inside_bar(prices: Sequence[Tuple[float, float]], before: Optional[float] = None) -> Dict[str, Optional[float]]:
    """What went on inside a 15-minute bar. prices: (last price, volume) of each of its minutes; before: the last price ahead
    of it. Both answers are None with fewer than 13 of the 15 minutes.
      smooth   net change / all minute-to-minute changes added up: 1 straight up, -1 straight down, near 0 back and forth
      buying   volume of the rising minutes less that of the falling ones, as a share of all volume (1 all buying)"""
    if len(prices) < 13:
        return {"smooth": None, "buying": None}
    last = start = prices[0][0] if before is None else before
    way = signed = volume = 0.0
    for price, traded in prices:
        way += abs(price - last)
        signed += traded * ((price > last) - (price < last))
        volume += traded
        last = price
    return {"smooth": round((last - start) / way, 4) if way else 0.0, "buying": round(signed / volume, 4) if volume else None}


# ---------------------------------------------------------------------------------------------- levels and touches
def move_pct(d: int, entry: Decimal, price: Decimal) -> Decimal:
    return 100 * d * (price / entry - 1)


def levels(d: int, entry: Decimal, stop: Decimal, target: Optional[Decimal] = TARGET) -> Tuple[Decimal, Optional[Decimal]]:
    """(stop price, target price or None), before tick rounding."""
    return entry * (1 - d * stop), None if target is None else entry * (1 + d * target)


def touch(d: int, entry: Decimal, price: Decimal, stop: Decimal, target: Optional[Decimal] = TARGET) -> Optional[str]:
    """'stop', 'target' or None for one observed price. Both levels count when exactly reached."""
    gain = d * (price - entry)
    if gain <= -stop * entry:
        return "stop"
    if target is not None and gain >= target * entry:
        return "target"
    return None


@dataclass(frozen=True)
class Outcome:
    exit: str                    # stop | target | time | ambiguous | incomplete
    seconds: Optional[int]
    price: Optional[Decimal]
    move: Optional[Decimal]      # percent, in the trade's own direction, before costs


def complete(seconds: Sequence[float], hold: int = HOLD, max_gap: int = MAX_GAP) -> bool:
    """Is this a full study hour: a sample at 0, one exactly at the end, and no hole over max_gap seconds?"""
    inside = [s for s in seconds if 0 <= s <= hold]
    return bool(inside) and inside[0] == 0 and inside[-1] == hold and all(b - a <= max_gap for a, b in zip(inside, inside[1:]))


def first_touch(samples: Iterable[Tuple[float, Decimal]], d: int, entry: Decimal, stop: Decimal,
                target: Optional[Decimal] = TARGET, hold: int = HOLD) -> Outcome:
    """The study's rule: later samples in time order, first level reached wins, and the last sample is tested against
    the levels before it becomes a time exit. samples: (seconds after the reference, price); the reference is second 0."""
    last = None
    for sec, price in samples:
        if sec <= 0:
            continue
        if sec > hold:
            break
        hit = touch(d, entry, price, stop, target)
        if hit:
            return Outcome(hit, int(sec), price, move_pct(d, entry, price))
        last = (sec, price)
    if last and last[0] == hold:
        return Outcome("time", hold, last[1], move_pct(d, entry, last[1]))
    return Outcome("incomplete", None, None, None)


def bar_touch(d: int, entry: Decimal, o: Decimal, h: Decimal, l: Decimal, stop: Decimal, target: Optional[Decimal] = TARGET) -> Optional[str]:
    """One OHLC bar. The open is the bar's first trade, so a level it already passed came first. A bar that reaches both
    levels afterwards does not say which came first: 'ambiguous'."""
    at_open = touch(d, entry, o, stop, target)
    if at_open:
        return at_open
    worst, best = (l, h) if d > 0 else (h, l)
    stopped = touch(d, entry, worst, stop, target) == "stop"
    reached = touch(d, entry, best, stop, target) == "target"
    return "ambiguous" if stopped and reached else "stop" if stopped else "target" if reached else None


# ---------------------------------------------------------------------------------------------- the price grid
def fallback_tick(price: Decimal) -> Decimal:
    """NSE's equity tick by price level (from 15 Apr 2025), used only where the quote carries no tick; such a tick is
    labelled unverified and blocks new entries."""
    for limit, step in ((250, "0.01"), (1000, "0.05"), (5000, "0.10"), (10000, "0.50"), (20000, "1")):
        if price < limit:
            return Decimal(step)
    return Decimal(5)


def to_grid(price: Decimal, tick: Decimal, up: bool) -> Decimal:
    return (price / tick).to_integral_value(rounding=ROUND_CEILING if up else ROUND_FLOOR) * tick


def on_grid(price: Decimal, tick: Decimal) -> bool:
    return tick > 0 and price % tick == 0


def grid_levels(d: int, entry: Decimal, stop: Decimal, target: Optional[Decimal], tick: Decimal) -> Tuple[Decimal, Optional[Decimal]]:
    """Both levels moved AWAY from the entry to the next tick (long: stop down, target up). A traded price is always on
    the grid, so it reaches the rounded level exactly when it reaches the unrounded one: rounding changes no outcome."""
    s, t = levels(d, entry, stop, target)
    return to_grid(s, tick, up=d < 0), None if t is None else to_grid(t, tick, up=d > 0)


def worse(price: Decimal, side: str, tick: Decimal) -> Decimal:
    """A market fill's price moved to the tick that is worse for the trader: a buy up, a sale down."""
    return to_grid(price, tick, up=side == "BUY")


def slipped(price: Decimal, side: str, bps: Decimal) -> Decimal:
    return price * (1 + (bps if side == "BUY" else -bps) / BPS)


# ---------------------------------------------------------------------------------------------- fills
Level = Tuple[Decimal, int]


def walk(book: Sequence[Level], qty: int, side: str, limit: Optional[Decimal] = None) -> Tuple[int, Optional[Decimal]]:
    """Take visible quantity level by level, never past `limit`. (filled quantity, average price or None)."""
    left, cost = qty, Decimal(0)
    for price, size in book:
        if left <= 0 or (limit is not None and (price > limit if side == "BUY" else price < limit)):
            break
        take = min(left, size)
        cost += take * price
        left -= take
    done = qty - left
    return done, (cost / done if done else None)


def market_fill(book: Sequence[Level], qty: int, side: str, slip_bps: Decimal, tick: Decimal) -> Tuple[int, Optional[Decimal]]:
    """A simulated market order: the average visible price on the side it must cross (so the spread is paid once, by the
    choice of side), then the stated slippage, then the worse tick."""
    done, average = walk(book, qty, side)
    return (done, worse(slipped(average, side, slip_bps), side, tick)) if done else (0, None)


def gross(d: int, qty: int, entry: Decimal, exit_: Decimal) -> Decimal:
    return d * qty * (exit_ - entry)


# ---------------------------------------------------------------------------------------------- position size
Charges = Callable[[str, Decimal, int], Decimal]          # (side, price, quantity) -> total rupees


@dataclass(frozen=True)
class Size:
    qty: int
    bound_by: str                 # the limit that set the quantity
    allowed: Dict[str, int]       # whole shares each limit alone would allow
    entry: Optional[Decimal] = None
    stop: Optional[Decimal] = None
    target: Optional[Decimal] = None
    notional: Optional[Decimal] = None
    loss_at_stop: Optional[Decimal] = None      # estimated: price loss, half the spread, exit slippage, both legs' charges
    round_trip: Optional[Decimal] = None        # estimated charges of both legs


def stop_fill_estimate(d: int, stop_price: Decimal, spread: Decimal, slip_bps: Decimal, tick: Decimal) -> Decimal:
    """Where a stop would probably fill: the stop triggers on the last price, the exit crosses to the other side of the
    book (half the spread away) and slips. A gap can always be worse."""
    side = "SELL" if d > 0 else "BUY"
    return worse(slipped(stop_price - d * spread / 2, side, slip_bps), side, tick)


def _largest(ok: Callable[[int], bool], top: int) -> int:
    """The largest whole quantity from 0 to `top` that passes a test which only gets harder as quantity grows."""
    lo, hi = 0, max(0, top)
    while lo < hi:
        mid = (lo + hi + 1) // 2
        lo, hi = (mid, hi) if ok(mid) else (lo, mid - 1)
    return lo


def size(d: int, entry_book: Sequence[Level], exit_book: Sequence[Level], strategy: Strategy, *, tick: Decimal, spread: Decimal,
         slip_bps: Decimal, charges: Charges, risk_budget: Decimal, max_notional: Decimal, exposure_room: Decimal,
         cash: Decimal, depth_share: Decimal) -> Size:
    """Whole shares such that the estimated loss at the stop, including the round trip's charges, fits the risk budget,
    and the position also fits the allocation, the exposure left, the free cash (no leverage: a short sets aside its
    full value too) and a share of the quantity visible on both sides of the book. `strategy` must be fitted()."""
    if strategy.in_atr:
        raise ValueError("Fit the rule to the stock's daily range first")
    first, last = ("BUY", "SELL") if d > 0 else ("SELL", "BUY")
    visible = min(sum(q for _, q in entry_book), sum(q for _, q in exit_book))
    top = int(visible * depth_share)

    def plan(q: int):
        done, entry = market_fill(entry_book, q, first, slip_bps, tick)
        if done < q or entry is None:
            return None
        stop, target = grid_levels(d, entry, strategy.stop, strategy.target, tick)
        out = stop_fill_estimate(d, stop, spread, slip_bps, tick)
        fees = charges(first, entry, q) + charges(last, out, q)
        return {"entry": entry, "stop": stop, "target": target, "notional": q * entry, "round_trip": fees,
                "loss_at_stop": -gross(d, q, entry, out) + fees}

    def within(key: str, limit: Decimal) -> Callable[[int], bool]:
        def ok(q: int) -> bool:
            p = plan(q)
            return p is not None and (p["notional"] + p["round_trip"] if key == "cash" else p[key]) <= limit
        return ok
    tests = {"risk": within("loss_at_stop", risk_budget), "allocation": within("notional", max_notional),
             "exposure": within("notional", exposure_room), "cash": within("cash", cash)}
    allowed = {**{k: _largest(ok, top) for k, ok in tests.items()}, "liquidity": top}
    qty = min(allowed.values())
    bound = next(k for k in allowed if allowed[k] == qty)
    while qty > 0 and not all(ok(qty) for ok in tests.values()):      # tick rounding can move the average by a tick
        qty -= 1
    return Size(qty, bound, allowed, **plan(qty)) if qty > 0 else Size(0, bound, allowed)


# ---------------------------------------------------------------------------------------------- results
def breakeven(stop: Decimal, cost: Decimal, target: Decimal = TARGET) -> Decimal:
    """The share of trades that must reach the target before the stop to break even, when both levels fill exactly and a
    round trip costs `cost` (a fraction of the entry): (s + c) / (s + g). Without costs or drift, a price moving at
    random reaches the target first in s / (s + g) of trades, so the difference is what an alert has to add."""
    return (stop + cost) / (stop + target)


def summary(nets: Sequence[Decimal]) -> Dict[str, object]:
    """Win rate, average, median, profit factor, largest loss and the drawdown of the running total, in trade order."""
    n = len(nets)
    if not n:
        return {"n": 0}
    ordered = sorted(nets)
    mid = ordered[n // 2] if n % 2 else (ordered[n // 2 - 1] + ordered[n // 2]) / 2
    gains, losses = sum((x for x in nets if x > 0), Decimal(0)), -sum((x for x in nets if x < 0), Decimal(0))
    return {"n": n, "wins": sum(x > 0 for x in nets), "losses": sum(x < 0 for x in nets), "total": sum(nets, Decimal(0)),
            "average": sum(nets, Decimal(0)) / n, "median": mid, "profit_factor": gains / losses if losses else None,
            "largest_loss": ordered[0] if ordered[0] < 0 else Decimal(0), "drawdown": drawdown(nets)}


def drawdown(steps: Iterable[Decimal]) -> Decimal:
    """The largest fall of a running total below its earlier peak (which starts at zero). Never negative."""
    total = peak = worst = Decimal(0)
    for x in steps:
        total += x
        peak = max(peak, total)
        worst = max(worst, peak - total)
    return worst


def quantiles(values: List[Decimal], *shares: str) -> List[Decimal]:
    ordered = sorted(values)
    return [ordered[min(len(ordered) - 1, int(Decimal(s) * len(ordered)))] for s in shares]
