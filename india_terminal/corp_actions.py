"""Verified corporate actions from NSE's own corporate-actions feed (nseindia.com), for the Lab's promotion gate.

The Lab only promotes a strategy when the stock's bars are broker-sourced AND its corporate actions are verified
for the whole bar period (india_terminal/actions.py). This importer fills `corporate_actions.json` from NSE:
  * "Bonus a:b"                                    -> bonus, ratio (a+b)/b   (shares after / shares before)
  * "Face Value Split (Sub-Division) From X To Y"  -> split, ratio X/Y
  * "Consolidation ... From X To Y"                -> split, ratio X/Y (< 1)
  * dividends (interim/final/special)              -> dividend (no price adjustment; flagged on the ex-date)
  * AGM/EGM, buy-backs, interest/redemption notices -> no price effect
Anything else (rights issues, demergers, schemes of arrangement, capital reduction, unknown subjects) cannot be
modelled safely, so that stock is left UNVERIFIED and can never be promoted on a possibly wrong price series.
Run: python -m india_terminal.corp_actions --top 100
"""
import argparse
import http.cookiejar
import json
import re
import time
import urllib.request
from datetime import date, datetime
from typing import Dict, List, Optional, Tuple

from . import service
from .actions import validate
from .market import IST

HOME = "https://www.nseindia.com/"
API = "https://www.nseindia.com/api/corporates-corporateActions?index=equities&symbol={sym}&from_date={a}&to_date={b}"
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)", "Accept": "application/json,text/html",
           "Accept-Language": "en-US,en;q=0.9", "Referer": "https://www.nseindia.com/companies-listing/corporate-filings-actions"}
NO_EFFECT = re.compile(r"\b(annual general meeting|agm|egm|extra ordinary general meeting|buy ?back|interest payment|"
                       r"redemption|distribution|e-?voting|postal ballot)\b", re.I)
BLOCKING = re.compile(r"\b(rights|demerger|de-merger|scheme of arrangement|amalgamation|capital reduction|reduction of capital|"
                      r"spin ?off|warrant)\b", re.I)


def _num(s: str) -> float:
    return float(s.replace(",", ""))


def parse(subject: str) -> Tuple[str, Optional[dict]]:
    """('ok', event) | ('ok', None) for no price effect | ('block', None) when the action cannot be modelled."""
    s = " ".join(str(subject).split())
    low = s.lower()
    m = re.search(r"bonus\s*(\d+(?:\.\d+)?)\s*:\s*(\d+(?:\.\d+)?)", low)
    if m:
        a, b = _num(m.group(1)), _num(m.group(2))
        return ("ok", {"kind": "bonus", "ratio": (a + b) / b}) if a > 0 and b > 0 else ("block", None)
    if "split" in low or "sub-division" in low or "subdivision" in low or "consolidation" in low:
        m = re.search(r"from\s*(?:rs\.?|re\.?|inr)?\s*([\d.,]+)\s*/?-?.*?to\s*(?:rs\.?|re\.?|inr)?\s*([\d.,]+)", low)
        if not m:
            return "block", None
        before, after = _num(m.group(1)), _num(m.group(2))
        return ("ok", {"kind": "split", "ratio": before / after}) if before > 0 and after > 0 else ("block", None)
    if BLOCKING.search(low):
        return "block", None
    if "dividend" in low:
        return "ok", {"kind": "dividend"}
    if NO_EFFECT.search(low):
        return "ok", None
    return "block", None                                     # unknown subject: never guess


class NSE:
    def __init__(self, opener=None):
        self.opener = opener
        self.at = 0.0

    def _open(self):
        jar = http.cookiejar.CookieJar()
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(jar))
        self.opener.open(urllib.request.Request(HOME, headers=HEADERS), timeout=20).read(4000)
        self.at = time.time()

    def actions(self, symbol: str, start: date, end: date) -> Tuple[str, List[dict]]:
        if self.opener is None or time.time() - self.at > 240:
            self._open()                                      # NSE's cookies expire after a few minutes
        url = API.format(sym=urllib.request.quote(symbol), a=start.strftime("%d-%m-%Y"), b=end.strftime("%d-%m-%Y"))
        raw = self.opener.open(urllib.request.Request(url, headers=HEADERS), timeout=20).read(2_000_000)
        rows = json.loads(raw)
        if not isinstance(rows, list):
            raise ValueError("Unexpected NSE corporate-actions response")
        return url, rows


def verify(symbol: str, start: date, end: date, fetch) -> Dict:
    """Build and validate one stock's report, or raise ValueError when it cannot be verified."""
    url, rows = fetch(symbol, start, end)
    events, seen = [], set()
    for r in rows:
        if str(r.get("series", "EQ")).upper() not in ("EQ", "BE", "BZ", ""):
            continue
        try:
            when = datetime.strptime(str(r.get("exDate")), "%d-%b-%Y").date()
        except ValueError:
            continue                                          # no ex-date yet: not effective
        if not start <= when <= end:
            continue
        status, event = parse(r.get("subject", ""))
        if status == "block":
            raise ValueError(f"{symbol}: cannot model '{str(r.get('subject'))[:60]}' on {when}")
        if event and (when, event["kind"]) not in seen:
            seen.add((when, event["kind"]))
            events.append({"date": when.isoformat(), **event})
    return validate(symbol, {"symbol": symbol, "source": url, "verified_from": start.isoformat(),
                             "verified_to": end.isoformat(), "events": events})


def run(symbols: List[str], start: date, end: Optional[date] = None, fetch=None, pause: float = 1.0) -> Dict:
    end = end or datetime.now(IST).date()
    fetch = fetch or NSE().actions
    reports = service.read("corporate_actions.json", {})
    out = {"verified": 0, "blocked": [], "failed": []}
    for sym in symbols:
        try:
            reports[sym] = verify(sym, start, end, fetch)
            out["verified"] += 1
        except ValueError as exc:
            reports.pop(sym, None)                            # never keep a stale "verified" for a blocked stock
            out["blocked"].append(str(exc)[:120])
        except Exception as exc:
            out["failed"].append(f"{sym}: {type(exc).__name__}")
        time.sleep(pause)
    service.write("corporate_actions.json", reports)
    return out


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--top", type=int, default=100)
    ap.add_argument("--since", type=date.fromisoformat, default=date(2023, 1, 1))
    a = ap.parse_args()
    syms = [s["symbol"] for s in service.read("universe.json", {}).get("symbols", [])[:a.top]]
    print(run(syms, a.since))
