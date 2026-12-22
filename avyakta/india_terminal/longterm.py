"""Long-term rules for the delivery (CNC) book: a momentum portfolio of liquid NSE stocks. Paper only.

Added on 8 Dec 2026 at the owner's request: real long-term holding rules for the CNC book, drawn from published
strategies and from a design of our own.

Where the rules come from. They were rewritten here from published descriptions; no outside code was downloaded or
run.
* The ranking is Andreas Clenow's "Stocks on the Move" (2015). Fit a straight line to the log of the last 90 closes,
  turn its slope into a yearly rate, and multiply by R^2, so a steady rise ranks above a jumpy one. A stock must
  close above its 100-day average, and none of its daily moves in those 90 sessions may exceed 15 %. Open-source
  versions consulted: GGabriele/momentum and the QuantConnect "Stocks on the Move" threads.
* The universe, the monthly review and the rank buffer follow NSE's momentum-index practice (NIFTY200 Momentum 30):
  the 200 largest liquid stocks, a periodic review, and holdings kept while they stay well ranked.
docs/LONGTERM_RESEARCH.md lists the sources and the 92 variants tested on the local daily archive (May 2024 to
Dec 2026), and says why this one was chosen. The variants covered Minervini's trend template, Weinstein's stage 2,
52-week highs, Donchian, golden cross, NSE-style and 63-day momentum, and low volatility, each with several exits.

The rules (config/india.json "longterm"; the fleet reads them at START ALL):
  universe  the `universe` (200) most traded stocks by 126-session median turnover. A stock qualifies with a price of
            at least Rs 50, a 20-session median turnover of at least Rs 10 crore, 252 sessions of history and a known
            sector (the ledger refuses an unknown sector).
  rank      by the score above (`ranking` "clenow"), or since 15 Dec 2026 by the research lab's blend (`ranking`
            "blend", blend()): 50 % the percentile of that score, 25 % of 6-month and 25 % of 12-month momentum. A
            stock that fails a filter is not ranked.
  monthly   after the last session of each month, and at the first build. Sell a holding that ranks below
            `keep_rank` (24) or fails a filter. Queue the best-ranked stocks, from within the top `keep_rank`, for the
            empty slots. Missing data never sells: a holding without a full window of daily closes keeps its slot.
  weekly    after the last session of each week. Sell a holding that closed below its 100-session average.
  buys      at most `holdings` (12), each `size_scale` x 95 % / 12 of the book (10 % at most), 3 per sector, 4 a
            day. Since 15 Dec 2026 `size_scale` is 0.5: 3.96 % a holding (Rs 39,583 on Rs 10 lakh), 47.5 % invested
            when every slot is full. A queued buy waits for a free slot and the day's room until the next monthly
            review. It is dropped once it fails a filter or leaves the top `keep_rank`.
  orders    decided after the close, once the evening download has put that session's daily candles in the archive,
            and only when the candles of each of the last 5 sessions are complete (`min_coverage`, 90 % of a usual
            day's stocks; COVERAGE_DAYS). They
            are placed from 09:16 at the next session, sells first; a buy waits while the bid-ask spread is wider
            than `max_spread_bps` (0.20 %).
  stop      a disaster stop `disaster_stop` (25 %) below the entry, watched like any other stop. No target and no
            time limit.
  regime    not used. Buying only while NIFTY was above its 200-day average lost most of the edge in the test; the
            regime is shown on the page but never acts.

The book's own limits still apply to every buy: open, daily and sector caps, cash, 95 % invested at most, and the
3 % day-loss and 15 % drawdown pauses. Positions the rules did not open (the carried swing holdings, manual buys)
count against the slots and sectors, but the rules never sell them.

15 Dec 2026, the owner's CNC research lab (~/Documents/finance/Avyakta_CNC_Research_Lab_20261215.py; a frozen copy in
docs/research/, summary in docs/LONGTERM_RESEARCH.md). Its replay of these rules (1 Jul 2024 - 14 Dec 2026, the same
functions as this file) found that at 7.92 % a holding the book falls more than 15 % in a correction (worst -24 %),
and the drawdown pause then keeps it in cash until the owner re-bases the peak: -15.7 % instead of +19.4 %. At half
size the worst fall was -12.5 % and the pause fired on one day: +10.5 % (NIFTY 50 +8.0 %). The owner took half size,
asked for nothing in shadow, and for the lab's data checks: the coverage guard, missing data never selling, and the
spread check on buys. Later the same day the owner made the lab's 50/25/25 blend the live
ranking: +23.4 % at full size and +10.9 % at half size with the pauses in the lab, against +19.4 % and +10.5 % for
Clenow alone. The lab called that lead weak evidence (its yearly-edge range, -10.0 to +12.6 points, includes zero; it
trailed Clenow from a January 2026 start). Its volatility-sized variant is not live.
"""
from __future__ import annotations

import math
import sqlite3
from datetime import date, datetime, time as dtime, timedelta
from typing import Any, Dict, Iterable, List, Optional, Sequence

import numpy as np

from .market import CONFIG, IST, RUNTIME, session

RULE = "momentum_v1"                 # Clenow's ranking (8 Dec 2026): the trades' strategy_version
BLEND_RULE = "momentum_v2"           # the blend ranking (owner, 15 Dec 2026, after the CNC research lab)
BLEND_WEIGHTS = (0.50, 0.25, 0.25)   # percentiles of Clenow's score, 6-month and 12-month momentum
BLEND_SKIP = 21                      # both momentum factors end 21 sessions (a month) before the plan's close
BLEND_SPANS = (126, 252)             # 6 and 12 months, in sessions
BLEND_VOL_FLOOR = 0.08               # momentum / max(8 %, the yearly volatility of 252 daily log returns)
BLEND_HISTORY = BLEND_SKIP + BLEND_SPANS[1] + 1   # 274 consecutive closes
STRATEGY = "longterm_momentum"
POLICY = "longterm"                  # positions' exit_policy: the rules manage them (no target, no time limit)
STATE = "longterm.json"
INDEX = "NSE:NIFTY50-INDEX"
SESSIONS = 250                       # Clenow annualises the daily regression slope with 250 sessions
LOAD_SESSIONS = 420                  # daily bars read for a plan: 252 of history + room for gaps
COVERAGE_RECHECK_S = 300             # while a session's candles are incomplete, look again every 5 minutes
COVERAGE_DAYS = 5                    # sessions a plan checks: the evening NSE top-up fills up to 5 missing ones
_COVERAGE_WAIT: Dict[str, float] = {}  # {session: when to look again}

DEFAULTS: Dict[str, Any] = {
    "mode": "off",                   # off | shadow (plan only, no orders) | paper (plan and paper orders)
    "trend_tier": "cnc",             # TREND-tier long signals: cnc (old 5-session swing) | mis (intraday book) | off
    "universe": 200, "min_price": 50.0, "min_turnover": 1e8, "min_history": 252,
    "lookback": 90, "trend_sma": 100, "max_move": 0.15,
    "holdings": 12, "keep_rank": 24, "sector_cap": 3,
    "invest": 0.95, "weight_cap": 0.10,
    "size_scale": 1.0,               # a new holding = size_scale x min(weight_cap, invest / holdings); 0.5 since 15 Dec 2026
    "disaster_stop": 0.25,
    "trade_from": "09:16", "trade_until": "14:30",
    "exclude_sectors": ["General"],
    "ranking": "clenow",             # clenow | blend (the research lab's 50/25/25 blend; live since 15 Dec 2026)
    "min_coverage": 0.90,            # a plan needs the session's candles for this share of a usual day's stocks
    "max_spread_bps": 20.0,          # a buy waits while the bid-ask spread is wider (basis points of the mid price)
}

# Sell reasons (closed trades show the code; the page shows the text).
EXIT_TEXT = {"lt_rank": "Long-term: fell out of the top ranks", "lt_trend": "Long-term: closed below its 100-day average",
             "lt_filter": "Long-term: failed a filter"}


def settings() -> Dict[str, Any]:
    cfg = {**DEFAULTS, **(CONFIG.get("longterm") or {})}
    if cfg.get("mode") not in ("off", "shadow", "paper"):
        cfg["mode"] = "off"
    if cfg.get("trend_tier") not in ("cnc", "mis", "off"):
        cfg["trend_tier"] = "cnc"
    if cfg.get("ranking") not in ("clenow", "blend"):
        cfg["ranking"] = "clenow"
    for key in ("size_scale", "min_coverage"):           # shares: above 0, at most 1
        x = _num(cfg.get(key))
        cfg[key] = x if x is not None and 0 < x <= 1 else DEFAULTS[key]
    x = _num(cfg.get("max_spread_bps"))
    cfg["max_spread_bps"] = x if x is not None and x > 0 else DEFAULTS["max_spread_bps"]
    return cfg


def rule_for(cfg: Optional[dict] = None) -> str:
    """The rules' name for a plan and the trades it makes: momentum_v1 ranks by Clenow's score, momentum_v2 by the
    blend."""
    return BLEND_RULE if (cfg or settings()).get("ranking") == "blend" else RULE


def weight(cfg: Optional[dict] = None) -> float:
    """The share of the book one new holding gets: invest / holdings (95 % / 12 = 7.92 %), at most weight_cap, times
    size_scale. The owner halved it on 15 Dec 2026 (size_scale 0.5: 3.96 %) after the research lab's replay: at full
    size the book fell past its 15 % drawdown pause in a correction and then stayed in cash."""
    cfg = cfg or settings()
    scale = _num(cfg.get("size_scale", 1.0))
    scale = scale if scale is not None and 0 < scale <= 1 else 1.0
    return min(float(cfg["weight_cap"]), float(cfg["invest"]) / max(1, int(cfg["holdings"]))) * scale


def signal_product(row: Optional[dict]) -> Optional[str]:
    """The product of an ordinary long signal. Before the long-term rules, a TREND-tier stock went to delivery (CNC)
    for a five-session swing and everything else was intraday (MIS). trend_tier keeps that ("cnc"), sends TREND-tier
    signals to the intraday book ("mis"), or skips them ("off": None)."""
    if (row or {}).get("tier") != "TREND":
        return "MIS"
    return {"cnc": "CNC", "mis": "MIS"}.get(settings()["trend_tier"])


def managed(p: dict) -> bool:
    """A position the long-term rules opened and manage."""
    return (p or {}).get("exit_policy") == POLICY


# ============================================================================================ the rules (pure)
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


# ============================================================================================ data
def _day(ts) -> date:
    return datetime.fromtimestamp(int(ts), IST).date()


def load_daily(now: datetime, path=None, sessions: int = LOAD_SESSIONS) -> Dict[str, Any]:
    """Daily bars of every stock and of NIFTY 50 from the candle archive (read-only), on NIFTY's sessions, the last
    `sessions` of them up to now. Impossible bars are dropped and split / bonus jumps back-adjusted, as in the
    research (clean())."""
    path = path or RUNTIME / "candles.db"
    since = int((now - timedelta(days=int(sessions * 1.55) + 30)).timestamp())
    con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
    try:
        rows = con.execute("SELECT symbol,ts,o,h,l,c,v FROM candles WHERE timeframe=1440 AND ts>=? AND ts<=? "
                           "ORDER BY symbol,ts", (since, int(now.timestamp()))).fetchall()
    finally:
        con.close()
    cal = sorted({_day(r[1]) for r in rows if r[0] == INDEX})[-sessions:]
    row_of = {d: i for i, d in enumerate(cal)}
    symbols = sorted({r[0] for r in rows if not r[0].startswith("NSE:")})
    col_of = {s: j for j, s in enumerate(symbols)}
    shape = (len(cal), len(symbols))
    o, h, l, c, v = (np.full(shape, np.nan) for _ in range(5))
    index = np.full(len(cal), np.nan)
    for sym, ts, *ohlcv in rows:
        i = row_of.get(_day(ts))
        if i is None:
            continue
        if sym == INDEX:
            index[i] = ohlcv[3]
            continue
        j = col_of.get(sym)
        if j is None:
            continue
        o[i, j], h[i, j], l[i, j], c[i, j], v[i, j] = (float(x) if x is not None else np.nan for x in ohlcv)
    clean(o, h, l, c, v)
    return {"cal": cal, "symbols": symbols, "o": o, "h": h, "l": l, "c": c, "v": v, "index": index}


def clean(o, h, l, c, v) -> List[tuple]:
    """In place: drop impossible bars, and back-adjust the overnight jumps no NSE price band allows (open / previous
    close below 0.70 or above 1.45: a split or bonus) by scaling the earlier prices. Returns the jumps."""
    with np.errstate(invalid="ignore"):
        bad = ((o <= 0) | (h <= 0) | (l <= 0) | (c <= 0) | (h < l) | (h < np.maximum(o, c) * 0.999)
               | (l > np.minimum(o, c) * 1.001))
    for x in (o, h, l, c, v):
        x[bad] = np.nan
    events = []
    for j in range(c.shape[1]):
        idx = np.where(np.isfinite(c[:, j]))[0]
        if len(idx) < 2:
            continue
        a, b = idx[:-1], idx[1:]
        with np.errstate(divide="ignore", invalid="ignore"):
            g = o[b, j] / c[a, j]
        for k in np.where(np.isfinite(g) & ((g < 0.70) | (g > 1.45)))[0]:
            at, ratio = int(b[k]), float(g[k])
            for x in (o, h, l, c):
                x[:at, j] *= ratio
            v[:at, j] /= ratio
            events.append((j, at, ratio))
    return events


def sectors() -> Dict[str, Optional[str]]:
    from . import data
    return {r["symbol"]: r.get("sector") for r in data.instruments() if r.get("series") == "EQ"}


def coverage(panel: Dict[str, Any], t: Optional[int] = None, days: int = 1) -> Dict[str, Any]:
    """How complete session t's daily candles are (default: the panel's last session): the stocks with a usable bar
    that day against a usual day, the median of the 20 sessions before it. Sessions with under half the stocks of the
    best day in the 60 before are left out of that median, so a run of broken days cannot lower the bar. With
    days > 1, the least complete of the `days` sessions up to t: a hole in any of the last 90 closes keeps a stock out
    of the ranking, and the evening NSE top-up fills up to 5 missing sessions, so a hole among them is still filling.

    The research lab (15 Dec 2026) froze a review below 90 %: missing data must not choose the buys or sell a holding.
    On 11 and 14 Dec 2026 the evening download stopped after about 140 of the usual 1,227 stocks; a plan from such a
    day ranks only the stocks that happened to be downloaded."""
    t = len(panel["cal"]) - 1 if t is None else t
    if days > 1:
        rows = [coverage(panel, k) for k in range(max(0, t - days + 1), t + 1)]
        known = [r for r in rows if r["share"] is not None]
        return min(known, key=lambda r: r["share"]) if known else rows[-1]
    c = np.asarray(panel["c"], dtype=float)
    counts = np.isfinite(c).sum(axis=1) if c.size else np.zeros(len(panel["cal"]), dtype=int)
    bars = int(counts[t]) if len(counts) else 0
    day = panel["cal"][t].isoformat() if panel["cal"] else None
    before = counts[max(0, t - 60):t]
    if not len(before) or before.max() <= 0:
        return {"day": day, "bars": bars, "usual": None, "share": None}
    recent = counts[max(0, t - 20):t]
    recent = recent[recent >= 0.5 * before.max()]
    usual = float(np.median(recent)) if len(recent) else float(before.max())
    return {"day": day, "bars": bars, "usual": int(round(usual)), "share": round(bars / usual, 4)}


def is_data_gap(row: Optional[dict]) -> bool:
    """A stock left out of the ranking only because its daily closes are incomplete (no bars at all, or a gap in the
    last `lookback` sessions): missing data, not a rule's verdict."""
    return row is None or str(row.get("why_not") or "").startswith("missing closes")


def _num(x, nd: int = 6):
    try:
        x = float(x)
    except (TypeError, ValueError):
        return None
    return round(x, nd) if math.isfinite(x) else None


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
            # The filter is symmetric on the log scale: a rise of max_move (15 %) or a fall of about 13 %
            # (1 - 1 / 1.15) is too much (research lab, 15 Dec 2026: "label it correctly if displayed").
            mm = float(cfg["max_move"])
            why = "a one-day rise of %d %% or fall of %d %% or more in %d sessions" % (
                round(100 * mm), round(100 * (1 - 1 / (1 + mm))), n)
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


def percentile(x) -> np.ndarray:
    """Midrank percentiles in (0, 1]: ties share a value (the research lab's percentile())."""
    x = np.asarray(x)
    y = np.sort(x)
    return (y.searchsorted(x, "left") + y.searchsorted(x, "right") + 1) / (2 * len(y))


def blend(snap: Dict[str, Any], panel: Dict[str, Any], t: Optional[int] = None) -> Dict[str, Any]:
    """Re-rank the stocks that pass every filter (snap["ranked"], ranked by Clenow's score) by the research lab's blend
    (its ranking(blend=True), 15 Dec 2026; made live by the owner the same day):

        blend = 0.50 P(Clenow's score) + 0.25 P(M6) + 0.25 P(M12)
        Mk    = log(C[t-21] / C[t-21-k]) / max(0.08, the yearly volatility of the 252 daily log returns to t-21)

    with k = 126 and 252 sessions, P the midrank percentile among the ranked stocks, and ties in the blend broken by
    the symbol. The last 21 sessions are left out of the two momentum factors only. A stock needs 274 consecutive
    closes: a gap in them is missing data (a holding keeps its slot, is_data_gap()); a shorter listing is not ranked.

    Changes snap in place and returns it: a ranked row's `score` becomes the blend (Clenow's stays in `clenow`, with
    `m6` / `m12` the two factors and `r6` / `r12` the plain returns behind them), and `rank` its place in the blend."""
    c = panel["c"]
    t = len(panel["cal"]) - 1 if t is None else t
    col = {s: j for j, s in enumerate(panel["symbols"])}
    base = snap["ranked"]
    n = BLEND_HISTORY
    hist = np.asarray(c[max(0, t - n + 1):t + 1], dtype=float)[:, [col[r["symbol"]] for r in base]]
    ok = np.isfinite(hist).all(axis=0) & (len(hist) == n)
    for r in snap["rows"].values():                       # every row: Clenow's score kept apart from the blend
        r["clenow"] = r.get("score")
        r["score"] = None
        for k in ("m6", "m12", "r6", "r12"):
            r[k] = None
    for r, w, good in zip(base, hist.T, ok):
        if not good:
            seen = np.isfinite(w)
            gap = len(w) == n and seen.any() and not seen[int(np.argmax(seen)):].all()
            r["rank"] = None
            r["why_not"] = ("missing closes in the last %d sessions" % n if gap else
                            "under %d sessions of history (the blend's 12-month momentum)" % n)
    keep = [r for r, good in zip(base, ok) if good]
    if keep:
        logp = np.log(hist[:, ok])
        vol = np.maximum(np.diff(logp[:-BLEND_SKIP], axis=0).std(axis=0, ddof=1) * np.sqrt(252), BLEND_VOL_FLOOR)
        end = logp[-1 - BLEND_SKIP]
        l6, l12 = end - logp[-1 - BLEND_SKIP - BLEND_SPANS[0]], end - logp[-1 - BLEND_SKIP - BLEND_SPANS[1]]
        m6, m12 = l6 / vol, l12 / vol
        w0, w1, w2 = BLEND_WEIGHTS
        scores = w0 * percentile([r["clenow"] for r in keep]) + w1 * percentile(m6) + w2 * percentile(m12)
        order = sorted(range(len(keep)), key=lambda i: (-float(scores[i]), keep[i]["symbol"]))
        for i in range(len(keep)):
            keep[i].update(score=_num(float(scores[i])), m6=_num(m6[i], 4), m12=_num(m12[i], 4),
                           r6=_num(math.expm1(l6[i]), 4), r12=_num(math.expm1(l12[i]), 4))
        keep = [keep[i] for i in order]
    for i, r in enumerate(keep):
        r["rank"] = i + 1
    snap["ranked"] = keep
    snap["ranking"] = "blend"
    return snap


def rank_stocks(panel: Dict[str, Any], cfg: dict, held: Iterable[str] = ()) -> Dict[str, Any]:
    """The live ranking: snapshot(), re-ranked by blend() when cfg["ranking"] is "blend"."""
    snap = snapshot(panel, cfg, sectors(), held=held)
    return blend(snap, panel) if cfg.get("ranking") == "blend" else snap


# ============================================================================================ schedule
def is_session(d: date) -> bool:
    return bool(session(datetime.combine(d, dtime(12, 0), IST)).get("open"))


def next_session(d: date) -> Optional[date]:
    x = d
    for _ in range(20):
        x += timedelta(days=1)
        if is_session(x):
            return x
    return None


def last_close(now: datetime) -> Optional[date]:
    """The last session whose close has passed (from 15:35 IST on a session day: that day)."""
    from .scanner import last_close_date
    return last_close_date(now)


def archive_day(path=None) -> Optional[date]:
    """The last daily bar of NIFTY 50 in the archive: the evening download writes the session's candles."""
    path = path or RUNTIME / "candles.db"
    try:
        con = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=30)
        try:
            ts = con.execute("SELECT max(ts) FROM candles WHERE symbol=? AND timeframe=1440", (INDEX,)).fetchone()[0]
        finally:
            con.close()
    except sqlite3.Error:
        return None
    return _day(ts) if ts else None


def next_month_start(d: date) -> Optional[date]:
    """The first session of the month after d's month."""
    x = date(d.year + (d.month == 12), d.month % 12 + 1, 1)
    return x if is_session(x) else next_session(x)


# ============================================================================================ the plan
def _carry_buy(row: dict) -> dict:
    """Keep the candidate and its retry history, but start each session with checks pending."""
    queued = dict(row)
    if queued.get("status") == "retry" or queued.get("note"):
        queued["previous_attempt"] = {
            key: queued.get(key) for key in ("at", "note", "check_detail", "spread_bps")
        }
    for key in ("at", "check_detail", "spread_bps"):
        queued.pop(key, None)
    queued.update(status="queued", note=None)
    return queued


def build(snap: Dict[str, Any], positions: Sequence[dict], cfg: dict, previous: Optional[dict], now: datetime,
          coverage: Optional[dict] = None) -> Dict[str, Any]:
    """The plan for the session after snap["as_of"]: sells, the buy queue, the ranking, and what the page shows.
    positions are the delivery book's open positions. previous is the last plan (its queue, pending sells, review
    month). coverage: how complete the session's candles were (coverage(), shown on the page)."""
    prev = previous or {}
    as_of = date.fromisoformat(snap["as_of"])
    nxt = next_session(as_of)
    if nxt is None:
        raise ValueError("No next NSE session in the calendar")
    month, week = nxt.strftime("%Y-%m"), "%d-W%02d" % nxt.isocalendar()[:2]
    first = not prev.get("review_month")
    rebalance = first or prev.get("review_month") != month
    weekly = prev.get("checked_week") != week
    mine = [p for p in positions if managed(p)]
    others = [p for p in positions if not managed(p)]
    rows = snap["rows"]
    # Sells still waiting from an earlier plan stay (until filled or the holding is gone).
    sells = {s["symbol"]: s for s in prev.get("sell", []) if s.get("status") not in ("done", "gone")
             and any(p["symbol"] == s["symbol"] for p in mine)}
    new_sells: Dict[str, tuple] = {}
    if weekly:
        for p in mine:
            r = rows.get(p["symbol"]) or {}
            if p["symbol"] not in sells and r.get("close") is not None and r.get("sma") is not None and r["close"] < r["sma"]:
                new_sells[p["symbol"]] = ("lt_trend", "closed at %.2f, below its %d-day average %.2f"
                                          % (r["close"], int(cfg["trend_sma"]), r["sma"]))
    # Missing data never sells (research lab, 15 Dec 2026): a holding whose daily closes have a gap keeps its slot and
    # its sector room like a position outside the rules, and is reviewed again once its candles are complete.
    kept = [p for p in mine if p["symbol"] not in sells and p["symbol"] not in new_sells and is_data_gap(rows.get(p["symbol"]))]
    gaps = {p["symbol"] for p in kept}
    holdings = {p["symbol"]: {"sector": p.get("sector"), "why_not": (rows.get(p["symbol"]) or {}).get("why_not")}
                for p in mine if p["symbol"] not in sells and p["symbol"] not in new_sells and p["symbol"] not in gaps}
    universe = snap["ranked"]
    out = plan(universe, holdings, cfg, rebalance=rebalance, others=[p.get("sector") for p in others + kept],
               skip=[p["symbol"] for p in others + kept])
    for s, why in out["sell"].items():
        new_sells[s] = ("lt_rank" if why.startswith("rank") else "lt_filter", why)
    stamp = now.timestamp()
    for s, (code, why) in new_sells.items():
        sells[s] = {"symbol": s, "code": code, "why": why, "status": "pending", "decided": snap["as_of"], "note": None,
                    "at": stamp}
    rank = out["rank"]
    if rebalance:
        queue = [{"symbol": s, "status": "queued", "since": nxt.isoformat(), "note": None} for s in out["buy"]]
    else:
        held = {p["symbol"] for p in positions}
        queue = []
        for q in prev.get("queue", []):
            if q.get("status") in ("bought", "dropped"):
                continue
            s = q["symbol"]
            if s in held:
                continue
            r = rank.get(s)
            if r is None or r > int(cfg["keep_rank"]):
                continue                                # failed a filter or left the top ranks since it was queued
            queue.append(_carry_buy(q))
    for q in queue:
        r = rows.get(q["symbol"]) or {}
        q.update(rank=rank.get(q["symbol"]), score=r.get("score"), sector=r.get("sector"), turnover20=r.get("turnover20"),
                 close=r.get("close"))
    review = nxt.isoformat() if rebalance else prev.get("review_for")
    upcoming = next_month_start(nxt)                 # None until the NSE calendar covers next month
    return {"rule": rule_for(cfg), "ranking": snap.get("ranking", "clenow"), "mode": cfg["mode"], "as_of": snap["as_of"], "for": nxt.isoformat(), "made_at": stamp,
            "rebalance": rebalance, "why": "first build" if first else ("monthly review" if rebalance else None),
            "weekly_check": weekly, "review_month": month if rebalance else prev.get("review_month"),
            "review_for": review, "checked_week": week, "next_review": upcoming.isoformat() if upcoming else None,
            "regime": snap["regime"], "universe_size": snap["universe_size"], "ranked": len(universe),
            "weight": weight(cfg), "size_scale": float(cfg.get("size_scale", 1.0)), "coverage": coverage,
            "keep_rank": int(cfg["keep_rank"]), "holdings_max": int(cfg["holdings"]),
            "top": [{k: r.get(k) for k in ("rank", "symbol", "sector", "score", "slope", "r2", "close", "sma", "move",
                                           "clenow", "m6", "m12", "r6", "r12")}
                    for r in universe[:30]],
            "holdings": [{"symbol": p["symbol"], "rank": rank.get(p["symbol"]),
                          **{k: (rows.get(p["symbol"]) or {}).get(k) for k in ("score", "slope", "r2", "close", "sma",
                                                                             "clenow")},
                          "why_not": (rows.get(p["symbol"]) or {}).get("why_not")
                          or ("no daily candles" if p["symbol"] not in rows else None),
                          "data_gap": p["symbol"] in gaps}
                         for p in mine],
            "sell": sorted(sells.values(), key=lambda s: s["symbol"]), "queue": queue,
            "log": list(prev.get("log", []))[-40:], "waiting": None}


def refresh(ledger, now: datetime, read=None, write=None, path=None) -> Dict[str, Any]:
    """Make the next session's plan once its inputs are in: the last closed session's daily candles in the archive.
    Cheap when nothing is due. Returns the current plan (or the waiting note)."""
    from . import service
    read = read or service.read
    write = write or service.write
    cfg = settings()
    state = read(STATE, {}) or {}
    if cfg["mode"] == "off":
        return state
    last = last_close(now)
    if last is None or state.get("as_of") == last.isoformat():
        return state
    have = archive_day(path)
    if have is None or have < last:
        note = (f"Waiting for the {last:%d %b} daily candles (the evening download); the plan is made as soon as "
                "they are in the archive")
        if state.get("waiting") != note:
            write(STATE, {**state, "waiting": note})
        return {**state, "waiting": note}
    if now.timestamp() < _COVERAGE_WAIT.get(last.isoformat(), float("-inf")):
        return {**state, "waiting": state.get("waiting")}   # incomplete candles: looked again at most every 5 minutes
    panel = load_daily(now, path)
    if not panel["cal"] or panel["cal"][-1] != last:
        return state
    cov = coverage(panel, days=COVERAGE_DAYS)
    if cov["share"] is not None and cov["share"] < float(cfg["min_coverage"]):
        # Fail closed (research lab, 15 Dec 2026): no review, no buy queue and no sale decided on a partial archive.
        # Sells already on the plan keep working; today's buys wait for the plan.
        _COVERAGE_WAIT[last.isoformat()] = now.timestamp() + COVERAGE_RECHECK_S
        note = (f"Waiting for complete daily candles: {cov['bars']:,} stocks have the {date.fromisoformat(cov['day']):%d %b} "
                f"close, a usual day has {cov['usual']:,} ({round(100 * cov['share'])} %; a plan needs "
                f"{round(100 * float(cfg['min_coverage']))} % on each of the last {COVERAGE_DAYS} sessions). "
                "The evening download has not finished; the plan is made once it has (System: REFRESH + BACKFILL brings it now)")
        if state.get("waiting") != note:
            write(STATE, {**state, "waiting": note, "coverage": cov})
        return {**state, "waiting": note, "coverage": cov}
    _COVERAGE_WAIT.pop(last.isoformat(), None)
    positions = [p for p in ledger.report()["positions"] if p.get("product") == "CNC"]
    snap = rank_stocks(panel, cfg, held=[p["symbol"] for p in positions if managed(p)])
    new = build(snap, positions, cfg, state, now, coverage=cov)
    new["log"] = (new["log"] + [{"at": now.timestamp(), "text": plan_text(new)}])[-40:]
    write(STATE, new)
    return new


def preview(ledger, now: datetime, path=None) -> Optional[Dict[str, Any]]:
    """The plan the rules would make from the archive now, for the page while the fleet has not made one (never
    saved, never traded)."""
    have = archive_day(path)
    if have is None:
        return None
    cfg = settings()
    panel = load_daily(datetime.combine(have, dtime(23, 0), IST), path)
    positions = [p for p in ledger.report()["positions"] if p.get("product") == "CNC"]
    snap = rank_stocks(panel, cfg, held=[p["symbol"] for p in positions if managed(p)])
    out = build(snap, positions, cfg, {}, now, coverage=coverage(panel, days=COVERAGE_DAYS))
    out["preview"] = True
    return out


def plan_text(p: dict) -> str:
    sells = ", ".join(f"{s['symbol']} ({s['code'][3:]})" for s in p.get("sell", []) if s.get("status") == "pending")
    buys = ", ".join(q["symbol"] for q in p.get("queue", []))
    kind = {"first build": "First build", "monthly review": "Monthly review"}.get(p.get("why"), "Daily check")
    return (f"{kind} for {p['for']} (closes of {p['as_of']}): sell {sells or 'nothing'}; "
            f"buy queue {buys or 'empty'}")
