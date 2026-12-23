"""Research note for one NSE stock (Desk panel "Research Note"): results, valuation against sector peers, price
context, what usually moves the sector, a strengths / weaknesses list and a score out of 100. Rules only.

Data, all archived locally: quarterly results from fundamentals.db (NSE XBRL filings, consolidated preferred, EPS
restated for later splits / bonuses), daily bars from candles.db, the sector map (sector_map.py), the universe rank
and median turnover (universe.json) and bhavcopy delivery (controls.json). Nothing is fetched on a page view.

Score (each part only when its data exists; the total is scaled to the parts available):
  growth         25  latest quarter's revenue YoY (-10%..+25% -> 0..12.5) and profit YoY (-20%..+40% -> 0..12.5)
  profitability  20  trailing-four-quarter net margin (0%..25% -> 0..20)
  valuation      20  trailing P/E against the median of sector peers with filings (2x..0.5x -> 0..20); without
                     peers, the P/E itself (80..10 -> 0..20); a loss scores 0
  momentum       20  63-session return minus NIFTY 50's (-15..+15 points -> 0..10), distance from the 52-week high
                     (-40%..0 -> 0..5), close above the 200-day average (5)
  stability      15  annualised 63-session volatility (60%..20% -> 0..10), worst drawdown in a year (-50%..-10% -> 0..5)

Ideas from market-lab's research note (MIT, (c) 2026 Market Lab contributors; see docs/MARKET_LAB_PORT.md),
rewritten for ZILLERS' archive (no Wikipedia, news or live macro prices). Research only; not investment advice.
"""
from __future__ import annotations

import math
from datetime import date, datetime
from statistics import median
from typing import Dict, List, Optional, Sequence

from .market import IST

# What usually moves each board sector (plain language, general and not a forecast).
DRIVERS = {
    "IT": "Export services billed in dollars: US and European tech budgets, deal wins and the rupee (a weaker rupee "
          "lifts margins) drive it; wage hikes and visa costs weigh on it.",
    "Pharma": "US generic pricing, FDA inspection outcomes, new launches and domestic branded demand; a weaker rupee helps "
              "exporters, raw-material prices from China matter.",
    "Auto": "Monthly volumes, rural income and the monsoon (two-wheelers, tractors), loan rates, fuel prices and steel / "
            "aluminium costs; EV policy shifts the mix.",
    "FMCG": "Rural and urban consumption, food inflation and input costs (palm oil, crude derivatives, packaging); steady "
            "demand makes it defensive.",
    "Oil & gas": "Crude and gas prices, refining margins, government pricing and subsidy decisions, and the rupee.",
    "Metal": "Global metal prices (China's demand above all), coking coal and power costs, import duties and the "
             "domestic construction cycle.",
    "Cap goods": "Government and private capex: order inflows from infrastructure, defence, power and railways, and "
                 "execution of the order book.",
    "Cement": "Construction and housing demand, government infrastructure spend, fuel (pet coke, coal) and freight costs, "
              "and regional pricing discipline.",
    "Realty": "Home-loan rates, housing demand in the big cities, launches and pre-sales, and land / approval cycles.",
    "Power": "Electricity demand (heat waves, industry), coal supply, tariff orders, renewable capacity additions and "
             "state distribution companies' dues.",
    "Consumer": "Discretionary spending: urban incomes, the festive season, credit availability and input costs.",
    "Telecom": "Tariff increases, subscriber additions and data usage, spectrum costs and debt.",
    "Infra": "Government project awards and payments, execution pace, interest rates and commodity costs.",
    "Logistics": "Trade volumes (exports and imports), freight rates, fuel costs and e-commerce growth.",
    "Chem": "Global chemical prices and Chinese supply, export demand, crude-linked raw materials and capacity cycles.",
    "Textiles": "Export orders from the US and Europe, cotton and yarn prices, the rupee and trade-policy changes.",
    "Media": "Advertising budgets (tracking the economy and festive season), subscription growth and content costs.",
    "NBFC": "Loan growth, borrowing costs (falling rates help), asset quality and collections, and RBI rules.",
    "Bank": "Credit and deposit growth, net interest margins (RBI rate moves), asset quality and treasury gains.",
    "PSU Bank": "Credit growth, margins and bad-loan recoveries, plus government policy and capital decisions.",
    "Defence": "Government defence budgets and order awards, indigenisation policy and export wins.",
    "Insurance": "Premium growth, product mix and margins (VNB), regulation and equity-market returns on float.",
    "Cap mkts": "Market activity: trading volumes, IPOs and mutual-fund flows, plus SEBI rules on fees and derivatives.",
    "New-age": "Growth in users and orders against cash burn, the path to profitability, and funding conditions.",
    "Others": "A mixed group (NSE classifies these outside the board's main sectors): read the company's own results.",
}

PARTS = {"growth": 25, "profitability": 20, "valuation": 20, "momentum": 20, "stability": 15}


def lin(v: Optional[float], a: float, b: float, points: float) -> Optional[float]:
    """Map v from [a, b] onto [0, points] (a may exceed b for 'lower is better'); clipped."""
    if v is None or not math.isfinite(v):
        return None
    x = (v - a) / (b - a)
    return max(0.0, min(1.0, x)) * points


def quarters(rows: List[dict], keep: int = 8) -> List[dict]:
    """Quarter-length filings (80-100 days), oldest first, in Rs crore, with YoY growth where a year-ago quarter exists."""
    q = [r for r in rows if r.get("period_start") and 80 <= (date.fromisoformat(r["period_end"]) - date.fromisoformat(r["period_start"])).days <= 100]
    by_end = {r["period_end"]: r for r in q}
    out = []
    for r in q[-keep:]:
        end = date.fromisoformat(r["period_end"])
        try:
            prior = by_end.get(end.replace(year=end.year - 1).isoformat())
        except ValueError:
            prior = None
        rev = r.get("revenue") or r.get("income")
        prev_rev = (prior.get("revenue") or prior.get("income")) if prior else None
        out.append({"period_end": r["period_end"], "label": end.strftime("%b %y"), "basis": r.get("basis"),
                    "revenue_cr": rev / 1e7 if rev else None, "profit_cr": r["profit"] / 1e7 if r.get("profit") is not None else None,
                    "margin": r["profit"] / rev if rev and r.get("profit") is not None else None, "eps": r.get("eps"),
                    "revenue_yoy": rev / prev_rev - 1 if rev and prev_rev and prev_rev > 0 else None,
                    "profit_yoy": r["profit"] / prior["profit"] - 1 if prior and r.get("profit") is not None and prior.get("profit") and prior["profit"] > 0 else None,
                    "published": r.get("published")})
    return out


def price_context(bars: Sequence[dict], nifty: Sequence[dict]) -> Dict:
    c = [b["c"] for b in bars]
    out: Dict = {"close": c[-1] if c else None, "as_of": bars[-1]["t"] if bars else None}
    if len(c) < 30:
        return out

    def ret(xs, n):
        return xs[-1] / xs[-1 - n] - 1 if len(xs) > n and xs[-1 - n] else None
    nc = [b["c"] for b in nifty]
    out["returns"] = [{"label": lab, "stock": ret(c, n), "nifty": ret(nc, n)} for lab, n in (("1 week", 5), ("1 month", 21), ("3 months", 63), ("6 months", 126), ("1 year", 252))]
    year = bars[-252:]
    hi, lo = max(b["h"] for b in year), min(b["l"] for b in year)
    out.update(high52=hi, low52=lo, from_high=c[-1] / hi - 1, range_pos=(c[-1] - lo) / (hi - lo) if hi > lo else None)
    out["dma50"] = sum(c[-50:]) / 50 if len(c) >= 50 else None
    out["dma200"] = sum(c[-200:]) / 200 if len(c) >= 200 else None
    r = [math.log(c[i] / c[i - 1]) for i in range(max(1, len(c) - 63), len(c)) if c[i - 1] > 0 and c[i] > 0]
    if len(r) > 10:
        m = sum(r) / len(r)
        out["vol63"] = math.sqrt(sum((x - m) ** 2 for x in r) / (len(r) - 1) * 252)
    peak, dd = 0.0, 0.0
    for x in [b["c"] for b in year]:
        peak = max(peak, x)
        dd = min(dd, x / peak - 1)
    out["max_dd"] = dd
    s63, n63 = ret(c, 63), ret(nc, 63)
    out["rel63"] = (s63 - n63) if s63 is not None and n63 is not None else None
    return out


def score(fin: Dict, pe_median: Optional[float], px: Dict) -> Dict:
    parts: Dict[str, Optional[float]] = {}
    g = [lin(fin.get("revenue_yoy"), -0.10, 0.25, 12.5), lin(fin.get("profit_yoy"), -0.20, 0.40, 12.5)]
    parts["growth"] = sum(x for x in g if x is not None) * (25 / (12.5 * sum(x is not None for x in g))) if any(x is not None for x in g) else None
    parts["profitability"] = lin(fin.get("net_margin_ttm"), 0.0, 0.25, 20)
    if fin.get("eps_ttm") is not None and fin["eps_ttm"] <= 0:
        parts["valuation"] = 0.0
    elif fin.get("pe"):
        parts["valuation"] = lin(fin["pe"] / pe_median, 2.0, 0.5, 20) if pe_median else lin(fin["pe"], 80, 10, 20)
    else:
        parts["valuation"] = None
    if px.get("returns"):
        m = [lin((px["rel63"] or 0) * 100, -15, 15, 10) if px.get("rel63") is not None else None,
             lin(px.get("from_high", 0) * 100, -40, 0, 5),
             (5.0 if px["close"] > px["dma200"] else 0.0) if px.get("dma200") else None]
        avail = [(x, w) for x, w in zip(m, (10, 5, 5)) if x is not None]
        parts["momentum"] = sum(x for x, _ in avail) * 20 / sum(w for _, w in avail) if avail else None
        s = [(lin(px.get("vol63"), 0.60, 0.20, 10), 10), (lin(px.get("max_dd"), -0.50, -0.10, 5), 5)]
        avail = [(x, w) for x, w in s if x is not None]
        parts["stability"] = sum(x for x, _ in avail) * 15 / sum(w for _, w in avail) if avail else None
    else:
        parts["momentum"] = parts["stability"] = None
    got = sum(v for v in parts.values() if v is not None)
    room = sum(PARTS[k] for k, v in parts.items() if v is not None)
    return {"parts": [{"key": k, "points": parts.get(k), "of": w} for k, w in PARTS.items()],
            "total": round(100 * got / room) if room else None, "covered": room}


def bullets(fin: Dict, pe_median: Optional[float], px: Dict, qs: List[dict], sector_rel: Optional[float]) -> Dict[str, List[str]]:
    good, bad = [], []

    def pct(x):
        return f"{x * 100:+.0f}%"
    if fin.get("revenue_yoy") is not None:
        if fin["revenue_yoy"] >= 0.10:
            good.append(f"Revenue {pct(fin['revenue_yoy'])} year on year in the latest quarter.")
        elif fin["revenue_yoy"] < 0:
            bad.append(f"Revenue {pct(fin['revenue_yoy'])} year on year in the latest quarter.")
    if fin.get("profit_yoy") is not None:
        if fin["profit_yoy"] >= 0.15:
            good.append(f"Profit {pct(fin['profit_yoy'])} year on year.")
        elif fin["profit_yoy"] < 0:
            bad.append(f"Profit {pct(fin['profit_yoy'])} year on year.")
    if fin.get("net_margin_ttm") is not None:
        if fin["net_margin_ttm"] >= 0.15:
            good.append(f"High net margin: {fin['net_margin_ttm'] * 100:.1f}% over four quarters.")
        elif fin["net_margin_ttm"] < 0.05:
            bad.append(f"Thin net margin: {fin['net_margin_ttm'] * 100:.1f}% over four quarters.")
    if fin.get("eps_ttm") is not None and fin["eps_ttm"] <= 0:
        bad.append("Loss-making over the last four quarters.")
    if fin.get("pe") and pe_median:
        r = fin["pe"] / pe_median
        if r <= 0.8:
            good.append(f"P/E {fin['pe']:.1f} is below the sector peers' median {pe_median:.1f}.")
        elif r >= 1.5:
            bad.append(f"P/E {fin['pe']:.1f} is well above the sector peers' median {pe_median:.1f}.")
    margins = [q["margin"] for q in qs[-4:] if q.get("margin") is not None]
    if len(margins) >= 3 and all(b > a for a, b in zip(margins, margins[1:])):
        good.append("Net margin has risen for three quarters in a row.")
    elif len(margins) >= 3 and all(b < a for a, b in zip(margins, margins[1:])):
        bad.append("Net margin has fallen for three quarters in a row.")
    if px.get("rel63") is not None:
        if px["rel63"] >= 0.10:
            good.append(f"Leading NIFTY 50 by {px['rel63'] * 100:.0f} points over 3 months.")
        elif px["rel63"] <= -0.10:
            bad.append(f"Lagging NIFTY 50 by {-px['rel63'] * 100:.0f} points over 3 months.")
    if sector_rel is not None and abs(sector_rel) >= 0.05:
        (good if sector_rel > 0 else bad).append(
            f"{'Ahead of' if sector_rel > 0 else 'Behind'} its sector by {abs(sector_rel) * 100:.0f} points over 3 months.")
    if px.get("from_high") is not None:
        if px["from_high"] >= -0.05:
            good.append("Trading within 5% of its 52-week high.")
        elif px["from_high"] <= -0.35:
            bad.append(f"{-px['from_high'] * 100:.0f}% below its 52-week high.")
    if px.get("dma200"):
        (good if px["close"] > px["dma200"] else bad).append(f"Close {'above' if px['close'] > px['dma200'] else 'below'} the 200-day average.")
    if px.get("vol63") is not None and px["vol63"] >= 0.50:
        bad.append(f"Volatile: {px['vol63'] * 100:.0f}% annualised over 3 months.")
    return {"strengths": good, "weaknesses": bad}


def build(symbol: str, bars: List[dict], nifty: List[dict], sector: Optional[str], filings: List[dict],
          peer_pe: Dict[str, float], peers: List[dict], events: Sequence[dict] = (), extra: Optional[Dict] = None,
          sector_m3: Optional[float] = None) -> Dict:
    from .fundamentals import metrics
    px = price_context(bars, nifty) if bars else {}
    fin = metrics(filings, px.get("close"), events) if filings else {}
    qs = quarters(filings)
    notes = [] if filings else ["No quarterly filings are archived for this stock yet (fundamentals.db covers the stocks "
                                "the results collector has fetched), so growth, margin and valuation are left out."]
    if filings and fin.get("revenue_yoy") is None and qs and qs[-1]["revenue_yoy"] is not None:
        fin = {**fin, "revenue_yoy": qs[-1]["revenue_yoy"]}          # banks file total income, not revenue
    if filings and qs and all(q["profit_cr"] is None for q in qs):
        notes.append("The archived filings carry income but no profit or EPS (bank-format results are not parsed "
                     "yet), so only income growth is scored; margin and valuation are left out.")
    vals = [v for k, v in peer_pe.items() if k != symbol and v and v > 0]
    pe_median = median(vals) if len(vals) >= 3 else None
    stock_m3 = next((r["stock"] for r in px.get("returns", []) if r["label"] == "3 months"), None)
    sector_rel = stock_m3 - sector_m3 if stock_m3 is not None and sector_m3 is not None else None
    return {"symbol": symbol, "sector": sector, "drivers": DRIVERS.get(sector or "Others", DRIVERS["Others"]),
            "price": px, "financials": fin, "quarters": qs, "filings": len(filings),
            "last_filing": datetime.fromtimestamp(filings[-1]["published"], IST).date().isoformat() if filings and filings[-1].get("published") else None,
            "valuation": {"pe": fin.get("pe"), "sector_median_pe": pe_median, "peers_with_pe": len(vals)},
            "peers": peers, "sector_m3": sector_m3, "vs_sector_m3": sector_rel,
            "score": score(fin, pe_median, px), **bullets(fin, pe_median, px, qs, sector_rel), **(extra or {}),
            "notes": notes}


def note(symbol: str) -> Dict:
    """Gather from the archive and build the note."""
    from . import fundamentals, sector_map, service
    snap = sector_map.snapshot()
    st = snap["stocks"].get(symbol)
    sector = st["sector"] if st else None
    if not sector:
        from .moneyflow import sector_map as smap
        sector = smap().get(symbol)
    got = sector_map.load([symbol, sector_map.NIFTY], limit=400)
    bars = got.get(symbol, [])
    if not bars:
        raise ValueError(f"No archived daily bars for {symbol}")
    nifty = got.get(sector_map.NIFTY, [])
    actions = service.read("corporate_actions.json", {})
    members = snap["groups"].get(sector, []) if sector else []
    peer_pe, peers = {}, []
    with fundamentals.connect() as db:
        filings = fundamentals.history(symbol, db)
        for p in members:
            rows = fundamentals.history(p, db) if p != symbol else filings
            if rows:
                price = snap["stocks"][p]["close"]
                m = fundamentals.metrics(rows, price, actions.get(p, {}).get("events", []))
                if m.get("pe"):
                    peer_pe[p] = m["pe"]
    for p in sorted(members, key=lambda s: snap["stocks"][s].get("rank") or 1e9)[:10]:
        if p == symbol:
            continue
        m = snap["stocks"][p]
        peers.append({"symbol": p, "price": m["close"], "m3": m["m3"], "w1": m["w1"], "pe": peer_pe.get(p), "rank": m["rank"]})
    ctrl = service.read("controls.json", {}).get("symbols", {}).get(symbol, {})
    uni = next((u for u in service.read("universe.json", {}).get("symbols", []) if u["symbol"] == symbol), {})
    extra = {"rank": uni.get("rank"), "median_turnover": uni.get("median_turnover"), "delivery_pct": ctrl.get("delivery_pct")}
    sector_m3 = sector_map.sector_move(snap, sector, "m3") if sector in snap["groups"] else None
    return build(symbol, bars, nifty, sector, filings, peer_pe, peers[:8], actions.get(symbol, {}).get("events", []), extra, sector_m3)
