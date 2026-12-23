"""NautilusTrader (github.com/nautechsystems/nautilus_trader): event-driven backtest on NSE bars.

The bars are replayed through Nautilus' Rust-core BacktestEngine for an NSE equity (INR cash account, 0.05 tick,
lot 1). A long-only EMA-crossover strategy built on Nautilus' own indicators sends market orders on a bar's close;
the engine fills them on the following bar, charges the NSE delivery rate as a taker fee and keeps its own
portfolio accounting. This is the research-to-live engine design the library is known for. Run with
work/frameworks-venv.
"""
from decimal import Decimal

import engine_io


def run(job):
    import nautilus_trader
    from nautilus_trader.backtest.engine import BacktestEngine, BacktestEngineConfig
    from nautilus_trader.config import LoggingConfig, StrategyConfig
    from nautilus_trader.indicators import ExponentialMovingAverage
    from nautilus_trader.model.currencies import INR
    from nautilus_trader.model.data import Bar, BarType
    from nautilus_trader.model.enums import AccountType, OmsType, OrderSide, TimeInForce
    from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
    from nautilus_trader.model.instruments import Equity
    from nautilus_trader.model.objects import Money, Price, Quantity
    from nautilus_trader.trading.strategy import Strategy

    symbol = job["symbol"]
    fast_n, slow_n = int(job["params"].get("fast", 20)), int(job["params"].get("slow", 50))
    cash = float(job["params"].get("cash", 100000))
    fee = Decimal(str(round(float(job["fee_per_side"]), 8)))
    df = engine_io.frame(job)
    venue = Venue("NSE")
    instrument = Equity(instrument_id=InstrumentId(Symbol(symbol), venue), raw_symbol=Symbol(symbol), currency=INR,
                        price_precision=2, price_increment=Price.from_str("0.05"), lot_size=Quantity.from_int(1),
                        ts_event=0, ts_init=0, maker_fee=fee, taker_fee=fee)
    bar_type = BarType.from_str(f"{symbol}.NSE-1-DAY-LAST-EXTERNAL")
    # Build bars directly (BarDataWrangler cannot read pandas 3 copy-on-write arrays). Nautilus timestamps a bar when
    # it is complete, so each NSE daily bar is stamped at that session's close (open time + 6 h 15 m).
    close_ns = 22_500 * 1_000_000_000
    bars = [Bar(bar_type, Price(round(b["o"], 2), 2), Price(round(max(b["h"], b["o"], b["c"]), 2), 2),
                Price(round(min(b["l"], b["o"], b["c"]), 2), 2), Price(round(b["c"], 2), 2),
                Quantity(max(float(b["v"]), 1.0), 0), int(b["t"]) * 1_000_000_000 + close_ns,
                int(b["t"]) * 1_000_000_000 + close_ns) for b in job["bars"]]

    class LongOnlyEmaCrossConfig(StrategyConfig, frozen=True):
        fast: int = 20
        slow: int = 50

    class LongOnlyEmaCross(Strategy):
        def __init__(self, config):
            super().__init__(config)
            self.fast = ExponentialMovingAverage(config.fast)
            self.slow = ExponentialMovingAverage(config.slow)
            self.was_above = None

        def on_start(self):
            self.register_indicator_for_bars(bar_type, self.fast)
            self.register_indicator_for_bars(bar_type, self.slow)
            self.subscribe_bars(bar_type)

        def on_bar(self, bar):
            if not (self.fast.initialized and self.slow.initialized):
                return
            above = self.fast.value > self.slow.value
            flat = self.portfolio.is_flat(instrument.id)
            if above and self.was_above is False and flat:
                qty = int(cash * 0.98 // float(bar.close))      # whole shares, leave room for charges
                if qty >= 1:
                    self.submit_order(self.order_factory.market(instrument.id, OrderSide.BUY,
                                                                Quantity.from_int(qty), time_in_force=TimeInForce.DAY))
            elif not above and self.was_above and not flat:
                self.close_all_positions(instrument.id)
            self.was_above = above

        def on_stop(self):
            self.close_all_positions(instrument.id)

    engine = BacktestEngine(BacktestEngineConfig(logging=LoggingConfig(log_level="ERROR", bypass_logging=True)))
    engine.add_venue(venue=venue, oms_type=OmsType.NETTING, account_type=AccountType.CASH,
                     starting_balances=[Money(cash, INR)], base_currency=INR)
    engine.add_instrument(instrument)
    engine.add_data(bars)
    engine.add_strategy(LongOnlyEmaCross(LongOnlyEmaCrossConfig(fast=fast_n, slow=slow_n)))
    engine.run()

    account = engine.trader.generate_account_report(venue)
    positions = engine.trader.generate_positions_report()
    fills = engine.trader.generate_order_fills_report()
    balance = float(str(account["total"].iloc[-1]).split()[0]) if len(account) else cash
    trades = []
    for _, p in positions.iterrows():
        pnl = str(p.get("realized_pnl", "0 INR")).split()[0]
        trades.append({"opened": str(p.get("ts_opened"))[:10], "closed": str(p.get("ts_closed"))[:10],
                       "qty": float(str(p.get("peak_qty", 0)).split()[0] or 0),
                       "entry": float(p.get("avg_px_open") or 0), "exit": float(p.get("avg_px_close") or 0),
                       "pnl_inr": float(pnl or 0)})
    commissions = 0.0
    if len(fills) and "commissions" in fills:
        for c in fills["commissions"]:
            for part in (c if isinstance(c, list) else [c]):
                try:
                    commissions += float(str(part).split()[0])
                except ValueError:
                    pass
    stats = {}
    try:
        # P&L statistics only: Nautilus' returns statistics cover days in a position, which overstates a losing run.
        stats = {k: v for k, v in engine.portfolio.analyzer.get_performance_stats_pnls(INR).items()}
    except Exception:
        pass
    engine.dispose()
    wins = [t for t in trades if t["pnl_inr"] > 0]
    gross_win = sum(t["pnl_inr"] for t in wins)
    gross_loss = -sum(t["pnl_inr"] for t in trades if t["pnl_inr"] < 0)
    return {
        "engine": "NautilusTrader", "version": nautilus_trader.__version__,
        "strategy": f"Long-only EMA {fast_n}/{slow_n} crossover", "symbol": symbol, "bars": len(df),
        "from": int(df.index[0].timestamp()), "to": int(df.index[-1].timestamp()),
        "starting_cash": cash, "ending_balance": balance, "total_return": balance / cash - 1,
        "buy_hold": float(df["close"].iloc[-1] / df["open"].iloc[1] - 1),
        "orders_filled": int(len(fills)), "trades": trades[-30:], "trade_count": len(trades),
        "win_rate": len(wins) / len(trades) if trades else None, "commissions_inr": commissions,
        "profit_factor": gross_win / gross_loss if gross_loss else None,
        "fee_per_side": float(fee), "stats": {str(k): (float(v) if isinstance(v, (int, float)) else str(v)) for k, v in stats.items()},
    }


if __name__ == "__main__":
    engine_io.main(run)
