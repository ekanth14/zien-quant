"""Point-in-time quarterly results for NSE stocks, after Qanat's stage contract (github.com/fidetolabs/qanat, MIT).

Qanat's rule 4, "every row carries both dates", is the whole point: each quarterly result is stored with the period it
covers AND the moment NSE broadcast it. Every read is "as of" a time and sees only results already public then, so a
screen or a backtest run "as of March 2024" never uses numbers nobody had in March 2024.

  * Sources: NSE's legacy financial-results feed (quarters up to Dec 2024) and the Integrated Filing - Financials feed
    (2025 onward, SEBI's new format). Values are parsed from each filing's own XBRL; the filing URL is kept per row,
    so any number can be traced to the document it came out of.
  * Only ORIGINAL filings are stored, never later revisions: a revision is new information on a later date, and
    replacing the original would leak it backwards. (Qanat: a landed stage is never rewritten.)
  * Consolidated figures are preferred per quarter; standalone is the fallback.
Metrics (as of a time, with that time's price): TTM EPS, P/E, revenue and profit growth year on year, TTM net margin.
Research only; not investment advice.
"""
import http.cookiejar
import json
import re
import sqlite3
import time
import urllib.request
from contextlib import closing
from datetime import date, datetime, timedelta
from typing import Dict, Iterable, List, Optional

from .market import IST, RUNTIME

DB = RUNTIME / "fundamentals.db"
HOME = "https://www.nseindia.com/"
LEGACY = "https://www.nseindia.com/api/corporates-financial-results?index=equities&period=Quarterly&symbol={sym}"
INTEGRATED = "https://www.nseindia.com/api/integrated-filing-results?index=equities&symbol={sym}&type=Integrated%20Filing-%20Financials"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json,text/html,application/xml",
           "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-financial-results"}
FIELDS = {"revenue": ("RevenueFromOperations",), "income": ("Income",), "profit": ("ProfitLossForPeriod",),
          "eps": ("BasicEarningsLossPerShareFromContinuingOperations", "BasicEarningsLossPerShareFromContinuingAndDiscontinuedOperations"),
          "face": ("FaceValueOfEquityShareCapital",), "paid_up": ("PaidUpValueOfEquityShareCapital",)}
METRICS = ("eps_ttm", "pe", "revenue_yoy", "profit_yoy", "net_margin_ttm")


def connect(path=None):
    db = sqlite3.connect(path or DB, timeout=30)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS results(symbol TEXT, period_end TEXT, period_start TEXT, published REAL,
                  basis TEXT, revenue REAL, income REAL, profit REAL, eps REAL, face REAL, paid_up REAL, source TEXT,
                  PRIMARY KEY(symbol, period_end, basis))""")
    return db


# ---------------------------------------------------------------------------------------------- parsing
def parse_xbrl(text: str) -> Dict[str, Optional[float]]:
    """The quarter's values from one results XBRL: the context ending on the period end with the latest start
    (the 3-month column, not the year-to-date one)."""
    starts = dict(re.findall(r':DateOfStartOfReportingPeriod\b[^>]*contextRef="([^"]+)"[^>]*>([^<]+)<', text))
    ends = dict(re.findall(r':DateOfEndOfReportingPeriod\b[^>]*contextRef="([^"]+)"[^>]*>([^<]+)<', text))
    ctxs = [c for c in ends if c in starts]
    if not ctxs:
        raise ValueError("no reporting period in the filing")
    end = max(ends[c] for c in ctxs)
    ctx = max((c for c in ctxs if ends[c] == end), key=lambda c: starts[c])
    out: Dict[str, Optional[float]] = {"period_start": starts[ctx], "period_end": end}
    for key, tags in FIELDS.items():
        out[key] = None
        for tag in tags:
            m = re.search(r':%s\b[^>]*contextRef="%s"[^>]*>([^<]+)<' % (tag, re.escape(ctx)), text)
            if m:
                try:
                    out[key] = float(m.group(1).replace(",", ""))
                    break
                except ValueError:
                    pass
    return out


def _when(text: str) -> Optional[float]:
    for fmt in ("%d-%b-%Y %H:%M:%S", "%d-%b-%Y %H:%M", "%d-%b-%Y"):
        try:
            return datetime.strptime(text.strip().title(), fmt).replace(tzinfo=IST).timestamp()
        except (ValueError, AttributeError):
            continue
    return None


def filings(legacy: list, integrated: list, since: date) -> List[dict]:
    """Original quarterly filings with an XBRL file, from both feeds: [{period_end, basis, published, xbrl}]."""
    out = []
    for r in legacy or []:
        try:
            end = datetime.strptime(r["toDate"], "%d-%b-%Y").date()
        except (KeyError, ValueError):
            continue
        if str(r.get("xbrl", "")).endswith(".xml") and end >= since and r.get("period") == "Quarterly":
            out.append({"period_end": end.isoformat(), "basis": "Consolidated" if r.get("consolidated") == "Consolidated" else "Standalone",
                        "published": _when(r.get("broadCastDate") or r.get("filingDate") or ""), "xbrl": r["xbrl"]})
    for r in integrated or []:
        try:
            end = datetime.strptime(r["qe_Date"].title(), "%d-%b-%Y").date()
        except (KeyError, ValueError, AttributeError):
            continue
        if str(r.get("xbrl", "")).endswith(".xml") and end >= since and r.get("type_Sub") in (None, "Original"):
            out.append({"period_end": end.isoformat(), "basis": "Consolidated" if r.get("consolidated") == "Consolidated" else "Standalone",
                        "published": _when(r.get("broadcast_Date") or r.get("creation_Date") or ""), "xbrl": r["xbrl"]})
    first: Dict[tuple, dict] = {}
    for f in out:                                         # the earliest broadcast per quarter and basis is the original
        if f["published"] is None:
            continue
        k = (f["period_end"], f["basis"])
        if k not in first or f["published"] < first[k]["published"]:
            first[k] = f
    keep = {}
    for f in sorted(first.values(), key=lambda f: f["basis"]):    # Consolidated sorts before Standalone
        keep.setdefault(f["period_end"], f)                       # one filing per quarter: consolidated if filed
    return [keep[k] for k in sorted(keep)]


class NSE:
    def __init__(self):
        self.opener, self.at = None, 0.0

    def get(self, url: str) -> bytes:
        if self.opener is None or time.time() - self.at > 240:
            jar = http.cookiejar.CookieJar()
            self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
            self.opener.open(urllib.request.Request(HOME, headers=HEADERS), timeout=20).read(4000)
            self.at = time.time()
        return self.opener.open(urllib.request.Request(url, headers=HEADERS), timeout=40).read(8_000_000)


def update(symbol: str, since: date = date(2022, 1, 1), get=None, db=None, pause: float = 0.6) -> int:
    """Store any original quarterly filing of `symbol` not stored yet. Returns how many rows were added."""
    get = get or NSE().get
    legacy = json.loads(get(LEGACY.format(sym=urllib.request.quote(symbol))))
    integ = json.loads(get(INTEGRATED.format(sym=urllib.request.quote(symbol))))
    integ = integ.get("data", []) if isinstance(integ, dict) else integ
    own = db is None
    db = db or connect()
    added = 0
    try:
        have = {(r[0], r[1]) for r in db.execute("SELECT period_end, basis FROM results WHERE symbol=?", (symbol,))}
        for f in filings(legacy if isinstance(legacy, list) else [], integ, since):
            if (f["period_end"], f["basis"]) in have:
                continue
            try:
                v = parse_xbrl(get(f["xbrl"]).decode("utf-8", "replace"))
            except Exception:
                continue
            if v["period_end"] != f["period_end"]:
                continue                                  # the file disagrees with its listing: skip, never guess
            with db:
                db.execute("INSERT OR IGNORE INTO results VALUES(?,?,?,?,?,?,?,?,?,?,?,?)",
                           (symbol, f["period_end"], v["period_start"], f["published"], f["basis"], v["revenue"], v["income"],
                            v["profit"], v["eps"], v["face"], v["paid_up"], f["xbrl"]))
            added += 1
            time.sleep(pause)
    finally:
        if own:
            db.close()
    return added


# ---------------------------------------------------------------------------------------------- as-of reads
def history(symbol: str, db=None) -> List[dict]:
    """Every stored quarter of a stock (consolidated preferred), oldest first, each with its publication time."""
    own = db is None
    db = db or connect()
    try:
        rows = [dict(r) for r in db.execute("SELECT * FROM results WHERE symbol=? ORDER BY period_end, basis='Standalone'", (symbol,))]
    finally:
        if own:
            db.close()
    best: Dict[str, dict] = {}
    for r in rows:                                        # consolidated sorts first per quarter
        best.setdefault(r["period_end"], r)
    return [best[k] for k in sorted(best)]


def as_of(rows: Iterable[dict], when: float) -> List[dict]:
    """Only what was public at `when` (epoch seconds)."""
    return [r for r in rows if r["published"] is not None and r["published"] <= when]


def _shift_year(iso: str) -> str:
    d = date.fromisoformat(iso)
    return d.replace(year=d.year - 1).isoformat()


def restate(rows: List[dict], events: Iterable[dict]) -> List[dict]:
    """EPS on today's share count: divide each filing's EPS by the splits/bonuses that went ex AFTER it was
    published (its EPS used the old share count). Prices from broker history are already on today's count, so
    P/E compares like with like. Revenue and profit are unaffected."""
    ev = [e for e in events or () if e.get("kind") in ("split", "bonus") and e.get("ratio")]
    if not ev:
        return list(rows)
    out = []
    for r in rows:
        day = datetime.fromtimestamp(r["published"], IST).date().isoformat() if r.get("published") else r["period_end"]
        f = 1.0
        for e in ev:
            if e["date"] > day:
                f *= e["ratio"]
        out.append({**r, "eps": r["eps"] / f if r.get("eps") is not None else None})
    return out


def metrics(rows: List[dict], price: Optional[float], events: Iterable[dict] = ()) -> Dict[str, Optional[float]]:
    """TTM EPS, P/E at `price`, YoY revenue/profit growth and TTM net margin from as-of rows. `events` (verified
    splits/bonuses) restate EPS onto today's share count so P/E matches split-adjusted prices."""
    out = dict.fromkeys(METRICS)
    if not rows:
        return out
    rows = restate(rows, events)
    by_end = {r["period_end"]: r for r in rows}
    last = rows[-1]
    ends = sorted(by_end)[-4:]
    consecutive = len(ends) == 4 and (date.fromisoformat(ends[-1]) - date.fromisoformat(ends[0])).days <= 290
    if consecutive and all(by_end[e]["eps"] is not None for e in ends):
        out["eps_ttm"] = sum(by_end[e]["eps"] for e in ends)
        if price and out["eps_ttm"] > 0:
            out["pe"] = price / out["eps_ttm"]
    if consecutive and all(by_end[e]["profit"] is not None and (by_end[e]["revenue"] or by_end[e]["income"]) for e in ends):
        rev = sum(by_end[e]["revenue"] or by_end[e]["income"] for e in ends)
        out["net_margin_ttm"] = sum(by_end[e]["profit"] for e in ends) / rev if rev else None
    prior = by_end.get(_shift_year(last["period_end"]))
    if prior:
        for key, field in (("revenue_yoy", "revenue"), ("profit_yoy", "profit")):
            a, b = last.get(field), prior.get(field)
            if a is not None and b and b > 0:
                out[key] = a / b - 1
    return {k: (round(v, 6) if isinstance(v, float) else v) for k, v in out.items()}


OPS = {"<": lambda a, b: a < b, "<=": lambda a, b: a <= b, ">": lambda a, b: a > b, ">=": lambda a, b: a >= b}


def parse_clauses(text: str) -> List[tuple]:
    """'pe<30, profit_yoy>0.2' -> [('pe','<',30.0), ('profit_yoy','>',0.2)] (Qanat's screen clauses, inline)."""
    out = []
    for part in [p.strip() for p in str(text or "").split(",") if p.strip()]:
        m = re.fullmatch(r"([a-z_]+)\s*(<=|>=|<|>)\s*(-?\d+(?:\.\d+)?)", part)
        if not m or m.group(1) not in METRICS:
            raise ValueError(f"'{part}': use metric<op>number with a metric from {', '.join(METRICS)}")
        out.append((m.group(1), m.group(2), float(m.group(3))))
    if len(out) > 6:
        raise ValueError("At most 6 clauses")
    return out


def screen(symbols: List[str], when: float, clauses: List[tuple], price_of, events_of=lambda sym: ()) -> Dict:
    """Stocks whose as-of metrics pass every clause. `price_of(symbol, when)` gives the last close at or before when.
    Every row reports the quarter used and when it was published, so each number can be checked."""
    db = connect()
    rows, checked = [], 0
    try:
        for sym in symbols:
            hist = as_of(history(sym, db), when)
            if not hist:
                continue
            checked += 1
            m = metrics(hist, price_of(sym, when), events_of(sym))
            if all(m.get(k) is not None and OPS[op](m[k], v) for k, op, v in clauses):
                last = hist[-1]
                rows.append({"symbol": sym, **m, "period_end": last["period_end"], "published": last["published"],
                             "basis": last["basis"], "source": last["source"]})
    finally:
        db.close()
    return {"as_of": when, "clauses": [f"{k}{op}{v:g}" for k, op, v in clauses], "checked": checked, "rows": rows}


def run(symbols: List[str], since: date = date(2022, 1, 1)) -> Dict:
    """Nightly/one-off: update every symbol (incremental)."""
    nse, db = NSE(), connect()
    out = {"symbols": len(symbols), "added": 0, "failed": []}
    try:
        for sym in symbols:
            try:
                out["added"] += update(sym, since, nse.get, db)
            except Exception as exc:
                out["failed"].append(f"{sym}: {type(exc).__name__}")
            time.sleep(0.8)
    finally:
        db.close()
    return out


if __name__ == "__main__":
    import argparse
    from . import service
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--since", type=date.fromisoformat, default=date(2022, 1, 1))
    a = ap.parse_args()
    print(run([s["symbol"] for s in service.read("universe.json", {}).get("symbols", [])[:a.top]], a.since))
