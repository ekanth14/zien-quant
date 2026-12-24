"""The fast bots' rules: what a stock's session, read minute by minute, says about the next minutes to hours.

`Day` is fed one closed minute at a time and answers with the rules that this minute completes. The history test (`fast_study.py`) and the
live bots (`fastdesk.py`) use the same class, so what was tested is what trades. Distances are parts of the stock's usual daily range,
because 0.5 % is a large move for ITC and a small one for a volatile share."""
from pathlib import Path

STUDY = Path(__file__).with_name("fast_study.json")        # what the rules made of past prices (fast_study.py)
OPEN = 9*60+15                                             # minutes of the day, IST
RULES = {
    "open_drive":    "Opening drive",
    "gap_go":        "Gap that runs on",
    "gap_fade":      "Gap that turns",
    "prior_break":   "Break of yesterday's range",
    "vwap_pullback": "Pullback to the day's average",
    "stretch_fade":  "Stretched too far",
    "burst_follow":  "Sudden burst, with it",
    "burst_fade":    "Sudden burst, against it",
    "quiet_break":   "Break out of a quiet hour",
    "leader":        "Stronger than the market",
    "late_trend":    "Afternoon trend",
    "noise_break":   "Further than usual by now",
    "first_five":    "Rush in the first five minutes",
    "hour_range":    "Break of a quiet first hour",
    "vwap_reclaim":  "Back across the day's average",
    "failed_break":  "Failed break of yesterday's range",
    "opening_trap":  "Failed opening break",
    "climax_fade":   "One huge minute, against it",
    "catch_up":      "Behind the market",
}
LIVE = {"book_lean","book_flow","hurry","absorbed"}        # fastdesk.py finds these in the order book, tick by tick


class Day:
    """One stock's session. `before`: {"high","low","close"} of the session before, "range": its usual daily range as a part of the price,
    "volume15": the usual volume of the first quarter hour, "volume": the usual volume of a minute, "noise": {minutes since the open: how far
    the price usually is from its open by then}."""

    def __init__(self, before):
        self.before,self.range = before,before["range"]
        self.open = self.high = self.low = self.average = None
        self.bars = []                                     # (minute of the day, o, h, l, c, v)
        self.money = self.volume = 0.0
        self.above = 0                                     # minutes closed above the day's average, minus those below
        self.apart = 0                                     # minutes in a row above the average, or below it as a negative number
        self.crossed = {}                                  # (which range, side) -> how old the day was when the price left it
        self.climax = None                                 # (the day's age, side, the bar) of the last huge minute
        self.market = {}                                   # the day's age -> the index' change since its open
        self.done = set()                                  # (rule, side) fire once a day

    def add(self, minute, o, h, l, c, v, market=None):
        """[(rule, 1 to buy first or -1 to sell first)] that this closed minute completes. `market`: the index' change since its open."""
        if self.open is None:
            self.open,self.high,self.low = o,h,l
        first,previous = not self.bars,self.bars[-1] if self.bars else None
        high,low = self.high,self.low                      # before this minute
        self.high,self.low = max(self.high,h),min(self.low,l)
        self.money += (h+l+c)/3*v
        self.volume += v
        self.average = self.money/self.volume if self.volume else c
        self.above += (c>self.average)-(c<self.average)
        apart,side = self.apart,(c>self.average)-(c<self.average)
        self.apart = side if side*apart<=0 else apart+side
        if market is not None:
            self.market[minute-OPEN+1] = market
        self.bars.append((minute,o,h,l,c,v))
        if first or not self.range or minute>=14*60+30:
            return []
        found,age,unit = [],minute-OPEN+1,self.range*self.before["close"]

        def fire(rule, side):
            if side and (rule,side) not in self.done:
                self.done.add((rule,side))
                found.append((rule,side))
        gap = (self.open-self.before["close"])/unit
        since = lambda n: self.bars[-n:]
        # --- the morning
        if age==5 and abs(gap)>=.4:
            side = 1 if gap>0 else -1
            if side*(c-self.open)>.05*unit:
                fire("gap_go",side)
        if 15<age<=105:
            opening = [b for b in self.bars[:15] if b[0]<OPEN+15]
            top,bottom = max(b[2] for b in opening),min(b[3] for b in opening)
            side = 1 if c>top>=previous[4] else -1 if c<bottom<=previous[4] else 0
            if side and self.before.get("volume15") and sum(b[5] for b in opening)>=1.5*self.before["volume15"]:
                fire("open_drive",side)
            if side and abs(gap)>=.4 and side*gap<0:
                fire("gap_fade",side)
        # --- all day
        pace = self.volume/age/self.before["volume"] if self.before.get("volume") else 0.0
        if age>15 and self.before["low"]<=self.open<=self.before["high"] and pace>=1.3:
            fire("prior_break",1 if c>self.before["high"]>=high else -1 if c<self.before["low"]<=low else 0)
        if age>45 and previous:
            for side in (1,-1):
                if side*(c-self.open)>=.3*unit and side*self.above>=.6*age:
                    edge = l if side>0 else h
                    if side*(edge-self.average)<=.0002*c and side*(c-self.average)>0:
                        fire("vwap_pullback",side)
            away = (c-self.average)/unit
            if abs(away)>=.6 and len(self.bars)>4:
                side = -1 if away>0 else 1
                turn = [b[3] if side<0 else b[2] for b in self.bars[-4:-1]]
                if (c<min(turn) if side<0 else c>max(turn)):
                    fire("stretch_fade",side)
        if age>20:
            five = since(5)
            move,volume = (c-five[0][1])/unit,sum(b[5] for b in five)
            if abs(move)>=.3 and self.before.get("volume") and volume>=5*4*self.before["volume"]:
                side = 1 if move>0 else -1
                fire("burst_follow",side)
                fire("burst_fade",-side)
        if age>75:
            hour = self.bars[-61:-1]
            top,bottom = max(b[2] for b in hour),min(b[3] for b in hour)
            if top-bottom<=.25*unit and v>=2*sum(b[5] for b in hour)/60:
                fire("quiet_break",1 if c>top else -1 if c<bottom else 0)
        if age in (75,135,195) and market is not None:
            own = c/self.open-1
            side = 1 if own-market>=.4*self.range else -1 if own-market<=-.4*self.range else 0
            if side*market>0:
                fire("leader",side)
        if age==240:
            total = (c-self.before["close"])/unit
            if total>=.6 and self.high-c<=.1*unit:
                fire("late_trend",1)
            if total<=-.6 and c-self.low<=.1*unit:
                fire("late_trend",-1)
        self.more(fire,age,unit,previous,apart)
        return found

    def more(self, fire, age, unit, previous, apart):
        """The rules of 24 December 2026."""
        minute,o,h,l,c,v = self.bars[-1]
        before,usual = self.before,self.before.get("volume")
        far = (before.get("noise") or {}).get(age)
        if far and age<=300:
            fire("noise_break",1 if c>max(self.open,before["close"])*(1+far) else -1 if c<min(self.open,before["close"])*(1-far) else 0)
        if 5<age<=60 and before.get("volume15"):
            five = [b for b in self.bars[:5] if b[0]<OPEN+5]
            if five and sum(b[5] for b in five)>=before["volume15"]:
                top,bottom,way = max(b[2] for b in five),min(b[3] for b in five),five[-1][4]-five[0][1]
                fire("first_five",1 if way>0 and c>top>=previous[4] else -1 if way<0 and c<bottom<=previous[4] else 0)
        if 60<age<=180:
            hour = [b for b in self.bars[:60] if b[0]<OPEN+60]
            top,bottom = max(b[2] for b in hour),min(b[3] for b in hour)
            if top-bottom<=.5*unit and v>=1.5*sum(b[5] for b in hour)/60:
                fire("hour_range",1 if c>top>=previous[4] else -1 if c<bottom<=previous[4] else 0)
        if abs(apart)>=60 and usual and v>=2*usual and self.apart*apart<0:
            fire("vwap_reclaim",1 if self.apart>0 else -1)
        # --- a break that doesn't hold
        ranges = {"yesterday":(before["high"],before["low"],30,.05*unit)} if before["low"]<=self.open<=before["high"] else {}
        if 15<age<=120:
            opening = [b for b in self.bars[:15] if b[0]<OPEN+15]
            ranges["opening"] = max(b[2] for b in opening),min(b[3] for b in opening),15,.05*unit
        for name,(top,bottom,within,beyond) in ranges.items():
            for side,edge in ((1,top),(-1,bottom)):
                left = self.crossed.get((name,side))
                if left is None:
                    if side*(c-edge)>=beyond:
                        self.crossed[name,side] = age
                elif age-left<=within and side*(c-edge)<=-beyond:
                    fire("failed_break" if name=="yesterday" else "opening_trap",-side)
        # --- a huge minute that finds no followers
        if self.climax and age==self.climax[0]+3:
            _,side,bar = self.climax
            extreme = max(b[2] for b in self.bars[-3:]) if side>0 else min(b[3] for b in self.bars[-3:])
            if side*(extreme-(bar[2] if side>0 else bar[3]))<=0 and side*(bar[4]-c)>=(bar[2]-bar[3])/3:
                fire("climax_fade",-side)
        if age>15 and usual and v>=10*usual and abs(c-o)>=.15*unit:
            self.climax = age,1 if c>o else -1,self.bars[-1]
        if age>30 and age%5==0 and age in self.market and age-15 in self.market and len(self.bars)>15:
            pull,own = self.market[age]-self.market[age-15],c/self.bars[-16][4]-1
            if abs(pull)>=.002 and pull*own<=0:
                fire("catch_up",1 if pull>0 else -1)


def before(sessions):
    """What `Day` needs from earlier sessions (oldest first), each a list of (minute, o, h, l, c, v). None with fewer than 15."""
    if len(sessions)<15:
        return None
    days = [(max(b[2] for b in s),min(b[3] for b in s),s[-1][4],sum(b[5] for b in s)) for s in sessions[-15:]]
    ranges = [max(h-l,abs(h-p[2]),abs(l-p[2]))/p[2] for p,(h,l,_,_) in zip(days,days[1:])]
    ranges = [x for x in ranges if x<.25]                  # larger is a split
    first = [sum(b[5] for b in s if b[0]<OPEN+15) for s in sessions[-14:]]
    return {"high":days[-1][0],"low":days[-1][1],"close":days[-1][2],"range":sum(ranges)/len(ranges) if len(ranges)>=10 else None,
            "volume15":sum(first)/len(first),"volume":sum(d[3] for d in days[1:])/14/375,"noise":noise(sessions[-14:])}


def noise(sessions):
    """{30, 60, ... minutes since the open: the average distance from the open by then}, from bars of any length up to half an hour."""
    out = {}
    for age in range(30,330,30):
        far = []
        for s in sessions:
            length = min((b[0]-a[0] for a,b in zip(s,s[1:4])),default=1)
            until = [b for b in s if b[0]+length<=OPEN+age]
            if until:
                far.append(abs(until[-1][4]/s[0][1]-1))
        if len(far)>=10:
            out[age] = sum(far)/len(far)
    return out
