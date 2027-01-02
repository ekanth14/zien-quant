# Avyakta and ZILLERS compared

Avyakta is [chethanchintu](https://github.com/chethanchintu)'s terminal for the Mac. It grew out of an older ZILLERS and came back as
[pull request 6](https://github.com/ekanth14/zien-quant/pull/6). This page lists what the version of 23 December 2026 does, what ZILLERS
makes of it, and how each idea did on past prices. It was read, not run.

**In short:** ZILLERS has the trading ideas. Most of them lost money after charges, here as in the author's own tests. The one that did
well is the [momentum portfolio](MOMENTUM.md). The version of 23 December has no new trading rule compared with the pull request. It is
mainly faster, in places where ZILLERS already uses Rust.

## Trading strategies

Results are averages per trade after charges, unless they say "a year".

| Strategy | In ZILLERS | On past prices |
| --- | --- | --- |
| Strategy Lab: 25 classic rules, 10 extra ones, 8 for India, 15 popular ones | Yes, the same | None passed the Lab's bar in the [README's example](../README.md) |
| EMA 9/21 and volatility breakout, bought first | Yes, main account | −0.10% intraday, −0.26% delivery |
| The same two sold short first | Yes, [intraday book](INTRADAY.md) | −0.08% and −0.10% |
| Falling first bar, failed rally (short, mornings) | Yes, intraday book | −0.08% and −0.07% |
| Selling a jump at the open, selling a failed 20-day high | Yes, switched off | Lost money in the author's tests |
| Long-term momentum after Clenow | Yes, [momentum portfolio](MOMENTUM.md) | +24% to +26% a year from 2019 to 2026, worst fall 35% to 38% |
| Its blend with the rise over 6 and 12 months | Yes, the careful version | +24% a year, worst fall 29% |
| Following or fading strong radar alerts | Yes, [Big Player Bot](BIG_PLAYER_BOT.md) | −0.20% to −0.15% for the plain rules |
| Doing the opposite of the rules ("flip mode") | **New:** a switch in the intraday book, off | −0.10% to −0.14%, worse than the rules |
| Selling when a big rise turns | No, only shown on the Flow page | −0.14% over 1,929 trades; after the biggest rises no better than chance |
| Buying small companies after a sharp fall | No | −0.45% over 12,953 trades |
| Weekly purchases and grid wallets | Yes | Depends on the share |

ZILLERS also has strategies that Avyakta hasn't: the [fast desk](FAST_DESK.md), [Market leaders and Quiet breakouts](PORTFOLIOS.md).

## Formulas

| Formula | What it is for | In ZILLERS |
| --- | --- | --- |
| Yearly slope of the last 90 log prices × R² | Ranks steady risers | Yes |
| ½ slope score + ¼ rise over 6 months + ¼ over 12, each divided by volatility | The careful ranking | Yes |
| Unusual move = move against the market ÷ the share's usual move at that time of day | Radar alerts | Yes |
| Share of a rise given back ≥ 35% before a new high, within an hour | Has an alert's move turned? | **New** |
| Order flow: change in the best offers ÷ their usual size (Cont, Kukanov and Stoikov) | Did the order books back the move? | **New** on the radar; the fast desk had it |
| Lean: (buyers − sellers) ÷ (buyers + sellers) | The same | **New** on the radar; the fast desk had it |
| Sell signal at a top: volume fades, price falls back | Peak watch | Yes |
| New target = target + 2 × first risk, stop = highest price − 2.5 × average range | Lets a strong trade run | **New** as an experiment, off |
| Kaufman's efficiency ratio, volume against the usual at that time, price above the day's average | Is the rise strong? | **New**, part of that experiment |
| Stop at 1.2 × average range or the last low, target 2 × as far | Stops that fit the share | Yes, an experiment, off |
| Gain at the target ÷ loss at the stop, both after charges | Refuses poor trades | Yes, an experiment, off |
| Gain ÷ risk ≥ 1.15, and nothing from 13:00 on | The same, for purchases | Yes in the intraday book, **new** for the main account, off |
| Size × √(28% ÷ yearly volatility), between 0.6 and 1.15 | More of calm shares, less of wild ones | **New** for the portfolios, off |
| Correlation < 0.85 with every share held | No two of the same kind | Yes in the main account, **new** for the portfolios, off |
| √(wᵀΣw) ≤ 18% a year, with Σ shrunk by a quarter | Limits the swings of a whole portfolio | **New** for the portfolios, off |
| Triple barriers, purged folds, probability of overfitting, deflated Sharpe ratio | The Strategy Lab's bar | Yes |
| Residual momentum, 52-week high, low volatility, delivery share | The Scanner's ranking | Yes |
| NSE charges, settlement and intraday margins | Costs | Yes |
| Loss at the stop **with** charges and slippage sets the size | Sizing | No, see below |

## Everything else

| Feature | In ZILLERS |
| --- | --- |
| Radar, peak watch, bulk and block deals | Yes, on the Flow page |
| What became of each alert, and what the order books said | **New**, on the Flow page |
| Paper fills from the real order book, in parts if it is thin | Yes |
| Settling intraday trades that nobody could close | Yes |
| Shares held overnight valued at NSE's closing price | **New**, also while the bots are stopped |
| What worked, tests with worse fills, downloads, what refused signals would have made | Yes, on the P&L page |
| Did asking the AI pay off? | **New**, on the P&L page |
| Start-up checks for the calendar and for enough tradeable shares | **New** |
| Practice on past days | Yes |
| Viewing links, staying signed in, keeping the PC awake | Yes |
| A second provider when the first has no answer | Yes, for any two of the providers |
| Strategy discovery, LEAN, local AI debate, THX-02 and Laya, Telegram | Yes |

## What was left out, and why

- **Real orders.** Avyakta can mirror its trades to a FYERS account. ZILLERS is paper only and stays that way.
- **Sizing by the loss with charges.** ZILLERS counts the distance to the stop only. In the main account the limit of 15% a position nearly
  always decides first, so nothing would change. In the intraday book a stopped trade costs about 0.1% of its value more than planned.
- **Selling half at the target, and a veto after a jump at the open.** They made no difference, or did worse.
- **Live feeds and account tests for Dhan and Angel One.** They need an account there to be tested. Kite's live prices are in use already.
- **Correcting stored closing prices.** ZILLERS' daily prices match NSE's files.
- **Scripts for the Mac, and Avyakta's own Rust program.** ZILLERS' Rust core does the same work.

## Which language does what

| Part | Language | Why |
| --- | --- | --- |
| Radar, portfolios, sizing, experiments, intraday orders, ledger | Rust | They go through a lot of prices, or handle money |
| The same once more | Python | The reference. The tests demand identical results, and it takes over if the Rust core is missing |
| Second check of every order | OCaml | Separate code is unlikely to share a mistake |
| Monte Carlo and GARCH | C++ | Fast number work. Nothing from Avyakta needed it |
| Proof of the order limits | Rattle | It covers the limits. None of the new parts loosens one |
| Pages | JavaScript | Browsers run it |

This is research software, not investment advice.
