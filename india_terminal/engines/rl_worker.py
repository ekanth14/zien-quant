"""TensorTrade (github.com/tensortrade-org/tensortrade) + Stable-Baselines3 PPO: a reinforcement-learning agent on
NSE bars.

The TensorTrade environment holds an INR cash wallet and a stock wallet on a simulated "NSE" exchange charging the
NSE delivery rate. Features at step t use bars up to t only (log return, 5/20-bar momentum, RSI 14, 20-bar
volatility, distance from EMA 20/50). TensorTrade fills at the current step's price, so that price stream is the
NEXT bar's open: decide on the close of t, fill at the open of t+1 (no lookahead). The agent (buy-sell-hold actions,
position-based-return reward) is trained on the first 70 % of bars and then trades the last 30 % once, unseen,
against buy-and-hold over the same bars. Run with work/rl-venv.
"""
import numpy as np

import engine_io


def features(df):
    c = df["close"]
    lr = np.log(c).diff()
    delta = c.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rsi = 100 - 100 / (1 + gain / loss.replace(0, np.nan))
    f = {"lr": lr, "mom5": c / c.shift(5) - 1, "mom20": c / c.shift(20) - 1, "rsi": (rsi - 50) / 50,
         "vol20": lr.rolling(20).std() * np.sqrt(252),
         "ema20": c / c.ewm(span=20, adjust=False).mean() - 1, "ema50": c / c.ewm(span=50, adjust=False).mean() - 1}
    return {k: v.fillna(0.0).clip(-5, 5) for k, v in f.items()}


def make_env(df, feats, fee, symbol, window, cash=100000.0):
    import tensortrade.env.default as default
    from tensortrade.feed.core import DataFeed, Stream
    from tensortrade.oms.exchanges import Exchange, ExchangeOptions
    from tensortrade.oms.instruments import Instrument
    from tensortrade.oms.services.execution.simulated import execute_order
    from tensortrade.oms.wallets import Portfolio, Wallet

    inr = Instrument("INR", 2, "Indian rupee")
    stock = Instrument(symbol[:12], 0, symbol)
    fill = df["open"].shift(-1).ffill().tolist()            # price at t = open of t+1
    price = Stream.source(fill, dtype="float").rename(f"INR/{stock.symbol}")
    nse = Exchange("nse", service=execute_order, options=ExchangeOptions(commission=fee))(price)
    cash_w, stock_w = Wallet(nse, cash * inr), Wallet(nse, 0 * stock)
    portfolio = Portfolio(inr, [cash_w, stock_w])
    feed = DataFeed([Stream.source(list(v.values), dtype="float").rename(k) for k, v in feats.items()])
    action = default.actions.BSH(cash=cash_w, asset=stock_w)
    reward = default.rewards.PBR(price=price)
    action.attach(reward)
    env = default.create(portfolio=portfolio, action_scheme=action, reward_scheme=reward, feed=feed,
                         window_size=window, max_allowed_loss=0.95)
    return env, portfolio, stock_w


def gym_env(env):
    """Stable-Baselines3 needs the gymnasium API; wrap older gym-style TensorTrade environments."""
    import gymnasium
    if isinstance(env, gymnasium.Env):
        return env
    from shimmy import GymV26CompatibilityV0
    return GymV26CompatibilityV0(env=env)


def episode(model, env, portfolio, stock_w):
    obs, _ = env.reset()
    worth, held, trades, last_pos, done = [], 0, 0, 0, False
    while not done:
        act, _ = model.predict(obs, deterministic=True)
        obs, _, terminated, truncated, _ = env.step(act)
        done = terminated or truncated
        pos = 1 if float(stock_w.total_balance.size) > 0 else 0
        trades += pos != last_pos
        held += pos
        last_pos = pos
        worth.append(float(portfolio.net_worth))
    return worth, trades, held / max(1, len(worth))


def run(job):
    from stable_baselines3 import PPO
    import tensortrade

    df = engine_io.frame(job)
    df = df.iloc[:-1]                                         # the last bar has no next open to fill at
    p = job.get("params", {})
    window, steps = int(p.get("window", 10)), int(p.get("timesteps", 20000))
    fee = float(job["fee_per_side"])
    split = int(len(df) * 0.7)
    feats = features(df)
    train = df.iloc[:split]
    test = df.iloc[split - window:]                           # warm-up rows only feed the observation window
    tr_env, tr_pf, tr_w = make_env(train, {k: v.iloc[:split] for k, v in feats.items()}, fee, job["symbol"], window)
    te_env, te_pf, te_w = make_env(test, {k: v.iloc[split - window:] for k, v in feats.items()}, fee, job["symbol"], window)
    tr_env, te_env = gym_env(tr_env), gym_env(te_env)
    model = PPO("MlpPolicy", tr_env, seed=7, verbose=0, n_steps=256, batch_size=64, learning_rate=3e-4)
    model.learn(total_timesteps=steps)
    train_worth, _, _ = episode(model, tr_env, tr_pf, tr_w)
    test_worth, test_trades, exposure = episode(model, te_env, te_pf, te_w)
    test_ret = test_worth[-1] / 100000.0 - 1 if test_worth else None
    bh = float(df["close"].iloc[-1] / df["open"].iloc[split] - 1)
    verdict = ("The agent beat buy-and-hold on bars it never saw, once, on one stock: encouraging but not evidence of skill."
               if test_ret is not None and test_ret > bh else
               "The agent did not beat buy-and-hold on unseen bars. That is the usual outcome for RL on daily prices after charges.")
    return {"engine": "TensorTrade + Stable-Baselines3 PPO", "version": getattr(tensortrade, "__version__", "dev"),
            "strategy": "PPO agent, buy/sell/hold, position-based-return reward", "symbol": job["symbol"],
            "bars": len(df), "from": int(df.index[0].timestamp()), "split_at": int(df.index[split].timestamp()),
            "to": int(df.index[-1].timestamp()), "timesteps": steps, "window": window, "fee_per_side": fee,
            "train_return": train_worth[-1] / 100000.0 - 1 if train_worth else None,
            "test_return": test_ret, "test_buy_hold": bh, "test_trades": int(test_trades), "test_exposure": exposure,
            "test_net_worth": test_worth[::max(1, len(test_worth) // 150)], "verdict": verdict}


if __name__ == "__main__":
    engine_io.main(run)
