"""Next-open bracket research using Indian charges and time-ordered validation."""
import math
from dataclasses import dataclass
from datetime import datetime, timedelta
from statistics import mean
import numpy as np
from . import (extra_rules, india_rules, indicator_catalog, popular_rules, research_rules, rules, rustcore,
               research_execution as execution)
from .indicators import atr, ema
from .market import CONFIG, IST, INTERVALS, charges_inr, session
from .validation import cpcv_splits, deflated_sharpe, probability_of_backtest_overfitting

EXTRA = ["vol_tsmom","keltner_squeeze","vwap_revert","aroon","stochrsi","cci_revert","mfi_revert","hma_trend","kama_trend","vortex"]
PROMOTION_VERSION = 2


def features(bars):
    return [dict(open=b["o"],high=b["h"],low=b["l"],close=b["c"],volume=b["v"],open_time=b["t"]) for b in bars]


def intraday_signals(bars, interval, opening_minutes=None, *, confirmed_volume=False):
    step = INTERVALS[interval]
    positions = []
    day = previous_high = None
    highs = {}
    opening_volumes = {}
    for b in bars:
        dt = datetime.fromtimestamp(b["t"], IST)
        if dt.date() != day:
            previous_high = None
            if day is not None and expected and highs.keys() >= expected:
                prior = dt - timedelta(days=1)
                while prior.date() > day and session(prior)["status"] in ("Closed","Holiday") and not session(prior)["open"]:
                    prior -= timedelta(days=1)
                if prior.date() == day:
                    previous_high = max(highs[m] for m in expected)
            day = dt.date()
            hours = session(dt,cas=False)
            def minutes(value):
                hour,minute = map(int,value.split(":"))
                return 60*hour+minute
            start = minutes(hours["open"]) if hours["open"] else 0
            end = minutes(hours["close"]) if hours["close"] else 0
            expected = set(range(start,end,step))
            opening_range = set(range(start,start+(opening_minutes or 0),step))
            highs = {}
            opening_volumes = {}
        minute = dt.hour*60+dt.minute
        trigger = previous_high
        if opening_minutes:
            trigger = max(highs[m] for m in opening_range) if opening_range <= highs.keys() else None
        on_grid = minute in expected and not dt.second and not dt.microsecond
        volume_ok = not confirmed_volume or (opening_range <= opening_volumes.keys() and
                    b["v"]>1.5*mean(opening_volumes[m] for m in opening_range))
        positions.append(int(on_grid and session(dt)["status"]=="Open" and trigger is not None and b["c"]>trigger and volume_ok))
        if on_grid:
            highs[minute] = b["h"]
            if confirmed_volume and minute in opening_range:
                opening_volumes[minute] = b["v"]
    return positions


def missing_rules():
    """The rules that need pandas-ta, when it is not installed."""
    return [] if indicator_catalog.available() else EXTRA[3:]


def own_rules(bars, interval, extra=None):
    """Rules that only exist in Python: strategy-discovery survivors (india_terminal/discovery.py), then `extra`
    candidates under test."""
    found = {}
    if interval=="1d":
        try:
            from .discovery import discovered_strategies
            for key,(name,fn) in discovered_strategies().items():
                found[key] = (name,fn(bars))
        except Exception:
            pass
    return {**found,**(extra or {})}


def _request(bars, interval, context, extra):
    """What the Rust Lab needs besides its settings. Index bars are cut down to the fields it reads."""
    ctx = context or {}
    closes = lambda key: [{"t":b["t"],"c":b["c"]} for b in ctx.get(key) or ()]
    return dict(bars=bars,step=INTERVALS[interval],missing=missing_rules(),
                own_rules=[(key,name,list(pos)) for key,(name,pos) in own_rules(bars,interval,extra).items()],
                context={"nifty":closes("nifty"),"sector":closes("sector"),"delivery":ctx.get("delivery") or {},
                         "results":list(ctx.get("results") or ())})


def signals(bars, interval, context=None, extra=None):
    """{key: (name, 0/1 per bar)} for every rule, and the keys of the rules that are not available."""
    if bars and rustcore.ready():
        found = rustcore.run("signals",lambda: None,**_request(bars,interval,context,extra))
        if found is not None:
            return {key:(name,pos) for key,name,pos in found},missing_rules()
    return python_signals(bars,interval,context,extra)


def python_signals(bars, interval, context=None, extra=None):
    close, high, low = ([b[k] for b in bars] for k in ("c","h","l"))
    positions = {key:(name,fn(bars,close,high,low)) for key,name,_,_,fn in rules.STRATEGIES}
    long_form = features(bars)
    missing = missing_rules()
    for key in EXTRA:
        if key in missing:
            continue
        positions[key] = (key.replace("_"," ").title(),getattr(extra_rules,"s_"+key)(long_form))
    if interval in ("5m","15m"):
        for n in (15,30):
            positions["orb"+str(n)] = (f"Opening range {n}m", intraday_signals(bars,interval,n))
        positions["pdh"] = ("Previous day high",intraday_signals(bars,interval))
        positions["orb30_volume"] = ("Opening range 30m with volume",
                                     intraday_signals(bars,interval,30,confirmed_volume=True))
    elif interval=="1d":
        trend = ema(close,50)
        positions["nse_volume_channel"] = ("NSE 20-session volume breakout",[
            int(i>=50 and close[i]>trend[i] and close[i]>max(high[i-20:i]) and
                bars[i]["v"]>=1.5*mean(b["v"] for b in bars[i-20:i]) and
                mean(b["v"]*b["c"] for b in bars[i-20:i])>=CONFIG["scanner"]["min_turnover"])
            for i in range(len(bars))])
    # India-specific candidates (residual momentum, delivery %, sector strength, turn of month, gaps ...)
    for key,value in india_rules.positions(bars,interval,context).items():
        positions["in_"+key] = value
    # Literature-review candidates (frog-in-the-pan, risk-managed momentum, reversal, pre-holiday, intraday momentum)
    for key,value in research_rules.positions(bars,interval,context).items():
        positions["rs_"+key] = value
    # Popular Indian retail strategies (pivots/CPR/Camarilla, Open=Low, Minervini, Weinstein, Darvas, Elder, Connors ...)
    for key,value in popular_rules.positions(bars,interval,context).items():
        positions["pp_"+key] = value
    positions.update(own_rules(bars,interval,extra))
    return positions,missing


def brackets(price, atr_value, product):
    pct = atr_value/price
    floor = CONFIG["risk"]["stop_floor"]
    if product == "CNC":
        stop = max(floor,1.5*pct)
        return stop,2*stop
    target = min(.015,max(.006,1.5*pct))
    return min(max(floor,1.2*pct),target),target


@dataclass(frozen=True)
class Outcome:
    exit_bar: int
    net: float
    fees: float
    quantity: int
    paid: float
    slippage: float


def opportunities(bars, interval, product, notional, stress=1):
    atr_values = atr(bars)
    out = {}
    dates = [datetime.fromtimestamp(b["t"],IST) for b in bars]
    states = [session(dt) for dt in dates]
    volumes = [execution.volume_reference(bars,i) for i in range(len(bars))]
    for t in range(20,len(bars)-1):
        e = t+1
        at = dates[e]
        state = states[e]
        if product == "MIS" and (not state["mis_entry"] or dates[t].date() != at.date()):
            continue
        if INTERVALS[interval] < 1440 and state["status"] != "Open":
            continue
        reference = bars[e]["o"]
        qty,entry,buy_fee = execution.affordable_buy(notional,reference,volumes[e],product,stress=stress)
        if not qty:
            continue
        stop,target = brackets(bars[t]["c"],atr_values[t],product)
        base = entry*qty
        estimate = buy_fee + charges_inr(product,"SELL",entry*(1+target),qty)["total"]
        if target < 3*estimate/base:
            continue
        stop_px, take_px = entry*(1-stop),entry*(1+target)
        sessions = 0
        last_day = None
        market_pending = False
        for x in range(e,len(bars)):
            b = bars[x]
            dt = dates[x]
            if dt.date() != last_day:
                sessions += 1
                last_day = dt.date()
            if product == "MIS" and dt.date() != at.date():
                break  # incomplete square-off coverage
            if INTERVALS[interval] < 1440 and states[x]["status"] != "Open":
                continue
            if product=="CNC" and interval!="1wk" and dt.date()==at.date():
                continue
            if market_pending or b["o"]<=stop_px or (product=="MIS" and states[x]["square_off"]) or sessions>=5:
                raw,market_pending = b["o"],True
            elif b["o"]>take_px:
                raw = take_px
            elif b["l"]<=stop_px:
                raw,market_pending = stop_px,True
            elif b["h"]>take_px:
                raw = take_px
            elif interval=="1wk":
                raw,market_pending = b["c"],True
            else:
                continue
            if execution.liquidity_cap(volumes[x])<qty:
                if interval=="1wk":
                    break
                continue
            fill = execution.market_fill(raw,qty,volumes[x],"SELL",stress) if market_pending else raw
            fees = buy_fee + charges_inr(product,"SELL",fill,qty)["total"]
            out[t] = Outcome(x,((fill-entry)*qty-fees)/(base+buy_fee),fees,qty,base+buy_fee,
                             qty*(entry-reference+raw-fill))
            break
    return out


def trades(indices, opportunities, end):
    busy = -1
    taken = []
    for i in indices:
        if i < busy or i not in opportunities:
            continue
        outcome = opportunities[i]
        if outcome.exit_bar < end:
            taken.append((i,outcome))
            busy = outcome.exit_bar
    return taken


def run(bars, interval, product, *, verified=False, trials=None, catalog=False, symbol=None, extra=None, dsr_trials=None):
    """Backtest and gate every rule. `trials` limits the timing test to a random sample, which only Python does."""
    if product not in ("CNC","MIS") or interval not in INTERVALS:
        raise ValueError("Unknown cost profile or interval")
    if product == "MIS" and interval not in ("5m","15m"):
        raise ValueError("MIS needs 5m or 15m bars for the square-off")
    if len(bars) < 400:
        raise ValueError(f"Need 400 closed bars. Available: {len(bars)}")
    if trials is not None and trials<1:
        raise ValueError("At least one timing trial is required")
    context = india_rules.context(symbol) if symbol and interval=="1d" else None
    coverage_reason = ("Broker history required for promotion" if bars[-1].get("source")=="NSE historical EQ"
                       else "Unverified corporate-action coverage")
    found = None
    if trials is None and rustcore.ready():
        found = rustcore.run("lab",lambda: None,**_request(bars,interval,context,extra),product=product,
                             unverified=None if verified else coverage_reason,dsr_trials=dsr_trials,
                             fees=CONFIG["fees"],execution=CONFIG["research_execution"],
                             stop_floor=CONFIG["risk"]["stop_floor"],bars_per_year=CONFIG["bars_per_year"][interval])
    found = found or python_run(bars,interval,product,context,None if verified else coverage_reason,trials,extra,dsr_trials)
    summary = indicator_catalog.catalog_summary(indicator_catalog.compute_catalog(features(bars)) if catalog and indicator_catalog.available() else None)
    return {"rows":found["rows"],"pbo":found["pbo"],"splits":found["splits"],"missing":missing_rules(),
            "timing":found["timing"],"promoted":found["promoted"],"catalog":summary,"product":product,
            "interval":interval,"as_of":bars[-1]["t"],"source":bars[-1].get("source","supplied history")}


def python_run(bars, interval, product, context=None, unverified=None, trials=None, extra=None, dsr_trials=None):
    """The reference for rust/src/lab.rs; also the fallback without the Rust core."""
    positions,missing = python_signals(bars,interval,context,extra)
    opp = opportunities(bars,interval,product,100000.)
    stressed = opportunities(bars,interval,product,100000.,stress=2)
    n,start = len(bars),252
    split = start + int(.7*(n-start))
    columns,rows,oos_samples = [],[],[]
    label_end = np.arange(n)
    rng = np.random.default_rng(701)
    for key,(name,pos) in positions.items():
        flips = np.flatnonzero(np.diff(np.asarray(pos,dtype=int),prepend=0)>0)
        ins = trades(flips[(flips>=start)&(flips<split)],opp,split)
        oos_idx = flips[flips>=split]
        oos = trades(oos_idx,opp,n)
        all_trades = ins+oos
        # Mark open positions at each close until the actual bracket exit.
        daily = np.zeros(n)
        exposure = 0
        for i,outcome in all_trades:
            e = i+1
            x = outcome.exit_bar
            prev = 1.
            for j in range(e,x+1):
                nav = 1+outcome.net if j == x else bars[j]["c"]*outcome.quantity/outcome.paid
                daily[j] = nav/prev-1
                prev = nav
            label_end[i] = max(label_end[i],x)
            exposure += x-i
        columns.append(daily[start:])
        values = np.array([t.net for _,t in oos])
        oos_samples.append(values)
        observed = float(np.log1p(values).sum())
        # Circular shifts preserve spacing between proposed entries. Re-execute each
        # shifted proposal including bracket, eligibility, overlap and all charges.
        window = n-split
        perms = range(window) if trials is None or trials>=window else np.r_[0,rng.choice(np.arange(1,window),trials-1,replace=False)]
        p = None
        if len(oos):
            exceeds = 0
            for shift in perms:
                indices = np.sort((oos_idx-split+shift)%window+split)
                timing_return = sum(math.log1p(t.net) for _,t in trades(indices,opp,n))
                exceeds += timing_return>=observed-1e-12
            p = exceeds/len(perms)
        r = daily[start:]
        years = len(r)/CONFIG["bars_per_year"][interval]
        equity = np.cumprod(1+r)
        drawdown = min(0.,float(np.min(equity/np.maximum.accumulate(np.r_[1.,equity])[1:]-1)))
        std = np.std(r)
        downside = np.sqrt(np.mean(np.minimum(r,0)**2))
        rets = [t.net for _,t in all_trades]
        losses = -sum(min(0.,v) for v in rets)
        cagr = math.expm1(math.log(equity[-1])/years)
        rows.append(dict(key=key,name=name,net=equity[-1]-1,cagr=cagr,drawdown=drawdown,
            sharpe=r.mean()/std*math.sqrt(CONFIG["bars_per_year"][interval]) if std else None,
            sortino=r.mean()/downside*math.sqrt(CONFIG["bars_per_year"][interval]) if downside else None,
            calmar=cagr/abs(drawdown) if drawdown else None,exposure=exposure/len(r),
            trades=len(rets),win_rate=sum(1 for v in rets if v>0)/len(rets) if rets else None,
            profit_factor=sum(max(0.,v) for v in rets)/losses if losses else None,
            in_sample=math.prod(1+t.net for _,t in ins)-1,oos=math.expm1(observed),oos_trades=len(values),
            stress_oos=math.prod(1+t.net for _,t in trades(oos_idx,stressed,n))-1,
            expectancy=float(np.mean(values)) if len(values) else None,p=p,charges=sum(t.fees for _,t in all_trades),
            slippage=sum(t.slippage for _,t in all_trades)))
    matrix = np.asarray(columns).T
    splits = cpcv_splits(len(matrix),8,4,label_end[start:]-start,1)
    pbo = probability_of_backtest_overfitting(matrix,splits=splits)["pbo"]
    sample_sharpes = [np.mean(x)/np.std(x,ddof=1) for x in oos_samples if len(x)>3 and np.std(x)>1e-12]
    variance = float(np.var(sample_sharpes,ddof=1)) if len(sample_sharpes)>1 else None
    # The unshifted path is always counted. Strict p < .05/N requires >20*N shifts.
    required = 20*(len(rows)+len(missing))+1
    available = n-split if trials is None else min(n-split,trials)
    for row,sample in zip(rows,oos_samples):
        # Deflated by every candidate tried here, or by every rule discovery has ever tested (if larger).
        dp = deflated_sharpe(sample,max(len(rows)+len(missing),dsr_trials or 0),variance)["p_value"]
        row["dsr_p"] = dp
        row["reasons"] = [reason for condition,reason in (
            (unverified is not None,unverified),(bool(missing),"Candidate library incomplete"),
            (row["oos_trades"]<100,"Fewer than 100 OOS trades"),(dp>=.05,"DSR p ≥ 0.05"),
            (pbo is None or pbo>=.3,"PBO ≥ 0.30"),((row["expectancy"] or 0)<=0,"Nonpositive net expectancy"),
            (row["stress_oos"]<=0,"Nonpositive OOS return at 2× slippage"),
            (available < required,"Insufficient timing shifts"),
            (row["p"] is None or row["p"]>=.05/(len(rows)+len(missing)),"Random timing gate")) if condition]
    return {"rows":sorted(rows,key=lambda r:-r["oos"]),"pbo":pbo,"splits":len(splits),
            "promoted":[r["key"] for r in rows if not r["reasons"]],
            "timing":{"available":available,"required":required,"minimum_p":1/available}}
