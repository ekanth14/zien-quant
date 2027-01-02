# Two more paper portfolios

**Market leaders** and **Quiet breakouts** stand next to the [momentum portfolio](MOMENTUM.md) on the
[Bots page](http://127.0.0.1:8900/bots). Each holds up to 12 shares and has its own paper wallet of ₹1 lakh to ₹10 lakh. You start and stop
each one yourself. They can't touch the main paper account or each other, and they never send a real order.

They are what was left of twelve published strategies after a test on eight years of NSE prices. The other ten are listed below too.

## The rules

Both choose among the 200 most traded shares: at least ₹50 a share, ₹10 crore of trading a day and 252 sessions of prices, a known sector,
no funds. Both only look at shares above their 200-session average.

| | Market leaders | Quiet breakouts |
| --- | --- | --- |
| **Looks for** | Shares that rose most beyond what the NIFTY 50 explains | Shares that leave an unusually quiet spell upwards |
| **In numbers** | The rise over 252 sessions without the last 21, minus the share's usual part (its beta) in the NIFTY 50's rise, divided by the share's volatility | A close above the highest price of the 20 sessions before, while the average daily range of 10 sessions was, the evening before, within 10% of its smallest in 126 sessions. The strongest rise over the year comes first |
| **Buys** | Once a month, the best ranked for the free places | Every day, for the free places. An order that finds no seller lapses after a day |
| **Sells** | Once a month, what has left the best 24 | What closes below the lowest price of the 10 sessions before, or more than four average daily ranges (14 sessions) below its best close, or has been held for 60 sessions |
| **Has no** | stop, weekly check or limit for one sector | limit for one sector |

Orders, charges, splits and old prices are handled as in the [momentum portfolio](MOMENTUM.md). The settings are under `portfolios` in
[`config/india.json`](../config/india.json).

## The test

NSE's daily files from January 2018 to 14 December 2026, shares that have since left the exchange included. 12 equal places, decisions from
closing prices, orders at the next opening price, 0.1% lost on every fill, all delivery charges. The settings come from the publications and
were fixed before the first run. So was the bar: a strategy had to work in 2019 to 2022 **and** in 2023 to 2026, and beat portfolios that
bought random shares of the same 200 on the same days.

| Strategy | A year, 2019 to 2026 | Worst fall | Trades | Average trade | Passed |
| --- | --- | --- | --- | --- | --- |
| **Rise beyond the market's, monthly** (Market leaders) | **+29.4%** | −36% | 262 | +10.34% | **yes** |
| 52-week high with a wide trailing stop | +22.4% | −36% | 82 | | no: random shares often did better until 2022 |
| Calm shares with momentum, monthly | +15.0% | −42% | 265 | +5.38% | no |
| **Quiet range, then a 20-day high** (Quiet breakouts) | **+11.2%** | **−13%** | 531 | +2.07% | **yes** |
| Turtle 55-day breakout | +10.7% | −44% | 461 | +2.37% | no |
| Nearest to the 52-week high, monthly | +8.3% | −32% | 700 | +1.07% | no |
| Jump of 5% on three times the usual volume | +2.4% | −48% | 481 | +0.95% | no |
| RSI(2) dip in an uptrend | −10.1% | −59% | 4,548 | −0.18% | no |
| Three falling days in an uptrend | −13.0% | −69% | 5,067 | −0.22% | no |
| Narrowest day of seven, then up | −13.4% | −72% | 4,168 | −0.30% | no |
| Worst week of the 100 largest | −13.7% | −70% | 4,171 | −0.28% | no |
| Close near the day's low | −21.7% | −86% | 5,057 | −0.44% | no |
| *NIFTY 50* | *+11.7%* | *−39%* | | | |

**Trading often lost money.** All five strategies with more than 4,000 trades lost, because each trade earned less than its charges.

### The two that passed

| | Market leaders | Quiet breakouts |
| --- | --- | --- |
| 2019 to 2022 | +27.4% a year | +9.2% a year |
| 2023 to 2026 | +31.8% a year | +13.2% a year |
| Random portfolios that did better | none of 250 | 1 of 250 |
| With 0.5% instead of 0.1% lost on a fill | +26.9% a year | +6.4% a year |
| With other, similar settings | +25% to +33% a year | +3% to +16% a year |
| Against the NIFTY 50 | 15 points a year ahead, somewhere between 4 and 25 | level, somewhere between 8 behind and 11 ahead |

**The finished code** was then driven through all eight years day by day, with its own ranking, its own wallet and a fresh start each January:

| | Finished code | Simulation, same shares to choose from |
| --- | --- | --- |
| Market leaders | +28.4% a year | +28.7% a year |
| Quiet breakouts | +9.6% a year | +9.9% a year |

It ranks trading by the median of 126 sessions and the simulation above by 60, which is why it doesn't choose from exactly the same 200 shares.

**What speaks against them:**

- **They are the best of twelve.** The more strategies one tries, the better the best looks by chance. Expect less from now on.
- **Market leaders falls hard**, by 36% at worst, and lost 11% in 2025. Half of its trades lost money: a few large winners made the profit.
- **Quiet breakouts is the weaker one.** It made about as much as the NIFTY 50, only with a third of its worst fall. Without its best 5% of
  trades it would have lost money.
- **They resemble each other.** Market leaders and the momentum portfolio move together on most days (0.77), so having both spreads the risk
  only a little. Quiet breakouts is more its own thing (0.57 and 0.51). A third of the money in each made 23.8% a year with a worst fall of
  26%, and lost 10% in 2025.
- The figures leave out dividends and short-term capital gains tax.
- They have not traded forward yet. That is what the paper wallets are for.

## Size by risk

Each portfolio, the momentum one included, can size its purchases by risk. Tick **Size by risk** when you start it. It is off otherwise.

1. **Calm or wild:** up to 1.15 times the usual amount of a calm share, down to 0.6 times of a wild one, from its swings over 63 sessions.
2. **Alike:** nothing that moves like a share it holds already (a correlation of 0.85 or more).
3. **The whole portfolio:** a purchase shrinks, or is left out, once the portfolio would swing by more than 18% a year.

In the simulation above, from 2019 to 2026:

| | As it is | Sized by risk | Simply buying less |
| --- | --- | --- | --- |
| Momentum | +23.9% a year, worst fall 38% | +19.5%, 33% | +18.5%, 28% |
| Momentum, careful ranking | +24.4%, 29% | +18.6%, 25% | +19.8%, 23% |
| Market leaders | +29.4%, 36% | +23.6%, 32% | +22.1%, 28% |
| Quiet breakouts | +11.2%, 13% | +10.1%, 13% | +10.0%, 12% |

The last column buys less of every share, as much less as the sizing did on average. **It fell less hard and earned about the same**, so the
sizing adds caution, not skill. The formulas come from a research note in chethanchintu's Avyakta, the settings are under
`momentum.risk` in [`config/india.json`](../config/india.json).

## Where the ideas come from

- **Market leaders:** residual momentum, after David Blitz, Joop Huij and Martin Martens, *Residual Momentum* (2011). Theirs uses three factors
  and monthly returns; this one uses the NIFTY 50 and daily returns.
- **Quiet breakouts:** a volatility contraction followed by a Donchian breakout, both long known among trend followers.
- On India: [NSE's paper on momentum](https://www.niftyindices.com/docs/default-source/indices/nifty200-momentum-30/momentum-strategy-whitepaper_2026.pdf) and
  [Joshipura and Joshipura on momentum and low volatility](https://www.businessperspectives.org/images/pdf/applications/publishing/templates/article/assets/13547/IMFI_2020_02_Joshipura.pdf) (2020).

This is research software, not investment advice.
