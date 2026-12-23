# Research workstation

Daily-bar research for NSE stocks. It is adapted from the ZILLERS *Algorithms & Decision Architecture* reference and extended with more analytics.
Research and paper planning only: nothing here places orders.

## Pages

| Page (sidebar) | Route | What it answers |
|---|---|---|
| Daily screener | `#screener` | Which stocks in my universe qualify today? Shows the top 5 eligible names. |
| Stock research → Decision | `#desk` | BUY / HOLD / SELL from 4 weighted rules, with paper book, risk panel and permutation scoreboard |
| Stock research → Analytics | `#desk` tab | Volatility, GARCH forecast, tail risk, beta vs NIFTY, Hurst/ADF/variance ratio, Monte Carlo, seasonality |
| Stock research → Strategies | `#lab` | 25 strategies vs buy-and-hold and random timing, plus Deflated Sharpe and walk-forward |
| Stock research → Trade plan | `#desk` tab | Shares to buy under a risk budget, position cap and liquidity cap, checked by the OCaml shadow gate |
| Portfolio risk | `#portfolio` | Correlation map, market-factor share, and four weightings (equal, inverse-vol, min-variance, risk parity) |

## Modules and API

| Module | Endpoint | Notes |
|---|---|---|
| `marketscope/action_desk.py` | `/api/desk`, `/api/desk/scan` | Yahoo candles, indicators, rule models, PM, paper book, scoreboard, scanner |
| `marketscope/quant_analytics.py` | `/api/analytics` | Per-stock analytics; NIFTY 50 (`^NSEI`) is the benchmark |
| `marketscope/strategy_lab.py` | `/api/lab` | Strategies, PSR/DSR, walk-forward, Monte-Carlo drawdown |
| `marketscope/portfolio.py` | `/api/portfolio?symbols=A,B,…` | Ledoit-Wolf covariance, weightings, PCA |
| `marketscope/risk_gate.py` | `/api/plan?symbol=&capital=&risk_pct=&atr_mult=&reward_mult=` | Pre-trade gate, OCaml shadow, Kelly |
| `marketscope/native.py` | `/api/engine` | C++ bridge with Python fallback |

Every endpoint accepts `interval=1h|1d|1wk`. Results are cached for 5 minutes. Short history returns `422 INSUFFICIENT_DATA`; nothing is estimated in its place.

## Formulas added

* **Volatility:** close-to-close; Parkinson `σ² = mean(ln(H/L)²)/(4 ln 2)`; Garman-Klass `½ln(H/L)² − (2ln2−1)ln(C/O)²`; Rogers-Satchell; Yang-Zhang (overnight + open-close + RS); EWMA with λ = 0.94. Squeeze when GK20/GK120 < 0.65.
* **GARCH(1,1):** `σ²ₜ = ω + αε²ₜ₋₁ + βσ²ₜ₋₁`, fitted by maximum likelihood with variance targeting (Nelder-Mead). Forecasts revert to the long-run level at rate α+β.
* **Tail risk:** historical, normal and Cornish-Fisher VaR; CVaR; Ulcer index, Sortino, Calmar, Omega, tail ratio, longest drawdown.
* **CAPM vs NIFTY:** beta, annual alpha, R², tracking error, information ratio, up/down capture, rolling 63-bar beta.
* **Statistical character:** Hurst (rescaled range), ADF t-stat with 1 lag, Lo-MacKinlay variance ratio VR(5), autocorrelation lags 1–5, Ljung-Box Q(5), ADX/DI, mean-reversion half-life.
* **Monte Carlo:** 4,000 IID-bootstrap paths of one year; percentiles of return and max drawdown.
* **Strategy validation:**
  * Probabilistic Sharpe `Φ((SR−SR*)√(n−1)/√(1−γ₃SR+(γ₄−1)SR²/4))`.
  * Deflated Sharpe, where SR* is the expected best Sharpe of N unskilled trials.
  * Trade-order shuffle (95th-percentile drawdown).
  * Expanding-window walk-forward selection, with efficiency = OOS mean ÷ IS mean.
* **Portfolio:** Ledoit-Wolf shrinkage toward μI; minimum variance by projected gradient (long-only, ≤ 25%); equal risk contribution by fixed-point iteration; diversification ratio; effective N = 1/Σw².
* **Trade gate:**
  * Size = min(risk budget ÷ (stop distance + round-trip fees), 15% of capital ÷ price, 1% of 20-day turnover ÷ price).
  * Rejects a stop under 0.5% or over 20%, reward:risk under 1.5, 5+ open positions, or a 3% daily loss.

New strategies: 52-week-high momentum, absolute 12-1 momentum, ADX trend, triple EMA, Chandelier, Turtle 55/20, NR7, inside bar, Bollinger-Keltner squeeze, z-score reversion, stochastic cross, internal bar strength.

## C++ and OCaml

**C++ (`native/quant_kernels.cpp`)** runs the hot loops: permutation tests, random-timing tests, bootstrap Monte Carlo, trade-order shuffle, Hurst and the GARCH likelihood.
The Python mirrors in `native.py` use the same splitmix64 generator. `tests/test_native_kernels.py` checks that native results are bit-identical to them.
On this machine the desk dropped from ~2.9 s to ~0.03 s and the lab from ~1.8 s to ~0.07 s.

```bash
python scripts/build_native.py
```

It uses MSVC on Windows (found automatically) and g++/clang++ elsewhere. Without a build, or when Windows blocks the DLL, the app falls back to Python. Set `ZIEN_NATIVE=0` to force the fallback.

**OCaml (`ocaml/risk_gate/risk_gate.ml`)** is an independent second risk gate. It uses only the standard library.
When Rust has approved and sized a paper order, OCaml tests the limits again before anything is written. It can block the order (`OCAML_GATE`), never approve one or change its size. The journal notes *agree*, *blocked* or *unavailable* with each decision; when it is not built, Rust's decision stands. Before that, Rust itself tests the finished order once more in whole numbers (`rust/src/limits.rs`, vetoes `LIMIT_...`); `rattle/README.md` says how that file is to be proved. It still evaluates the older trade plans too.

```bash
cd ocaml/risk_gate && ocamlopt -o risk_gate risk_gate.ml
```

`dune build` also works.

**Windows with Smart App Control:** Windows-native OCaml toolchains (opam/Cygwin, DkML) are blocked because their binaries are unsigned. Build inside WSL instead:

```bash
wsl -d Ubuntu -u root -- apt-get install -y ocaml
```

```bash
wsl -d Ubuntu --cd ocaml/risk_gate -- ocamlopt -o risk_gate risk_gate.ml
```

On Windows, `risk_gate.py` sees the Linux (ELF) binary and runs it through `wsl.exe`, which takes about 0.1 s per call. Use `ZIEN_WSL_DISTRO` to choose a distro other than Ubuntu.

CI (`native` job) builds both components on Ubuntu and runs randomised parity tests: 500 plans for the gate, plus exact kernel parity.
