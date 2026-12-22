#!/usr/bin/env python3
"""AVYAKTA | LONG-TERM CNC RESEARCH LAB
15 December 2026 · frozen review of the installation in ~/ZillersIndia
One editable Python file. Read this first section as a report. Full numerical
output is at the bottom. The code in between runs independently of the site.

HOW TO USE
    cd ~/Documents/finance
    ~/ZillersIndia/venv/bin/python -B Avyakta_CNC_Research_Lab_20261215.py
    Append --test for offline checks or --run to recompute using the local
    candle and stock master archives. --runtime PATH changes the input folder.
    Requires Python 3.10+ and NumPy. Snapshot copies live only in a temporary
    folder. Archive revisions may change a replay. Research only. No order API.

DECISION
Keep the incumbent as the benchmark. Investigate smaller starting allocations
under the existing drawdown constraint first. Then test the 50/25/25 ranking
in parallel against identical sizing. Avoid selecting a strategy just because
it posts the best cumulative return. No candidate has established superiority.

1 | What the website does today
Source map, relative to ~/ZillersIndia
  config/india.json, india_terminal/longterm.py (snapshot, plan, build, refresh)
  india_terminal/fleet.py (longterm_step, longterm_orders, longterm_buy)
  india_terminal/ledger.py (entry and book limits), books.py, market.py,
  cnc.py, cnc_target.py, __main__.py (/api/pnl/longterm),
  docs/LONGTERM_RESEARCH.md and india_terminal/longterm_research.json.

Configured mode is paper. The separate TREND signals route to MIS. The
longterm_momentum rule manages only holdings with exit_policy=longterm.
Other CNC holdings consume slots. The local ledger snapshot showed 28 closed
CNC rows tagged EMA 9/21 and zero open CNC rows. Those older exits do not
validate momentum_v1. A selected mode alone does not prove the fleet is active.

Filter to known eligible sectors, at least 252 closes, price >= Rs 50, 20-day
median turnover >= Rs 10 crore with at least 15 observations. Take the 200
highest 126-day median turnovers, minimum 60 observations. The current
snapshot also evaluates existing holdings outside that list. This universe
is different from official historical Nifty 200 membership.
Fit log(close) on time for 90 sessions. Rank by expm1(250*slope) times R².
Close must exceed SMA100. Reject when exp(max absolute log change)-1 >= .15.
That excludes a decline of about 13.04% as well as a rise of 15%. Preserve
this exact convention in comparisons, and label it correctly if displayed.
A first or monthly review fills available slots from ranks 1 to 24, keeping
eligible holdings through rank 24. Weekly review sells below SMA100. Queue
rechecks, pending exits and next-session processing matter. The Nifty 200-day
average is displayed, with no hard regime gate in build(). A separate five-day
swing policy, MIS reversals and LLM opinions are outside this ranking.

Rs 10 lakh cash delivery book, 12 slots, three per sector, four new entries
per day. 95% / 12 = 7.9167% initial allocation, subject to 10% single-name
and 95% aggregate limits. The 25% emergency stop implies about Rs 19,792
nominal downside on a Rs 79,167 position before gaps and costs. The general
0.5% risk budget does not size this branch of ledger.entry. The long-term
proposal uses a distant placeholder target and expiry. There is no ordinary
fixed profit-taking rule in the planner. Weekly and monthly exits can let
winners run. The fleet checks plans about every minute and attempts orders
between 09:16 and 14:30 IST at roughly 30-second intervals, exits first.
It uses depth and market safeguards. The long-term proposal gets a rule-based
approval record. Conviction 10 is a routing flag, not a win probability.

2 | Existing evidence and reproducibility
The 8 Dec report records 640 sessions from 13 May 2024, 1,266 stocks,
92 variants, +14.57% annualized, -23.87% worst drawdown, 0.78 Sharpe,
148 closed trades, 40% profitable, -17.19% in 2025 and deflated Sharpe 0.30.
These are saved figures. The earlier study also covered Donchian, Minervini,
Weinstein, 52-week high, moving-average cross, 63-day momentum, low volatility,
ATR trails and broad-market gates. A hard Nifty trend gate and wholesale ATR
sizing sacrificed return there. This study uses new variants and shared costs.

3 | New controlled replay
610 Nifty dates, July 1 2024 through Dec 14 2026. Earlier daily bars warm up
the factors. The 1,267 symbol count is raw archive coverage, not simultaneous
eligible names. FYERS, Upstox and NSE rows share one archive. The Nifty 50
price series returned 8.00% over the full period with a 15.77% drawdown.
Start and end years are partial. All results are simulated, before income tax.

At 5 basis points adverse slippage per side, screening strategies without
book-level entry pauses isolates ranking and sizing effects. These runs
cannot be treated as expected returns from the configured book.

Case          Total   Annualized   Worst drawdown   Sharpe   2025    Closed
Reference    19.36%      7.58%        -24.25%        0.48   -17.56%    142
Blend        23.35%      9.06%        -23.30%        0.55   -10.55%    134
Risk         18.04%      7.09%        -18.82%        0.50   -12.92%    141
Combined     16.26%      6.42%        -21.14%        0.46    -7.93%    133
Guarded      11.88%      4.75%        -20.49%        0.37    -7.30%    135

The blend advantage narrowed from 3.99 percentage points to 0.62 at 30 bp.
From Feb 26 2026 with earlier holdings carried, the blend gained 30.37%
against 30.67%. From a fresh January 2026 start it gained 30.55% against
38.18%. The paired 20-day circular block bootstrap (2,000 draws) gives
[-9.98, +12.64] percentage points for annualized mean log excess at 5 bp.
This range includes zero. It is exploratory, without multiple-test correction.
The overlapping start dates are sensitivity tests, not independent samples.
The older study already saw much of this period. No pristine holdout remains.

4 | Why the pause matters
At each opening after planned exits the lab blocks new purchases on a 3%
loss versus prior close or 15% drawdown versus the highest prior daily NAV.
It continues exits. This approximates a continuously monitored book. There
are no manual resets or deposits. The reference blocked entries on 454 days,
ended in cash and lost 15.69% cumulatively. Blend lost 11.73% with 467
blocked days. A cash-only book below its high-water limit cannot recover
through its positions. A pause cannot prevent gap losses through the limit.
Surface the date, peak, current NAV, drawdown, reason and blocked candidates
for human review. Keep the existing halt and manual peak-review authority.

A follow-up experiment halves new position sizes (about Rs 39,583 at initial
NAV for equal sizing). It was conceived after seeing the pause results.
This reduces exposure, and cash earns zero. It is not a guarantee of safety.
Under the same pause approximation and 5 bp slippage the half-size cases were

Case             Total   Annualized   Worst drawdown   2025     Pause days
Reference       10.53%      4.22%       -12.49%       -8.79%       1
Blend           10.92%      4.38%       -12.37%       -5.14%       1
Risk            10.32%      4.14%        -9.26%       -6.07%       1

The extra 0.39 points for blend at the same smaller size is weak evidence.
The risk variant produced the smallest drawdown here. Compare against a
cash-matched benchmark and a total-return index before attributing skill.

5 | Candidate formulas and implementation choices
Blend = 0.50 P(Clenow) + 0.25 P(M6) + 0.25 P(M12), P is midrank percentile.
Mk = log(C[t-21]/C[t-21-k]) / max(.08,annualized volatility), k=126,252.
Use 252 log returns ending 21 sessions ago for volatility. Require 274
consecutive closes. This jointly tests longer history and ranking changes.
It is an NSE-inspired adaptation. The latest 21 sessions are skipped only
in the two long factors. Avoid double counting correlated momentum scores.

Risk keeps the reference ordering. Multiply the initial share by
clip(sqrt(.28 / annualized 63-day sigma), .60, 1.15). Reject correlations
>= .85 to a holding. Shrink the covariance matrix 25% toward its diagonal,
then bisect the candidate weight to keep modeled annualized volatility at
or below 18%. Existing positions are not forcibly cut. Risk can exceed that
estimate after price moves. The fixed shrinkage is a design choice.
Combined applies blend and risk. Guarded also scales additions by
clip(.16 / Nifty annualized 63-day sigma, .5, 1) and skips gaps over 5%.
It gave up substantial upside. Avoid enabling every overlay at once.

6 | Research safeguards and remaining gaps
Frozen app functions are marked below. The replay is an independent simulator.
The reference ranks the eligible universe only. Existing out-of-universe
holdings can be retained by the site and dropped here. Fresh cash starts,
missing-data freezes, 0.1% turnover cap, 0.5% minimum ticket, one opening fill,
and the absence of other books, manual holdings, live order retries, AI,
intraday depth, circuit, broker and surveillance checks all affect results.
The daily opening print is a proxy for a later executable price. The gap
screen observes that same print, making it optimistic. Require next available
ask after a decision for forward practice. The same-day sale lock holds
through the entry session. Stops use the worse opening price through a gap
or the stop on a later low, then slippage. Unavailable bars carry last marks
and block additions. The 5 bp reference carried 20 position-days of stale
marks and deferred one missing-data review. Verify suspended names separately.

18 extreme overnight gaps were normalized prospectively using the local
ratio heuristic. No position encountered one in the main 5 bp runs. Always
reconcile against dated splits, bonuses, mergers and provider adjustments
before accepting results. Survivorship, today's sector classifications,
missing delistings, absent dividends and inconsistent historical vendor
adjustments can bias comparisons. Nifty is a price benchmark without fees.
Portfolio NAV includes open holdings at last mark with no end liquidation.
Sharpe uses daily arithmetic returns, 252 days and zero risk-free rate.
Annualized growth uses 252/number of return observations.

Frozen config rates include CNC brokerage 0.3% capped at Rs 20, STT 0.1%
each side, stamp duty on purchases and the configured DP, GST and exchange
rates. The earlier report describes Zerodha pricing. Check dated contract
notes and broker profiles before relying on either. Slippage models round
trip friction, with no separate observed bid-ask series. Replaying higher
costs changes whole-share quantities and subsequent opportunities.

The isolated quality_overlay() requires dated ROE, debt/equity, EPS
variability, an audited flag and first-known timestamps. Local fundamentals
showed 112 consolidated and 23 standalone symbols, potentially overlapping,
with no complete ROE/debt fields or revision history. Keep this outside
the tested ranking. Future tests should rank within comparable industries,
use restatements only after receipt, and measure factor coverage each date.
review_flags() illustrates fail-closed entry checks. Its spread/depth limits
are experimental, separate from the historical test.

7 | Future comparison protocol
Freeze the reference, half-reference, half-blend and half-risk code before
new data arrive. Shadow only. Store run ID, rule version, input hashes,
calendar, eligibility, per-factor ranks, cash, blocked reason, time of first
available quote, proposed and filled quantities, slippage, fees and daily
marked NAV. Count missed and partial fills. Compare equal capital, identical
restrictions and cash returns across all books. Monitor returns, downside,
turnover, concentration, drawdown duration, manual interventions and excess
returns versus a dated liquid basket and Nifty TRI. Reassess after at least
12 new monthly reviews and a stressed market period. Require data and fill
reconciliation, cost resilience, stable subperiod results and explicit owner
review before any adoption. A profitable retrospective run is insufficient.

8 | Online references and how to use them
NSE Indices, volatility-adjusted six and twelve month price momentum
https://www.niftyindices.com/indices/equity/strategy-indices/nifty200-momentum-30
NSE quality factors and data requirements
https://www.niftyindices.com/indices/equity/strategy-indices/nifty200-quality-30
Daniel and Moskowitz, crash exposure and rebounds
https://www.nber.org/papers/w20439
Barroso and Santa-Clara, volatility scaling in a long-short setting
https://www.sciencedirect.com/science/article/abs/pii/S0304405X14002566
Novy-Marx and Velikov, turnover costs and holding buffers
https://www.nber.org/papers/w20721
Open-source NSE Clenow implementation for ranking comparison
https://github.com/G1BS/nse-momentum-clenow
QuantConnect LEAN optimizer and trailing stop references
https://github.com/QuantConnect/Lean/blob/master/Algorithm.Framework/Portfolio/RiskParityPortfolioOptimizer.py
https://github.com/QuantConnect/Lean/blob/master/Algorithm.Framework/Risk/TrailingStopRiskManagementModel.py
PyPortfolioOpt covariance estimators
https://github.com/PyPortfolio/PyPortfolioOpt/blob/main/pypfopt/risk_models.py
QuantStats reporting reference
https://github.com/ranaroussi/quantstats/blob/main/quantstats/reports.py
Broker pricing reconciliation
https://zerodha.com/charges
External work informed the design. New code was written independently.
The local frozen functions are copied from the user's installed project.
"""
from __future__ import annotations
import argparse
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
import math
from pathlib import Path
import sqlite3
import tempfile
from typing import Any, Dict, Iterable, List, Optional, Sequence
from collections import Counter
from contextlib import closing
import numpy as np

SESSIONS = 250
INDEX = "NSE:NIFTY50-INDEX"
IST = timezone(timedelta(hours=5, minutes=30))
CFG = {'mode': 'paper', 'trend_tier': 'mis', 'universe': 200, 'min_price': 50, 'min_turnover': 100000000, 'min_history': 252, 'lookback': 90, 'trend_sma': 100, 'max_move': 0.15, 'holdings': 12, 'keep_rank': 24, 'sector_cap': 3, 'invest': 0.95, 'weight_cap': 0.1, 'disaster_stop': 0.25, 'trade_from': '09:16', 'trade_until': '14:30', 'exclude_sectors': ['General']}
CONFIG = {'fees': {'CNC': {'brokerage': 0.003, 'stt_buy': 0.001, 'stt_sell': 0.001, 'stamp': 0.00015}, 'MIS': {'brokerage': 0.0003, 'stt_buy': 0, 'stt_sell': 0.00025, 'stamp': 3e-05}, 'brokerage_cap': 20, 'dp': 12.5, 'exchange': 3.0699e-05, 'sebi': 1e-06, 'ipft': 1e-09, 'gst': 0.18}}


# Frozen local Avyakta function from india_terminal/market.py
def charges_inr(segment, side, price, qty, broker_profile=None, *, dp_due=True):
    cfg = broker_profile or CONFIG["fees"]
    if segment not in ("CNC", "MIS") or side not in ("BUY", "SELL"):
        raise ValueError("Choose CNC or MIS and BUY or SELL")
    if type(qty) is not int or qty < 1 or not math.isfinite(price) or price <= 0:
        raise ValueError("A positive price and whole-share quantity are required")
    def number(value):
        return Decimal(str(value))
    value = number(price) * qty
    rates = cfg[segment]
    parts = {"brokerage": min(number(cfg["brokerage_cap"]), value * number(rates["brokerage"])),
             "stt": value * number(rates["stt_" + side.lower()]),
             "exchange": value * number(cfg["exchange"]), "sebi": value * number(cfg["sebi"]),
             "ipft": value * number(cfg["ipft"]),
             "stamp": value * number(rates["stamp"]) if side == "BUY" else Decimal(0),
             "dp": number(cfg["dp"]) if dp_due and side == "SELL" and segment == "CNC" else Decimal(0)}
    taxable = ("brokerage", "exchange", "sebi", "ipft", "dp")
    parts["gst"] = sum(parts[k] for k in taxable) * number(cfg["gst"])
    # Per-fill estimates. A broker may aggregate and round statutory levies on a contract note.
    total = sum(parts.values())
    parts["total"] = total.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
    return {k: float(v) for k, v in parts.items()}


# Frozen local Avyakta function from india_terminal/longterm.py
def regression_momentum(closes, sessions: int = SESSIONS):
    """Clenow's adjusted slope. Fit ln(close) against the session number by least squares over the window. The yearly
    slope is e^(slope x 250) - 1, and the score is that slope x R^2. Takes one window (1-D) or one column per stock
    (2-D) and returns (score, yearly slope, R^2); each is NaN where a close is missing or not positive."""
    c = np.asarray(closes, dtype=float)
    one = c.ndim == 1
    if one:
        c = c[:, None]
    with np.errstate(divide="ignore", invalid="ignore"):
        y = np.log(np.where(c > 0, c, np.nan))
    n = y.shape[0]
    x = np.arange(n, dtype=float) - (n - 1) / 2.0
    sxx = float((x * x).sum())
    ok = np.isfinite(y).all(axis=0) & (n >= 3)
    y = np.where(ok, y, 0.0)
    yc = y - y.mean(axis=0)
    b = (x[:, None] * yc).sum(axis=0) / sxx if sxx > 0 else np.zeros(y.shape[1])
    ss = (yc * yc).sum(axis=0)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        r2 = np.where(ss > 0, b * b * sxx / np.where(ss > 0, ss, 1.0), 0.0)
        slope = np.expm1(b * sessions)
    score = np.where(ok, slope * r2, np.nan)
    slope, r2 = np.where(ok, slope, np.nan), np.where(ok, r2, np.nan)
    if one:
        return float(score[0]), float(slope[0]), float(r2[0])
    return score, slope, r2


# Frozen local Avyakta function from india_terminal/longterm.py
def largest_move(closes):
    """The largest one-session move in the window (|close / previous close - 1| on the log scale, reported as a
    fraction), per column. NaN when no two consecutive closes are known."""
    c = np.asarray(closes, dtype=float)
    one = c.ndim == 1
    if one:
        c = c[:, None]
    with np.errstate(divide="ignore", invalid="ignore"):
        d = np.abs(np.diff(np.log(np.where(c > 0, c, np.nan)), axis=0))
    d = np.where(np.isfinite(d), d, -1.0)
    out = d.max(axis=0) if d.shape[0] else np.full(c.shape[1], -1.0)
    out = np.where(out >= 0, np.expm1(out), np.nan)
    return float(out[0]) if one else out


# Frozen local Avyakta function from india_terminal/longterm.py
def plan(universe: Sequence[dict], holdings: Dict[str, dict], cfg: dict, *, rebalance: bool,
         others: Iterable[Optional[str]] = (), skip: Iterable[str] = (), regime_ok: bool = True,
         paused: bool = False) -> Dict[str, Any]:
    """Tomorrow's orders.

    universe   the stocks that may be held, best score first: dicts {symbol, score, sector}. A stock that fails a
               filter (below its trend average, a move above max_move, missing closes) is left out.
    holdings   {symbol: {"sector", "why_not"}}: the positions the rules manage. why_not says why a holding is
               missing from the universe.
    others     the sectors of the book's other positions (they take slots and sector room, and are never sold here).
    skip       symbols held some other way (never bought twice).
    rebalance  True on a monthly review: ranks are acted on. Otherwise this only fills empty slots, and only when
               cfg["refill_daily"] is set (the live rules do not set it).
    Returns {"sell": {symbol: reason}, "buy": [symbols, best first], "rank": {symbol: rank}}."""
    rank = {u["symbol"]: i + 1 for i, u in enumerate(universe)}
    keep, slots = int(cfg["keep_rank"]), int(cfg["holdings"])
    sell: Dict[str, str] = {}
    if rebalance:
        for s, h in holdings.items():
            r = rank.get(s)
            if r is None:
                sell[s] = h.get("why_not") or "not ranked"
            elif r > keep:
                sell[s] = f"rank {r} (keeps only the top {keep})"
    buy: List[str] = []
    if (rebalance or cfg.get("refill_daily")) and regime_ok and not paused:
        others = list(others)
        staying = [s for s in holdings if s not in sell]
        free = slots - len(staying) - len(others)
        per_sector: Dict[Optional[str], int] = {}
        for sec in [holdings[s].get("sector") for s in staying] + others:
            per_sector[sec] = per_sector.get(sec, 0) + 1
        excluded, skip = set(cfg.get("exclude_sectors") or ()), set(skip)
        limit = int(cfg.get("buy_rank") or keep)
        for u in universe:
            if len(buy) >= free or rank[u["symbol"]] > limit:
                break
            s, sec = u["symbol"], u.get("sector")
            if s in holdings or s in skip or sec in excluded or per_sector.get(sec, 0) >= int(cfg["sector_cap"]):
                continue
            buy.append(s)
            per_sector[sec] = per_sector.get(sec, 0) + 1
    return {"sell": sell, "buy": buy, "rank": rank}


# Frozen local Avyakta function from india_terminal/longterm.py
def _num(x, nd: int = 6):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if math.isfinite(x) else None


# Frozen local Avyakta function from india_terminal/longterm.py
def snapshot(panel: Dict[str, Any], cfg: dict, sector_of: Dict[str, Optional[str]], held: Iterable[str] = (),
             t: Optional[int] = None) -> Dict[str, Any]:
    """The ranking after session t (default: the last one in the panel). `rows` holds every stock the rules look at
    (the liquid universe plus any holding), with its figures. `ranked` lists the stocks that pass the filters, best
    first."""
    c, v = panel["c"], panel["v"]
    t = len(panel["cal"]) - 1 if t is None else t
    n, ma = int(cfg["lookback"]), int(cfg["trend_sma"])
    if t + 1 < max(n, ma, 126):
        raise ValueError("Not enough daily history for the long-term ranking")
    with np.errstate(invalid="ignore"):
        tv = c * v
    win20, win126 = tv[t - 19:t + 1], tv[t - 125:t + 1]
    cnt20, cnt126 = np.isfinite(win20).sum(axis=0), np.isfinite(win126).sum(axis=0)
    import warnings
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", RuntimeWarning)
        to20 = np.where(cnt20 >= 15, np.nanmedian(win20, axis=0), np.nan)
        turn = np.where(cnt126 >= 60, np.nanmedian(win126, axis=0), np.nan)
    bars = np.isfinite(c[:t + 1]).sum(axis=0)
    wma = c[t - ma + 1:t + 1]
    sma = np.where(np.isfinite(wma).all(axis=0), np.where(np.isfinite(wma), wma, 0.0).sum(axis=0) / ma, np.nan)
    window = c[t - n + 1:t + 1]
    score, slope, r2 = regression_momentum(window)
    move = largest_move(window)
    close = c[t]
    syms = panel["symbols"]
    excluded = set(cfg.get("exclude_sectors") or ())
    with np.errstate(invalid="ignore"):
        eligible = (close >= float(cfg["min_price"])) & (to20 >= float(cfg["min_turnover"])) & (bars >= int(cfg["min_history"]))
    known = np.array([(sector_of.get(s) not in (None, "") and sector_of.get(s) not in excluded) for s in syms])
    tvs = np.where(eligible & known & np.isfinite(turn), turn, -1.0)
    order = [j for j in np.argsort(-tvs) if tvs[j] > 0][:int(cfg["universe"])]
    col = {s: j for j, s in enumerate(syms)}
    look = list(dict.fromkeys(order + [col[s] for s in held if s in col]))
    rows, ranked = {}, []
    for j in look:
        s = syms[j]
        why = None
        if not np.isfinite(score[j]):
            why = "missing closes in the last %d sessions" % n
        elif not close[j] > sma[j]:
            why = "closed below its %d-day average" % ma
        elif not move[j] < float(cfg["max_move"]):
            why = "a one-day move above %d %% in %d sessions" % (round(100 * float(cfg["max_move"])), n)
        rows[s] = {"symbol": s, "sector": sector_of.get(s), "close": _num(close[j], 2), "sma": _num(sma[j], 2),
                   "score": _num(score[j]), "slope": _num(slope[j], 4), "r2": _num(r2[j], 4), "move": _num(move[j], 4),
                   "turnover": _num(turn[j], 0), "turnover20": _num(to20[j], 0), "universe": j in order, "why_not": why}
        if why is None:
            ranked.append(rows[s])
    ranked.sort(key=lambda r: -r["score"])
    for i, r in enumerate(ranked):
        r["rank"] = i + 1
    idx = panel["index"]
    with np.errstate(invalid="ignore"):
        good = idx[:t + 1][np.isfinite(idx[:t + 1])]
    regime = {"nifty": _num(idx[t], 2), "sma200": _num(good[-200:].mean(), 2) if len(good) >= 200 else None}
    regime["above"] = (regime["nifty"] > regime["sma200"]) if regime["nifty"] and regime["sma200"] else None
    return {"as_of": panel["cal"][t].isoformat(), "rows": rows, "ranked": ranked, "regime": regime,
            "universe_size": len(order)}

# The rest of the engine is original research code. No Avyakta imports.
START = date(2024, 7, 1)
END = date(2026, 12, 14)
SPLIT = date(2026, 2, 26)
CAPITAL = 1_000_000
CASES = ("reference", "blend", "risk", "combined", "guarded")


def copy_db(source, folder):
    """Read private snapshots. Even SQLite shared memory is private to the lab."""
    import shutil
    target = folder / source.name
    def signature():
        return [(p.stat().st_size, p.stat().st_mtime_ns) if p.exists() else None
                for p in (source, Path(str(source) + "-wal"), Path(str(source) + "-journal"))]
    before = signature()
    if before[2]:
        raise RuntimeError("Rollback journal present. Retry after updates finish.")
    shutil.copyfile(source, target)
    if before[1]:
        shutil.copyfile(str(source) + "-wal", str(target) + "-wal")
    if before != signature():
        raise RuntimeError("Archive changed during copy. Retry when quiet.")
    db = sqlite3.connect(target.as_uri() + "?mode=ro", uri=True)
    db.execute("PRAGMA query_only=ON")
    if db.execute("PRAGMA quick_check").fetchone()[0] != "ok":
        db.close()
        raise ValueError("Archive integrity check failed")
    return db


def read_panel(root):
    with tempfile.TemporaryDirectory() as tmp:
        with closing(copy_db(root / "stock_master.db", Path(tmp))) as db:
            sectors = dict(db.execute("""SELECT symbol, sector FROM stocks
                    WHERE exchange IN ('NSE','NSE/BSE') AND series='EQ'"""))
        with closing(copy_db(root / "candles.db", Path(tmp))) as db:
            rows = db.execute("""SELECT symbol, date(ts,'unixepoch','+330 minutes'),o,h,l,c,v
                       FROM candles WHERE timeframe=1440 AND ts < ?
                       ORDER BY symbol,ts""", (int(datetime(2026,12,15,tzinfo=IST).timestamp()),)).fetchall()
    idx = {d: c for s,d,o,h,l,c,v in rows if s == INDEX and c > 0}
    days = sorted(idx)
    names = sorted({r[0] for r in rows if not r[0].startswith('NSE:')})
    col = {s:i for i,s in enumerate(names)}
    pos = {d:i for i,d in enumerate(days)}
    prices = np.full((4, len(days), len(names)), np.nan)
    op, low, close, volume = prices
    duplicates = bad = 0
    for s,d,o,h,l,c,v in rows:
        if d not in pos or s not in col:
            continue
        i, j = pos[d], col[s]
        if not (0 < l <= min(o,c)*1.001 and h >= max(o,c)*.999 and h>=l and v>=0
                and all(map(math.isfinite,(o,h,l,c,v)))):
            bad += 1
            continue
        duplicates += int(math.isfinite(close[i,j]))
        prices[:,i,j] = o,l,c,v
    # Forward scaling removes extreme overnight jumps from the return series as of
    # the event. No future split changes an earlier price-floor or size decision.
    jumps = np.ones_like(close)
    for j in range(len(names)):
        ids = np.flatnonzero(np.isfinite(close[:,j]))
        ratios = op[ids[1:],j]/close[ids[:-1],j]
        strange = (ratios < .70) | (ratios > 1.45)
        jumps[ids[1:][strange],j] = ratios[strange]
    scale = np.cumprod(jumps, axis=0)
    return dict(cal=list(map(date.fromisoformat,days)),symbols=names,col=col,sectors=sectors,
                index=np.array([idx[d] for d in days]),o=op,l=low,raw=close,c=close/scale,
                v=volume*scale,volume=volume,jump=jumps,scale=scale,cache={},
                diagnostics=dict(bad=bad,duplicate_symbol_dates=duplicates,
                                 proxy_events=int((jumps!=1).sum()),symbols=len(names)))


def percentile(x):
    """Midrank. Ties get equal scores."""
    x = np.asarray(x)
    y = np.sort(x)
    return (y.searchsorted(x,'left')+y.searchsorted(x,'right')+1)/(2*len(y))


def ranking(p, t, blend):
    key = t, blend
    if key in p['cache']:
        return p['cache'][key]
    a = max(0,t-419)
    panel = dict(cal=p['cal'][a:t+1], symbols=p['symbols'], index=p['index'][a:t+1],
                 c=p['c'][a:t+1]*p['scale'][t], v=p['v'][a:t+1]/p['scale'][t])
    base = snapshot(panel, CFG, p['sectors'])['ranked']
    if blend and base:
        # Six and twelve months, leaving out the latest 21 sessions.
        # Require a full contiguous window so missing months cannot distort volatility.
        ids = [p['col'][r['symbol']] for r in base]
        hist = panel['c'][-274:,ids]
        ok = np.isfinite(hist).all(axis=0) & (len(hist)==274)
        base = [r for r,k in zip(base,ok) if k]
        if base:
            logp = np.log(hist[:,ok])
            vol = np.maximum(np.diff(logp[:-21],axis=0).std(axis=0,ddof=1)*np.sqrt(252),.08)
            medium = (logp[-22]-logp[-148])/vol
            long = (logp[-22]-logp[-274])/vol
            scores = (.50*percentile([r['score'] for r in base])+
                      .25*percentile(medium)+.25*percentile(long))
            base = sorted([dict(r,score=float(x)) for r,x in zip(base,scores)],
                          key=lambda r:(-r['score'], r['symbol']))
    for n,r in enumerate(base,1):
        r['rank'] = n
    p['cache'][key] = base
    return base


def risk_weight(p,t,symbol,held,mode):
    """Capped inverse-volatility tilt and marginal portfolio risk screen."""
    w = min(.10,.95/12)
    if mode not in ('risk','combined','guarded'):
        return w
    ids = [p['col'][s] for s in [*held,symbol]]
    history = p['c'][t-63:t+1,ids]
    if len(history)!=64 or not np.isfinite(history).all():
        return 0.
    returns = np.diff(np.log(history),axis=0)
    cov = np.atleast_2d(np.cov(returns,rowvar=False))*252
    sig = np.sqrt(np.diag(cov))
    if min(sig)<.01:
        return 0.
    if len(ids)>1 and np.max(cov[-1,:-1]/(sig[-1]*sig[:-1]))>=.85:
        return 0.
    cov = .75*cov+.25*np.diag(np.diag(cov))
    w *= float(np.clip(np.sqrt(.28/sig[-1]),.60,1.15))
    if mode=='guarded':
        # Gradually reduce new exposure when the index is unusually volatile.
        idx = p['index'][t-63:t+1]
        sigma = np.std(np.diff(np.log(idx)),ddof=1)*np.sqrt(252)
        w *= float(np.clip(.16/max(.01,sigma),.5,1))
    weights = np.array([*held.values(), 0.])
    def variance(size):
        weights[-1] = size
        return weights @ cov @ weights
    limit = .18**2
    if variance(w)<=limit:
        return w
    left,right = 0.,w
    for _ in range(24):
        mid = (left+right)/2
        if variance(mid)<=limit:
            left=mid
        else:
            right=mid
    return left


def stop_fill(opening, low, stop):
    return min(opening,stop) if low<=stop or opening<=stop else None


def quantity(nav,cash,exposure,weight,price,turnover):
    budget = min(nav*min(weight,.10),cash,.95*nav-exposure,.001*turnover)
    n = max(0,int(budget//price))
    while n and n*price+charges_inr('CNC','BUY',price,n)['total']>cash:
        n-=1
    return n


def replay(p, mode, bps=5, start=START, pauses=False, size_scale=1.0):
    if mode not in CASES or not 0<=bps<1000 or not 0<size_scale<=1:
        raise ValueError("Unknown model or invalid slippage")
    dates, col = p['cal'],p['col']
    first = next(i for i,d in enumerate(dates) if d>=start)
    if first<274:
        raise ValueError('Insufficient warmup')
    cash, friction = CAPITAL,bps/10000.
    book, pending, queue, trades = {},set(),[],[]
    values = [CAPITAL]
    stats = Counter()
    for i in range(first,len(dates)):
        t = i-1
        day = dates[i]
        monthly = i==first or day.month!=dates[t].month
        weekly = day.isocalendar()[:2]!=dates[t].isocalendar()[:2]
        if weekly:
            for s in book:
                prices = p['c'][t-99:t+1,col[s]]
                if prices[-1]<prices.mean():
                    pending.add(s)
        if monthly or queue:
            rows = ranking(p,t,mode in ('blend','combined','guarded'))
            ranked = {r['symbol']:r for r in rows}
            if monthly:
                # Freeze on a broad outage. Missing data cannot itself force a sale.
                coverage = np.isfinite(p['raw'][t]).sum()
                typical = np.median(np.isfinite(p['raw'][t-20:t]).sum(axis=1))
                if coverage < .90*typical or not rows:
                    stats['frozen_reviews']+=1
                    queue=[]
                else:
                    held = {s:{'sector':p['sectors'][s]} for s in book if s not in pending}
                    decision = plan(rows,held,CFG,rebalance=True)
                    for s in decision['sell']:
                        if np.isfinite(p['raw'][t-99:t+1,col[s]]).all():
                            pending.add(s)
                        else:
                            stats['missing_reviews']+=1
                    queue = decision['buy']
            else:
                queue = [s for s in queue if s in ranked and ranked[s]['rank']<=24]
        sold=set()
        def sell(s,raw,why):
            nonlocal cash
            pos=book.pop(s)
            assert pos['day']<day
            price=raw*(1-friction)
            qty=pos['qty']
            net=qty*price-charges_inr('CNC','SELL',price,qty)['total']
            cash+=net
            trades.append((s,pos['day'],day,net-pos['paid'],why))
            sold.add(s)
            pending.discard(s)
        for s,pos in list(book.items()):
            j=col[s]
            o=p['o'][i,j]
            if not math.isfinite(o):
                stats['stale_marks']+=1
                continue
            jump=p['jump'][i,j]
            if jump!=1:
                stats['held_proxy_events']+=1
                # Fractional synthetic split equivalent is settled as cash at open.
                units=pos['qty']/jump
                cash+=(units-int(units))*o
                pos['qty']=int(units)
                pos['stop']*=jump
                if not pos['qty']:
                    raise ValueError('Action requires manual reconciliation')
            pos['mark']=o
            if s in pending or o<=pos['stop']:
                sell(s,o,'review' if s in pending else 'gap')
        opening_nav = cash + sum(b['qty']*b['mark'] for b in book.values())
        blocked = pauses and (opening_nav <= .85*max(values) or opening_nav <= .97*values[-1])
        if blocked:
            stats['pause_days']+=1
        bought=0
        if any(not np.isfinite(p['raw'][i,col[s]]) for s in book):
            blocked = True
        for s in queue[:]:
            if blocked or bought>=4 or len(book)>=12:
                break
            j=col[s]
            o=p['o'][i,j]
            if s in sold or s in book or not math.isfinite(o) or p['jump'][i,j]!=1:
                continue
            if sum(p['sectors'][x]==p['sectors'][s] for x in book)>=3:
                continue
            if mode=='guarded' and abs(o/p['raw'][t,j]-1)>.05:
                stats['gap_veto']+=1
                queue.remove(s)
                continue
            market={x:b['mark']*b['qty'] for x,b in book.items()}
            total=sum(market.values())
            nav=cash+total
            weight=size_scale*risk_weight(p,t,s,{x:v/nav for x,v in market.items()},mode)
            price=o*(1+friction)
            qty=quantity(nav,cash,total,weight,price,ranked[s]['turnover20'])
            if not qty or price*qty<.005*nav:
                continue
            cost=price*qty+charges_inr('CNC','BUY',price,qty)['total']
            cash-=cost
            book[s]=dict(day=day,qty=qty,paid=cost,mark=o,stop=price*.75)
            bought+=1
            queue.remove(s)
        for s,pos in list(book.items()):
            j=col[s]
            if not math.isfinite(p['raw'][i,j]):
                continue
            pos['mark']=p['raw'][i,j]
            trigger = stop_fill(p['o'][i,j],p['l'][i,j],pos['stop'])
            if pos['day']<day and trigger is not None:
                sell(s,trigger,'stop')
        assert cash>=-1e-5 and len(book)<=12 and bought<=4
        values.append(cash+sum(b['qty']*b['mark'] for b in book.values()))
    stats['closed']=len(trades)
    stats['open']=len(book)
    return np.array(values),dict(stats)


def metrics(curve):
    daily = np.diff(curve)/curve[:-1]
    return [round(float(v),2) for v in
            (100*(curve[-1]/curve[0]-1),100*((curve[-1]/curve[0])**(252/len(daily))-1),
             100*np.min(curve/np.maximum.accumulate(curve)-1),
             np.sqrt(252)*daily.mean()/max(daily.std(ddof=1),1e-12))]


def paired_interval(curve, ref):
    """Paired circular block bootstrap of annualized mean log excess, in pp."""
    excess=np.diff(np.log(curve))-np.diff(np.log(ref))
    rng=np.random.default_rng(151226)
    n=len(excess)
    seeds=rng.integers(0,n,size=(2000,math.ceil(n/20)))
    ids=((seeds[:,:,None]+np.arange(20))%n).reshape(2000,-1)[:,:n]
    return np.round(np.percentile(excess[ids].mean(axis=1)*25200,[2.5,97.5]),2).tolist()


def study(root):
    p=read_panel(root)
    d=p['cal']
    i=next(i for i,x in enumerate(d) if x>=START)
    if d[-1]!=END:
        raise ValueError('Missing final Nifty session')
    days=d[i:]
    print('Archive',p['diagnostics'],days[0],days[-1],len(days))
    print('Columns: total %, annualized %, max drawdown %, Sharpe (rf 0), 2024/25/26 %, late period %')
    def summary(v):
        cuts=[0]+[next(i for i,x in enumerate(days) if x.year==year) for year in (2025,2026)]+[len(days)]
        years=[round(float(100*(v[b]/v[a]-1)),2) for a,b in zip(cuts,cuts[1:])]
        late=next(i for i,x in enumerate(days) if x>=SPLIT)
        return metrics(v)+years+[round(float(100*(v[-1]/v[late]-1)),2)]
    print('Nifty50',summary(p['index'][i-1:]))
    for bps in (5,15,30):
        for mode in CASES:
            curve,stats=replay(p,mode,bps)
            if mode=='reference':
                ref=curve
            print(bps,mode,summary(curve),stats if bps==5 else '',
                  paired_interval(curve,ref) if bps==5 else '',flush=True)
    for mode in CASES:
        curve,stats=replay(p,mode,pauses=True)
        print('Pause sensitivity',mode,summary(curve),stats)
    # Exploratory follow-up after observing the hard pause. Identical exits and hard limits.
    for bps in (5,15,30):
        for mode in ('reference','blend','risk'):
            curve,stats=replay(p,mode,bps,pauses=True,size_scale=.5)
            print('Half size with pauses',bps,mode,summary(curve),stats)
    for start in (date(2024,10,1), date(2025,1,1),date(2025,7,1),date(2026,1,1)):
        print('Start',start,{m:metrics(replay(p,m,start=start)[0])[:3] for m in CASES},flush=True)


def review_flags(*, as_of, expected, coverage, sector, action_verified, quote_age,
                 depth_age, spread_bps, book_paused, adjusted, stale_holding):
    """Future shadow adapter. Each reason blocks a new candidate. No effect on exits."""
    reasons=[]
    if not expected or as_of != expected:
        reasons.append('SESSION_MISMATCH')
    if not (isinstance(coverage,(int,float)) and math.isfinite(coverage) and .90<=coverage<=1):
        reasons.append('INCOMPLETE_UNIVERSE')
    if not sector or sector=='General':
        reasons.append('UNKNOWN_SECTOR')
    if action_verified is not True or adjusted is not True:
        reasons.append('CHECK_CORPORATE_ACTIONS')
    if book_paused is not False:
        reasons.append('REVIEW_BOOK_PAUSE')
    if stale_holding is not False:
        reasons.append('STALE_PORTFOLIO')
    for x,cap,label in ((quote_age,30,'QUOTE'),(depth_age,5,'DEPTH'),(spread_bps,20,'SPREAD')):
        if not isinstance(x,(float,int)) or not math.isfinite(x) or not 0<=x<=cap:
            reasons.append(label)
    return reasons


def quality_overlay(records,cutoff):
    """Optional quality factor for one periodic cross-section. Requires audited
    versioned publication and ingestion times. Caller supplies comparable firms.
    Financial companies need a separate schema. No missing-factor imputation.
    """
    latest={}
    for row in records:
        if row.get('financial') is not False or row.get('audited') is not True:
            continue
        if not all(isinstance(row.get(k),(int,float)) and math.isfinite(row[k])
                   for k in ('period','published','received','roe','debt_equity','eps_variability')):
            continue
        if not row['period']<=row['published']<=row['received']<=cutoff:
            continue
        if cutoff-row['period']>550*86400 or min(row['debt_equity'],row['eps_variability'])<0:
            continue
        sym=row['symbol']
        if sym not in latest or (row['period'],row['received'])>(latest[sym]['period'],latest[sym]['received']):
            latest[sym]=row
    if len(latest)<10:
        return {}
    weights=[percentile([sign*r[k] for r in latest.values()])
             for sign,k in [(1,'roe'),(-1,'debt_equity'),(-1,'eps_variability')]]
    return dict(zip(latest,np.mean(weights,axis=0).tolist()))


def tests():
    import unittest

    class Checks(unittest.TestCase):
        def test_log_slope(self):
            score,annual,r2=regression_momentum(np.exp(.001*np.arange(90)))
            self.assertAlmostEqual(score,math.expm1(.25))
            self.assertAlmostEqual(r2,1)
            self.assertTrue(math.isnan(regression_momentum([4,np.nan,6])[0]))

        def test_ties(self):
            np.testing.assert_allclose(percentile([2,1,2]),[2.5/3,1/3,2.5/3])

        def test_gap_stop(self):
            self.assertEqual(stop_fill(65,60,75),65)
            self.assertEqual(stop_fill(80,70,75),75)
            self.assertIsNone(stop_fill(90,77,75))

        def test_cash_and_fees(self):
            self.assertEqual(quantity(CAPITAL,1000,0,.1,100,1e8),9)
            self.assertEqual(quantity(CAPITAL,CAPITAL,950000,.1,100,1e8),0)
            self.assertGreater(charges_inr('CNC','SELL',100,10)['dp'],0)

        def test_sector_and_buffer(self):
            rows=[dict(symbol=str(i),sector='one',score=30-i) for i in range(26)]
            selected=plan(rows,{'23':{'sector':'one'},'24':{'sector':'one'}},CFG,rebalance=True)
            self.assertEqual(selected['buy'],['0','1'])
            self.assertEqual(list(selected['sell']),['24'])

        def test_fail_closed(self):
            bad=review_flags(as_of='a',expected='b',coverage=.7,sector=None,action_verified=None,
                quote_age=35,depth_age=None,spread_bps=float('nan'),book_paused=True,
                adjusted=False,stale_holding=True)
            self.assertEqual(len(bad),9)

        def test_temporal_quality(self):
            rows=[dict(symbol=str(i),roe=i,debt_equity=1,eps_variability=2,
                       period=1,published=2,received=3,audited=True,financial=False) for i in range(10)]
            self.assertFalse(quality_overlay(rows,2))
            self.assertTrue(quality_overlay(rows,3)['9']>quality_overlay(rows,3)['0'])

        def test_replay_no_lookahead(self):
            days=[date(2020,1,1)+timedelta(days=i) for i in range(300)]
            close=(120*np.exp(.001*np.arange(300)))[:,None]
            p=dict(cal=days,symbols=['A'],col={'A':0},c=close,raw=close.copy(),
                   o=close.copy(),l=close.copy(),v=np.full_like(close,2e6),scale=np.ones_like(close),
                   jump=np.ones_like(close),sectors={'A':'Tech'},index=close[:,0],cache={})
            before=ranking(p,274,True)
            self.assertEqual(len(before),1)
            p['c'][290:,0]*=.5
            p['cache'].clear()
            self.assertEqual(before,ranking(p,274,True))
            p['l'][275,0]=1
            p['o'][276,0]=50
            p['l'][276,0]=49
            curve,stats=replay(p,'reference',start=days[275])
            self.assertGreater(curve[1],999000)
            self.assertLess(curve[2],960000)
            self.assertEqual(stats['closed'],1)

    result=unittest.TextTestRunner(verbosity=2).run(unittest.defaultTestLoader.loadTestsFromTestCase(Checks))
    if not result.wasSuccessful():
        raise SystemExit(1)



FROZEN_RUN = """
Archive {'bad': 0, 'duplicate_symbol_dates': 0, 'proxy_events': 18, 'symbols': 1267} 2024-07-01 2026-12-14 610
Columns: total %, annualized %, max drawdown %, Sharpe (rf 0), 2024/25/26 %, late period %
Nifty50 [8.0, 3.23, -15.77, 0.3, -1.52, 10.51, -0.76, 1.76]
5 reference [19.36, 7.58, -24.25, 0.48, 5.47, -17.56, 37.27, 30.67] {'stale_marks': 20, 'missing_reviews': 1, 'closed': 142, 'open': 9} [0.0, 0.0]
5 blend [23.35, 9.06, -23.3, 0.55, 3.82, -10.55, 32.82, 30.37] {'stale_marks': 20, 'missing_reviews': 1, 'closed': 134, 'open': 10} [-9.98, 12.64]
5 risk [18.04, 7.09, -18.82, 0.5, 5.0, -12.92, 29.09, 22.72] {'stale_marks': 20, 'missing_reviews': 1, 'closed': 141, 'open': 9} [-4.6, 4.09]
5 combined [16.26, 6.42, -21.14, 0.46, 3.82, -7.93, 21.63, 20.45] {'stale_marks': 20, 'missing_reviews': 1, 'closed': 133, 'open': 10} [-11.11, 9.24]
5 guarded [11.88, 4.75, -20.49, 0.37, 3.31, -7.3, 16.83, 18.18] {'gap_veto': 2, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 135, 'open': 10} [-13.22, 8.42]
15 reference [19.07, 7.48, -24.93, 0.47, 4.95, -18.33, 38.93, 32.48]  
15 blend [20.23, 7.91, -23.64, 0.49, 3.35, -11.38, 31.27, 29.01]  
15 risk [15.71, 6.21, -19.31, 0.45, 4.44, -13.48, 28.06, 21.92]  
15 combined [14.39, 5.71, -21.41, 0.42, 3.43, -8.63, 21.03, 20.77]  
15 guarded [9.92, 3.99, -21.3, 0.32, 2.94, -7.98, 16.04, 17.58]  
30 reference [15.6, 6.17, -25.91, 0.41, 4.28, -19.42, 37.57, 31.53]  
30 blend [16.22, 6.41, -24.56, 0.42, 2.45, -12.38, 29.47, 27.5]  
30 risk [12.31, 4.91, -20.38, 0.37, 3.96, -14.66, 26.59, 20.95]  
30 combined [12.1, 4.83, -21.93, 0.37, 2.84, -9.59, 20.57, 20.53]  
30 guarded [7.01, 2.84, -22.83, 0.26, 2.42, -9.22, 15.1, 17.58]  
Pause sensitivity reference [-15.69, -6.81, -21.45, -0.56, 5.47, -20.06, 0.0, 0.0] {'pause_days': 454, 'closed': 47, 'open': 0}
Pause sensitivity blend [-11.73, -5.02, -17.57, -0.44, 3.82, -14.98, 0.0, 0.0] {'pause_days': 467, 'closed': 36, 'open': 0}
Pause sensitivity risk [-13.46, -5.8, -18.59, -0.59, 5.0, -17.58, 0.0, 0.0] {'pause_days': 449, 'closed': 47, 'open': 0}
Pause sensitivity combined [-16.04, -6.97, -21.61, -0.72, 3.82, -19.13, 0.0, 0.0] {'pause_days': 455, 'closed': 45, 'open': 0}
Pause sensitivity guarded [-15.68, -6.8, -20.5, -0.74, 3.31, -18.38, 0.0, 0.0] {'pause_days': 453, 'closed': 45, 'open': 0}
Half size with pauses 5 reference [10.53, 4.22, -12.49, 0.46, 2.72, -8.79, 17.97, 15.63] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 144, 'open': 9}
Half size with pauses 5 blend [10.92, 4.38, -12.37, 0.49, 2.06, -5.14, 14.57, 14.46] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 133, 'open': 10}
Half size with pauses 5 risk [10.32, 4.14, -9.26, 0.51, 2.05, -6.07, 15.08, 12.61] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 144, 'open': 9}
Half size with pauses 15 reference [9.34, 3.76, -12.94, 0.42, 2.5, -9.28, 17.59, 15.37] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 144, 'open': 9}
Half size with pauses 15 blend [9.89, 3.97, -12.52, 0.45, 1.89, -5.52, 14.14, 14.15] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 133, 'open': 10}
Half size with pauses 15 risk [9.1, 3.66, -9.67, 0.46, 1.89, -6.48, 14.5, 12.21] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 144, 'open': 9}
Half size with pauses 30 reference [7.26, 2.94, -13.5, 0.34, 2.14, -9.89, 16.54, 14.59] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 144, 'open': 9}
Half size with pauses 30 blend [8.04, 3.25, -12.92, 0.38, 1.59, -6.22, 13.4, 13.51] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 133, 'open': 10}
Half size with pauses 30 risk [7.38, 2.98, -10.41, 0.38, 1.64, -7.12, 13.74, 11.64] {'pause_days': 1, 'stale_marks': 20, 'missing_reviews': 1, 'closed': 144, 'open': 9}
Start 2024-10-01 {'reference': [18.71, 8.24, -23.92], 'blend': [21.5, 9.41, -22.3], 'risk': [16.37, 7.25, -18.68], 'combined': [13.46, 6.0, -19.75], 'guarded': [9.44, 4.25, -19.81]}
Start 2025-01-01 {'reference': [15.18, 7.64, -23.32], 'blend': [18.44, 9.21, -21.51], 'risk': [13.09, 6.62, -17.36], 'combined': [13.47, 6.8, -18.45], 'guarded': [8.24, 4.21, -18.49]}
Start 2025-07-01 {'reference': [25.75, 17.35, -14.29], 'blend': [40.41, 26.73, -10.86], 'risk': [23.0, 15.54, -10.7], 'combined': [29.35, 19.68, -10.72], 'guarded': [24.14, 16.29, -12.78]}
Start 2026-01-01 {'reference': [38.18, 41.45, -9.73], 'blend': [30.55, 33.09, -11.41], 'risk': [29.03, 31.43, -10.08], 'combined': [22.71, 24.54, -11.52], 'guarded': [18.95, 20.45, -12.23]}
"""

if __name__ == "__main__":
    parser=argparse.ArgumentParser(description="Standalone Avyakta delivery portfolio research")
    group=parser.add_mutually_exclusive_group()
    group.add_argument("--run",action="store_true",help="Replay private copies of the installed daily archive")
    group.add_argument("--test",action="store_true",help="Run synthetic offline tests")
    parser.add_argument("--runtime",type=Path,default=Path.home()/"ZillersIndia/work/runtime")
    args=parser.parse_args()
    if args.test:
        tests()
    elif args.run:
        study(args.runtime.resolve())
    else:
        print(__doc__)
        print(FROZEN_RUN)

