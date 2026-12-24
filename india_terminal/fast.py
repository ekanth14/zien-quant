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
}


class Day:
    """One stock's session. `before`: {"high","low","close"} of the session before, "range": its usual daily range as a part of the price,
    "volume15": the usual volume of the first quarter hour, "volume": the usual volume of a minute."""

    def __init__(self, before):
        self.before,self.range = before,before["range"]
        self.open = self.high = self.low = self.average = None
        self.bars = []                                     # (minute of the day, o, h, l, c, v)
        self.money = self.volume = 0.0
        self.above = 0                                     # minutes closed above the day's average, minus those below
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
        return found


def before(sessions):
    """What `Day` needs from earlier sessions (oldest first), each a list of (minute, o, h, l, c, v). None with fewer than 15."""
    if len(sessions)<15:
        return None
    days = [(max(b[2] for b in s),min(b[3] for b in s),s[-1][4],sum(b[5] for b in s)) for s in sessions[-15:]]
    ranges = [max(h-l,abs(h-p[2]),abs(l-p[2]))/p[2] for p,(h,l,_,_) in zip(days,days[1:])]
    ranges = [x for x in ranges if x<.25]                  # larger is a split
    first = [sum(b[5] for b in s if b[0]<OPEN+15) for s in sessions[-14:]]
    return {"high":days[-1][0],"low":days[-1][1],"close":days[-1][2],"range":sum(ranges)/len(ranges) if len(ranges)>=10 else None,
            "volume15":sum(first)/len(first),"volume":sum(d[3] for d in days[1:])/14/375}
