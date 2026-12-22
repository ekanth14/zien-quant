"""Rank liquid cash-equity candidates and retain every exclusion."""
import math
from datetime import datetime, timedelta
from statistics import NormalDist, mean, median, pstdev
from .indicators import atr, ema, rsi
from .market import CONFIG, IST, session


def flow(bars):
    deltas, imbalance, volumes, series = [], [], [], []
    for prev, cur in zip(bars, bars[1:]):
        change = cur["c"] - prev["c"]
        deltas.append(change)
        sigma = pstdev(deltas[-20:]) if len(deltas) >= 20 else None
        if sigma is None:
            continue
        fraction = NormalDist().cdf(change / sigma) if sigma else .5
        volumes.append(cur["v"])
        imbalance.append(abs(2 * fraction - 1) * cur["v"])
        vol = sum(volumes[-20:])
        if len(volumes) >= 20 and vol:
            series.append(sum(imbalance[-20:]) / vol)
    logs = [math.log(b["c"]/a["c"]) for a,b in zip(bars,bars[1:])]
    base = pstdev(logs[-252:]) if len(logs) >= 30 else 0
    ratio = pstdev(logs[-20:])/base if base else None
    pct = sum(x <= series[-1] for x in series)/len(series) if series else None
    toxic = bool(len(series) >= 10 and series[-1] > 0 and pct >= .9 and series[-1] >= 1.5*median(series))
    mult = .25 if ratio and ratio >= 2.5 else .5 if toxic or (ratio and ratio >= 1.5) else 1.
    return {"vpin":series[-1] if series else None,"percentile":pct,"toxic":toxic,"vol_ratio":ratio,"multiplier":mult}


def last_close_date(now):
    day = now.astimezone(IST)
    if day.strftime("%H:%M") < "15:35":
        day -= timedelta(days=1)
    for _ in range(15):
        if session(day)["open"]:
            return day.date()
        day -= timedelta(days=1)
    return None


def factors(item, bars, micro, nifty_return, now, intraday=()):
    cfg = CONFIG["scanner"]
    reasons = []
    symbol = item["symbol"]
    if symbol in cfg["exclude"]:
        reasons.append("operator_excluded")
    if item["series"] != "EQ":
        reasons.append("trade_to_trade")
    if item.get("kind")=="fund":
        reasons.append("fund_outside_stock_universe")
    row = {**item, "tier":None, "score":None, "reasons":reasons}
    if len(bars) < 200:
        reasons.append("insufficient_history")
        return row
    closes = [b["c"] for b in bars]
    price = closes[-1]
    trade_day = datetime.fromtimestamp(bars[-1]["t"], IST).date()
    if trade_day != last_close_date(now):
        reasons.append("stale_daily_history")
    turnover = median(b["v"]*b["c"] for b in bars[-20:])
    if turnover < cfg["min_turnover"] or price < cfg["min_price"]:
        reasons.append("illiquid")
    r1 = price/closes[-2]-1
    if r1 > .15:
        reasons.append("spike_1d")
    if r1 <= -.05 or micro.get("hour_return",0) <= -.02:
        reasons.append("free_fall")
    reference_day = now.date() if session(now)["status"] == "Open" else last_close_date(now)
    if not reference_day or micro.get("session_date") != reference_day.isoformat():
        reasons.append("current_market_controls_unavailable")
    for key, label in (("surveillance","surveillance"),("circuit_locked","circuit_locked")):
        if micro.get(key) is None:
            reasons.append(key+"_unknown")
        elif micro[key]:
            reasons.append(label)
    for key, fail in (("spread", lambda v:v < 0 or v > cfg["max_spread"]),("depth",lambda v:v < cfg["min_depth"])):
        value = micro.get(key)
        if key == "depth" and value is None and micro.get("book_pending"):
            continue          # spread from the live quote; the book's depth is read when the fleet chooses the stock
        if value is None or not math.isfinite(value):
            reasons.append(key+"_unknown")
        elif fail(value):
            reasons.append("wide_spread" if key == "spread" else "thin_book")
    if micro.get("event_risk"):
        reasons.append("event_risk")
    m50,m200 = ema(closes,50)[-1],ema(closes,200)[-1]
    strength = rsi(closes)[-1]
    trend = price > m50 > m200 and 45 <= strength <= 78 and price/max(b["h"] for b in bars[-252:]) >= .75
    relative = price/closes[-64]-1-nifty_return if nifty_return is not None else None
    tier = "TREND" if trend and relative is not None and relative > 0 else "POTENTIAL"
    if tier == "POTENTIAL" and len(intraday) >= 50:
        c = [b["c"] for b in intraday]
        if ema(c,20)[-1] > ema(c,50)[-1] and 40 <= rsi(c)[-1] <= 72 and .001 <= atr(intraday)[-1]/c[-1] <= .025:
            tier = "SHORT_TERM"
    row.update(tier=tier, price=price, momentum=closes[-22]/closes[-64]-1, week=price/closes[-6]-1,
               log_turnover=math.log(max(1,turnover)), atr_pct=atr(bars)[-1]/price,
               relative=relative, delivery_pct=micro.get("delivery_pct"), sector_strength=micro.get("sector_strength"))
    return row


def rank(rows, regime):
    risk_off = None
    if all(regime.get(k) is not None for k in ("nifty","sma50","vix","breadth")):
        risk_off = (regime["nifty"] < regime["sma50"] and regime["vix"] > CONFIG["scanner"]["vix"]) or regime["breadth"] < CONFIG["scanner"]["breadth"]
    pool = [r for r in rows if r.get("momentum") is not None and not r["reasons"]]
    for row in pool:
        row["score"] = 0.
    for key,weight in (("momentum",.45),("week",.25),("log_turnover",.20),("atr_pct",-.10)):
        values = [r[key] for r in pool]
        if len(values) < 2 or not (sd := pstdev(values)):
            continue
        center = mean(values)
        for r in pool:
            r["score"] += weight*(r[key]-center)/sd
    for row in pool:
        if risk_off is None:
            row["reasons"].append("regime_unavailable")
        elif risk_off and row["tier"] != "TREND":
            row["reasons"].append("risk_off")
    rows.sort(key=lambda r:(bool(r["reasons"]), -(r.get("score") or 0), r["symbol"]))
    return {"risk_off":risk_off,"picks":[r for r in rows if not r["reasons"]][:5],"rows":rows}
