# Stage 9: End-to-end proof

_Started 2026-12-08. Simulation only: no wallet, no key, no real orders._

**Goal:** show that the whole desk works on live data by itself, for days, and that every record it writes can be trusted. Stage 8 answered "does the strategy make money?" (no). Stage 9 answers "does the machine work?": data → features → agents → decision → risk → broker → ledger → audit log, for both sleeves, with restarts in between.

## 1. What counts as proof

| # | Check | How | Status |
| --- | --- | --- | --- |
| 1 | It runs by itself on live data | `python -m scheme1.desk.cli --db stage9.db run --pool … --traders copy_traders.txt`, kept running by a watchdog that starts it again if it stops | **running** since 2026-12-09 05:14 UTC |
| 2 | The audit log is intact and the books add up | `verify`: the hash chain, and each sleeve's books rebuilt from the fills = the stored snapshot | built (Stage 7) |
| 3 | **Every record makes sense** | `audit` (new): every order explained by a decision or a followed trader's trade and an approved risk verdict; no look-ahead; exact costs; one sleeve per token; order limits kept | **built** |
| 4 | A restart loses nothing | stop and start the desk during the run; `verify` and `audit` stay clean | **passed once** (05:23 on 2026-12-09, below); more with every machine restart |
| 5 | Live = backtest | `replay-check` (new): the desk records everything it is handed for 24 hours (D11); a fresh desk replays it and must write the same decisions, orders, fills, desk events and final equity | **built** |
| 6 | Nothing gets stuck | `audit` on a live desk (new): no exit has waited more than an hour; no position is held more than 15 minutes past its time limit (2 hours bot, 24 hours copy). The daily limit's new day: unit test since 2026-12-07 | **built**, to watch in the run |

## 2. The record check (`scheme1.desk.audit`)

`python -m scheme1.desk.cli --db stage9.db audit` reads every record and reports problems in plain words. Exit code 0 means none.

1. **Every order is explained.** A bot order by a BUY or SELL decision, a copy buy by a followed trader's trade, and both by an approved risk verdict whose checks all passed. An exit only while the sleeve held the token.
2. **No look-ahead.** No fill before its order. A bot order fills in a candle that opened at or after the close of the candle it was decided on. A copy buy fills at or after the trader's trade.
3. **Costs** to the last digit: each sleeve's slippage and fee.
4. **Holdings:** one sleeve per token; nothing sold that wasn't held.
5. **Limits:** at most 20 new orders per sleeve and UTC day; 15 minutes between orders on one token.
6. **Nothing stuck** (the command, on a live desk): no exit waiting more than an hour, no position held more than 15 minutes past its time limit.

**The checks only read.** `status`, `verify`, `audit` and `replay-check` open the desk read-only and read one state of the database (`DeskStore.snapshot()`: SQLite's write-ahead log keeps a reader's view fixed while the running desk commits). So they are safe to run every hour next to the running desk, and they never write anything. What a desk repairs or stops for when it opens (lost protective exits, broken records) is reported instead.

Every backtest now runs the same check on its own desk and prints `records check (Stage 9)`. Tests: `tests/test_desk_audit.py` (a clean bot and copy trade pass; an order without a verdict, look-ahead, wrong costs, selling more than held, a token in two sleeves and broken limits are all found). On the random-price backtest (many trades through the real desk) it finds nothing, as it should.

## 3. Live = backtest (`scheme1.desk.replay`)

`run` (and `pause`, `resume`, `kill`, `reset`) now record every input the desk gets, in order, in the table `desk_inputs`: each candle with its data check, safety report and features; each followed trader's trade with the market lookup (pool, safety, price); every start or restart; every operator command. `python -m scheme1.desk.cli --db stage9.db replay-check` gives the same inputs to a fresh desk in memory and compares what both wrote: decisions, orders (with quantities and prices), fills (prices, fees, candles), desk events and the final equity. Record ids and write times are left out.

The inputs hold GeckoTerminal data, so they are deleted after 24 hours (D11). The check therefore covers a run that is younger than 24 hours; after that it says so. Tests: `tests/test_desk_replay.py` (a bot trade with a restart and a pause, a copy trade, a changed input found, nothing to replay without recording or after 24 hours).

## 4. The live run

- **Bot sleeve:** the pools that pass today's safety checks (holder rule b). Each pool costs about 2 GeckoTerminal requests per 5 minutes (candles and the safety check), so only a few pools fit in the free limit.
- **Copy sleeve:** the 4 traders in `copy_traders.txt`, read every minute (Helius); copy rules D23, D24.
- Started after the 30-day copy test's downloads end: both use GeckoTerminal's small limit (about 4 requests a minute from this machine).
- `scripts/stage9_checks.sh` runs `verify`, `audit` and `status` at 5 past every hour, and `replay-check` too while the run is younger than 23 hours (the inputs go at 24 hours, D11). Results: `data/stage9/checks.log`; the desk's own output: `data/stage9/run.log` (both git-ignored).
- **Restarts:** this cloud machine restarts about every 2 hours (files stay, programs stop). Both scripts are started again after each restart, so every restart is also a real test of check 4. While the desk is off, followed traders' trades wait; after the restart the desk reads them and copies a buy at the price then (D23 has no age limit for a copy: it assumes the desk is about a minute behind).

## 5. Log

| When (UTC) | What | Result |
| --- | --- | --- |
| 2026-12-08 20:04–20:25 | **Trial run**, 15 passes: bot on Fartcoin and BOME, copy on the 4 traders | 7 HOLD decisions (Fartcoin score +0.17 to +0.33, BOME −0.22 to −0.37: below the 0.35 bar); the desk turned DEGRADED at 20:20 when Fartcoin's data stopped being fresh (fail closed, as it should); no trader traded in that window. `verify` ok; `audit` ok (16 records); `replay-check`: the same records (9 inputs, 7 decisions). The trial database was deleted afterwards (D11). |
| 2026-12-09 | **Fix before the long run.** The hourly checks opened a normal (writable) desk on the database the running desk writes to. Reading while the desk commits a step could show half of it (a fill without its order), and the check would then have written an emergency stop, and its own older copy of the working state, into the live database. Now the checks only read, from one state of the database (section 2). The check script also runs on the clock and survives machine restarts | 5 new tests; 3 of them let the running desk commit in the middle of a check and fail without the fix. 315 tests pass |
| 2026-12-09 | **Second fix before the long run**, found in the 30-day copy test: a copy position in a coin nobody trades any more got no new candle, so its 24-hour limit never acted, and the position kept one of the 5 copy places for ever (check 6 would have reported it). Now the live loop sells a copy still held 5 minutes after its limit at the current price (`PaperDesk.overdue_copies`, strategy `copy-1.1.1`, STAGE7B_COPY.md section 3); the copy backtest does the same | 4 new tests. 319 tests pass |
| 2026-12-09 05:14 | **Long run started** (bot: Fartcoin, BOME; copy: the 4 traders), with the hourly checks | First bot decisions HOLD: the risk agent flagged a blocking risk on both pools (score −0.60) |
| 2026-12-09 05:20 | **Third fix, found in the first minutes:** `trader1: more than 300 new transactions; the oldest were skipped` at every poll. trader1's wallet gets about 1,600 failed transactions a minute from other people's bots, so the watcher never reached trader1's own trades. Now a flooded wallet is read through its successful transactions only (STAGE7B_COPY.md section 2). Desk restarted with the fix: this is also the first restart test (check 4) | 2 new tests (replacing 1). 320 tests pass |
| 2026-12-09 05:30 | **First checks by hand after the restart** (`verify`, `audit`, `replay-check`, `status`) | All ok: 21 records, 7 HOLD decisions, no orders yet; the replay of 10 inputs over the 2 starts wrote the same records. trader3's trades are seen again after the fix |
| 2026-12-09 06:00–06:05 | **First copy trade** (trader4 bought 3.5 SOL of GfJvYA…; the desk copied it at 06:00) and **first hourly check** | All ok: `verify`, `audit` (60 records, 1 fill), `replay-check` (33 inputs over 2 starts, the same records). Equity 1002.76 |
| 2026-12-09 07:05 | Hourly check | All ok: 140 records, 2 copy trades open (trader4 since 06:00, trader3's Edwhka… since 06:17), replay of 137 inputs the same. Equity 1041.49 |
| 2026-12-09 07:14–08:05 | **First exits and the bot's first buy.** Copy: trader1's buy of 5i9hbV… was copied at 07:14 and its trailing stop sold it at 07:23 (**+3.2%** after costs); trader4's copy from 06:00 was sold by its trailing stop at 07:32 (**+13.9%**). trader1 bought the same coin again at 07:25: skipped by the frequency limit. trader3's copy is still open at about +120%. Bot: the first BUY decision, on Fartcoin at the 07:35 candle, filled at the open of the next candle (07:40), as the no-look-ahead rule says. Three times a pool's data was not fresh for one step (DEGRADED, back to normal at the next step) | Hourly check at 08:05 all ok: `verify`, `audit` (218 records, 6 fills: 3 copy buys, 2 copy stops, 1 bot buy), `replay-check` (205 inputs over 2 starts, the same records). Equity 1034.36 (+3.4%), peak 1045.03 |
| 2026-12-09 08:15 | **Small fix found in the log:** the bot's BUY was written as `BUY ()`, because a BUY decision kept no reason. Now it says why, e.g. `BUY (combined score +0.41 >= buy threshold +0.35)`. Only the text changes, and the replay compares signals, not text, so the run goes on; the running desk takes the new text at its next restart | 1 test extended. 320 tests pass |
| 2026-12-09 08:05–09:05 | **The bot's first round trip.** At the 08:05 candle the combined score on Fartcoin fell to −0.13 (the market and technical agents disagreed), so the bot sold, as D17 says (exit when the score is no longer above 0). The sale was more than 5% of the next candle's USD volume (D19), so it filled in two parts over two candles. Result **−1.8%** after costs, held 40 minutes | Hourly check at 09:05 all ok: `verify`, `audit` (274 records, 8 fills), `replay-check` (230 inputs over 2 starts, the same records). Equity 1034.15 |
| 2026-12-09 09:15 | **Fourth fix, found in the run:** trader3's copy of Edwhka… had shown the same price since 06:19. trader3 bought it on its pump.fun bonding curve at 06:17; at 06:19 the curve was full, the coin moved to a PumpSwap pool, and the curve never traded again. The desk kept the curve's last price, so the trailing stop couldn't act, and a trader's sell or the 24-hour limit would have sold at that old price (on PumpSwap the coin traded 2.5 times higher by then). Now a copy position follows its coin to the new pool (STAGE7B_COPY.md section 3, strategy `copy-1.1.2`). First a dry run on a copy of the database: all checks clean | 3 new tests. 323 tests pass |
| 2026-12-09 09:19–09:21 | **Restart with the fix** (second restart test): the desk was stopped and the watchdog started it again 60 s later. Its first copy pass followed Edwhka… to PumpSwap and ran the 174 minutes missed since 06:20. At the move the price was 5 times the buy price, then it fell 25% in the next minute, so the trailing stop sold at 06:21: **+267%** after costs. This sale is what the rule gives with the missed minutes; a desk with the fix from the start would have seen the move at about 06:23 | All ok right after: `verify`, `audit`, `replay-check` (417 inputs over 3 starts, the same records). Equity 1070.02 (+7.0%) |
| 2026-12-09 10:05–12:05 | Hourly checks; the traders were quiet (one trade, a sell of a coin we don't hold). Checked on the chain that the watcher missed nothing: each wallet's read position was its newest transaction, and the traders signed no other trade | All ok. Equity 1070.02 |
| 2026-12-09 12:50–14:05 | **The bot's second trade**, Fartcoin, now with its reason in the log: `BUY (combined score +0.58 >= buy threshold +0.35)`. The entry asked for 841 coins but filled 458, the 5% of the candle's USD volume (D19); the rest was dropped, as the rule says. The trailing stop sold after 15 minutes: **−2.7%** after costs. The bot's 2 trades so far both lost a little, like in the backtest (8a) | Hourly checks at 13:05 and 14:05 all ok: `audit` (522 records, 11 fills), `replay-check` (537 inputs over 3 starts, the same records). Equity 1069.29 (+6.9%) |
