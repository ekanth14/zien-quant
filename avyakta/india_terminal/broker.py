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
from .env_loader import load_dotenv
from .fyers_history import FyersHistoryAuthError, FyersHistoryProvider
from .candle_archive import CandleArchive
from .fyers_limits import FyersDataQuotaError, acquire_data_api_slot, note_rate_limited
from .market import IST, ROOT, RUNTIME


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
        reloaded = retried = False
        for attempt in range(5):
            app,token = self.provider._credentials()
            req = Request(url,headers={"Authorization":app+":"+token,"Accept":"application/json","User-Agent":"ZienQuant/1.0"})
            if path.startswith("data/"):
                acquire_data_api_slot(RUNTIME,endpoint=path)
            else:
                Fyers.PACE.wait()
            try:
                with urlopen(req,timeout=8) as reply:
                    value = json.loads(reply.read(4_000_000))
                break
            except HTTPError as exc:
                if exc.code==429 and path.startswith("data/") and attempt==0:
                    try:
                        note_rate_limited(RUNTIME)       # Standard-plan Data API minute window: every process waits it out
                    except Exception:
                        time.sleep(61)
                    continue
                if exc.code==429 and attempt<3 and not path.startswith("data/"):
                    time.sleep(5*2**attempt)
                    continue
                if exc.code in (401,403) and not reloaded:
                    reloaded = True                       # expired token: pick up a renewed one from .env, once
                    if Fyers.reload_token():
                        continue
                # The status code and path are safe to show; the request headers (credentials) never are.
                raise ValueError(f"FYERS HTTP {exc.code} on {path}") from None
            except Exception as exc:
                # No HTTP answer: a network drop or an 8-second timeout. One more try a second later (a blip on 1 Dec
                # 2026 at 12:25 and 13:26 failed a whole 30-request market sweep); then it is reported.
                if not retried:
                    retried = True
                    time.sleep(1)
                    continue
                kind = "timed out" if isinstance(exc,TimeoutError) or "timed out" in str(exc) else "unreachable"
                raise ValueError(f"FYERS did not answer twice ({kind}: network) on {path}") from None
        if path.startswith("data/") and str(value.get("code", "")) == "-360":
            raise FyersDataQuotaError("FYERS reports that the daily data API allowance is exhausted.")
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
        # FYERS `tt` is the provider's day/time marker, not a last-trade timestamp. A quote response is
        # a fresh snapshot at the time this API call completes; keep both clocks so freshness gates
        # use the observation time while diagnostics can retain the provider field.
        received_at = time.time()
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
            row = {"price":nums["lp"],"stamp":received_at,"provider_stamp":nums["tt"],"received_at":received_at,
                   "change":v.get("chp"),"volume":v.get("volume")}
            # The best bid and ask come with every quote: the spread is read from them, so an order-book request is
            # only needed for the depth (controls.check_books, fleet.risk). Kept only when two-sided and not crossed.
            try:
                bid,ask = float(v.get("bid")),float(v.get("ask"))
                if math.isfinite(bid) and math.isfinite(ask) and 0<bid<ask:
                    row.update(bid=bid,ask=ask)
            except (TypeError,ValueError):
                pass
            out[r["n"]] = row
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
        # bids / asks (price, visible quantity) and the time the reply arrived feed the paper execution model
        # (execution.py): exits and entries fill only against the visible quantity of the executable side.
        # ltt is the exchange's last-trade time (epoch seconds): kept beside the reply's receipt time, never in place
        # of it (an order book can be current while the last trade is minutes old).
        try:
            ltt = float(payload.get("ltt"))
            ltt = ltt if math.isfinite(ltt) and ltt>1e9 else None
        except (TypeError,ValueError):
            ltt = None
        return {"lower":float(payload["lower_ckt"]),"upper":float(payload["upper_ckt"]),
                "bid":bid,"ask":ask,"spread":(ask-bid)/mid,"depth":min(bv,av),
                "imbalance":(bv-av)/(bv+av) if bv+av else None,
                "bids":bids,"asks":asks,"received_at":time.time(),"exchange_trade_at":ltt,"provider":"FYERS"}

    def history(self,symbol,tf,days,fresh=False):
        """Closed bars. fresh=True skips the provider's 10-minute cache (the fleet, right after a bar closes)."""
        today = datetime.now(IST)
        ticker = symbol if symbol.startswith("NSE:") else f"NSE:{symbol}-EQ"
        args = (ticker,(today.date()-timedelta(days=days)).isoformat(),today.date().isoformat(),"D" if tf==1440 else str(tf))
        max_age = 0 if fresh else None
        try:
            rows = self.provider.get_candles(*args,max_age=max_age)["candles"]
        except FyersHistoryAuthError:
            if not Fyers.reload_token():                 # expired token: retry once with a renewed one from .env
                raise
            rows = self.provider.get_candles(*args,max_age=max_age)["candles"]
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
