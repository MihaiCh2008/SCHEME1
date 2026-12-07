# Stage 8: Backtesting

_Built and run 2026-12-07. Simulation only._

## 1. How it works

**Bot strategy (8a)** — `python -m scheme1.backtest.cli --pools backtest_pools.txt --days 60`
- Downloads 5-minute candles from GeckoTerminal, 1000 per request, back in time (free API: at least 6 months for 5-minute candles, 30+ days for 1-minute). Checked by the same validator as live data. **Kept in memory only** (D11): every run downloads again.
- Replays every closed candle of every pool, in time order, through the **real paper desk** (`PaperDesk.on_candle`): features, agents, decision, risk engine, broker, ledger. The desk's clock is the candle's close, so a decision fills at the next open: no look-ahead. A test checks that the future never changes the past (the same trades before a cut-off with or without the later data).
- Data status like live: DEGRADED while a gap or an outlier lies within the last 80 candles.
- **Safety:** there is no history of liquidity, holders or mint settings, so today's safety report is used for the whole period (for the holder-rule comparison), or the token is assumed safe (for the other runs).
- Runs in parallel (4 processes), about 1.6 ms per candle.

**Copy trading (8b)** — `python -m scheme1.backtest.copy_cli --traders copy_traders.txt --days 5`
- Downloads the followed wallets' successful transactions (Helius `getTransactionsForAddress`, 10 credits per 100) and parses them like live: only trades the trader signed.
- For each token bought big enough to copy: the pool that traded it at the time (the pump.fun bonding curve until the coin moved to a DEX pool) and its 1-minute candles; today's mint settings; SOL/USDC candles for the trader's own price in USD.
- Replays the trades and the candles through the real desk (`on_trader_trade`, `on_candle`) two ways: **1 minute late** (like the live loop) and **instant** (at the trader's own price).
- Not known for the past, so not checked: the token's liquidity and holders at the time.

**Metrics** (`scheme1.backtest.metrics`): closed trades, win rate, return on the sleeve, max drawdown, profit factor, average trade with a 95% range, exits by reason, time in the market, fees, buy-and-hold for context. **Fewer than 30 trades = "too few trades to judge"**, and no 95% range is given. First half vs second half shows whether a result holds over time.

**A check of the backtester itself:** on random prices with no trend, the strategy must lose about its costs. It does (test `test_on_random_prices_the_strategy_loses_about_its_costs`). A backtester that finds profit in noise would be broken.

## 2. Results

_Filled in below by the runs of 2026-12-07._
