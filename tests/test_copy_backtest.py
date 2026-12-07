from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from scheme1.backtest import History, summarize
from scheme1.backtest.copyreplay import CopyData, _pick_pool, price_at, replay, trader_price_usd
from scheme1.contracts import Interval, PoolSnapshot, SafetyCheck, SafetyReport, SafetyStatus, Side, TraderTrade
from scheme1.desk.desk import DeskConfig
from data_helpers import make_candle

T0 = datetime(2026, 12, 1, 12, 0, tzinfo=timezone.utc)
POOL = "solana:CMTxtP44CHMxP92ac6FsfJQoqr7YaTjEc33CvDVrNYMn"
SOLPOOL = "solana:Czfq3xZZDmsdGdUyrNLtRhGc47cXcZtLG4crryfu44zE"
MINT = "DPmHerVsAmpSyRzXrFJqKXkzmUbkWzTmkMUqZAfnpump"
WALLET = "FQpu9hW7C5p7irsXYRDHjtBKFc6ooNWni2TX1S6VHxRz"
M = timedelta(minutes=1)


def minutes(prices, symbol=POOL, start=T0):
    """1-minute candles; each entry is the close (open = previous close)."""
    out, prev = [], D(str(prices[0]))
    for i, p in enumerate(prices):
        p = D(str(p))
        out.append(make_candle(start + i * M, interval=Interval.M1, symbol=symbol, open=prev, high=max(prev, p),
                               low=min(prev, p), close=p, volume=D(10_000)))
        prev = p
    return History(symbol, Interval.M1, tuple(out), (), 0)


def trade(side, minute, sol="1", tokens="1000000", sig=None, trader="trader4"):
    return TraderTrade(trader=trader, wallet=WALLET, signature=sig or f"{side.value}{minute}", slot=minute,
                       block_time=T0 + minute * M + timedelta(seconds=10), mint=MINT, side=side,
                       token_amount=D(tokens), quote="SOL", quote_amount=D(sol))


def safe(ok=True):
    status = SafetyStatus.PASS if ok else SafetyStatus.FAIL
    return SafetyReport(symbol=POOL, checked_at=T0, safety_config_version="backtest-static", tradable=ok,
                        checks=(SafetyCheck(name="mint_authority_revoked", status=status, observed="", limit=""),))


def data(trades, token_prices, ok=True):
    return CopyData(start=T0, end=T0 + len(token_prices) * M, trades=trades, pools={MINT: POOL},
                    prices={MINT: minutes(token_prices)}, safety={MINT: safe(ok)},
                    sol_usd=minutes([100] * len(token_prices), symbol=SOLPOOL))


def test_price_lookup_and_the_traders_own_price():
    h = minutes([1, 2, 3])
    assert price_at(h, T0 + timedelta(seconds=70)) == 2      # inside the second minute: its close
    assert price_at(h, T0 + 4 * M) == 3                       # just after the last candle: still within 2 minutes
    assert price_at(h, T0 + 10 * M) is None and price_at(h, T0 - M) is None
    sol = minutes([100] * 3, symbol=SOLPOOL)
    assert trader_price_usd(trade(Side.BUY, 0, sol="2", tokens="1000"), sol) == D("0.2")   # 2 SOL × $100 / 1000


def test_the_pool_that_traded_the_token_at_the_time_is_chosen():
    curve = (PoolSnapshot(symbol="solana:Curve", provider="geckoterminal", retrieved_at=T0,
                          pool_created_at=T0 - timedelta(days=2), content_sha256="0" * 64), "pump-fun")
    amm = (PoolSnapshot(symbol="solana:Amm", provider="geckoterminal", retrieved_at=T0,
                        pool_created_at=T0 - timedelta(days=1), content_sha256="0" * 64), "pumpswap")
    assert _pick_pool([amm, curve], T0) == "solana:Amm"                         # moved to the DEX pool: use it
    assert _pick_pool([amm, curve], T0 - timedelta(days=1, hours=1)) == "solana:Curve"   # before the move
    assert _pick_pool([amm], T0 - timedelta(days=3)) is None


def test_late_copy_pays_the_price_a_minute_later_and_follows_the_traders_sell():
    # the price runs up right after the trader's buy at 0.001; they sell at minute 10 (0.0016) and it drops
    prices = [0.001, 0.0012, 0.0013, 0.0013, 0.0014, 0.0014, 0.0015, 0.0015, 0.0016, 0.0016, 0.0016, 0.0014, 0.0013]
    trades = [trade(Side.BUY, 0, sol="1", tokens="100000"), trade(Side.SELL, 10, sol="1.6", tokens="100000")]
    late = replay(data(trades, prices), DeskConfig(), "late")
    instant = replay(data(trades, prices), DeskConfig(), "instant")
    lt, it = late.run.trades[0], instant.run.trades[0]
    assert lt.exit_reasons == ["trader_exit"] and it.exit_reasons == ["trader_exit"]
    assert lt.opened_at == T0 + timedelta(seconds=70) and it.opened_at == T0 + timedelta(seconds=10)
    assert it.pnl > lt.pnl                                    # the minute's delay costs money in a run-up
    assert late.by_trader["trader4"]["trades"] == 1 and late.followed_buys["trader4"] == 1
    assert summarize(late.run).closed_trades == 1


def test_trailing_stop_on_the_tokens_candles_and_reasons_for_skipped_buys():
    prices = [0.001, 0.001, 0.002, 0.0021, 0.0012, 0.0012]     # doubles, then falls 43% from the high
    stopped = replay(data([trade(Side.BUY, 0)], prices), DeskConfig(), "late")
    t, = stopped.run.trades
    assert t.exit_reasons == ["stop_loss"] and t.closed_at is not None
    unsafe = replay(data([trade(Side.BUY, 0)], prices, ok=False), DeskConfig(), "late")
    small = replay(data([trade(Side.BUY, 0, sol="0.01")], prices), DeskConfig(), "late")
    assert unsafe.run.trades == [] and unsafe.skips["failed safety checks"] == 1
    assert small.run.trades == [] and small.skips["too small to copy"] == 1
