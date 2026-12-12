# Project Status

_Last updated: 2026-12-12 (Stage 9: long run going, hour 66; nine fixes from the run; GeckoTerminal rate limits slow the desk since 12-11; 4 proposals waiting for the user)_

| # | Stage | Status |
| --- | --- | --- |
| 1 | Repository research and feasibility | **Done**: [docs/STAGE1_AUDIT.md](docs/STAGE1_AUDIT.md) |
| 2 | Architecture and interfaces | **Done (proposal)**: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md); contracts in `src/scheme1/contracts.py` |
| 3 | Data pipeline | **Done**: [docs/STAGE3_DATA.md](docs/STAGE3_DATA.md); code in `src/scheme1/data/` |
| 4 | Deterministic quantitative logic | **Done**: [docs/STAGE4_FEATURES.md](docs/STAGE4_FEATURES.md); features in `src/scheme1/features/`, token safety in `src/scheme1/safety/` |
| 4b | On-chain token checks | **Verified live, all 4 checks run** (Helius free plan). BONK fails holder concentration and stays blocked by choice (D13) |
| 5 | Research agents | **Phase 1 done** (deterministic): [docs/STAGE5_AGENTS.md](docs/STAGE5_AGENTS.md); code in `src/scheme1/agents/`. Phase 2 (optional LLM) not started |
| 6 | Decision and risk engines | **Done**: [docs/STAGE6_DECISION_RISK.md](docs/STAGE6_DECISION_RISK.md); code in `src/scheme1/decision/` and `src/scheme1/risk/`. Quick-trade strategy with take profit, stop loss and time limit (D15); trailing stop checked inside each candle (D16, D17). Safety review 2026-11-17: exits no longer blocked by bad data |
| 7 | Paper execution and accounting | **Done**: [docs/STAGE7_PAPER.md](docs/STAGE7_PAPER.md); code in `src/scheme1/broker/`, `src/scheme1/accounting/`, `src/scheme1/desk/`. Paper broker, ledger, desk states, hash-chained audit log, 5% daily loss limit (D18, D19). Run it with `python -m scheme1.desk.cli run --pool <address>` |
| 7b | Two sleeves and copy trading | **Done**: [docs/STAGE7B_COPY.md](docs/STAGE7B_COPY.md); code in `src/scheme1/copytrade/` and the desk. Money split 50/50 between the bot and copying the user's 4 traders (D22, D23). Run with `python -m scheme1.desk.cli run --traders copy_traders.txt --pool <address>` |
| 8 | Backtesting | **Done**: [docs/STAGE8_BACKTEST.md](docs/STAGE8_BACKTEST.md); code in `src/scheme1/backtest/`. **Bot:** on 60 days of 14 pools it lost about its trading costs (−0.94% a trade, 324 trades) and hit the 20% drawdown stop; its score doesn't predict the price, and no tested rule change helps. Holder rule b beats c; the jump limit makes no difference. **Copy:** one minute late, −15% in 7 days (100 trades); the traders lost money themselves that week. A daily-loss-limit bug was found and fixed. **After it (user's OK):** copy stops sell everything at once (D24); 11 new bot signal ideas tested, none passed (8d); 30 days of copying: about break-even one minute late (−1.8%, 273 trades), carried by a few big winners and stopped by the drawdown limit after 16 days; the profit is in the first minute after the traders' buys (8e) |
| 9 | End-to-end proof | **Started**: [docs/STAGE9_E2E.md](docs/STAGE9_E2E.md). Built: `audit` (every record checked: orders explained, no look-ahead, exact costs, one sleeve per token, limits, nothing stuck) and `replay-check` (recorded inputs replayed through a fresh desk give the same records). Scripts in `scripts/`. A 15-minute live trial passed all checks (2026-12-08). Fixed on 2026-12-09: the checks only read, from one state of the database, so they can't disturb the running desk; a copy position in a coin nobody trades is now sold at its 24-hour limit (`copy-1.1.1`) instead of keeping a copy place for ever; and trader1's wallet, flooded with ~1,600 failed transactions a minute, is now read through its successful transactions only (before, its trades were never seen). **The long live run is running since 2026-12-09 05:14 UTC** (bot: Fartcoin, BOME; copy: the 4 traders), checked every hour. By 09:20: 3 copy trades, all sold by their trailing stops (+3.2%, +13.9%, +267%), and the bot's first round trip (−1.8%); equity +7.0%; every check ok. Found and fixed in the run: a copy now follows its coin to the new pool when a pump.fun bonding curve is full (`copy-1.1.2`; before, it kept the dead curve's last price); and after late data or a restart, a copy position now gets every missed minute (before, only the newest 15); and a trader's sale copied in the same pass as the buy is no longer dated before that buy (found by the audit); and the daily loss limit now stays on for the rest of the UTC day, as D18 says (before, an open position's gain reopened buying); and the holder check now asks again when Helius answers "deprioritized … slow down", and if Helius stays busy it uses the holder list from the last check while it is at most 10 minutes old (before, that answer left the check unverified, and 5 of the first 14 bot trades were sold only for that). On 2026-12-09 from 19:48 GeckoTerminal was up to 50 minutes late: the desk marked the data stale and held, as it should |
| 10 | Performance and reliability | Not started |
| 11 | Frontend | Not started (old JS prototype in `prototype/` uses synthetic data and is not part of this system) |
| 12 | Acceptance and documentation | Not started |

## Test results

Command (from the repo root, inside `.venv`):

```
python -m pytest
```

Result on 2026-12-10, Python 3.13.18: **331 passed, 0 failed, 0 skipped** (23 contract, 44 data-pipeline, 12 feature, 16 safety, 30 on-chain, 14 agent, 36 decision and risk, 18 protective-exit, 9 ledger, 17 broker, 10 audit-store, 15 desk, 9 desk-command, 15 copy-reading, 22 copy-desk, 10 backtest, 11 copy-backtest, 5 study, 4 download-cache, 6 record-check, 5 replay tests). No test uses the network.

Live check on 2026-10-12 from the cloud session: `python -m scheme1.data.cli --pool 5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9` ingested 299 closed 5m candles and 999 closed 1m candles of BONK/SOL, status ok, no gaps.

Live check on 2026-10-15: `python -m scheme1.agents.cli --pool 5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9` ran all six agents on BONK/SOL 5m candles. All outputs OK and every citation valid; market and technical bearish, risk −1 (holder concentration fails, D13). Decision: HOLD; no order proposed.

Live check on 2026-11-17: `python -m scheme1.desk.cli run --pool 5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9 --steps 1` ran the full paper desk on BONK/SOL: HOLD (token failed safety checks), equity 1000.00. Safety checks on WIF, POPCAT, Fartcoin and MEW pools: all blocked by the holder rule (Fartcoin closest: top 10 wallets 31.3%). Found and fixed a wrong Token-2022 program id (see docs/STAGE7_PAPER.md section 7).

Live check on 2026-11-17, 21:22–21:40 UTC: `python -m scheme1.desk.cli run --traders copy_traders.txt --pool Bzc9NZfMqkXR6fz1DBph7BDf9BroyEf6pnzESP7v5iiw --steps 15` ran both sleeves. **Copy:** trader 1 bought 8 SOL of a new coin; the desk copied it ($24.74) after the copy safety checks passed. Two sells of coins bought before the start were correctly ignored. **Bot:** FOMO buy on Fartcoin, +1.64% at the end (its fill came before the late-decision fix, so it doesn't count). Total equity 1000.20, integrity ok.

Backtests on real data, 2026-12-07 and 08 (results in [docs/STAGE8_BACKTEST.md](docs/STAGE8_BACKTEST.md) section 2): `python -m scheme1.backtest.cli --pools backtest_pools.txt --days 60` (14 pools, 8 Oct → 7 Dec, 249 GeckoTerminal requests), `python -m scheme1.backtest.copy_cli --traders copy_traders.txt --days 7` (747 trades of the 4 traders, 192 coins, about 330 GeckoTerminal and 190 Helius requests) and `python -m scheme1.backtest.study --pools backtest_pools.txt --days 60` (236,121 scored candles). 30-day copy test, 2026-12-08 and 09: `copy_cli --days 30` with `--save-trades`, then `--load-trades --cache` (4,398 trades, 1,128 coins, about 9 hours of GeckoTerminal requests through two machine restarts, 1,061 Helius requests). GeckoTerminal allowed only about 3.5 to 4.5 calls a minute in these long runs.

## Missing access and limitations

- **GeckoTerminal and DexScreener APIs work from the cloud session** (verified 2026-10-12).
- **Terms read on 2026-10-12** (text supplied by the user): GeckoTerminal Website Terms, CoinGecko API Terms of Service and DEX Screener Terms. Result: personal local use, 24-hour retention of GeckoTerminal data (now enforced in code), "Powered by CoinGecko" attribution, no redistribution. See DECISIONS.md D11 and docs/STAGE3_DATA.md section 1a. The DexScreener API terms page (if any) is unread.
- **Recommended:** make this repository private. It's public; it no longer contains provider data (the one real response remains in git history at commit 7be4292), but the docs describe CoinGecko's API, and API Terms 4.1.7.6 restrict public statements about it.
- **Recommended:** keep `desk.db` on a disk with full-disk encryption (API Terms 6.1.2 asks for strong encryption of stored data).
- GeckoTerminal's free limit is about 10 calls/minute (a 429 was observed). That caps how many pools can be watched. In the long Stage 8 downloads it allowed only about 3.5 to 4.5 calls a minute, so a 60-day test of 14 pools takes about 70 minutes.
- **Centralized-exchange APIs are blocked in the cloud session.** `api.binance.com`, `data-api.binance.vision`, `data.binance.vision`, `api.exchange.coinbase.com`, `api.kraken.com`, `api.bybit.com` and `www.okx.com` all got 403 from the environment proxy. PyPI and GitHub work. Real-data steps must run on your PC, or the environment must allow the chosen host.
- **Solana RPC (`api.mainnet-beta.solana.com`) is reachable from the cloud session** (verified 2026-10-12). Live run of `python -m scheme1.safety.cli --pool 5zpyutJu9ee6jFymDGoK7F6S5Kczqtc9FomP3ueKuyA9`: mint authority revoked, freeze authority revoked, `spl-token` with no extensions, matching the parser exactly. Other public RPCs tried (publicnode, ankr, drpc) are blocked by the proxy.
- **The public endpoint refuses `getTokenLargestAccounts`** with HTTP 429 on every call, for every token tried (BONK, WIF), even after waiting. So `holder_concentration` stays unverified and **every token is still blocked**. A failed holder lookup no longer discards the mint checks.
- **Helius free plan works** (1M credits/month, no card; verified 2026-10-12). The environment sets `SCHEME1_SOLANA_RPC_URL` to a Helius URL and allows `mainnet.helius-rpc.com`. A full BONK check takes about 5 seconds. Live result: mint authority revoked, freeze authority revoked, no extensions, **holder concentration FAIL**: largest wallet 8.83%, top 10 wallets 38.41% (limit 30%), program-controlled 0.99%. So BONK is blocked.
- No LLM provider is configured. None is needed until Stage 5 phase 2.
- No code from the five audited repositories has been installed or executed.

## Open questions

See section 5 of [docs/STAGE1_AUDIT.md](docs/STAGE1_AUDIT.md).

## Scope change (2026-10-12)

Target is now **Solana memecoins, paper trading only** (see DECISIONS.md D9). Stage 3 verified both DEX-data endpoints and chose GeckoTerminal for candles (D10). DexScreener has no candle endpoint.

## Future (not scheduled)

Live trading through a dedicated bot wallet is documented as an idea with entry gates in [docs/future/LIVE_TRADING.md](docs/future/LIVE_TRADING.md). It is out of scope until those gates are met.

## Two strategies (built 2026-11-17, Stage 7b)

- **bot** (50%): FOMO trades on watched pools (D20).
- **copy** (50%): copies the 4 wallets in `copy_traders.txt` (from the user's pump.fun app). New pump.fun coins are allowed for copy trades only (D22). Rules in D23.

## Holder rule (decided 2026-11-17)

Option **b** (D21): known exchange wallets are left out of the holder check. Live result: **Fartcoin/SOL is now tradable** (top 10 wallets 27.3% after leaving out Gate.io and MEXC). BONK, WIF, POPCAT and MEW still fail on non-exchange wallets. In the first live desk pass on Fartcoin the agents were bullish (market +0.95), but the bot held because nobody had traded in that pool for 15 minutes (data stale): correct, no fresh price.

**Tested in Stage 8 (2026-12-07): c does not make more money.** Over the same 31 days, b lost 11% and c lost 20%: c lets in one more coin (USELESS), and with a strategy that loses on every trade, more coins mean more losing trades. **b stays.** Test c again if a later strategy makes money per trade.

## Next stage

Done after Stage 8 (2026-12-08, the user said "do 1 2 and 3, then start stage 9"):
1. **Copy stops sell everything at once** (D24, `copy-1.1.0`): no more waiting for 5% of a quiet minute's trading.
2. **30-day copy test: done** (docs/STAGE8_BACKTEST.md, 8e). One minute late: −1.8% in 30 days, 273 trades, 20% won; +52% before costs, so the assumed costs (~4% a round trip) decide it. The best 5 trades made all the profit. The traders lost money themselves (trader1 −19%, trader3 −6%, trader4 −20%). The price was already 17% higher one minute after their buys (median): that first minute is where the profit is, and a copier can't get it.
3. **New bot signal: none passed** (docs/STAGE8_BACKTEST.md, 8d). 11 ideas, fixed before the test; none made money after costs. The bot keeps `quick-1.2.0`.

**Stage 9 (end-to-end proof), running:** the record check (`audit`) and the replay check (`replay-check`) are built and tested. The live paper run started on 2026-12-09 at 05:14 UTC (`scripts/stage9_watchdog.sh`, checked every hour by `scripts/stage9_checks.sh`). Since 2026-12-11 11:05 GeckoTerminal answers most minutes with "too many requests" (HTTP 429) although the desk asks at most 8 times a minute (probably others on the same internet address); each refusal costs a 60-second wait, so steps end 1–2 minutes late and some minute steps are skipped. Nothing is lost and no price changes (fail closed), but for Stage 10: a CoinGecko API key, or DexScreener for live prices. Next: keep it running for some days through restarts, record the hourly checks in docs/STAGE9_E2E.md section 5, then close Stage 9.

**For the user to decide (not changed):**
1. A copy-buy age limit. After the desk was off (a machine restart), it copies a trader's missed buy at the price at restart, however old the buy is (D23 assumes about a minute of delay). The 30-day test shows how much a minute already costs.
2. **How live copies are priced** (found in Stage 9). A copy is filled right away at GeckoTerminal's price (D23), and for a coin only minutes old that price can be a minute behind the chain: one copy was priced 3 times too high and showed −51% where the trader lost 3% (STAGE9_E2E.md, 15:54), and a second, 1.8 times too high, showed −54% where the real price would have given about −22% (17:51). Both were coins under 15 minutes old that crashed just before the trader's buy; these two copies lost 29 USD; at the real prices it would have been about 8 USD. The lag also works the other way: a third copy was priced from before a jump and showed +47% where the real price gives about −4% (18:40). So far 6 of the 17 copies bought got a buy or sell price off by more than a quarter (one lost 39% where trader1 made 23%; one lost 4% where trader1 made 34%, because our sale got the old price); counting every price lookup, bought or skipped, 18 of 53 were off by more than a quarter (STAGE9_E2E.md section 5, from 21:00). trader1 often sells seconds after buying: such trades can't be copied with prices that are up to a minute old. Proposal: price each copy like the copy backtest, at the close of the 1-minute candle after the trader's trade, read once that minute's data is complete (about 2 minutes after the trade; copies waiting for their price are saved, so a restart doesn't lose them). Live copies would then follow the same model as the 30-day test. **The same lag also hits the copies' trailing stop:** GeckoTerminal sends a minute as finished before all its trades are in. At 23:07 a copy's stop was missed this way, and it sold a minute later at −32% instead of about −19% (STAGE9_E2E.md, 23:05); of the 461 one-minute candles the desk acted on, 19 later showed a low more than 2% lower. So the proposal also runs each copy position's candles only once they are complete (2 minutes after they close), like the backtest, which uses finished candles. The bot's 5-minute candles are not affected (no price changed by more than 2%). A new example on 2026-12-11: trader1 bought a coin at 00:44:31 (average price 0.0000281 USD); our copy, 52 seconds later, paid 0.0000412, 1.45 times as much and the top of that minute (its range was 0.0000293 to 0.0000407); the next minute opened under the −20% stop, and the copy lost 23% (STAGE9_E2E.md, 01:05). And the other way at 08:38: a copy priced at 0.68 times trader3's price (from before a jump within that minute) showed +1.5%, where trader3's own price would have given about −23% (STAGE9_E2E.md, 09:05). Twice (11:24 and 17:15) one desk step saw a trader's buy and its sale together, and the desk bought and sold at the same price, paying only costs (−1.86 USD): with the proposal, a copy still waiting for its price would be dropped when the trader sells first. Candle prices would also stop a slow desk step from changing a copy's price: at 18:03 trader1 sold FeRhe6… for +11.7%, GeckoTerminal's refusals held the desk up, it saw the sale at 18:05, 20% lower, and the copy lost 18.8% (STAGE9_E2E.md, 18:05).
3. **A quiet pool stops the bot in every pool** (found in Stage 9). When one watched pool gets no new candle in time because nobody traded in it (often BOME's pool), the desk goes DEGRADED, and then the bot buys in no pool at all (STAGE7_PAPER.md, desk states). On 2026-12-10 this refused 3 Fartcoin BUY signals (12:20, 12:25, 19:30). Option: a pool without fresh data blocks only its own buys (it already does), and DEGRADED for the whole bot is kept for when no watched pool has fresh data (a provider problem). Not changed, because it is a desk-state rule.
4. **Should a safety check without an answer sell an open bot position?** Today it does: if a check can't be done, the coin counts as not tradable (fail closed), and an open bot position is sold ("token is no longer tradable", Stage 6). In Stage 9 this sold 5 of the first 14 bot trades while their score was still positive, because Helius was busy (STAGE9_E2E.md, 15:05). The eighth and ninth fixes (asking again; using the holder list from the last 10 minutes) cover most cases, but not a check that comes after 10 minutes or more without one (GeckoTerminal late, or a quiet pool): since the ninth fix, 5 of 99 checks. Option: sell only when a check really fails; when the data is only missing, keep the position (its stop, take profit, 2-hour limit and score still work) and buy nothing. Not changed, because it is an exit rule.

Later, optional: Stage 5 phase 2 (an LLM agent behind the same contract). Needs a provider decision first.
