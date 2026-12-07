"""Copy-trading backtest (Stage 8b): replay the followed traders' past trades through the real desk.

Data, downloaded when the backtest runs and kept in memory only (D11):
- each trader's successful transactions in the period (Helius ``getTransactionsForAddress``, 10 credits
  per 100), turned into trades by the same parser as live: only trades the trader signed;
- for every token a trader bought (big enough to copy): its pools on GeckoTerminal, and 1-minute candles
  of the pool that was trading it then (a pump.fun bonding curve until the coin moved to a DEX pool);
- SOL's price (SOL/USDC, 1-minute candles), to turn a trader's own SOL price into USD;
- each token's mint settings today (mint, freeze, extensions don't change over a token's life).

Two ways to copy, side by side:
- **1 minute late**, like the live loop (it reads the wallets once a minute): our buy and our sell use the
  close of the 1-minute candle that contains "trade time + 60 s".
- **instant**: at the trader's own price, the best a much faster bot could hope for.
Both go through ``PaperDesk.on_trader_trade`` and the copy sleeve's rules: size, 5 positions, 1% slippage
and 1% fee, the trailing stop and the 24-hour limit on 1-minute candles, the trader's sell.

Not known for the past, so not checked: the token's liquidity and its holders when the trade happened.
"""

from __future__ import annotations

from bisect import bisect_right
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from scheme1.accounting import gross_pnl, round_trips
from scheme1.backtest.engine import BacktestRun
from scheme1.backtest.history import History, fetch_history
from scheme1.contracts import (
    DataStatus, Interval, SafetyCheck, SafetyReport, SafetyStatus, Side, TraderTrade, ValidationReport,
)
from scheme1.copytrade import CopyMarket, Trader, parse_trade
from scheme1.data.providers.base import MarketDataProvider, ProviderError
from scheme1.desk.desk import CandleInputs, DeskConfig, PaperDesk
from scheme1.desk.store import DeskStore
from scheme1.safety.checks import static_token_checks
from scheme1.safety.pools import GeckoTerminalPools
from scheme1.safety.solana import SolanaRpc

SOL_USDC_POOL = "solana:Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"  # SOL/USDC, ~$17M liquidity (2026-11-17)
MINUTE = timedelta(minutes=1)
LATE = timedelta(seconds=60)


@dataclass
class CopyData:
    start: datetime
    end: datetime
    trades: list[TraderTrade]  # every trade of every followed wallet, oldest first
    pools: dict[str, str] = field(default_factory=dict)  # mint -> pool used for prices
    prices: dict[str, History] = field(default_factory=dict)  # mint -> 1-minute candles of that pool
    safety: dict[str, SafetyReport] = field(default_factory=dict)  # mint -> today's static checks
    sol_usd: History | None = None
    notes: list[str] = field(default_factory=list)
    rpc_calls: int = 0


def price_at(h: History, t: datetime) -> Decimal | None:
    """Close of the candle containing ``t``, or of the last one before it within 2 minutes."""
    i = bisect_right([c.open_time for c in h.candles], t) - 1
    if i < 0:
        return None
    c = h.candles[i]
    return c.close if t - c.close_time <= 2 * MINUTE else None


def trader_price_usd(trade: TraderTrade, sol_usd: History | None) -> Decimal | None:
    """The trader's own price per token in USD (network fees included in what they paid)."""
    if trade.quote in ("USDC", "USDT"):
        return trade.quote_amount / trade.token_amount
    sol = price_at(sol_usd, trade.block_time) if sol_usd else None
    return trade.quote_amount * sol / trade.token_amount if sol else None


def _pick_pool(pools: list[tuple], bought_at: datetime) -> str | None:
    """The pool that traded the token at ``bought_at``: a pump.fun bonding curve until the coin moved to a DEX
    pool; after that, the most traded DEX pool that existed then."""
    existed = [(snap, dex) for snap, dex in pools
               if snap.pool_created_at is None or snap.pool_created_at <= bought_at + MINUTE]
    moved = [snap for snap, dex in existed if dex != "pump-fun"]
    if moved:
        return moved[0].symbol  # token_pools lists the most traded first
    return existed[0][0].symbol if existed else None


def collect(rpc: SolanaRpc, gecko: GeckoTerminalPools, provider: MarketDataProvider, traders: list[Trader],
            start: datetime, end: datetime, config: DeskConfig, log=print,
            trades: list[TraderTrade] | None = None) -> CopyData:
    """Download everything a copy backtest needs. ``trades`` skips the wallet download (already done)."""
    if trades is None:
        trades, calls = collect_trades(rpc, traders, start, end, log)
    else:
        calls = 0
    return collect_market(rpc, gecko, provider, trades, start, end, config, log, calls)


def collect_trades(rpc: SolanaRpc, traders: list[Trader], start: datetime, end: datetime,
                   log=print) -> tuple[list[TraderTrade], int]:
    """Every trade the followed wallets signed in the period, oldest first (Helius only)."""
    trades: list[TraderTrade] = []
    calls = 0
    for t in traders:
        page, own = None, 0
        while True:
            txs, page = rpc.transactions_for(t.wallet, start, end, page)
            calls += 1
            for tx in txs:
                trade = parse_trade(tx, t.wallet, t.name)
                if trade is not None:
                    trades.append(trade)
                    own += 1
            if not page or not txs:
                break
        log(f"  {t.name}: {own} trades ({calls} requests so far)")
    trades.sort(key=lambda tr: (tr.block_time, tr.slot))
    return trades, calls


def collect_market(rpc: SolanaRpc, gecko: GeckoTerminalPools, provider: MarketDataProvider,
                   trades: list[TraderTrade], start: datetime, end: datetime, config: DeskConfig, log=print,
                   calls: int = 0) -> CopyData:
    """Pools, 1-minute candles and mint settings of the tokens bought, and SOL's price."""
    data = CopyData(start=start, end=end, trades=trades, rpc_calls=calls)
    copy = config.copy
    buys: dict[str, list[datetime]] = defaultdict(list)
    sells: dict[tuple[str, str], list[datetime]] = defaultdict(list)  # (wallet, mint) -> sell times
    last_needed: dict[str, datetime] = {}  # mint -> when a copied position is over at the latest
    for tr in trades:
        if tr.side is Side.SELL:
            sells[(tr.wallet, tr.mint)].append(tr.block_time)
    for tr in trades:
        if tr.side is Side.BUY and tr.quote_amount >= copy.min_buy_for(tr.quote):
            buys[tr.mint].append(tr.block_time)
            # our copy ends when this trader sells, or at the 24-hour limit: no need for prices after that
            over = tr.block_time + copy.exits.max_hold + 5 * MINUTE
            later = [t for t in sells[(tr.wallet, tr.mint)] if t > tr.block_time]
            if later:
                over = min(over, later[0] + 10 * MINUTE)
            last_needed[tr.mint] = max(last_needed.get(tr.mint, over), over)
    log(f"  {len(buys)} tokens bought big enough to copy; looking up their pools and prices")
    for n, (mint, times) in enumerate(buys.items(), 1):
        try:
            pools = gecko.token_pools(mint)
        except ProviderError as err:
            data.notes.append(f"{mint[:6]}…: no pools ({err.reason})")
            continue
        symbol = _pick_pool(pools, times[0])
        if symbol is None:
            data.notes.append(f"{mint[:6]}…: no pool existed at the first buy")
            continue
        window_end = min(end, last_needed[mint])
        try:
            h = fetch_history(provider, symbol, Interval.M1, times[0] - 5 * MINUTE, window_end)
        except ProviderError as err:
            data.notes.append(f"{mint[:6]}…: no candles ({err.reason})")
            continue
        data.pools[mint], data.prices[mint] = symbol, h
        try:
            checks = static_token_checks(rpc.token_info(mint, with_holders=False))
            calls += 1
        except (ProviderError, ValueError) as err:
            checks = (SafetyCheck(name="mint_settings", status=SafetyStatus.UNVERIFIED, observed="no data",
                                  limit="required", detail=str(err)[:200]),)
        data.safety[mint] = SafetyReport(symbol=symbol, checked_at=end, safety_config_version="backtest-static",
                                         checks=checks, tradable=all(c.status is SafetyStatus.PASS for c in checks))
        if n % 10 == 0:
            log(f"  {n}/{len(buys)} tokens done")
    data.sol_usd = fetch_history(provider, SOL_USDC_POOL, Interval.M1, start - 5 * MINUTE, end)
    data.rpc_calls = calls
    return data


@dataclass
class CopyRun:
    run: BacktestRun
    by_trader: dict[str, dict[str, Decimal | int]]
    followed_buys: Counter  # trader -> buys seen (big enough or not)
    skips: Counter  # reason -> count


def replay(data: CopyData, config: DeskConfig, mode: str) -> CopyRun:
    """``mode`` is "late" (1 minute, like live) or "instant" (the trader's own price)."""
    desk = PaperDesk(DeskStore(), config, now=data.start)
    copy_ledger = desk.ledgers["copy"]
    events: list[tuple[datetime, int, tuple]] = []
    for tr in data.trades:
        if mode == "late":
            at = tr.block_time + LATE
            price = price_at(data.prices[tr.mint], at) if tr.mint in data.prices else None
        else:
            at = tr.block_time
            price = trader_price_usd(tr, data.sol_usd) if tr.mint in data.prices or tr.side is Side.SELL else None
        events.append((at, 1, ("trade", tr, price)))
    for h in data.prices.values():
        events += [(c.close_time, 0, ("candle", c)) for c in h.candles]
    events.sort(key=lambda e: (e[0], e[1]))
    ok = ValidationReport(batch_id="copy_backtest", status=DataStatus.OK, candles_in=1, candles_out=1,
                          checked_at=data.start)

    run = BacktestRun(label=f"copy, {'1 minute late' if mode == 'late' else 'instant'}", symbols=[],
                      start=data.start, end=data.end, start_equity=copy_ledger.initial_cash,
                      end_equity=copy_ledger.initial_cash)
    followed = Counter()
    for at, _, event in events:
        if event[0] == "candle":
            c = event[1]
            if c.symbol not in desk.copy_symbols():
                continue
            desk.on_candle(CandleInputs(c, ok, watched=False), now=c.close_time)
        else:
            tr, price = event[1], event[2]
            if tr.side is Side.BUY:
                followed[tr.trader] += 1
                if price is None or tr.mint not in data.pools:
                    desk.on_trader_trade(tr, at, None, market_note="no price history")
                else:
                    market = CopyMarket(symbol=data.pools[tr.mint], safety=data.safety[tr.mint], price_usd=price,
                                        priced_at=at)
                    desk.on_trader_trade(tr, at, market)
            else:
                desk.on_trader_trade(tr, at, exit_price=price)
        run.equity.append((at, desk.sleeve_equity("copy", at)))
        run.in_market.append(bool(copy_ledger.open_symbols()))

    orders = desk.store.orders()
    fills = [f for f in desk.store.fills() if orders[f.order_id].sleeve == "copy"]
    run.trades = round_trips(fills, orders)
    run.gross_pnl = gross_pnl(fills)
    run.symbols = sorted({t.symbol for t in run.trades})
    run.fees = copy_ledger.fees_paid
    run.end_equity = run.equity[-1][1] if run.equity else copy_ledger.initial_cash

    trader_of = {f"copy_{tr.signature[:24]}": tr.trader for tr in data.trades}
    opened_by: dict[tuple[str, datetime], str] = {}
    for f in fills:
        order = orders[f.order_id]
        if f.side is Side.BUY and (f.symbol, f.filled_at) not in opened_by:
            opened_by[(f.symbol, f.filled_at)] = trader_of.get(order.decision_id, "?")
    by_trader: dict[str, dict[str, Decimal | int]] = defaultdict(lambda: {"trades": 0, "wins": 0, "pnl": Decimal(0)})
    for t in run.trades:
        if t.closed_at is None:
            continue
        row = by_trader[opened_by.get((t.symbol, t.opened_at), "?")]
        row["trades"] += 1
        row["wins"] += t.pnl > 0
        row["pnl"] += t.pnl
    skips = Counter(reason.split(" (")[0].split(":")[0]
                    for r in desk.store.records("copy_decision") if r["action"] == "skipped" for reason in r["reasons"])
    desk.store.close()
    return CopyRun(run=run, by_trader=dict(by_trader), followed_buys=followed, skips=skips)
