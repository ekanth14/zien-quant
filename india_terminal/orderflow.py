"""Order Flow River: buyer- vs seller-initiated volume as flowing streams (page /flow).

NSE does not publish who initiated each trade, so volume is split per bar by Bulk Volume Classification (Easley,
Lopez de Prado & O'Hara, "Flow Toxicity and Liquidity in a High-Frequency World", RFS 2012):
    buy share = Phi(dP / sigma(dP))   over a rolling window of past price changes (past bars only)
    buy = v * share,  sell = v * (1 - share),  delta = buy - sell
VPIN = sum |buy - sell| / sum v over the last 50 bars (order-flow toxicity). The market river adds up net flow in
rupees (delta x close) across the most liquid stocks, grouped by sector or by stock, per bar. A classification,
not a record of real aggressor flags; research only.
"""
from statistics import NormalDist, pstdev
from typing import Dict, List

from . import data, service

PHI = NormalDist().cdf


def classify(bars: List[dict], window: int = 50, vpin_window: int = 50) -> List[dict]:
    """Per bar: buy, sell, delta, cumulative delta and VPIN, from that bar and earlier ones only."""
    out, changes, cum = [], [], 0.0
    imb, vol = [], []
    for i, b in enumerate(bars):
        if i == 0:
            out.append({"t": b["t"], "c": b["c"], "v": b["v"], "buy": b["v"] / 2, "sell": b["v"] / 2, "delta": 0.0,
                        "cum": 0.0, "vpin": None})
            continue
        dp = b["c"] - bars[i - 1]["c"]
        sigma = pstdev(changes[-window:]) if len(changes) >= 10 else 0.0
        changes.append(dp)
        share = PHI(dp / sigma) if sigma > 0 else (1.0 if dp > 0 else 0.0 if dp < 0 else .5)
        buy, sell = b["v"] * share, b["v"] * (1 - share)
        cum += buy - sell
        imb.append(abs(buy - sell))
        vol.append(b["v"])
        tot = sum(vol[-vpin_window:])
        vpin = sum(imb[-vpin_window:]) / tot if len(vol) >= vpin_window and tot else None
        out.append({"t": b["t"], "c": b["c"], "v": b["v"], "buy": buy, "sell": sell, "delta": buy - sell, "cum": cum, "vpin": vpin})
    return out


def stock_river(symbol: str, interval: str = "15m", limit: int = 300) -> Dict:
    bars = service.records(symbol, interval)[-max(60, min(int(limit), 2000)) - 60:]
    if len(bars) < 30:
        raise ValueError("Not enough bars for this stock and interval")
    rows = classify(bars)[-max(60, min(int(limit), 2000)):]
    buy, sell = sum(r["buy"] for r in rows), sum(r["sell"] for r in rows)
    last = next((r["vpin"] for r in reversed(rows) if r["vpin"] is not None), None)
    vp = sorted(r["vpin"] for r in rows if r["vpin"] is not None)
    pct = sum(v <= last for v in vp) / len(vp) if vp and last is not None else None
    return {"symbol": symbol, "interval": interval, "bars": rows, "source": bars[-1].get("source"),
            "summary": {"buy": buy, "sell": sell, "buy_share": buy / (buy + sell) if buy + sell else None,
                        "net_value": sum(r["delta"] * r["c"] for r in rows), "vpin": last, "vpin_pct": pct,
                        "cum_delta": rows[-1]["cum"]}}


def market_river(interval: str = "1d", bars_back: int = 30, by: str = "sector", top: int = 60) -> Dict:
    """Net flow (Rs, delta x close) per group per bar across the `top` most liquid universe stocks."""
    syms = [s["symbol"] for s in service.read("universe.json", {}).get("symbols", [])[:max(5, min(int(top), 150))]]
    sectors = {r["symbol"]: (r.get("sector") or "Other") for r in data.instruments()}
    per_t: Dict[int, Dict[str, float]] = {}
    used = []
    path = data.RUNTIME / "candles.db"
    if not path.exists():
        raise ValueError("No candle archive yet")
    with data.readonly(path) as db:
        for s in syms:
            bars = service.records(s, interval, limit=bars_back + 70, db=db)
            if len(bars) < 30:
                continue
            used.append(s)
            for r in classify(bars)[-bars_back:]:
                g = sectors.get(s, "Other") if by == "sector" else s
                per_t.setdefault(r["t"], {}).setdefault(g, 0.0)
                per_t[r["t"]][g] += r["delta"] * r["c"]
    times = sorted(per_t)[-bars_back:]
    totals: Dict[str, float] = {}
    for t in times:
        for g, v in per_t[t].items():
            totals[g] = totals.get(g, 0.0) + abs(v)
    groups = sorted(totals, key=totals.get, reverse=True)
    if by != "sector" and len(groups) > 12:                    # 12 biggest streams + the rest, readable
        keep, rest = groups[:12], set(groups[12:])
        for t in times:
            per_t[t]["Others"] = sum(v for g, v in per_t[t].items() if g in rest)
        groups = keep + ["Others"]
    return {"interval": interval, "by": by, "stocks": len(used), "times": times, "groups": groups,
            "series": {g: [round(per_t[t].get(g, 0.0), 2) for t in times] for g in groups},
            "net": [round(sum(per_t[t].values()), 2) for t in times]}
