<p align="center">
  <img src="docs/screenshots/banner.png" alt="ZILLERS India: paper trading and research for Indian shares, on your own computer" width="100%">
</p>

[![CI](https://github.com/ekanth14/zien-quant/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/ekanth14/zien-quant/actions/workflows/ci.yml)

ZILLERS India is a research and **paper-trading** terminal for shares on India's National Stock Exchange (NSE). It scans the
2,000 most traded stocks, tests trading strategies against years of prices, and runs a fleet of paper bots whose every
order has to pass a strict risk check.

**No real money is ever traded.** There is no code that sends an order to an exchange. Everything runs on your own computer
at `http://127.0.0.1:8900`, and nothing is published to the internet.

[See it](#see-it) | [How it works](#how-it-works) | [The risk limits](#the-risk-limits) | [Speed](#speed) |
[Install](#install) | [Every trading day](#every-trading-day) | [Tests](#tests) | [Layout](#layout)

## See it

**Money flow.** Where money moved in the last session: sectors on the left, and the stocks behind the biggest moves on the right.

![Ribbons run from each sector to the total inflow and outflow, and on to the stocks behind them](docs/screenshots/money-flow.png)

| Sector map | Potential ranking |
| --- | --- |
| ![Sectors ranked by their move against the NIFTY 50](docs/screenshots/sector-map.png) | ![Stocks ranked by momentum, 52-week high, volatility and delivery](docs/screenshots/potential-ranking.png) |
| Which sectors beat the NIFTY 50, and which are climbing | Every stock with enough history, scored on the same measures |
| **Desk** | **Order flow** |
| ![Daily candles of RELIANCE with averages, volume and RSI](docs/screenshots/desk.png) | ![Buying and selling pressure in RELIANCE, bar by bar](docs/screenshots/order-flow.png) |
| One stock in depth: chart, indicators and the rule desk's view | An estimate of who was in control, buyers or sellers |
| **Strategy Lab** | **Swing Lab** |
| ![57 strategies tested on RELIANCE, with none promoted](docs/screenshots/strategy-lab.png) | ![Swing rules with their results on data they had not seen](docs/screenshots/swing-lab.png) |
| Each strategy after costs, on prices that it hasn't seen | 23 swing rules, each with 7 ways to exit, over 1,675 stocks |

The pictures show a saved copy of market data from December 2026. They are examples, not recommendations.

## How it works

```mermaid
%%{init: {"flowchart": {"rankSpacing": 24, "nodeSpacing": 22, "padding": 10}}}%%
flowchart LR
  subgraph IN["Market data"]
    B["Your broker<br/>FYERS, Dhan, Upstox,<br/>Angel One, Zerodha Kite"]
    N["NSE daily files"]
    Y["Yahoo Finance<br/>research only"]
  end
  subgraph PC["Your computer"]
    G["Shared budget<br/>for broker calls"]
    D[("Price database")]
    R["Scanner,<br/>ranking, labs"]
    K["Simulations"]
    F["Paper fleet"]
    L[("Paper ledger")]
  end
  subgraph OUT["What you see"]
    W["Browser pages"]
    T["Telegram group"]
  end
  W ~~~ GAP["gap gap"]
  T ~~~ GAP
  B --> G --> D
  N --> D
  Y --> D
  D --> R
  R <--> K
  R --> F
  G -- live prices --> F
  F --> L
  R --> W
  L --> W
  L --> T
  classDef rust fill:#14553f,stroke:#1fb888,color:#ffffff
  classDef cpp fill:#2f3a7a,stroke:#7c8cff,color:#ffffff
  classDef py fill:#4a4020,stroke:#d6a93a,color:#ffffff
  class G,D,R,L,W,T rust
  class K cpp
  class F py
  classDef gap fill:none,stroke:none,color:transparent
  class GAP gap
```

Green is Rust, blue is C++ and yellow is Python. The fleet's main loop is Python, and Rust applies its price rules. On Mac and
Linux, Python also makes the broker calls, runs the Telegram bot and serves the pages.

### The life of a paper order

A signal has to get past every step. One refusal is enough to stop it, and the journal records why.

```mermaid
%%{init: {"flowchart": {"rankSpacing": 26, "nodeSpacing": 46, "wrappingWidth": 420}}}%%
flowchart TD
  S["Signal: EMA 9/21, a volatility breakout,<br/>or a strategy that passed the Lab"]
  P["Plan: buy at the live ask, with a stop and a target"]
  F["First look at the risk rules, so that the AI<br/>only judges trades that are possible"]
  A["Local AI debate, for and against"]
  V["16 risk rules, in Rust"]
  Q["Size: the smallest amount that any limit allows<br/>and the order book offers"]
  C["Costs: the target must earn at least 3 times as much"]
  M["Last check in whole numbers, proved with Rattle"]
  O["Second opinion in OCaml, which can only refuse"]
  B["Bought on paper"]
  E["Sold at the stop, at the target, when its time is up,<br/>or at 15:00 for intraday trades"]
  X["Refused, with the<br/>reason in the journal"]
  S --> P --> F
  F -- possible --> A
  A -- approved --> V
  V -- all kept --> Q --> C
  C -- worth it --> M
  M -- within limits --> O
  O -- agrees --> B --> E
  F -. no .-> X
  A -. no .-> X
  V -. no .-> X
  C -. no .-> X
  M -. no .-> X
  O -. no .-> X
  classDef ok fill:#14553f,stroke:#1fb888,color:#ffffff
  classDef no fill:#6b1f33,stroke:#ff5f7e,color:#ffffff
  class B,E ok
  class X no
```

If OCaml isn't installed, the order goes ahead on Rust's decision.

Paper orders pay what the order book asks and sell for what it bids, level by level, so a large order gets a worse price than a
small one. If nobody is buying, a sale waits. The SIP and grid bots are simpler and fill at the last price.

### How a strategy earns its place

The Lab tries dozens of strategies, so some will look good by luck. A strategy reaches the fleet only if it passes every test.

```mermaid
%%{init: {"flowchart": {"rankSpacing": 26, "nodeSpacing": 46, "wrappingWidth": 420}}}%%
flowchart TD
  A["Test on older prices, then on newer, unseen ones"]
  B["At least 100 trades on the unseen prices"]
  C["Profitable after costs, even with double the slippage"]
  D["Better than luck, given how many strategies were tried"]
  E["Less than a 30% chance of being overfitted"]
  F["Better than random entry times"]
  G["Tested on your broker's own prices"]
  H["Promoted to the paper fleet"]
  Z["Stays in the Lab"]
  A --> B -- yes --> C -- yes --> D -- yes --> E -- yes --> F -- yes --> G -- yes --> H
  B -. no .-> Z
  C -. no .-> Z
  D -. no .-> Z
  E -. no .-> Z
  F -. no .-> Z
  G -. no .-> Z
  classDef ok fill:#14553f,stroke:#1fb888,color:#ffffff
  classDef no fill:#6b1f33,stroke:#ff5f7e,color:#ffffff
  class H ok
  class Z no
```

The bar is high on purpose. In the picture above, none of the 57 strategies passed.

### Side experiments

Each has its own paper money and its own limits, and stays off until you start it on the Bots page.

- **Momentum portfolio** (Bots page): holds the 12 steadiest risers among the 200 most traded shares. On prices from 2019 to April 2023, which had no part in choosing its rules, it made 21.6% a year against 12.4% for
  the NIFTY 50. From May 2024 on it was 10.8% against 6.4%. It fell 35% in 2020, lost 14% in 2025, and it can still be luck. [The rules and the full test](docs/MOMENTUM.md).
- **Market leaders and Quiet breakouts** (Bots page): the two of twelve published strategies that passed a test on prices from 2019 to 2026. The finished code
  made about 28% and 10% a year there, the NIFTY 50 11.7%. Their worst falls were 36% and 14%, against 39%. They are the best of twelve, so expect less.
  [The rules, and all twelve results](docs/PORTFOLIOS.md).
- **Intraday book:** short trades in both directions, closed the same day. On past prices every one of its rules lost money after charges.
  [The rules and the test](docs/INTRADAY.md).
- **Big Player Bot:** seven rules that follow or bet against the Flow page's strongest alerts. The four plain ones clearly lost money on
  past prices, two did slightly better than nothing but within chance, and one is untested. [The rules and the test](docs/BIG_PLAYER_BOT.md).
- **Fast desk:** eleven intraday rules on Kite's live prices, checked every second. On past prices none of the five that could be tested
  reliably paid for its charges, and the six that read the order book are untested. [The rules and the test](docs/FAST_DESK.md).

The main account also has [seven switches](docs/EXPERIMENTS.md) for different stops, targets and limits. All are off, and none of the
six that could be tested made its rules profitable.

### Tools that never trade

- **Unusual buying and selling** (Flow page): 15-minute bars in which a share moved far more than the market, on far more volume than
  usual. It also shows what followed earlier alerts, whether the move turned, and whether the order books backed it. So far that is close
  to a coin toss.
- **Peak watch** and **large deals** (Flow page): sharp rises that may have reached their top, and the bulk and block deals NSE publishes.
- **Index board** (Markets page): 25 NIFTY indices with their moves, P/E, P/B and dividend yield, plus India VIX, from
  [NSE's own MCP servers](https://www.nseindia.com/nse-mcp). NSE offers this data for information, not for trading, so no bot uses it.
- **What worked** (P&L page): which rules, sides and holding times made or lost money, and what the refused signals would have made.
- **Practice** (Practice page): replay a past day with pretend money, without seeing what comes next. [How it works](docs/PRACTICE.md).

These come from ideas by [chethanchintu](https://github.com/chethanchintu), whose terminal Avyakta is
[compared with ZILLERS here](docs/AVYAKTA.md), feature by feature.

## The risk limits

The paper account starts with ₹10 lakh. These are the defaults in [`config/india.json`](config/india.json).

| Limit | Default |
| --- | --- |
| Loss if a trade hits its stop | 0.5% of the account |
| Size of one position | 15% of the account |
| Share of a stock's average daily turnover | 1% |
| Distance to the stop | at least 0.6% of the price |
| Open positions, positions in one sector, new positions a day | no limit |
| The fleet halts itself | after losing 2% in a day, or 10% from its peak |

[Rattle](https://github.com/anthropics/rattle), a programming language from Anthropic, has proved that an order which passes
the last check in [`limits.rs`](rust/src/limits.rs) keeps within every limit on an order, give or take one paisa, whatever the
numbers are. The proof covers the rules, not whether a price is right, and not the halt in the last row. The
[Rattle notes](rattle/README.md) say what else it leaves out.

## Which language does what

| Language | Its job here | Why |
| --- | --- | --- |
| Rust | Data, scanner, rankings, radar, labs, paper ledger and risk check. On Windows also the broker calls, Telegram bot and web server | Fast, and careful with memory and errors |
| Python | The fleet's main loop, AI debate, research pages and backtest engines | Has the research libraries. Also stands in for Rust |
| C++ | Monte Carlo and GARCH simulations | Fast number work |
| OCaml | A second, separate risk check | Separate code is unlikely to share the same mistake |
| Rattle | Proves the risk limits. It never runs while you trade | A proof covers every possible order |
| JavaScript | The pages in your browser | Browsers run it |

Without the Rust core, or with `INDIA_RUST=0`, the Python version of each part answers instead. The tests compare the two.

## Speed

![Seconds to finish each job in Python and with the Rust core. Scanning 2,000 stocks: 11.6 and 0.7. Ranking: 9.0 and 0.2. Strategy Lab on 15-minute bars: 7.8 and 2.7. Swing Lab: 4.8 and 0.2. Strategy Lab on daily bars: 2.2 and 1.3.](docs/screenshots/speed.png)

Measured on one Windows 11 laptop in December 2026. Yours will differ.

## Install

You need Windows 11, Python 3.12 and, for live prices, an account with one of the five brokers. FYERS is the one described here;
the [data provider guide](docs/ZILLERS_INDIA_DATA_PROVIDERS.md) covers the rest. For a Mac, `scripts/build_mac_installer.py` builds an
installer, which hasn't been tested with this version yet.

```powershell
py -3.12 -m venv work\india-venv
work\india-venv\Scripts\python.exe -m pip install -r india_terminal\requirements.txt
work\india-venv\Scripts\python.exe -m india_terminal setup
```

`setup` creates the administrator password that protects the controls. If you forget it, see the
[morning guide](docs/ZILLERS_INDIA_MORNING.md#forgot-the-administrator-password).

Copy `.env.example` to `.env` and put your keys there. Git ignores that file, so your keys stay on your computer.

**Recommended: the Rust core.** Install Rust from [rustup.rs](https://rustup.rs) and the MSVC Build Tools, stop the terminal, then run:

```powershell
work\india-venv\Scripts\python.exe scripts\build_rust.py
```

`scripts\check_rust_core.py` then compares Rust with Python on your own data.

**Optional:**

- **AI debate:** [Ollama](https://ollama.com) with `qwen3:8b`. The fleet needs it, but the research pages don't.
- **C++ simulations and the second risk check in OCaml:** see [how to build them](docs/NATIVE_BUILDS.md).

## Every trading day

```mermaid
%%{init: {"flowchart": {"rankSpacing": 34, "nodeSpacing": 46, "wrappingWidth": 420}}}%%
flowchart LR
  A["<b>Before 09:15</b><br/>renew the login,<br/>start ZILLERS,<br/>press START ALL"]
  D["<b>Checks</b><br/>broker, data,<br/>models, engines"]
  E["The System page<br/>names what failed"]
  F["<b>From 09:15</b><br/>the fleet trades<br/>on paper"]
  G["<b>14:45</b><br/>last intraday<br/>entry"]
  H["<b>15:00</b><br/>intraday trades<br/>are closed"]
  I["<b>15:45</b><br/>summary in<br/>Telegram"]
  A --> D -- pass --> F --> G --> H --> I
  I ~~~ GAP["gap gap"]
  D -. fail .-> E -.-> A
  classDef ok fill:#14553f,stroke:#1fb888,color:#ffffff
  classDef no fill:#6b1f33,stroke:#ff5f7e,color:#ffffff
  class F ok
  class E no
  classDef gap fill:none,stroke:none,color:transparent
  class GAP gap
```

1. Renew the FYERS login, which ends every day at 06:00 IST:
   `work\india-venv\Scripts\python.exe scripts\connect_fyers.py`. With Zerodha Kite, run `kite auth login` instead.
2. Start everything: `powershell -ExecutionPolicy Bypass -File scripts\zillers_india_start.ps1`
3. Open http://127.0.0.1:8900/system, sign in, choose **PAPER**, then **START ALL**.

**HALT**, at the top of every page, stops the fleet at once. The [morning guide](docs/ZILLERS_INDIA_MORNING.md) has the full checklist.

### FYERS limits

FYERS allows 50 data calls a minute and 5,000 a day, and blocks an account that keeps going over. All parts of ZILLERS therefore
share one budget of at most 20 calls a minute and 4,800 a day. If FYERS still refuses a call, everything waits 65 seconds and then
runs slower for the rest of the day.

## Tests

```powershell
work\india-venv\Scripts\python.exe -m unittest discover -t . -s india_terminal -p "test*.py"
work\india-venv\Scripts\python.exe -m unittest india_terminal.tests
```

GitHub runs them on Windows and Linux for every change, checks that Rust, C++ and OCaml agree with Python, and looks for leaked keys.

## Layout

| Path | Contents |
| --- | --- |
| `india_terminal/` | The terminal: data, scanner, labs, fleet, ledger, web pages and tests |
| `config/india.json` | Market hours, costs, scanner and risk settings |
| `rust/` | The Rust core |
| `native/`, `ocaml/` | C++ simulations and the OCaml risk check |
| `rattle/` | The proof of the risk limits |
| `scripts/` | FYERS login, start scripts and builds |
| `installer/macos/` | Mac installer |
| `docs/` | Guides: [mornings](docs/ZILLERS_INDIA_MORNING.md), [Quant page](docs/ZILLERS_INDIA_QUANT.md), [Telegram](docs/ZILLERS_INDIA_TELEGRAM.md), [momentum portfolio](docs/MOMENTUM.md), [two more portfolios](docs/PORTFOLIOS.md), [intraday book](docs/INTRADAY.md), [Big Player Bot](docs/BIG_PLAYER_BOT.md), [fast desk](docs/FAST_DESK.md), [experiments](docs/EXPERIMENTS.md), [practice](docs/PRACTICE.md), [data providers](docs/ZILLERS_INDIA_DATA_PROVIDERS.md), [FYERS login](docs/FYERS_CONNECTION.md), [Zerodha Kite login](docs/KITE_CONNECTION.md), [C++ and OCaml](docs/NATIVE_BUILDS.md), [LEAN](docs/ZILLERS_INDIA_LEAN.md), [backtest engines](docs/OPEN_SOURCE_ENGINES.md) |
| `work/` | Your local environments and data, ignored by Git |

## Good to know

This is research software, not investment advice. Paper results don't show what real trades would have earned.

Copyright (c) 2026. All rights reserved.
