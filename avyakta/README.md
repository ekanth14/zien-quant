# Avyakta

A website for researching and paper trading Indian shares (NSE cash market) that runs on your own Mac at
`http://127.0.0.1:8900`. It trades with paper money on live prices, keeps two separate paper books (intraday and
long-term) and shows why trades were taken or refused.

This is a separate program from Zien Quant. It has its own folder, its own Python packages and its own port, and
neither program imports the other. It grew out of the "ZILLERS India for macOS" package of 22 November 2026.
[CHANGELOG.md](CHANGELOG.md) lists what was added since, by date.

> **Nothing here is investment advice, and no profit is claimed.** Several experiments lost money after costs. Their
> results are in `docs/`, next to the ones that did better.

## The nine pages

| Page | What it does |
| --- | --- |
| **Desk** (`/`) | Practice trading: a replay of 1 September to 30 November 2026 with radar alerts, one to four charts, and buying or short selling by hand with practice money. `/?symbol=RELIANCE` opens the chart and statistics of one share. |
| **Live** (`/live`) | Live tiles for held, pinned and top-ranked shares, the switches (entries, shorts, leverage, stop guard), and the real-trading panel, which is off. |
| **Markets** (`/markets`) | Every listed NSE share, FII and DII cash flows, and a screen on quarterly results. |
| **Scanner** (`/scanner`) | The shortlist with its checks (spread, depth, surveillance, price bands) and a research ranking. |
| **Flow** (`/flow`) | Big Player Radar (unusual buying and selling), peak watch, the Big Player Paper Bot (off), and the order-flow river. |
| **Lab** (`/lab`) | Tests strategies with Indian charges on data they have not seen, promotes the ones that pass, looks for new rules, and cross-checks with QuantConnect LEAN. |
| **Bots** (`/bots`) | Paper SIP and grid bots with their own wallets. |
| **P&L** (`/pnl`) | Both paper books, open and closed trades, charges, what worked, the long-term plan, and the SAME / REVERSE view. |
| **System** (`/system`) | Checks before the start, START ALL and STOP, data providers, limits, the NSE calendar, viewer invitations. |

## Features

**Market data.** FYERS, Upstox, Angel One and Dhan with your own accounts, NSE's public daily files, and Yahoo as a
labelled display fallback that never fills a trade. Each provider has its own request allowance, and one can take over
from another. A missing or old price is shown as missing or old.

**Paper trading**
- Intraday book: ₹2 lakh, long and short, with Zerodha's published intraday leverage, closed before the end of the day.
- Long-term book: ₹10 lakh, long only, a momentum portfolio of up to 12 shares that is reviewed every month.
- Every fill is simulated against the live order book, with Indian charges, partial fills and slippage.
- Limits on open positions, sectors, one company, daily loss and drawdown, plus a stop guard switch.
- A local AI review (Ollama) can refuse a trade and can never start one. Two small classifiers add an opinion that is
  only recorded.
- Rules that were tried and paused stay in the code behind switches in `config/india.json`.

**Research**
- Big Player Radar, peak watch and the further-rise line. They notify only: trading code never reads them, and tests
  check that.
- Big Player Paper Bot: a separate paper experiment that follows the radar's alerts. It is switched off. Its four
  original rules lost 0.18 to 0.30 % per trade after costs over a year of alerts, and the one better rule is unproven.
- Strategy Lab with out-of-sample tests and deflated Sharpe gates, and written studies of the main rules in `docs/`.

**Running it.** Start and stop script, daily login helper, Telegram group bot, keep-awake during market hours, recovery
after a lost connection, read-only viewer links, and a [run guide](docs/RUN_GUIDE.html).

## Install (macOS)

1. Double-click `Install ZILLERS India.command` in this folder. It installs to `~/ZillersIndia`, asks before the large
   optional parts, and then asks for your keys in dialog windows. Running it again upgrades the program and keeps your
   keys, password and data.
2. Open `http://127.0.0.1:8900`.

It needs macOS 11 or newer and Python 3.11 to 3.14 (tested with 3.12). The Python packages are in
[`india_terminal/requirements.txt`](india_terminal/requirements.txt) (numpy, pandas, scipy, pandas-ta-classic), plus
certifi. The automatic paper trading also needs Ollama with the `qwen3:8b` model; the research pages work without it.
Optional: Apple's command line tools for the C++ kernels, OCaml for the second risk check, and LEAN for the cross-check.

Every day, from Terminal:

```bash
~/ZillersIndia/mac/zillers.sh daily     # the broker login, before 09:00
~/ZillersIndia/mac/zillers.sh start     # or: stop, status, open, logs
```

To run it without the installer, use your own Python environment inside this folder:

```bash
python3.12 -m venv venv
venv/bin/python -m pip install -r india_terminal/requirements.txt certifi
venv/bin/python -m india_terminal setup
venv/bin/python -m india_terminal
```

The market databases are not part of the repository. The program downloads its own data on the first start, which takes
about 30 to 60 minutes for 2,000 shares. The Desk's practice days are built once with
`python -m india_terminal.practice build`, from the candle archive and Upstox's 1-minute history (see
[docs/PRACTICE_DESK.md](docs/PRACTICE_DESK.md)).

## Settings

- **Keys** go only into `.env`; [`.env.example`](.env.example) lists the names. The web pages never receive them.
- **Trading rules and limits** are in [`config/india.json`](config/india.json). The paper fleet reads them at START ALL.
- **Calendar.** The program trades only on days its NSE calendar knows. The 2027 holidays have to be added to
  `config/india.json` once NSE publishes them.

## Real orders are off by default

`india_terminal/live_trading.py` is the only code that can send a real order (through FYERS). It does nothing until an
administrator arms it on the Live page with the password, money limits and the word LIVE. It then copies new paper
trades within those limits, protects each one with a stop order at the exchange, and disarms itself on a loss limit, on
three rejected orders in a row, or when the broker's positions do not match. Left disarmed, it sends nothing.

The website listens on this computer only. Viewers can be invited through a second, read-only address.

## Tests

```bash
venv/bin/python -m unittest discover -s tests
```

The tests use temporary folders, need no keys and send no orders. With Node.js installed they also check the practice
engine of the Desk. As of 22 December 2026 one of the 831 tests fails:
`test_close_marks` was written before the second paper book existed, so the total it expects is ₹2 lakh too low.

## Folders

| Folder | Contents |
| --- | --- |
| `india_terminal/` | The program: web server, paper fleet, books, radar, research, and the pages in `static/` |
| `marketscope/`, `native/`, `ocaml/` | Shared calculations: risk gate, C++ kernels, OCaml risk check. This `marketscope` is a small helper package, not Zien Quant's. |
| `config/` | Settings and the NSE calendar |
| `mac/`, `scripts/` | Start and stop, setup, login and refresh helpers |
| `docs/` | Guides and research reports. Some mention files on the author's computer (`~/Documents/finance/…`) that are not included. |
| `tests/` | The tests |

## Licences

The base code carries the MIT licence in [`india_terminal/REFERENCE_LICENSE.txt`](india_terminal/REFERENCE_LICENSE.txt)
(Copyright (c) 2026 Ekanth B S, Zien Organisation). The charts use TradingView's Lightweight Charts under Apache 2.0
([licence](india_terminal/static/assets/LIGHTWEIGHT_CHARTS_LICENSE.txt)).
