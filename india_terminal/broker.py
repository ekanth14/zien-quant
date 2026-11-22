"""FYERS read-only gateway. Only the worker loads the broker environment."""
import base64
from datetime import datetime, timedelta
import json
import math
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from .env_loader import load_dotenv
from .fyers_history import FyersHistoryProvider
from .candle_archive import CandleArchive
from .market import IST, ROOT, RUNTIME


class Fyers:
    def __init__(self):
        load_dotenv(ROOT / ".env")
        self.provider = FyersHistoryProvider()
        self.archive = CandleArchive(str(RUNTIME/"candles.db"))

    def call(self, path, query=None):
        app,token = self.provider._credentials()
        url = "https://api-t1.fyers.in/"+path
        if query:
            url += "?"+urlencode(query)
        req = Request(url,headers={"Authorization":app+":"+token,"Accept":"application/json"})
        try:
            with urlopen(req,timeout=8) as reply:
                value = json.loads(reply.read(4_000_000))
        except Exception:
            raise ValueError("FYERS connection or authorization failed") from None
        if value.get("s") != "ok":
            raise ValueError("FYERS rejected the read-only request")
        return value

    def status(self):
        self.call("api/v3/profile")
        _,token = self.provider._credentials()
        expiry = None
        try:
            part = token.split(".")[1]
            expiry = int(json.loads(base64.urlsafe_b64decode(part+"="*(-len(part)%4)))["exp"])
        except (IndexError,ValueError,KeyError,TypeError):
            pass
        return {"valid":True,"expires":expiry}

    def halted(self):
        rows = self.call("data/marketStatus").get("marketStatus",[])
        normal = [r for r in rows if r.get("exchange")==10 and r.get("segment")==10 and str(r.get("market_type","")).upper()=="NORMAL"]
        return any(str(r.get("status","")).upper()!="OPEN" for r in normal) if normal else None

    def quotes(self, tickers):
        values = self.call("data/quotes",{"symbols":",".join(tickers)})
        out = {}
        for r in values.get("d",[]):
            if r.get("s") != "ok" or r.get("n") not in tickers:
                continue
            v = r["v"]
            if not all(isinstance(v.get(k),(int,float)) and math.isfinite(v[k]) and v[k]>0 for k in ("lp","tt")):
                continue
            out[r["n"]] = {"price":v["lp"],"stamp":v["tt"],"change":v.get("chp"),"volume":v.get("volume")}
        return out

    def depth(self,symbol):
        payload = self.call("data/depth",{"symbol":symbol,"ohlcv_flag":1})["d"][symbol]
        bids = [(float(r["price"]),int(r["volume"])) for r in payload.get("bids",[]) if r.get("price",0)>0]
        asks = [(float(r["price"]),int(r["volume"])) for r in payload.get("ask",payload.get("asks",[])) if r.get("price",0)>0]
        if not bids or not asks or bids[0][0]>=asks[0][0]:
            raise ValueError("One-sided or crossed FYERS order book")
        bid,ask = bids[0][0],asks[0][0]
        mid = (bid+ask)/2
        bv = sum(p*q for p,q in bids if p>=mid*.998)
        av = sum(p*q for p,q in asks if p<=mid*1.002)
        return {"lower":float(payload["lower_ckt"]),"upper":float(payload["upper_ckt"]),
                "bid":bid,"ask":ask,"spread":(ask-bid)/mid,"depth":min(bv,av),
                "imbalance":(bv-av)/(bv+av) if bv+av else None}

    def history(self,symbol,tf,days):
        today = datetime.now(IST)
        ticker = symbol if symbol.startswith("NSE:") else f"NSE:{symbol}-EQ"
        rows = self.provider.get_candles(ticker,(today.date()-timedelta(days=days)).isoformat(),
                                         today.date().isoformat(),"D" if tf==1440 else str(tf))["candles"]
        for b in rows:
            dt = datetime.fromtimestamp(b["t"],IST)
            end = dt.replace(hour=15,minute=35) if tf==1440 else dt+timedelta(minutes=tf)
            b["closed"] = end<=today
        self.archive.archive_closed_candles(symbol,tf,rows,source="FYERS")
        return [b for b in rows if b["closed"]]
