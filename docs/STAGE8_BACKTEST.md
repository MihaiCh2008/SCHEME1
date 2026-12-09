# Stage 8: Backtesting

_Built and run 2026-12-07 and 08. Simulation only._

## 1. How it works

**Bot strategy (8a)** — `python -m scheme1.backtest.cli --pools backtest_pools.txt --days 60`
- Downloads 5-minute candles from GeckoTerminal, 1000 per request, back in time (free API: at least 6 months for 5-minute candles, 30+ days for 1-minute). Checked by the same validator as live data. **Kept in memory only** (D11): every run downloads again.
- Replays every closed candle of every pool, in time order, through the **real paper desk** (`PaperDesk.on_candle`): features, agents, decision, risk engine, broker, ledger. The desk's clock is the candle's close, so a decision fills at the next open: no look-ahead. A test checks that the future never changes the past (the same trades before a cut-off with or without the later data).
- Data status like live: DEGRADED while a gap or an outlier lies within the last 80 candles.
- **Safety:** there is no history of liquidity, holders or mint settings, so today's safety report is used for the whole period (for the holder-rule comparison), or the token is assumed safe (for the other runs).
- Runs in parallel (4 processes), about 1.6 ms per candle.

**Copy trading (8b)** — `python -m scheme1.backtest.copy_cli --traders copy_traders.txt --days 7`
- Downloads the followed wallets' successful transactions (Helius `getTransactionsForAddress`, 10 credits per 100) and parses them like live: only trades the trader signed.
- For each token bought big enough to copy: the pool that traded it at the time (the pump.fun bonding curve until the coin moved to a DEX pool) and its 1-minute candles; today's mint settings; SOL/USDC candles for the trader's own price in USD.
- Replays the trades and the candles through the real desk (`on_trader_trade`, `on_candle`) two ways: **1 minute late** (like the live loop) and **instant** (at the trader's own price).
- A coin nobody trades any more brings no candle. Like the live desk (since 2026-12-09), a copy still held 5 minutes after its 24-hour limit is sold at the last price, and a trader's sell with no candle in the 2 minutes before uses the last price too. (Until 2026-12-09 the rest of a position was sold when the coin's price data ended; the 7-day run 8b used that rule.)
- Also shown: a research run whose sells are not limited by the minute's trading, and **the traders on their own**: what they made on the coins they bought and sold in the period, at their own prices.
- Not known for the past, so not checked: the token's liquidity and holders at the time.
- A long run is safe against a machine restart: `--save-trades FILE`, then `--load-trades FILE --cache FILE2` (downloads kept at most 24 hours, D11).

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

### 8b. Copying the four traders for 7 days

Run on 2026-12-07: 30 Nov 19:53 → 7 Dec 19:53 UTC. The 4 wallets made 747 trades; 192 coins were bought big enough to copy (0.1 SOL or $10). Prices: 1-minute candles of each coin's pool and of SOL/USDC (GeckoTerminal, about 330 requests), mint settings from Helius (190 requests). The copy sleeve starts with 500 USD and puts 5% into each copy. Costs: 1% fee and 1% slippage on each side, so a round trip costs about 4%. Details: `backtest_results/copy_backtest_20261207_1953_7d.json` (git-ignored).

**Two problems found and fixed first.** The first run copied only 4 trades, all on the first evening:
- **Bug in the desk:** the daily loss limit compared each buy with the equity at the start of the last day on which a candle or a fill had come. A copy position in a coin nobody traded any more brought no candles, so for 6 days every buy was refused as "more than 5% lost today". Now every trader trade starts the new UTC day too (test `test_the_daily_loss_limit_starts_again_on_a_new_day_without_any_candle`). The live desk could hit this when only the copy sleeve trades.
- **In the backtest:** a stop on a nearly dead coin can sell only 5% of each minute's trading (D19), a few cents a minute, and the coin's price data ended before it was done. Now the rest is sold at the last price when the data ends (8 positions in the main run).

| Run | Trades | Won | Return in 7 days | Average trade (95% range) | Before costs | Max drawdown |
| --- | --- | --- | --- | --- | --- | --- |
| **1 minute late (like live)** | 100 | 25% | **−15.4%** | −2.9% (−11.1% to +5.3%) | +2.8% | 20.8% |
| 1 minute late, sells not limited by trading (research) | 117 | 25% | −7.9% | −1.1% (−7.8% to +5.6%) | +14.6% | 17.4% |
| Instant, at the trader's own price (not reachable) | 74 | 54% | +332% | +43% (+18% to +68%) | +383% | 28.3% |

| Trader | Buys seen | Copied 1 minute late (closed) | Won | Our profit | The trader on their own: coins bought and sold in the 7 days |
| --- | --- | --- | --- | --- | --- |
| trader1 | 174 | 50 | 10 | +30 USD | 106 coins, 43 won, **−10.9%** (−3,826 USD on 35,007) |
| trader2 | 27 | 4 | 2 | −3 USD | 4 coins, −0.1% |
| trader3 | 119 | 39 | 12 | −83 USD | 64 coins, 18 won, **−15.0%** (−4,683 USD on 31,172) |
| trader4 | 11 | 7 | 1 | −21 USD | 2 coins, +12.1% |

What it means:
- **Copying them one minute late lost money:** −15% of the copy sleeve in one week, and 3 of 4 copies lost. The risk limits did their job: the daily loss limit refused 65 buys and the 20% drawdown limit 25. Before costs the copies made about +3%; at about 4% a round trip, the costs turn that into a clear loss.
- **The traders themselves lost money this week.** On the coins they bought and sold in these 7 days, trader1 lost 11% and trader3 15% of what they spent, at their own prices and with no delay. trader2 and trader4 closed too few coins to judge. Copying can't do better than the trader's own entries.
- **"Instant" can't be reached.** It buys at the trader's exact price. trader1 often buys at the very first price of a new coin (1 SOL for about 34 million tokens: the start of a pump.fun curve). In 32 of the 74 instant copies the price was already 25% or more higher by the end of that same minute. Those 32 made all the instant profit (+2,048 USD); the other 42 lost 387 USD. A copy bot only sees a buy after it happened, so it pays the higher price. What a bot reacting within one second would get can't be measured with 1-minute candles.
- trader1's copies made +30 USD on 50 trades: too few and too spread out to tell from luck. trader3's copies lost 83 USD on 39 trades.
- First half vs second half (1 minute late): 55 trades and −4.7%, then 45 trades and −11.2%. No steady edge.
- **The 5% volume limit hurts copies.** In a thin pump.fun minute a stop can sell almost nothing while the price keeps falling. Without the limit (research run) the loss is about half. Copy buys and the trader's sells already have no such limit (D23); stops still do. Changing that is a broker rule (D19), so it needs the user's OK.
- Exits (1 minute late): 76 stops, 19 trader sells, 5 time limits. Buys not copied: 65 daily loss limit, 57 order limits (20 a day, 15 minutes per coin), 40 no price history, 25 drawdown limit, 23 failed mint checks, 17 already holding the coin, 8 other.
- Liquidity at the time is unknown, so this test copied coins the live desk refuses (under $5k liquidity). Example: FJm6Fg…pump, whose only listed DEX pool held almost nothing. GeckoTerminal also doesn't list every pool: the trader's $610 buy of that coin isn't in its candles.

### 8c. Why the bot loses: does the score predict the price?

Same 60 days and 14 pools: 236,121 candles with a score (candles with a data issue in the last 80 left out). For each one: the combined score, exactly as the desk computes it, and what a buy at the next open made 30, 60 and 120 minutes later, before costs. The 95% ranges count each pool-day as one block. Details: `backtest_results/study_20261207_1935_60d.json` (git-ignored).

| Combined score | Candles | Return 60 minutes later (95% range) | Beat the ~1% cost |
| --- | --- | --- | --- |
| −1.00 to −0.35 (most bearish) | 48,745 | +0.035% (−0.004% to +0.073%) | 15.7% |
| −0.35 to 0.00 | 78,448 | −0.035% | 11.5% |
| 0.00 to +0.20 | 43,570 | −0.057% | 10.3% |
| +0.20 to +0.35 | 27,239 | −0.073% | 11.0% |
| +0.35 to +0.50 (the bot buys from here) | 20,472 | −0.098% | 11.5% |
| +0.50 to +0.65 | 13,477 | −0.091% | 13.9% |
| +0.65 to +1.00 (most bullish) | 4,170 | −0.185% (−0.289% to −0.081%) | 16.8% |

| Rule variant (all 14 pools, safety assumed, drawdown and daily stops off) | Trades | Won | Return | Average trade (95% range) | Before costs |
| --- | --- | --- | --- | --- | --- |
| Current rules | 712 | 15.3% | −43.4% | −1.10% (−1.19% to −1.01%) | −3.2% |
| Entry bar 0.5 instead of 0.35 | 708 | 16.0% | −44.0% | −1.07% (−1.18% to −0.97%) | −1.4% |
| No early exit when the score falls to 0 | 811 | 18.1% | −48.8% | −1.13% (−1.23% to −1.04%) | −3.8% |
| Both | 750 | 18.0% | −47.0% | −1.10% (−1.21% to −0.99%) | −2.8% |

What it means:
- **The score doesn't predict the price.** A higher score came before a slightly *lower* return, not a higher one (rank correlation −0.08, the same in both halves). The differences are tiny: at most 0.2% after an hour, while a round trip costs about 1%. On average every candle was followed by −0.04% an hour (the market fell); the most bearish scores did a little better than that, the most bullish a little worse.
- On the candles where the bot buys, the next hour made −0.04% on average (95% range −0.09% to +0.01%): nothing to pay the 1% cost with. First half +0.02%, second half −0.10%.
- **No tested rule change helps.** All four variants lose about 1.1% a trade: the cost plus a little. A higher entry bar or no early exit only changes which trades are made. Every variant lost in both halves of the period.
- So no threshold or exit tweak can fix the bot. It needs a signal that predicts moves bigger than the cost, which is a new strategy idea for the user to decide on.

### 8d. New signal ideas for the bot (written down before any result, 2026-12-08)

The user asked for a new signal after 8c. To avoid fooling ourselves, the ideas and the rule for judging them are fixed here **before** any of them was run on the data:

| Idea | Buy when (at a 5-minute close) | Why it could work |
| --- | --- | --- |
| A dip | the price fell at least 4%, 7% or 10% in the last hour | memecoins overshoot on panic and bounce |
| B dip + volume | as A (4% or 7%), and the last hour traded at least twice the 4-hour average | real selling pressure that runs out |
| C breakout | the close is above the highest price of the 4 hours before, with the last hour's volume 1.5× or 3× the 4-hour average | FOMO waves keep going |
| D volume spike | one candle trades 5× or 10× the 4-hour average and closes 1%+ up | a buyer wave starting |
| E pullback in an uptrend | the price is above its 24-hour average and RSI(14) ≤ 35 or ≤ 25 | buy a short dip inside a rise |
| Baseline | a buy every hour, no signal | must lose about the costs |

- Same data as 8a/8c (14 pools, 60 days, 5-minute candles), split in two: **TRAIN** = the first 30 days, **TEST** = the last 30.
- Each trade uses the user's exits (D16, D17): take profit +5%, stop 3% under the entry then 2% under the highest price, 2-hour limit; costs as the desk (0.25% slippage and 0.25% fee each side). One position per pool, 15 minutes between trades, no buy after a data issue in the last 80 candles.
- **The rule:** the idea that makes the most after costs per trade on TRAIN (with at least 30 trades) is the only candidate. It passes only if, on TEST, it also makes money after costs per trade, with at least 30 trades and on at least half of the pools that traded. Only then is it run through the real desk on both halves, and it becomes the bot's strategy only if that holds too (a DECISIONS entry).
- Script: kept outside the repository with the data (D11); its results are copied here.

**Result (run 2026-12-08 on the plan above, unchanged):**

| Idea | TRAIN trades | TRAIN after costs (95% range) | TEST trades | TEST after costs (95% range) | TEST before costs |
| --- | --- | --- | --- | --- | --- |
| A dip 4% in 1 hour | 145 | −1.00% (−1.31% to −0.70%) | 237 | −0.63% (−0.88% to −0.38%) | +0.37% |
| A dip 7% in 1 hour | 22 (too few) | −0.94% | 43 | −0.29% (−0.78% to +0.20%) | +0.71% |
| A dip 10% in 1 hour | 5 (too few) | −1.74% | 29 (too few) | +0.06% | +1.06% |
| B dip 4% + volume | 82 | −1.04% (−1.39% to −0.70%) | 102 | −0.52% (−0.83% to −0.21%) | +0.48% |
| B dip 7% + volume | 18 (too few) | −0.46% | 31 | −0.11% (−0.62% to +0.39%) | +0.89% |
| C breakout, volume ×1.5 | 459 | −1.02% (−1.14% to −0.89%) | 472 | −1.12% (−1.25% to −0.98%) | −0.12% |
| C breakout, volume ×3 | 46 | −1.35% (−1.78% to −0.93%) | 47 | −1.00% (−1.56% to −0.44%) | −0.01% |
| D spike ×5 and +1% | 254 | −1.27% (−1.46% to −1.07%) | 286 | −1.22% (−1.41% to −1.03%) | −0.23% |
| D spike ×10 and +1% | 126 | −1.21% (−1.47% to −0.95%) | 118 | −0.98% (−1.35% to −0.62%) | +0.01% |
| **E uptrend + RSI ≤ 35** | 180 | **−0.95%** (−1.12% to −0.78%) | 230 | **−1.03%** (−1.19% to −0.86%) | −0.03% |
| E uptrend + RSI ≤ 25 | 7 (too few) | −0.73% | 22 (too few) | −0.49% | +0.51% |
| Baseline: a buy every hour | 3,392 | −1.10% (−1.14% to −1.06%) | 3,973 | −1.05% (−1.09% to −1.01%) | −0.06% |

What it means:
- **No idea made money after costs in the first 30 days.** By the rule, the candidate is the least bad one with 30+ trades: E (uptrend + RSI ≤ 35, −0.95% a trade). On TEST it lost −1.03% a trade, so **it fails. The bot keeps its current rules.**
- Before costs almost every idea is close to zero, like the bot's own signal in 8c and the baseline that buys every hour (−0.1%). A round trip costs about 1%, and on these coins the moves inside 2 hours are too small to pay for it.
- **Worth watching, not proven:** buying after a big fall (A and B with 7% or 10%) was the least bad, and in the last 30 days it made +0.7% to +1.1% a trade before costs. But in the first 30 days the same ideas had only 5 to 22 trades and lost, and picking them now would be choosing by the TEST result. A new test on other days (and more coins) would have to confirm it first.
- The simulation agrees with the real desk: its baseline and its ideas lose about 1.0% to 1.1% a trade, like the desk's variants in 8c.

## 3. Limits of these tests

- **Survivors only:** the 14 bot pools are big coins that still exist today. Coins that died in these 60 days are missing, which makes the bot look better, not worse.
- **Safety from today:** there is no history of liquidity, holders or mint settings. The bot test uses today's report (or assumes safe), the copy test today's mint settings only.
- **Assumed costs:** 0.25% fee and 0.25% slippage a side for the bot, 1% and 1% for copies. Real slippage in thin pools can be higher.
- **Candles, not single trades:** 5-minute candles for the bot, 1-minute for copies. Inside a candle the order of high and low is unknown, so a stop is assumed first (the worse case). Nothing faster than a minute can be measured.
- **One market period:** 60 days in which all 14 coins fell 34% to 59%, and one week of copy trades. A rising market may give other numbers.
- **Small copy sample:** 100 copies in all, 4 to 50 per trader. The ranges are wide.
- **The 8c variants turn off the drawdown stop and the daily limit,** so they trade more than the real desk would.

## 4. Summary and what's next

| Question | Answer |
| --- | --- |
| Does the bot strategy make money? | **No.** It loses about its costs: −0.94% a trade, and the 20% drawdown stop came on day 28. |
| Does its score predict the price? | **No.** Higher scores came before slightly lower returns. |
| Holder rule c instead of b? (D21 reminder) | **No:** c lost twice as fast. Keep b. |
| Price-jump limit on buys? (D20) | No difference. Keep it off. |
| Does copying the 4 traders make money? | **Not one minute late:** −15% in 7 days. They lost money themselves that week. |
| Is there a better signal for the bot? (8d) | **None found:** 11 ideas of 5 kinds, none made money after costs; the pre-chosen one failed on the second half. |

Stage 8 changed no strategy rule by itself. One bug was fixed (the daily loss limit's new day, section 2, 8b). The proposals after it, and what became of them (2026-12-08, the user said "do 1 2 and 3"):
1. ~~Copy stops without the 5% volume limit~~ **done** (D24, strategy `copy-1.1.0`).
2. Test the traders over 30 days: **running** (about 1,900 GeckoTerminal requests at ~4 a minute; the many-tokens lookup saves about 40% of the pool requests).
3. ~~A new signal for the bot~~ **done, none passed** (8d). The bot keeps `quick-1.2.0`.
4. Stage 9 (end-to-end proof): **started**, see [STAGE9_E2E.md](STAGE9_E2E.md).
