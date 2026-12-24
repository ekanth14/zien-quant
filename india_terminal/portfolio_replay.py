"""Monthly, long-only NSE cash portfolio research with explicit fill and settlement accounting."""
import math
from collections import defaultdict
from datetime import date, datetime
from statistics import median, pstdev

from .market import CONFIG, IST, charges_inr
from .research_execution import affordable_buy, liquidity_cap, market_fill, volume_reference

MODELS = {"momentum":"Six-month momentum", "lowvol":"Low volatility with trend filter"}
DEFAULT_SYMBOLS = ("BPCL","OFSS","KOTAKBANK","TATACONSUM","TORNTPHARM")


def rank_candidates(series, indices, sectors, model):
    candidates = []
    for symbol,index in indices.items():
        if index<126:
            continue
        bars = series[symbol]
        window = bars[index-125:index+1]
        close = window[-1]["c"]
        if close<CONFIG["scanner"]["min_price"] or close<=sum(b["c"] for b in window[-100:])/100:
            continue
        if median(b["c"]*b["v"] for b in window[-20:])<CONFIG["scanner"]["min_turnover"]:
            continue
        momentum = bars[index-21]["c"]/bars[index-126]["c"]-1
        if model=="momentum" and momentum<=0:
            continue
        volatility = pstdev(math.log(b["c"]/a["c"]) for a,b in zip(window[-61:-1],window[-60:]))
        score = momentum if model=="momentum" else -volatility
        candidates.append((score,symbol))
    risk = CONFIG["replay"]
    sector_counts = defaultdict(int)
    selected = []
    for _,symbol in sorted(candidates,key=lambda x:(-x[0],x[1])):
        sector = sectors[symbol]
        if sector_counts[sector]>=risk["sector_cap"]:
            continue
        selected.append(symbol)
        sector_counts[sector] += 1
        if len(selected)>=risk["open_cap"]:
            break
    return selected


def run(series, sectors, model, start, end, cash_in, stress=1):
    if model not in MODELS or start>end:
        raise ValueError("Choose a portfolio model and a valid date range")
    if not 10000<=cash_in<=100000000 or stress not in (1,2):
        raise ValueError("Choose capital from ₹10,000 to ₹10 crore and normal or doubled slippage")
    calendar = defaultdict(dict)
    for symbol,bars in series.items():
        for index,bar in enumerate(bars):
            day = datetime.fromtimestamp(bar["t"],IST).date()
            if start<=day<=end:
                calendar[day][symbol] = index
    if len(calendar)<20:
        raise ValueError("Portfolio replay needs at least 20 archived sessions in the selected period")
    first = calendar[min(calendar)]
    if not any(i>=126 for i in first.values()):
        raise ValueError("Choose a later start date to allow 126 bars of indicator warm-up")

    cash,settling = cash_in,0.
    holdings,last_prices = {},{}
    events,curve = [],[]
    rotation_month = None
    target = None
    phase = "SELL"
    benchmark_base = None
    fees = slippage = 0.
    skipped = 0
    for day,indices in sorted(calendar.items()):
        cash += settling
        settling = 0.
        if target is not None:
            side = phase
            order_symbols = holdings.keys() if side=="SELL" else target.keys()
            for symbol in sorted(order_symbols):
                index = indices.get(symbol)
                if index is None:
                    skipped += 1
                    continue
                bars = series[symbol]
                price = bars[index]["o"]
                volume = volume_reference(bars,index)
                held = holdings.get(symbol,0)
                desired = int(target.get(symbol,0)/price)
                if side=="SELL":
                    qty = min(held-desired,liquidity_cap(volume))
                    if qty<=0:
                        skipped += int(held>desired)
                        continue
                    fill = market_fill(price,qty,volume,side,stress)
                    fee = charges_inr("CNC",side,fill,qty)["total"]
                    settling += fill*qty-fee
                    if qty==held:
                        del holdings[symbol]
                    else:
                        holdings[symbol] = held-qty
                else:
                    if desired<=held:
                        continue
                    risk = CONFIG["replay"]
                    if not held and (len(holdings)>=risk["open_cap"] or
                        sum(sectors[s]==sectors[symbol] for s in holdings)>=risk["sector_cap"]):
                        skipped += 1
                        continue
                    budget = min(cash,max(0.,target[symbol]-held*price))
                    qty,fill,fee = affordable_buy(budget,price,volume,"CNC",desired-held,stress)
                    if not qty:
                        skipped += 1
                        continue
                    cash -= fill*qty+fee
                    holdings[symbol] = held+qty
                impact = abs(fill-price)*qty
                fees += fee
                slippage += impact
                events.append(dict(day=day.isoformat(),symbol=symbol,side=side,qty=qty,price=fill,fee=fee,slippage=impact))
            if phase=="SELL":
                phase = "BUY"
            else:
                target,phase = None,"SELL"
        last_prices.update({s:series[s][i]["c"] for s,i in indices.items()})
        nav = cash+settling+sum(qty*last_prices[s] for s,qty in holdings.items())
        if benchmark_base is None and len(indices)==len(series):
            benchmark_base = dict(last_prices)
        gross_benchmark = (sum(last_prices[s]/base for s,base in benchmark_base.items())/
                           len(benchmark_base)-1) if benchmark_base and len(indices)==len(series) else None
        curve.append(dict(day=day.isoformat(),nav=nav,cash=cash,unsettled=settling,benchmark=gross_benchmark,
                          stale_marks=sum(s not in indices for s in holdings)))
        month = (day.year,day.month)
        if month!=rotation_month:
            selected = rank_candidates(series,indices,sectors,model)
            weight = min(CONFIG["risk"]["position_cap"],1/max(1,len(selected)))
            target,phase = dict.fromkeys(selected,nav*weight),"SELL"
            rotation_month = month

    peak = cash_in
    drawdown = 0.
    for point in curve:
        peak = max(peak,point["nav"])
        drawdown = max(drawdown,1-point["nav"]/peak)
    return {"model":model,"name":MODELS[model],"symbols":sorted(series),"initial":cash_in,
            "start":curve[0]["day"],"end":curve[-1]["day"],"net":curve[-1]["nav"]/cash_in-1,
            "benchmark":curve[-1]["benchmark"] if curve[0]["benchmark"]==0 else None,
            "drawdown":drawdown,"fees":fees,"slippage":slippage,"curve":curve,"fills":events[-100:],
            "fill_count":len(events),"unfilled":skipped,"holdings":holdings,"stress":stress,
            "sources":sorted({b["source"] for bars in series.values() for b in bars}),
            "position_cap":CONFIG["risk"]["position_cap"]}


def defaults():
    return {"symbols":DEFAULT_SYMBOLS,"models":MODELS,"capital":CONFIG["risk"]["initial_nav"],
            "start":date(datetime.now(IST).year-3,1,1).isoformat()}
