"""AI-assisted long and short analysis for NSE cash equities.

Paper and hypothetical replay only. This module has no broker order client and
never places, modifies or cancels an order. Its outputs are decision records and
replays on candles that have already closed.

Decision flow (deterministic first, LLM second):
  1. Indicators on closed candles: EMA 9/21, SMA 50, RSI(14), MACD(12,26,9),
     session VWAP, ATR(14), Bollinger(20,2), volume ratio, candle patterns, swing pivots.
  2. Long and short scores (0-100) from explicit, labelled rules. Unavailable inputs
     are excluded from the denominator and reported, never treated as passes.
  3. A plan: stop from ATR and the last swing; target at the nearest predicted
     resistance (long) or support (short); reward-to-risk must reach MIN_RR.
  4. Short-selling permission gate for the product, time window, MIS eligibility and
     broker permission. Delivery (CNC) shorts and overnight equity shorts are refused.
  5. Optional local LLM review. The model may only veto; it can never create a trade.
"""

from __future__ import annotations

import json
import math
import os
import urllib.parse
import urllib.request
from datetime import datetime, time as dtime, timedelta, timezone
from typing import Any, Callable, Dict, List, Optional, Sequence

IST = timezone(timedelta(hours=5, minutes=30))

MIN_SCORE = 65.0          # minimum rule score for an actionable signal
MIN_EDGE = 10.0           # the chosen side must beat the opposite side by this many points
MIN_RR = 1.5              # reward-to-risk gate (matches the existing setup-card gate)
VOLUME_EXPANSION = 1.2    # current volume / prior 20-bar average
EXIT_SCORE = 35.0         # a held position is closed when its side score decays below this
ENTRY_START = dtime(9, 30)
ENTRY_CUTOFF = dtime(14, 30)
INTRADAY_SQUARE_OFF = dtime(15, 10)
MAX_HOLD_BARS_SWING = 75  # used only for non-intraday products
WARMUP_BARS = 60
LOOKBACK_BARS = 300       # indicator window used at each decision point

PRODUCT_INTRADAY = "MIS"
PRODUCT_DELIVERY = "CNC"
PRODUCT_OVERNIGHT = "NRML"

DISCLAIMER = ("Paper and hypothetical analysis only. Not investment advice. "
              "No orders are placed. Past replays do not predict future results.")


# ----------------------------------------------------------------------------
# Indicators (pure functions over closed candles)
# ----------------------------------------------------------------------------

def _sma(values: Sequence[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    window = sum(values[:n])
    out[n - 1] = window / n
    for i in range(n, len(values)):
        window += values[i] - values[i - n]
        out[i] = window / n
    return out


def _ema(values: Sequence[float], n: int) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(values)
    if n <= 0 or len(values) < n:
        return out
    k = 2.0 / (n + 1)
    prev = sum(values[:n]) / n
    out[n - 1] = prev
    for i in range(n, len(values)):
        prev = values[i] * k + prev * (1 - k)
        out[i] = prev
    return out


def _rsi_value(avg_gain: float, avg_loss: float) -> float:
    if avg_loss == 0:
        return 100.0 if avg_gain > 0 else 50.0
    return 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)


def _rsi(values: Sequence[float], n: int = 14) -> List[Optional[float]]:
    """Wilder's smoothed RSI."""
    out: List[Optional[float]] = [None] * len(values)
    if len(values) <= n:
        return out
    gains = [max(values[i] - values[i - 1], 0.0) for i in range(1, n + 1)]
    losses = [max(values[i - 1] - values[i], 0.0) for i in range(1, n + 1)]
    avg_gain, avg_loss = sum(gains) / n, sum(losses) / n
    out[n] = _rsi_value(avg_gain, avg_loss)
    for i in range(n + 1, len(values)):
        change = values[i] - values[i - 1]
        avg_gain = (avg_gain * (n - 1) + max(change, 0.0)) / n
        avg_loss = (avg_loss * (n - 1) + max(-change, 0.0)) / n
        out[i] = _rsi_value(avg_gain, avg_loss)
    return out


def _macd(values: Sequence[float], fast: int = 12, slow: int = 26, signal: int = 9):
    fast_ema, slow_ema = _ema(values, fast), _ema(values, slow)
    line: List[Optional[float]] = [
        (a - b) if a is not None and b is not None else None for a, b in zip(fast_ema, slow_ema)
    ]
    signal_line: List[Optional[float]] = [None] * len(values)
    histogram: List[Optional[float]] = [None] * len(values)
    first = next((i for i, v in enumerate(line) if v is not None), None)
    if first is not None:
        tail = [v for v in line[first:] if v is not None]
        signal_tail = _ema(tail, signal)
        for offset, value in enumerate(signal_tail):
            index = first + offset
            if value is not None:
                signal_line[index] = value
                histogram[index] = line[index] - value
    return line, signal_line, histogram


def _atr(bars: Sequence[Dict[str, Any]], n: int = 14) -> List[Optional[float]]:
    out: List[Optional[float]] = [None] * len(bars)
    if len(bars) <= n:
        return out
    true_ranges = []
    for i, bar in enumerate(bars):
        if i == 0:
            true_ranges.append(bar["h"] - bar["l"])
        else:
            prev_close = bars[i - 1]["c"]
            true_ranges.append(max(bar["h"] - bar["l"], abs(bar["h"] - prev_close), abs(bar["l"] - prev_close)))
    value = sum(true_ranges[:n]) / n
    out[n - 1] = value
    for i in range(n, len(bars)):
        value = (value * (n - 1) + true_ranges[i]) / n
        out[i] = value
    return out


def _session_vwap(bars: Sequence[Dict[str, Any]]) -> List[Optional[float]]:
    """Cumulative VWAP that restarts on each IST trading date. None where volume is missing."""
    out: List[Optional[float]] = [None] * len(bars)
    current_day = None
    cumulative_pv = cumulative_v = 0.0
    for i, bar in enumerate(bars):
        day = datetime.fromtimestamp(bar["t"], IST).date()
        if day != current_day:
            current_day, cumulative_pv, cumulative_v = day, 0.0, 0.0
        volume = bar.get("v")
        if volume is None:
            continue
        typical = (bar["h"] + bar["l"] + bar["c"]) / 3.0
        cumulative_pv += typical * volume
        cumulative_v += volume
        if cumulative_v > 0:
            out[i] = cumulative_pv / cumulative_v
    return out


def _bollinger(values: Sequence[float], n: int = 20, k: float = 2.0):
    mid = _sma(values, n)
    upper: List[Optional[float]] = [None] * len(values)
    lower: List[Optional[float]] = [None] * len(values)
    for i in range(n - 1, len(values)):
        window = values[i - n + 1:i + 1]
        mean = sum(window) / n
        sd = math.sqrt(sum((x - mean) ** 2 for x in window) / n)
        upper[i] = mean + k * sd
        lower[i] = mean - k * sd
    return mid, upper, lower


def swing_points(bars: Sequence[Dict[str, Any]], left: int = 2, right: int = 2):
    """Strict fractal pivots: (index, price) lists for highs and lows."""
    highs, lows = [], []
    for i in range(left, len(bars) - right):
        window = bars[i - left:i + right + 1]
        high, low = bars[i]["h"], bars[i]["l"]
        if all(high > b["h"] for j, b in enumerate(window) if j != left):
            highs.append((i, high))
        if all(low < b["l"] for j, b in enumerate(window) if j != left):
            lows.append((i, low))
    return highs, lows


def _cluster(prices: Sequence[float], tolerance: float) -> List[float]:
    """Merge nearby price pivots into level means so repeated touches form one level."""
    levels: List[float] = []
    group: List[float] = []
    for price in sorted(prices):
        if group and price - group[-1] > tolerance:
            levels.append(sum(group) / len(group))
            group = []
        group.append(price)
    if group:
        levels.append(sum(group) / len(group))
    return levels


def _pattern(bars: Sequence[Dict[str, Any]]) -> Optional[str]:
    """Two-bar and single-bar candle patterns on the most recent closed candles."""
    if len(bars) < 2:
        return None
    prev, cur = bars[-2], bars[-1]
    prev_bear = prev["c"] < prev["o"]
    prev_bull = prev["c"] > prev["o"]
    cur_bull = cur["c"] > cur["o"]
    cur_bear = cur["c"] < cur["o"]
    if prev_bear and cur_bull and cur["o"] <= prev["c"] and cur["c"] >= prev["o"]:
        return "bullish_engulfing"
    if prev_bull and cur_bear and cur["o"] >= prev["c"] and cur["c"] <= prev["o"]:
        return "bearish_engulfing"
    body = abs(cur["c"] - cur["o"])
    lower_shadow = min(cur["o"], cur["c"]) - cur["l"]
    upper_shadow = cur["h"] - max(cur["o"], cur["c"])
    if body > 0 and lower_shadow >= 2 * body and upper_shadow <= 0.5 * body:
        return "hammer"
    if body > 0 and upper_shadow >= 2 * body and lower_shadow <= 0.5 * body:
        return "shooting_star"
    return None


def compute_features(bars: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
    """Indicator snapshot at the last closed candle. Missing inputs are None."""
    if not bars:
        raise ValueError("No candles supplied")
    closes = [b["c"] for b in bars]
    last = len(bars) - 1

    def at(series, index=last):
        return series[index] if 0 <= index < len(series) else None

    ema9, ema21 = _ema(closes, 9), _ema(closes, 21)
    sma50 = _sma(closes, 50)
    rsi14 = _rsi(closes, 14)
    _, _, macd_hist = _macd(closes)
    atr14 = _atr(bars, 14)
    vwap = _session_vwap(bars)
    bb_mid, bb_upper, bb_lower = _bollinger(closes, 20, 2.0)

    volumes = [b.get("v") for b in bars]
    vol_ratio = None
    if len(bars) > 20 and volumes[last] is not None and all(v is not None for v in volumes[last - 20:last]):
        average = sum(volumes[last - 20:last]) / 20.0
        if average > 0:
            vol_ratio = volumes[last] / average

    upper, lower = bb_upper[last], bb_lower[last]
    pct_b = None
    if upper is not None and lower is not None and upper > lower:
        pct_b = (closes[last] - lower) / (upper - lower)

    atr_now = at(atr14)
    highs, lows = swing_points(bars[-80:])
    tolerance = 0.25 * atr_now if atr_now else 0.0
    price = closes[last]
    resistances = [p for p in _cluster([p for _, p in highs], tolerance) if p > price * 1.0005]
    supports = [p for p in _cluster([p for _, p in lows], tolerance) if p < price * 0.9995]

    return {
        "close": bars[last]["c"], "open": bars[last]["o"], "high": bars[last]["h"], "low": bars[last]["l"],
        "time": bars[last]["t"],
        "ema9": at(ema9), "ema21": at(ema21), "sma50": at(sma50), "rsi14": at(rsi14),
        "macd_hist": at(macd_hist), "macd_hist_prev": at(macd_hist, last - 1),
        "atr14": atr_now, "vwap": at(vwap), "pct_b": pct_b, "vol_ratio": vol_ratio,
        "pattern": _pattern(bars),
        "resistances": sorted(resistances),
        "supports": sorted(supports, reverse=True),
        "recent_low": min(b["l"] for b in bars[-5:]),
        "recent_high": max(b["h"] for b in bars[-5:]),
    }


# ----------------------------------------------------------------------------
# Scoring
# ----------------------------------------------------------------------------

_BULL_PATTERNS = {"bullish_engulfing", "hammer"}
_BEAR_PATTERNS = {"bearish_engulfing", "shooting_star"}


def _rules(f: Dict[str, Any], side: str):
    """(weight, label, test) where test returns True, False or None (unavailable)."""
    def ok(value):
        return None if value is None else bool(value)

    def vol_expansion(bull):
        if f["vol_ratio"] is None:
            return None
        if bull:
            return f["vol_ratio"] >= VOLUME_EXPANSION and f["close"] > f["open"]
        return f["vol_ratio"] >= VOLUME_EXPANSION and f["close"] < f["open"]

    if side == "LONG":
        return [
            (15, "Price above session VWAP", ok(None if f["vwap"] is None else f["close"] > f["vwap"])),
            (15, "EMA 9 above EMA 21 (short-term uptrend)", ok(None if f["ema9"] is None else f["ema9"] > f["ema21"])),
            (10, "Price above SMA 50 (medium-term uptrend)", ok(None if f["sma50"] is None else f["close"] > f["sma50"])),
            (15, "MACD histogram positive and rising",
             ok(None if f["macd_hist"] is None or f["macd_hist_prev"] is None
                else f["macd_hist"] > 0 and f["macd_hist"] > f["macd_hist_prev"])),
            (15, "RSI(14) in the 50–70 momentum band (not overbought)",
             ok(None if f["rsi14"] is None else 50 <= f["rsi14"] <= 70)),
            (15, "Volume expansion on a bullish candle", vol_expansion(True)),
            (10, "Bullish candlestick pattern", ok(f["pattern"] in _BULL_PATTERNS)),
            (5, "Bollinger %B in upper half", ok(None if f["pct_b"] is None else 0.5 <= f["pct_b"] <= 1.0)),
        ]
    return [
        (15, "Price below session VWAP", ok(None if f["vwap"] is None else f["close"] < f["vwap"])),
        (15, "EMA 9 below EMA 21 (short-term downtrend)", ok(None if f["ema9"] is None else f["ema9"] < f["ema21"])),
        (10, "Price below SMA 50 (medium-term downtrend)", ok(None if f["sma50"] is None else f["close"] < f["sma50"])),
        (15, "MACD histogram negative and falling",
         ok(None if f["macd_hist"] is None or f["macd_hist_prev"] is None
            else f["macd_hist"] < 0 and f["macd_hist"] < f["macd_hist_prev"])),
        (15, "RSI(14) in the 30–50 weakness band (not oversold)",
         ok(None if f["rsi14"] is None else 30 <= f["rsi14"] <= 50)),
        (15, "Volume expansion on a bearish candle", vol_expansion(False)),
        (10, "Bearish candlestick pattern", ok(f["pattern"] in _BEAR_PATTERNS)),
        (5, "Bollinger %B in lower half", ok(None if f["pct_b"] is None else 0.0 <= f["pct_b"] <= 0.5)),
    ]


def score_side(f: Dict[str, Any], side: str) -> Dict[str, Any]:
    rules = _rules(f, side)
    earned = available = 0.0
    passed, failed, unavailable = [], [], []
    for weight, label, result in rules:
        if result is None:
            unavailable.append(label)
            continue
        available += weight
        if result:
            earned += weight
            passed.append(label)
        else:
            failed.append(label)
    score = round(100.0 * earned / available, 1) if available else 0.0
    overbought = side == "LONG" and f["rsi14"] is not None and f["rsi14"] > 75
    oversold = side == "SHORT" and f["rsi14"] is not None and f["rsi14"] < 25
    if overbought:
        failed.append("RSI above 75: overbought, long entries refused")
    if oversold:
        failed.append("RSI below 25: oversold, short entries refused")
    if overbought or oversold:
        score = min(score, MIN_SCORE - 1)
    return {"side": side, "score": score, "passed": passed, "failed": failed, "unavailable": unavailable}


# ----------------------------------------------------------------------------
# Plans, permission gate and LLM review
# ----------------------------------------------------------------------------

def build_plan(f: Dict[str, Any], side: str, min_rr: float = MIN_RR) -> Optional[Dict[str, Any]]:
    atr = f["atr14"]
    if not atr or atr <= 0:
        return None
    entry = f["close"]
    if side == "LONG":
        structural = f["recent_low"] - 0.1 * atr
        stop = max(structural, entry - 1.5 * atr)
        stop = min(stop, entry - 0.5 * atr)
        resistance = f["resistances"][0] if f["resistances"] else None
        target = resistance - 0.1 * atr if resistance else entry + 2.5 * atr
        risk, reward = entry - stop, target - entry
    else:
        structural = f["recent_high"] + 0.1 * atr
        stop = min(structural, entry + 1.5 * atr)
        stop = max(stop, entry + 0.5 * atr)
        support = f["supports"][0] if f["supports"] else None
        target = support + 0.1 * atr if support else entry - 2.5 * atr
        risk, reward = stop - entry, entry - target
    if risk <= 0 or reward <= 0:
        return None
    rr = reward / risk
    return {
        "side": side,
        "entry_reference": round(entry, 2),
        "stop": round(stop, 2),
        "target": round(target, 2),
        "predicted_levels": [round(v, 2) for v in (f["resistances"] if side == "LONG" else f["supports"])[:3]],
        "target_source": "nearest predicted resistance" if (side == "LONG" and f["resistances"]) or
                         (side == "SHORT" and f["supports"]) else "ATR multiple (no level found)",
        "risk_per_share": round(risk, 2),
        "reward_per_share": round(reward, 2),
        "reward_to_risk": round(rr, 2),
        "meets_min_rr": rr >= min_rr,
        "trailing": {"activates_after_r": 1.0, "distance_atr": 2.0, "atr": round(atr, 2)},
        "exit_rules": ["stop-loss", "trailing stop after 1R", "target", "signal decay below "
                       f"{EXIT_SCORE:.0f}", "intraday square-off at 15:10 IST for MIS"],
    }


def short_permission(*, product: str, now: datetime, mis_eligible: bool, broker_allows_short: bool) -> Dict[str, Any]:
    """Indian cash-equity short rules as enforced by this agent.

    * Intraday (MIS) short: allowed only where the broker permits it, the symbol is
      MIS-eligible, the entry is inside the window, and the position is squared off
      the same day.
    * Delivery (CNC) short: never. Shares delivered from a demat account cannot be sold short.
    * Overnight short exposure in cash equities: never through this agent. Permitted
      overnight exposure needs F&O or another eligible instrument, which is not implemented.
    """
    product = (product or "").upper()
    blocking: List[str] = []
    if product == PRODUCT_DELIVERY:
        blocking.append("Delivery (CNC) shares cannot be sold short. Short selling needs an intraday (MIS) position squared off the same day.")
    elif product == PRODUCT_OVERNIGHT:
        blocking.append("Overnight short exposure in cash equities is not permitted. Permitted overnight exposure needs F&O instruments, which this agent does not implement.")
    elif product != PRODUCT_INTRADAY:
        blocking.append(f"Unknown product '{product}'. Only MIS shorts are supported.")
    if not broker_allows_short:
        blocking.append("The broker account is not configured to permit short selling.")
    if not mis_eligible:
        blocking.append("The symbol is not on the published MIS-eligible list.")
    local = now.astimezone(IST).time()
    if not (ENTRY_START <= local <= ENTRY_CUTOFF):
        blocking.append(f"Outside the intraday entry window ({ENTRY_START:%H:%M}–{ENTRY_CUTOFF:%H:%M} IST).")
    return {"allowed": not blocking, "blocking": blocking, "square_off": f"{INTRADAY_SQUARE_OFF:%H:%M} IST"}


LLMReviewer = Callable[[Dict[str, Any]], Dict[str, Any]]


def ollama_review(payload: Dict[str, Any], *, host: Optional[str] = None, model: Optional[str] = None,
                  timeout: float = 8.0) -> Dict[str, Any]:
    """Ask a local Ollama model to agree or veto. Only 127.0.0.1 and localhost are allowed."""
    host = (host or os.environ.get("OLLAMA_HOST") or "http://127.0.0.1:11434").rstrip("/")
    parsed = urllib.parse.urlparse(host)
    if parsed.hostname not in {"127.0.0.1", "localhost"}:
        return {"status": "unavailable", "reason": "LLM review is restricted to a local Ollama host."}
    model = model or os.environ.get("TRADING_AGENT_MODEL") or "qwen3:8b"
    system = ("You review a mechanical trading decision. Use only the numbers given. "
              "Reply with JSON: {\"verdict\": \"agree\" or \"veto\", \"reason\": \"one sentence\"}. "
              "Veto only when the supplied evidence contradicts the decision.")
    body = {
        "model": model, "format": "json", "stream": False, "think": False,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": json.dumps(payload, default=str)}],
    }
    try:
        request = urllib.request.Request(f"{host}/api/chat", data=json.dumps(body).encode("utf-8"),
                                         headers={"Content-Type": "application/json"})
        with urllib.request.urlopen(request, timeout=timeout) as response:
            content = json.loads(response.read().decode("utf-8"))["message"]["content"]
        result = json.loads(content)
    except Exception as exc:  # network, timeout, malformed JSON: the deterministic result stands
        return {"status": "unavailable", "reason": type(exc).__name__}
    verdict = str(result.get("verdict", "")).lower()
    if verdict not in {"agree", "veto"}:
        return {"status": "unavailable", "reason": "unrecognised verdict"}
    return {"status": "ok", "model": model, "verdict": verdict, "reason": str(result.get("reason", ""))[:240]}


# ----------------------------------------------------------------------------
# Decision and replay
# ----------------------------------------------------------------------------

def decide(bars: Sequence[Dict[str, Any]], *, product: str = PRODUCT_INTRADAY, now: Optional[datetime] = None,
           mis_eligible: bool = False, broker_allows_short: bool = False, symbol: str = "",
           llm_review: Optional[LLMReviewer] = None) -> Dict[str, Any]:
    """Full decision record for the latest closed candle."""
    now = now or datetime.fromtimestamp(bars[-1]["t"], IST)
    f = compute_features(bars)
    long_score = score_side(f, "LONG")
    short_score = score_side(f, "SHORT")

    signal, side_score = "NONE", None
    if long_score["score"] >= MIN_SCORE and long_score["score"] - short_score["score"] >= MIN_EDGE:
        signal, side_score = "LONG", long_score
    elif short_score["score"] >= MIN_SCORE and short_score["score"] - long_score["score"] >= MIN_EDGE:
        signal, side_score = "SHORT", short_score

    blocking: List[str] = []
    plan = None
    permission = None
    if signal == "NONE":
        blocking.append(
            f"No side reaches the {MIN_SCORE:.0f}-point threshold with a {MIN_EDGE:.0f}-point edge "
            f"(long {long_score['score']}, short {short_score['score']}).")
    else:
        plan = build_plan(f, signal)
        if plan is None:
            blocking.append("No valid ATR-based stop and target could be built.")
        elif not plan["meets_min_rr"]:
            blocking.append(f"Reward-to-risk {plan['reward_to_risk']} is below the {MIN_RR} minimum "
                            f"(target is {plan['target_source']}).")
        if signal == "SHORT":
            permission = short_permission(product=product, now=now, mis_eligible=mis_eligible,
                                          broker_allows_short=broker_allows_short)
            blocking.extend(permission["blocking"])
        elif product == PRODUCT_INTRADAY and not (ENTRY_START <= now.astimezone(IST).time() <= ENTRY_CUTOFF):
            blocking.append("Outside the intraday entry window.")

    llm = None
    if llm_review is not None and signal != "NONE" and not blocking:
        llm = llm_review({"symbol": symbol, "signal": signal, "score": side_score["score"],
                          "passed": side_score["passed"], "failed": side_score["failed"],
                          "plan": plan, "price": f["close"]})
        if llm.get("status") == "ok" and llm.get("verdict") == "veto":
            blocking.append(f"LLM reviewer vetoed: {llm.get('reason', '')}")

    return {
        "symbol": symbol,
        "as_of": datetime.fromtimestamp(f["time"], IST).isoformat(timespec="seconds"),
        "product": product.upper(),
        "signal": signal,
        "actionable": signal != "NONE" and not blocking,
        "blocking": blocking,
        "score": {"long": long_score, "short": short_score},
        "plan": plan,
        "short_permission": permission,
        "llm": llm,
        "indicators": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in f.items()
                       if k not in {"resistances", "supports"}},
        "execution": "paper_only: no broker order is placed",
        "disclaimer": DISCLAIMER,
    }


def _bar_date(bar):
    return datetime.fromtimestamp(bar["t"], IST).date()


def replay(bars: Sequence[Dict[str, Any]], *, side_mode: str = "BOTH", product: str = PRODUCT_INTRADAY,
           mis_eligible: bool = False, broker_allows_short: bool = False,
           slippage_bps: float = 5.0, round_trip_cost_bps: float = 10.0) -> Dict[str, Any]:
    """Hypothetical replay. Signals use closed candles only; fills occur at the next candle's open.

    Within one candle, a stop is assumed to hit before a target (the conservative order).
    """
    if side_mode not in {"LONG", "SHORT", "BOTH"}:
        raise ValueError("side_mode must be LONG, SHORT or BOTH")
    trades: List[Dict[str, Any]] = []
    position: Optional[Dict[str, Any]] = None
    n = len(bars)
    for i in range(WARMUP_BARS, n - 1):
        bar = bars[i]
        nxt = bars[i + 1]
        if position is not None:
            exit_price = reason = None
            side = position["side"]
            # Exits on this candle; the entry candle is checked on the iteration after its fill.
            exit_price, reason = _check_exit(position, bar)
            position["bars_held"] += 1
            if exit_price is None:
                _advance_trailing(position, bar)
                if product.upper() == PRODUCT_INTRADAY and (
                        _bar_date(nxt) != _bar_date(bar) or _local(nxt) >= INTRADAY_SQUARE_OFF):
                    exit_price, reason = bar["c"], "INTRADAY SQUARE-OFF"
                elif product.upper() != PRODUCT_INTRADAY and position["bars_held"] >= MAX_HOLD_BARS_SWING:
                    exit_price, reason = bar["c"], "TIME STOP"
                elif position["bars_held"] >= 3:
                    decay = compute_features(bars[max(0, i + 1 - LOOKBACK_BARS):i + 1])
                    if score_side(decay, side)["score"] < EXIT_SCORE:
                        exit_price, reason = bar["c"], "SIGNAL DECAY"
            if exit_price is not None:
                trades.append(_close_trade(position, exit_price, bar, reason, slippage_bps, round_trip_cost_bps))
                position = None
            continue

        if product.upper() == PRODUCT_INTRADAY and _bar_date(nxt) != _bar_date(bar):
            continue
        window = bars[max(0, i + 1 - LOOKBACK_BARS):i + 1]
        decision = decide(window, product=product, now=datetime.fromtimestamp(nxt["t"], IST),
                          mis_eligible=mis_eligible, broker_allows_short=broker_allows_short)
        if not decision["actionable"]:
            continue
        if side_mode != "BOTH" and decision["signal"] != side_mode:
            continue
        plan = decision["plan"]
        fill = nxt["o"] * (1 + (1 if decision["signal"] == "LONG" else -1) * slippage_bps / 10000)
        if (decision["signal"] == "LONG" and fill >= plan["target"]) or \
                (decision["signal"] == "SHORT" and fill <= plan["target"]):
            continue  # gapped through the target at the open: no edge to take
        position = {"side": decision["signal"], "entry_time": nxt["t"], "entry": fill,
                    "stop": plan["stop"], "initial_stop": plan["stop"], "target": plan["target"],
                    "risk": abs(fill - plan["stop"]), "extreme": nxt["h"] if decision["signal"] == "LONG" else nxt["l"],
                    "atr": plan["trailing"]["atr"], "bars_held": 0, "trailed": False}
    if position is not None:
        last = bars[-1]
        trades.append(_close_trade(position, last["c"], last, "END OF DATA", slippage_bps, round_trip_cost_bps))
    return _summarise(trades, side_mode, product)


def _local(bar):
    return datetime.fromtimestamp(bar["t"], IST).time()


def _check_exit(position: Dict[str, Any], bar: Dict[str, Any]):
    if position["side"] == "LONG":
        if bar["o"] <= position["stop"]:
            return bar["o"], ("TRAILING STOP" if position["trailed"] else "STOP")
        if bar["l"] <= position["stop"]:
            return position["stop"], ("TRAILING STOP" if position["trailed"] else "STOP")
        if bar["h"] >= position["target"]:
            return position["target"], "TARGET"
    else:
        if bar["o"] >= position["stop"]:
            return bar["o"], ("TRAILING STOP" if position["trailed"] else "STOP")
        if bar["h"] >= position["stop"]:
            return position["stop"], ("TRAILING STOP" if position["trailed"] else "STOP")
        if bar["l"] <= position["target"]:
            return position["target"], "TARGET"
    return None, None


def _advance_trailing(position: Dict[str, Any], bar: Dict[str, Any]) -> None:
    """Trail only in the favourable direction, and only once the trade is at least 1R in profit."""
    if position["side"] == "LONG":
        position["extreme"] = max(position["extreme"], bar["h"])
        if position["extreme"] - position["entry"] >= position["risk"]:
            candidate = position["extreme"] - 2.0 * position["atr"]
            if candidate > position["stop"]:
                position["stop"], position["trailed"] = candidate, True
    else:
        position["extreme"] = min(position["extreme"], bar["l"])
        if position["entry"] - position["extreme"] >= position["risk"]:
            candidate = position["extreme"] + 2.0 * position["atr"]
            if candidate < position["stop"]:
                position["stop"], position["trailed"] = candidate, True


def _close_trade(position, exit_price, bar, reason, slippage_bps, round_trip_cost_bps):
    sign = 1 if position["side"] == "LONG" else -1
    exit_fill = exit_price * (1 - sign * slippage_bps / 10000)
    gross = sign * (exit_fill - position["entry"]) / position["entry"] * 100
    net = gross - round_trip_cost_bps / 100
    return {
        "side": position["side"],
        "entry_time": datetime.fromtimestamp(position["entry_time"], IST).isoformat(timespec="minutes"),
        "exit_time": datetime.fromtimestamp(bar["t"], IST).isoformat(timespec="minutes"),
        "entry_price": round(position["entry"], 2),
        "exit_price": round(exit_fill, 2),
        "bars_held": position["bars_held"],
        "exit_reason": reason,
        "pnl_pct": round(net, 3),
    }


def _summarise(trades, side_mode, product):
    equity, peak, max_dd = 1.0, 1.0, 0.0
    for t in trades:
        equity *= 1 + t["pnl_pct"] / 100
        peak = max(peak, equity)
        max_dd = max(max_dd, (peak - equity) / peak * 100)
    wins = [t for t in trades if t["pnl_pct"] > 0]
    losses = [t for t in trades if t["pnl_pct"] <= 0]
    gross_win = sum(t["pnl_pct"] for t in wins)
    gross_loss = -sum(t["pnl_pct"] for t in losses)
    return {
        "mode": "HYPOTHETICAL_REPLAY",
        "side_mode": side_mode,
        "product": product.upper(),
        "trades": trades,
        "summary": {
            "trade_count": len(trades),
            "win_rate_pct": round(100 * len(wins) / len(trades), 1) if trades else None,
            "average_pnl_pct": round(sum(t["pnl_pct"] for t in trades) / len(trades), 3) if trades else None,
            "compounded_return_pct": round((equity - 1) * 100, 2) if trades else 0.0,
            "max_drawdown_pct": round(max_dd, 2),
            "profit_factor": round(gross_win / gross_loss, 2) if gross_loss > 0 else None,
        },
        "disclaimer": DISCLAIMER,
    }
