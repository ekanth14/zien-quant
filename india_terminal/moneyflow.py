"""Money flow: where rupees are moving across NSE sectors and stocks (page /quant).

Snapshots (the chart-feed worker, low priority in the shared FYERS budget): every 5 minutes in the session, one quote
call per 50 stocks for the TOP_N most traded universe stocks plus Nifty 50, India VIX and Nifty Bank. Each row keeps
price, day open / high / low, previous close, average traded price and cumulative volume.

Formulas
  day money flow (Chaikin money-flow multiplier):  MF = traded value x CLV,  CLV = ((P - L) - (H - P)) / (H - L)
  interval flow (tick rule):                        dVolume x price x sign(dPrice) between two snapshots
  relative volume ("speed"):                        volume so far / (20-day average volume x share of session elapsed)
  surge ("glow"):                                   the latest interval flow above 2x the stock's mean |interval flow|
  pivots:                                           P = (H + L + C) / 3, S1 = 2P - H, R1 = 2P - L (previous session)
With no snapshots yet (before the first sweep, or a closed market) the last session's daily bars stand in: same
CLV formula, the day's traded value from the archive. A statistical reading of price and volume, not exchange
order-flow data; research only.
"""
from __future__ import annotations

import csv
import json
import math
import time
from datetime import datetime, timedelta
from functools import lru_cache
from io import StringIO
from pathlib import Path
from typing import Dict, List, Optional

from . import data, service
from .market import IST, session

TOP_N = 200
EVERY = 300
INDICES = {"NSE:NIFTY50-INDEX": "NIFTY", "NSE:INDIAVIX-INDEX": "INDIAVIX", "NSE:NIFTYBANK-INDEX": "BANKNIFTY"}
SNAPS = service.STATE / "moneyflow"
SESSION_SECONDS = 6 * 3600 + 15 * 60

# ------------------------------------------------------------------------------------------------------- sectors
# NSE "Industry" (index constituent files) -> the board's sector names.
INDUSTRY = {
    "Information Technology": "IT", "Healthcare": "Pharma", "Automobile and Auto Components": "Auto",
    "Fast Moving Consumer Goods": "FMCG", "Oil Gas & Consumable Fuels": "Oil & gas", "Metals & Mining": "Metal",
    "Capital Goods": "Cap goods", "Construction Materials": "Cement", "Realty": "Realty", "Power": "Power",
    "Consumer Durables": "Consumer", "Consumer Services": "Consumer", "Telecommunication": "Telecom",
    "Construction": "Infra", "Services": "Logistics", "Chemicals": "Chem", "Textiles": "Textiles",
    "Media Entertainment & Publication": "Media", "Diversified": "Others", "Forest Materials": "Others",
    "Financial Services": "NBFC",
}
# The older stock master's coarse names, for stocks no NSE index file lists.
MASTER = {"Technology": "IT", "Financials": "NBFC", "Healthcare": "Pharma", "Energy & Utilities": "Power",
          "Infrastructure": "Infra", "Chemicals": "Chem", "FMCG": "FMCG", "Automobile": "Auto",
          "Metals & Mining": "Metal", "Capital Goods": "Cap goods", "Retail & Consumer": "Consumer",
          "Telecom": "Telecom", "Manufacturing": "Others", "General": "Others"}
# The board's sectors in the stock master's coarser names, which the paper fleet's two-per-sector limit counts: a bank,
# an insurer and a broker are all "Financials" there. "Others" is no sector, so it has no entry.
RISK_SECTOR = {"IT": "Technology", "Pharma": "Healthcare", "Auto": "Automobile", "FMCG": "FMCG",
               "Oil & gas": "Energy & Utilities", "Power": "Energy & Utilities", "Metal": "Metals & Mining",
               "Cap goods": "Capital Goods", "Defence": "Capital Goods", "Cement": "Infrastructure",
               "Infra": "Infrastructure", "Realty": "Realty", "Consumer": "Retail & Consumer",
               "New-age": "Retail & Consumer", "Telecom": "Telecom", "Logistics": "Logistics", "Chem": "Chemicals",
               "Textiles": "Textiles", "Media": "Media", "NBFC": "Financials", "Bank": "Financials",
               "PSU Bank": "Financials", "Insurance": "Financials", "Cap mkts": "Financials"}
# Financial and thematic splits NSE's Industry column lumps together (well-known listed names).
INSURANCE = {"LICI", "SBILIFE", "HDFCLIFE", "ICICIPRULI", "ICICIGI", "GICRE", "NIACL", "STARHEALTH", "MFSL", "GODIGIT",
             "NIVABUPA"}
CAP_MKTS = {"BSE", "MCX", "CDSL", "CAMS", "KFINTECH", "ANGELONE", "MOTILALOFS", "NUVAMA", "360ONE", "IIFL", "NAM-INDIA",
            "HDFCAMC", "UTIAMC", "ABSLAMC", "CRISIL", "ICRA", "CARERATING", "IEX", "NSDL"}
NEW_AGE = {"ETERNAL", "SWIGGY", "NYKAA", "PAYTM", "POLICYBZR", "DELHIVERY", "NAUKRI", "CARTRADE", "IXIGO", "LENSKART",
           "GROWW", "MEESHO", "PINELABS", "FIRSTCRY", "OLAELEC", "IDEAFORGE", "ZAGGLE", "EASEMYTRIP", "HONASA",
           "MAPMYINDIA", "URBANCO"}
DEFENCE = {"HAL", "BEL", "BDL", "MAZDOCK", "COCHINSHIP", "GRSE", "BEML", "DATAPATTNS", "MIDHANI", "SOLARINDS",
           "ASTRAMICRO", "PARAS", "ZENTEC", "MTARTECH"}
LISTS = {"industry": ["content/indices/ind_nifty500list.csv", "content/indices/ind_niftytotalmarket_list.csv"],
         "Bank": ["content/indices/ind_niftybanklist.csv"], "PSU Bank": ["content/indices/ind_niftypsubanklist.csv"],
         "Defence": ["content/indices/ind_niftyindiadefence_list.csv"]}


def parse_index_csv(text: str) -> Dict[str, str]:
    """{symbol: NSE industry} from an NSE index constituent file (Company Name, Industry, Symbol, Series, ISIN)."""
    out = {}
    for row in csv.DictReader(StringIO(text)):
        row = {(k or "").strip().upper(): (v or "").strip() for k, v in row.items()}
        if row.get("SYMBOL") and row.get("SERIES", "EQ") in ("EQ", "BE", "BZ", ""):
            out[row["SYMBOL"]] = row.get("INDUSTRY", "")
    return out


def classify(symbol: str, industry: Optional[str], lists: Dict[str, set], master: Optional[str] = None) -> str:
    """Board sector: thematic lists first (PSU Bank, Bank, Defence), then known financial splits, then industry."""
    if symbol in lists.get("PSU Bank", ()):
        return "PSU Bank"
    if symbol in lists.get("Bank", ()):
        return "Bank"
    if symbol in DEFENCE or symbol in lists.get("Defence", ()):
        return "Defence"
    if symbol in INSURANCE:
        return "Insurance"
    if symbol in CAP_MKTS:
        return "Cap mkts"
    if symbol in NEW_AGE:
        return "New-age"
    if industry:
        return INDUSTRY.get(industry, "Others")
    return MASTER.get(master or "", "Others")


def refresh_sectors(fetch=None, now=None) -> Dict:
    """Rebuild sectors.json from NSE index files (a missing file is skipped); refreshed weekly by the worker."""
    from .exchange import BASE, download
    fetch = fetch or download
    industry, lists, sources = {}, {}, []
    for key, paths in LISTS.items():
        for path in paths:
            try:
                parsed = parse_index_csv(fetch(BASE + path))
            except (OSError, ValueError):
                continue
            sources.append(path)
            if key == "industry":
                for sym, ind in parsed.items():
                    industry.setdefault(sym, ind)
            else:
                lists.setdefault(key, set()).update(parsed)
    if not industry:
        raise ValueError("NSE index constituent files unavailable")
    master = {r["symbol"]: r.get("sector") for r in data.instruments()}
    universe = [u["symbol"] for u in service.read("universe.json", {}).get("symbols", [])]
    symbols = sorted(set(universe) | set(industry))
    mapping = {s: classify(s, industry.get(s), lists, master.get(s)) for s in symbols}
    doc = {"built": (now or time.time()), "sources": sources, "sectors": mapping}
    service.write("sectors.json", doc)
    sector_map.cache_clear()
    return {"stocks": len(mapping), "sources": len(sources)}


@lru_cache(maxsize=1)
def sector_map() -> Dict[str, str]:
    doc = service.read("sectors.json", {})
    mapping = dict(doc.get("sectors", {}))
    if mapping:
        return mapping
    master = {r["symbol"]: r.get("sector") for r in data.instruments()}
    return {s: classify(s, None, {}, m) for s, m in master.items()}


def risk_sector(symbol: str, own: Optional[str]) -> Optional[str]:
    """The sector the paper fleet's limit counts: the stock master's own, else NSE's lists; None when neither knows."""
    return own if own not in (None, "", "General") else RISK_SECTOR.get(sector_map().get(symbol, ""))


# ----------------------------------------------------------------------------------------------------- snapshots
def top_symbols(n: int = TOP_N) -> List[str]:
    return [u["symbol"] for u in service.read("universe.json", {}).get("symbols", [])[:n]]


def _num(v) -> Optional[float]:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return None
    return x if math.isfinite(x) else None


def quote_rows(broker, tickers: List[str]) -> Dict[str, list]:
    """{ticker: [price, open, high, low, prev_close, atp, cum_volume]}. FYERS quotes carry the day's OHLC and ATP;
    other providers give price, change and volume only (open/high/low stay None)."""
    out = {}
    if hasattr(broker, "ohlc_rows"):                       # Dhan: the full quote carries OHLC and average price
        return broker.ohlc_rows(tickers)
    if getattr(broker, "name", "") == "FYERS" and hasattr(broker, "call"):
        reply = broker.call("data/quotes", {"symbols": ",".join(tickers)})
        for r in reply.get("d", []):
            v = r.get("v") or {}
            if r.get("s") != "ok" or r.get("n") not in tickers or not _num(v.get("lp")):
                continue
            out[r["n"]] = [_num(v.get("lp")), _num(v.get("open_price")), _num(v.get("high_price")), _num(v.get("low_price")),
                           _num(v.get("prev_close_price")), _num(v.get("atp")), _num(v.get("volume"))]
        return out
    for t, q in broker.quotes(tickers).items():
        p, ch = _num(q.get("price")), _num(q.get("change"))
        prev = p / (1 + ch / 100) if p and ch is not None and ch > -100 else None
        out[t] = [p, None, None, None, prev, None, _num(q.get("volume"))]
    return out


def rows_and_books(broker, tickers: List[str]):
    """(quote_rows, {ticker: order book} as far as the same answer holds them)."""
    if hasattr(broker, "rows_and_books"):
        return broker.rows_and_books(tickers)
    return quote_rows(broker, tickers), {}


def day_file(day) -> Path:
    return SNAPS / f"{day.isoformat()}.json"


def load(day) -> List[dict]:
    try:
        return json.loads(day_file(day).read_text(encoding="utf-8")).get("snaps", [])
    except (OSError, ValueError):
        return []


def snapshot(broker, now: Optional[datetime] = None, every: int = EVERY) -> Optional[int]:
    """Take one snapshot if the session is open and the last one is `every` seconds old. Returns rows stored.
    Stamped when the quotes have arrived (the shared FYERS budget can spread a sweep over minutes), unless the
    caller fixes the time (tests)."""
    fixed = now is not None
    now = now or datetime.now(IST)
    if session(now)["status"] != "Open":
        return None
    snaps = load(now.date())
    if snaps and now.timestamp() - snaps[-1]["t"] < every:
        return None
    tickers = [f"NSE:{s}-EQ" for s in top_symbols()] + list(INDICES)
    rows = {}
    batch = 50 if getattr(broker, "name", "") == "FYERS" else int(getattr(broker, "quote_batch", 50) or 50)
    for i in range(0, len(tickers), batch):
        rows.update(quote_rows(broker, tickers[i:i + batch]))
    if not rows:
        return 0
    named = {INDICES.get(t, t[4:-3] if t.endswith("-EQ") else t): v for t, v in rows.items()}
    snaps.append({"t": now.timestamp() if fixed else time.time(), "rows": named})
    SNAPS.mkdir(parents=True, exist_ok=True)
    tmp = day_file(now.date()).with_suffix(".tmp")
    tmp.write_text(json.dumps({"snaps": snaps}, separators=(",", ":")), encoding="utf-8")
    tmp.replace(day_file(now.date()))
    return len(named)


_LAST: Dict[str, object] = {}
DAILY_EVERY = 900                     # seconds between two looks for missing daily bars


def maintain(broker, now: Optional[datetime] = None) -> None:
    """Worker hook (chart feed): weekly sector refresh, then a snapshot when one is due."""
    now = now or datetime.now(IST)
    key = now.date().isoformat()
    after_close = now.hour * 60 + now.minute >= 945
    if _LAST.get("history") != key or (after_close and _LAST.get("stocks") != key):
        _LAST["history"] = key
        if after_close:
            _LAST["stocks"] = key
        try:
            from .blueprint import ensure_history
            ensure_history(broker, stocks=after_close)
        except Exception as exc:
            print("history:", type(exc).__name__, str(exc)[:120], flush=True)
    # Daily bars for the whole universe from NSE bhavcopies (published in the evening; no broker calls), so the scanner's
    # history never goes stale, whenever ZILLERS was started. Without missing bars this is one local query.
    if now.timestamp() - _LAST.get("bhav", 0) >= DAILY_EVERY:
        _LAST["bhav"] = now.timestamp()
        try:
            from . import bhav_history
            bhav_history.catch_up(top_symbols(2000), now)
        except Exception as exc:
            print("bhavcopy history:", type(exc).__name__, str(exc)[:120], flush=True)
    if _LAST.get("sectors") != key:
        _LAST["sectors"] = key
        if time.time() - service.read("sectors.json", {}).get("built", 0) > 7 * 86400:
            try:
                refresh_sectors()
            except (OSError, ValueError) as exc:
                print("sector map:", type(exc).__name__, str(exc)[:120], flush=True)
    if now.timestamp() - _LAST.get(key, 0) < EVERY or session(now)["status"] != "Open":
        return
    stored = snapshot(broker)
    if stored is not None:
        _LAST[key] = time.time()
    elif key not in _LAST:
        snaps = load(now.date())
        _LAST[key] = snaps[-1]["t"] if snaps else 0


# -------------------------------------------------------------------------------------------------- computation
def clv(price, high, low) -> Optional[float]:
    """Close location value in [-1, 1]: +1 at the day's high, -1 at the low."""
    if None in (price, high, low) or high <= low:
        return None
    return ((price - low) - (high - price)) / (high - low)


def label(change: Optional[float], loc: Optional[float]) -> str:
    """Where price sits in the day's range, in plain words."""
    if change is None or loc is None:
        return "No range yet"
    if change >= 0:
        return "Buyers in control" if loc >= 0.3 else "Fading from highs" if loc <= -0.3 else "Holding gains"
    return "Sellers in control" if loc <= -0.3 else "Bouncing off lows" if loc >= 0.3 else "Holding losses"


def pivots(prev_bar: Optional[dict]) -> Optional[dict]:
    if not prev_bar:
        return None
    p = (prev_bar["h"] + prev_bar["l"] + prev_bar["c"]) / 3
    return {"pivot": p, "s1": 2 * p - prev_bar["h"], "r1": 2 * p - prev_bar["l"], "s2": p - (prev_bar["h"] - prev_bar["l"]),
            "r2": p + (prev_bar["h"] - prev_bar["l"])}


@lru_cache(maxsize=4096)
def _daily(symbol: str, day_key: str) -> tuple:
    bars = data.candles(symbol, "1d")[-25:]
    return tuple(bars)


def _session_share(t: float) -> float:
    d = datetime.fromtimestamp(t, IST)
    start = d.replace(hour=9, minute=15, second=0, microsecond=0)
    return min(1.0, max(1 / 75, (d - start).total_seconds() / SESSION_SECONDS))


def board(now: Optional[datetime] = None, top: int = TOP_N) -> Dict:
    """Everything the money-flow page draws: sectors (inflow / outflow / net, intraday lines), stocks (flow, CLV,
    relative volume, surge, pivots, sparkline), totals and the indices."""
    now = now or datetime.now(IST)
    sectors = sector_map()
    day_key = now.date().isoformat()
    snaps, source_day = load(now.date()), now.date()
    if not snaps:                                          # before today's first sweep: the latest stored session
        for back in range(1, 8):
            d = now.date() - timedelta(days=back)
            snaps = load(d)
            if snaps:
                source_day = d
                break
    stocks, mode = {}, "intraday"
    universe = top_symbols(top)
    if snaps:
        last = snaps[-1]
        for sym in universe:
            row = last["rows"].get(sym)
            if not row or not row[0]:
                continue
            p, o, h, l, pc, atp, vol = row
            series = [(s["t"], s["rows"][sym]) for s in snaps if sym in s["rows"] and s["rows"][sym][0]]
            flows = []
            for (t0, a), (t1, b) in zip(series, series[1:]):
                dv = (b[6] or 0) - (a[6] or 0)
                if dv > 0 and a[0] and b[0]:
                    flows.append((t1, dv * b[0] * (1 if b[0] > a[0] else -1 if b[0] < a[0] else 0)))
            stocks[sym] = _stock(sym, p, o, h, l, pc, atp, vol, last["t"], [(t, r[0]) for t, r in series], flows,
                                 sectors, day_key)
    else:
        mode = "last session"
        for sym in universe:
            bars = _daily(sym, day_key)
            if len(bars) < 2:
                continue
            b, prev = bars[-1], bars[-2]
            source_day = max(source_day, datetime.fromtimestamp(b["t"], IST).date()) if stocks else datetime.fromtimestamp(b["t"], IST).date()
            stocks[sym] = _stock(sym, b["c"], b["o"], b["h"], b["l"], prev["c"], (b["h"] + b["l"] + b["c"]) / 3, b["v"],
                                 b["t"], [], [], sectors, day_key, full_day=True)
    agg: Dict[str, dict] = {}
    for s in stocks.values():
        g = agg.setdefault(s["sector"], {"sector": s["sector"], "inflow": 0.0, "outflow": 0.0, "turnover": 0.0,
                                          "wchange": 0.0, "stocks": 0, "relvol": [], "surge": False})
        g["inflow" if s["flow"] >= 0 else "outflow"] += s["flow"]
        g["turnover"] += s["turnover"]
        g["wchange"] += (s["change"] or 0) * s["turnover"]
        g["stocks"] += 1
        if s["relvol"] is not None:
            g["relvol"].append(s["relvol"])
        g["surge"] = g["surge"] or s["surge"]
    lines = _sector_lines(snaps, stocks) if snaps else {}
    rows = []
    for g in agg.values():
        rows.append({"sector": g["sector"], "inflow": g["inflow"], "outflow": g["outflow"], "net": g["inflow"] + g["outflow"],
                     "turnover": g["turnover"], "change": g["wchange"] / g["turnover"] if g["turnover"] else None,
                     "stocks": g["stocks"], "relvol": sum(g["relvol"]) / len(g["relvol"]) if g["relvol"] else None,
                     "surge": g["surge"], "line": lines.get(g["sector"], [])})
    rows.sort(key=lambda r: -r["net"])
    ranked = sorted(stocks.values(), key=lambda s: -s["flow"])
    indices = {}
    if not snaps:                                         # last session from the daily archive
        for ticker, key in INDICES.items():
            b = data.candles(ticker, "1d")[-2:]
            if len(b) == 2:
                indices[key] = {"price": b[1]["c"], "change": b[1]["c"] / b[0]["c"] - 1, "open": b[1]["o"],
                                "high": b[1]["h"], "low": b[1]["l"], "prev_close": b[0]["c"], "line": [],
                                "day": datetime.fromtimestamp(b[1]["t"], IST).date().isoformat()}
    if snaps:
        for key in INDICES.values():
            r = snaps[-1]["rows"].get(key)
            if r and r[0]:
                indices[key] = {"price": r[0], "change": (r[0] / r[4] - 1) if r[4] else None, "open": r[1], "high": r[2],
                                "low": r[3], "prev_close": r[4], "line": [(s["t"], s["rows"][key][0]) for s in snaps
                                                                          if key in s["rows"] and s["rows"][key][0]]}
    inflow = sum(r["inflow"] for r in rows)
    outflow = sum(r["outflow"] for r in rows)
    return {"mode": mode, "day": source_day.isoformat(), "as_of": snaps[-1]["t"] if snaps else
            max((s["t"] for s in stocks.values()), default=None), "snapshots": len(snaps), "every": EVERY,
            "sectors": rows, "stocks": ranked, "inflow": inflow, "outflow": outflow, "net": inflow + outflow,
            "top_in": [s["symbol"] for s in ranked if s["flow"] > 0][:10],
            "top_out": [s["symbol"] for s in reversed(ranked) if s["flow"] < 0][:10], "indices": indices,
            "sector_source": "NSE index files" if service.read("sectors.json", {}).get("sectors") else "stock master"}


def _stock(sym, p, o, h, l, pc, atp, vol, t, line, flows, sectors, day_key, full_day=False) -> dict:
    bars = _daily(sym, day_key)
    prior = [b for b in bars if datetime.fromtimestamp(b["t"], IST).date().isoformat() < day_key]
    if full_day:
        prior = list(bars[:-1])
    avg_vol = sum(b["v"] for b in prior[-20:]) / len(prior[-20:]) if prior[-20:] else None
    traded = (vol or 0) * (atp or p or 0)
    loc = clv(p, h, l)
    change = (p / pc - 1) if p and pc else None
    share = 1.0 if full_day else _session_share(t)
    relvol = vol / (avg_vol * share) if vol and avg_vol else None
    mean_abs = sum(abs(f) for _, f in flows) / len(flows) if flows else 0
    surge = bool(flows) and abs(flows[-1][1]) > 2 * mean_abs and abs(flows[-1][1]) > 0
    flow = traded * loc if loc is not None else traded * (1 if (change or 0) > 0 else -1 if (change or 0) < 0 else 0) * 0.5
    return {"symbol": sym, "sector": sectors.get(sym, "Others"), "price": p, "change": change, "open": o, "high": h, "low": l,
            "prev_close": pc, "vwap": atp, "volume": vol, "turnover": traded, "clv": loc, "flow": flow, "relvol": relvol,
            "surge": surge, "label": label(change, loc), "pivots": pivots(prior[-1] if prior else None),
            "line": [[round(a), b] for a, b in line], "interval_flow": flows[-1][1] if flows else None, "t": t}


def _sector_lines(snaps: List[dict], stocks: Dict[str, dict]) -> Dict[str, list]:
    """Per snapshot: each sector's turnover-weighted % change from the previous close."""
    out: Dict[str, list] = {}
    for s in snaps:
        acc: Dict[str, list] = {}
        for sym, info in stocks.items():
            r = s["rows"].get(sym)
            if not r or not r[0] or not r[4]:
                continue
            w = info["turnover"] or 1
            a = acc.setdefault(info["sector"], [0.0, 0.0])
            a[0] += (r[0] / r[4] - 1) * w
            a[1] += w
        for sec, (num, den) in acc.items():
            out.setdefault(sec, []).append([round(s["t"]), num / den if den else None])
    return out
