# What ZILLERS India takes from Qanat

[Qanat](https://github.com/fidetolabs/qanat) (MIT, fidetolabs) is an investment-research data platform: point-in-time
metrics from company filings, served to AI agents. ZILLERS India takes only its core guarantees. None of its code is
copied; the ideas are re-implemented for NSE.

| Qanat idea | In ZILLERS India |
|---|---|
| **Every row carries both dates** (the period it covers + the day it became public) | `india_terminal/fundamentals.py` stores each quarterly result with its period **and** NSE's broadcast timestamp, parsed from the filing's own XBRL (legacy feed up to Dec 2024, Integrated Filing feed from 2025). Only original filings are kept, never revisions. Every number links to its filing. |
| **Reads are "as of" a date** | `as_of()` returns only what was public then. **Markets → Point-in-time screen** (e.g. `pe<30, profit_yoy>0.15` as of any date) and the new **PEAD** Lab candidate (`rs_pead`: reacts on the first session after the broadcast) both rely on it. |
| **Metrics as formulas, screen with clauses** | TTM EPS, P/E, revenue/profit growth year on year, TTM net margin. EPS is restated for splits and bonuses after publication, so P/E matches split-adjusted prices. |
| **A universe without membership dates flatters every screen** | The framework's new default universe is **top 20/40 by liquidity at each rebalance** (`framework.pit_members`), not today's list. |

**Not taken**, because it isn't needed here: Qanat's DAG and transform engine, lineage graph, project/YAML system,
scheduler, MCP server, and the SEC/EDGAR and 10-K parsers. ZILLERS already has its own pipeline, and US filings don't
apply to NSE.

**Order Flow River** (`/flow`, `india_terminal/orderflow.py`) is a new page:

- **Buyer- vs seller-initiated volume as streams.** Each bar's volume is split by bulk volume classification
  (Easley, López de Prado & O'Hara, 2012).
- **Under the streams:** cumulative delta and VPIN (order-flow toxicity).
- **Market river:** net rupee flow by sector or stock across the 60 most liquid names.
