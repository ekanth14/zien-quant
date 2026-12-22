"""Deterministic, closed-bar stock research overlays. Missing fundamentals abstain."""
import math
from statistics import fmean, pstdev
from .indicators import ema, macd, rsi, atr


def overlay(bars,pm):
    if len(bars)<201:
        return {"action":"HOLD" if pm=="BUY" else pm,"status":"Insufficient history","votes":{}}
    close = [b["c"] for b in bars]
    last,px = bars[-1],close[-1]
    avg = fmean(b["v"] for b in bars[-21:-1])
    ratio = last["v"]/avg if avg else 0
    e20,e50,e200 = [ema(close,n)[-1] for n in (20,50,200)]
    trend = 1 if px>e20>e50>e200 else -1 if px<e20<e50<e200 else 0
    strength = rsi(close)[-1]
    line,_,hist = macd(close)
    score = 30*trend
    if strength>=60 or strength<=40:
        score += max(-25,min(25,(strength-50)*1.5))
    score += 15 if hist[-1]>0 and line[-1]>0 else -15 if hist[-1]<0 and line[-1]<0 else 0
    if ratio>=1.5:
        score += 15 if px>=last["o"] else -15
    tags = []
    ranges = atr(bars)
    for i in range(len(bars)-32,len(bars)-1):
        b,after = bars[i],bars[i+1]
        sign = 1 if b["c"]<b["o"] and after["c"]>b["h"] else -1 if b["c"]>b["o"] and after["c"]<b["l"] else 0
        if not sign or abs(after["c"]-after["o"]) < ranges[i]:
            continue
        untouched = all(r["l"]>b["h"] if sign>0 else r["h"]<b["l"] for r in bars[i+2:-1])
        if untouched and b["l"]<=px<=b["h"]:
            score += 20*sign
            tags.append("Bullish order block" if sign>0 else "Bearish order block")
            break
    prior = bars[-21:-1]
    if last["l"]<min(b["l"] for b in prior) and px>min(b["l"] for b in prior):
        tags.append("Downside liquidity sweep");score+=10
    elif last["h"]>max(b["h"] for b in prior) and px<max(b["h"] for b in prior):
        tags.append("Upside liquidity sweep");score-=10
    if last["l"]>bars[-3]["h"]:
        tags.append("Bullish fair-value gap");score+=10
    elif last["h"]<bars[-3]["l"]:
        tags.append("Bearish fair-value gap");score-=10
    logs = [math.log(b/a) for a,b in zip(close,close[1:])]
    vol = pstdev(logs[-20:])
    sd = pstdev(close[-20:])
    z = (px-fmean(close[-20:]))/sd if sd else 0
    roc5,roc20 = px/close[-6]-1,px/close[-21]-1
    directional = .40*z+.30*20*roc5+.20*10*roc20  # no observed taker CVD on daily bars
    logits = [directional,(vol-.03)*50-abs(directional),-directional]
    top = max(logits)
    exp = [math.exp(v-top) for v in logits]
    probs = {k:v/sum(exp) for k,v in zip(("BUY","HOLD","SELL"),exp)}
    dd = 1-px/max(close[-252:])
    hist_var = -sorted(logs[-252:])[int(.05*min(252,len(logs)))]
    risk_veto = dd>=.15 or hist_var>=.05 or vol>=.06
    stat_vote = 1 if directional>.25 else -1 if directional<-.25 else 0
    growth_vote = 1 if roc5>0 and roc5>roc20/4 and ratio>=1.5 else -1 if roc5<0 and roc5<roc20/4 else 0
    committee_score = .35*stat_vote+.25*growth_vote
    committee = "SELL" if committee_score<-.25 else "BUY" if committee_score>.25 else "HOLD"
    smc = "BUY" if score>=50 and trend==1 and "Bullish order block" in tags else "SELL" if score<=-50 and trend==-1 and "Bearish order block" in tags else "HOLD"
    votes = {"SMC structure":smc,"Factor committee":committee,"Formula ensemble":max(probs,key=probs.get),
             "Fundamentals":"No opinion","Risk officer":"VETO" if risk_veto else "CLEAR"}
    return {"action":"HOLD" if pm=="BUY" and (risk_veto or "SELL" in votes.values()) else pm,
            "status":"Closed bars","votes":votes,"score":min(100,max(-100,score)),"structures":tags,
            "probabilities":probs,"risk_veto":risk_veto}
