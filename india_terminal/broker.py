"""FYERS read-only gateway. Only the worker loads the broker environment."""
import base64
from datetime import datetime, timedelta
import json
import math
import os
import time
from urllib.parse import urlencode
from urllib.error import HTTPError
from urllib.request import Request, urlopen
from . import fyers_budget
from .env_loader import load_dotenv
from .fyers_history import FyersHistoryAuthError, FyersHistoryProvider
from .candle_archive import CandleArchive
from .market import IST, ROOT, RUNTIME, session


class Fyers:
    # One shared pace for every FYERS REST call in this process: its quote endpoint rate-limits (HTTP 429)
    # at a sustained ~1 call per second, and the fleet's exchange-control sweep makes ~60 calls.
    PACE = None

    def __init__(self):
        if Fyers.PACE is None:
            from .providers.base import Limiter
            Fyers.PACE = Limiter(1/1.1)
        load_dotenv(ROOT / ".env")
        self.provider = FyersHistoryProvider()
        self.archive = CandleArchive(str(RUNTIME/"candles.db"))

    @staticmethod
    def reload_token():
        """Re-read FYERS_APP_ID / FYERS_ACCESS_TOKEN from .env (the daily token is renewed by
        scripts/connect_fyers.py while the fleet keeps running). True when the token changed."""
        before = os.environ.get("FYERS_ACCESS_TOKEN","")
        try:
            for line in (ROOT/".env").read_text(encoding="utf-8").splitlines():
                key,sep,value = line.partition("=")
                if sep and key.strip() in ("FYERS_APP_ID","FYERS_ACCESS_TOKEN") and value.strip():
                    os.environ[key.strip()] = value.strip().strip('"').strip("'")
        except OSError:
            return False
        return os.environ.get("FYERS_ACCESS_TOKEN","")!=before

    @staticmethod
    def token_expiry():
        """Expiry (epoch seconds) of the FYERS access token in .env, read from its JWT payload; None if absent."""
        Fyers.reload_token()
        token = os.environ.get("FYERS_ACCESS_TOKEN","")
        try:
            part = token.split(".")[1]
            return int(json.loads(base64.urlsafe_b64decode(part+"="*(-len(part)%4)))["exp"])
        except (IndexError,ValueError,KeyError,TypeError):
            return None

    def call(self, path, query=None):
        url = "https://api-t1.fyers.in/"+path
        if query:
            url += "?"+urlencode(query)
        # Data APIs (quotes, depth, market status) share one budget with every other ZILLERS process: FYERS
        # Standard allows 50 a minute and 5,000 a day, and blocks the account for the day after repeated breaches.
        data = path.startswith("data/")
        reloaded = limited = False
        for attempt in range(5):
            app,token = self.provider._credentials()
            req = Request(url,headers={"Authorization":app+":"+token,"Accept":"application/json","User-Agent":"ZienQuant/1.0"})
            Fyers.PACE.wait()
            if data:
                fyers_budget.acquire()
            try:
                with urlopen(req,timeout=8) as reply:
                    value = json.loads(reply.read(4_000_000))
                break
            except HTTPError as exc:
                if exc.code==429 and data:
                    # Every process pauses past FYERS' minute window, then this call tries once more. A second 429
                    # means the daily limit or a block, so stop rather than add another breach.
                    fyers_budget.cooldown()
                    if not limited:
                        limited = True
                        continue
                elif exc.code==429 and attempt<3:        # account APIs: back off 5 s, 10 s, 20 s
                    time.sleep(5*2**attempt)
                    continue
                if exc.code in (401,403) and not reloaded:
                    reloaded = True                       # expired token: pick up a renewed one from .env, once
                    if Fyers.reload_token():
                        continue
                # The status code and path are safe to show; the request headers (credentials) never are.
                raise ValueError(f"FYERS HTTP {exc.code} on {path}") from None
            except Exception:
                # A timeout or dropped connection is usually momentary, and one blip must not fail a ~60-call sweep.
                # Every call here is a read-only GET, so it is safe to repeat: two more tries after 2 s and 4 s.
                if attempt<2:
                    time.sleep(2*(attempt+1))
                    continue
                raise ValueError("FYERS connection or authorization failed") from None
        else:
            raise ValueError("FYERS connection or authorization failed")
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
        received = time.time()
        # FYERS' `tt` is the trading date (00:00 UTC), not the last trade time (seen live on 1 Dec 2026: tt 05:30 IST
        # at 09:21 while the book's ltt was 3 s old). During the session the reply is a real-time snapshot, so a stock
        # that has traded today is stamped with the reply time; closed-market quotes keep the date stamp.
        live = session(datetime.fromtimestamp(received,IST))["status"]=="Open"
        out = {}
        for r in values.get("d",[]):
            if r.get("s") != "ok" or r.get("n") not in tickers:
                continue
            v = r["v"]
            nums = {}
            for k in ("lp","tt"):           # FYERS sends tt (epoch seconds) as a string; accept numeric strings
                try:
                    nums[k] = float(v.get(k))
                except (TypeError,ValueError):
                    break
            if len(nums)<2 or not all(math.isfinite(x) and x>0 for x in nums.values()):
                continue
            stamp = nums["tt"]
            # Indices have no volume; a stock with none today has not traded, so its price is not current.
            if live and stamp%86400==0 and datetime.fromtimestamp(stamp,IST).date()==datetime.fromtimestamp(received,IST).date() \
                    and ((v.get("volume") or 0)>0 or r["n"].endswith("-INDEX")):
                stamp = received
            out[r["n"]] = {"price":nums["lp"],"stamp":stamp,"change":v.get("chp"),"volume":v.get("volume")}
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
                "imbalance":(bv-av)/(bv+av) if bv+av else None,"bids":[list(x) for x in bids],"asks":[list(x) for x in asks]}

    def history(self,symbol,tf,days):
        today = datetime.now(IST)
        ticker = symbol if symbol.startswith("NSE:") else f"NSE:{symbol}-EQ"
        args = (ticker,(today.date()-timedelta(days=days)).isoformat(),today.date().isoformat(),"D" if tf==1440 else str(tf))
        try:
            rows = self.provider.get_candles(*args)["candles"]
        except FyersHistoryAuthError:
            if not Fyers.reload_token():                 # expired token: retry once with a renewed one from .env
                raise
            rows = self.provider.get_candles(*args)["candles"]
        for b in rows:
            dt = datetime.fromtimestamp(b["t"],IST)
            if tf==1440:
                # FYERS stamps daily bars at 00:00 UTC (05:30 IST); the archive keys every source's daily bar at
                # 09:15 IST of its session date, so one day never appears twice.
                dt = dt.replace(hour=9,minute=15,second=0,microsecond=0)
                b["t"] = int(dt.timestamp())
            end = dt.replace(hour=15,minute=35) if tf==1440 else dt+timedelta(minutes=tf)
            b["closed"] = end<=today
        self.archive.archive_closed_candles(symbol,tf,rows,source="FYERS")
        return [b for b in rows if b["closed"]]
