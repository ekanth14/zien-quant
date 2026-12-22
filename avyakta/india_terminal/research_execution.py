"""Conservative historical fills for NSE cash equity research."""
from statistics import median

from .market import CONFIG, charges_inr


def volume_reference(bars, index):
    """Only use bars already closed when the fill bar begins."""
    window = CONFIG["research_execution"]["volume_window"]
    if index < window:
        return 0
    return median(bar["v"] for bar in bars[index-window:index])


def liquidity_cap(volume):
    return int(volume*CONFIG["research_execution"]["max_volume_share"])


def market_fill(price, quantity, volume, side, stress=1):
    cfg = CONFIG["research_execution"]
    share = quantity/max(volume,quantity)
    impact = stress*(cfg["base_bps"]/10000+cfg["volume_impact"]*share**2)
    return price*(1+impact if side=="BUY" else 1-impact)


def affordable_buy(cash, price, volume, product, maximum=None, stress=1):
    """Return the largest whole-share fill whose price impact and fees fit its cash budget."""
    high = min(int(cash/price),liquidity_cap(volume))
    if maximum is not None:
        high = min(high,maximum)
    for qty in range(high,max(0,high-4),-1):
        fill = market_fill(price,qty,volume,"BUY",stress)
        fee = charges_inr(product,"BUY",fill,qty)["total"]
        if qty*fill+fee<=cash:
            return qty,fill,fee
    high = max(0,high-4)
    low = 0
    while low<high:
        qty = (low+high+1)//2
        fill = market_fill(price,qty,volume,"BUY",stress)
        if qty*fill+charges_inr(product,"BUY",fill,qty)["total"]<=cash:
            low = qty
        else:
            high = qty-1
    if not low:
        return 0,0.,0.
    fill = market_fill(price,low,volume,"BUY",stress)
    return low,fill,charges_inr(product,"BUY",fill,low)["total"]
