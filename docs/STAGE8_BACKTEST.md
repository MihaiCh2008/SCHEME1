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

**Why the bot loses (8c, research only)** — `python -m scheme1.backtest.study --pools backtest_pools.txt --days 60`
- For every candle the bot could buy on: the combined score, exactly as the desk computes it, and what a buy at the next open made 30, 60 and 120 minutes later, before costs. If a higher score doesn't bring a higher return, no buy threshold can help.
- Four rule variants through the real desk (current rules, entry bar 0.5, no early exit on the score, both), with the 20% drawdown stop and the 5% daily limit off so each runs the whole period. Nothing in the strategy changes without the user.
- The 95% ranges count each pool-day as one block: candles next to each other share most of their future.

**Metrics** (`scheme1.backtest.metrics`): closed trades, win rate, return on the sleeve, max drawdown, profit factor, average trade with a 95% range, exits by reason, time in the market, fees, buy-and-hold for context. **Fewer than 30 trades = "too few trades to judge"**, and no 95% range is given. First half vs second half shows whether a result holds over time.

**A check of the backtester itself:** on random prices with no trend, the strategy must lose about its costs. It does (test `test_on_random_prices_the_strategy_loses_about_its_costs`). A backtester that finds profit in noise would be broken.

## 2. Results

### 8a. The bot strategy on 60 days of history

Run on 2026-12-07: 8 Oct 19:35 → 7 Dec 19:35 UTC, the 14 pools in `backtest_pools.txt` (big Solana memecoins), 5-minute candles (about 17,000 per pool; 31 with data issues in all). 249 candle requests, about 70 minutes, because GeckoTerminal allowed only about 3.5 calls a minute. The bot sleeve starts with 500 USD. Details: `backtest_results/backtest_20261207_1935_60d.json` (git-ignored).

**The market:** all 14 coins fell in these 60 days, by 34% to 59% (buy and hold).

| Run | Pools | Trades | Won | Return | Average trade (95% range) | Profit factor | 20% drawdown stop on |
| --- | --- | --- | --- | --- | --- | --- | --- |
| All pools, current rules (jump limit off) | 14 | 324 | 16.7% | −20.1% | −0.94% (−1.08% to −0.81%) | 0.21 | 5 Nov (day 28) |
| All pools, jump limit 2% | 14 | 324 | 16.7% | −20.1% | the same | 0.21 | 5 Nov |
| All pools, jump limit 5% | 14 | 324 | 16.7% | −20.1% | the same | 0.21 | 5 Nov |
| Holder rule b | Fartcoin, BOME | 260 | 15.8% | −20.1% | −1.17% (−1.34% to −1.00%) | 0.18 | 6 Dec (day 59) |
| Holder rule c | Fartcoin, BOME, USELESS | 286 | 19.2% | −20.1% | −1.01% (−1.20% to −0.82%) | 0.27 | 9 Nov (day 32) |

What it means:
- **The bot loses money.** Every run lost 20% of its sleeve and was then stopped by the 20% drawdown limit (no new buys until a person looks). The average trade lost about 1%, and the whole 95% range is below zero: this is not bad luck.
- **The loss is the trading costs.** A round trip costs about 1% (0.25% fee and 0.25% slippage on the buy and on the sell). Before costs, the 324 trades made about **+6 USD** (+1.3% of the sleeve, +0.06% a trade; estimate: costs = 2 × the 53.42 USD of fees, since slippage is the same 0.25%). The signals are about as good as a coin flip, and the costs turn that into a loss. The random-price check in section 1 behaves the same way.
- Most trades end early: 262 of 324 because the score fell to 0 (exit "signal"), 58 at the stop, only 4 at the +5% take profit. Average hold 69 minutes; the bot held something 10% of the time.
- 16,007 of the 239,119 decisions were buy signals. The order limits (20 orders a day, 15 minutes between orders on one coin) refused 5,505 of them; the bot made about 11 trades a day.
- Every pool lost money. The most: USELESS −20.5 USD, TRUMP −19.4, PENGU −12.7, BONK −12.5.
- First half vs second half can't be compared here: the drawdown stop came on day 28, so every trade was in the first half. The study (8c) runs without the stops for this reason.

**Holder rule b vs c (the user's reminder, D21).** Which pools may trade is decided with today's holder data (no holder history exists):

| Rule | Pools that pass today | Lost 20% after | Same 31 days for both (8 Oct → 9 Nov) |
| --- | --- | --- | --- |
| b: top 10 wallets ≤ 30%, exchange wallets left out | Fartcoin, BOME | 59 days | −11.0% (150 trades) |
| c: top 10 wallets ≤ 40% | Fartcoin, BOME, USELESS | 32 days | −20.1% (286 trades) |

**c doesn't make more money: it loses about twice as fast.** The one extra coin it lets in, USELESS, made 166 trades and lost 63 USD. When every trade loses on average, more coins only mean more losing trades. **Keep b.** If a later strategy makes money per trade, c is worth testing again: then more coins would mean more winning trades.

**Price-jump limit on buys (D20): off, 2% or 5%.** No difference at all: the same 324 trades. On 5-minute candles of these pools, the next open was never 2% or more above the decision price. So buying on FOMO with no limit (the user's choice) cost nothing here. **Keep it off.**
