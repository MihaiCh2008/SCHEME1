from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

from scheme1.backtest import History, summarize
from scheme1.backtest.copyreplay import (
    CopyData, _pick_pool, _skip_reason, price_at, replay, trader_price_usd, traders_own_results,
)
from scheme1.contracts import Interval, PoolSnapshot, SafetyCheck, SafetyReport, SafetyStatus, Side, TraderTrade
from scheme1.copytrade import CopyConfig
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
    assert late.run.audit_findings == [] and instant.run.audit_findings == []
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


def short_limit(minutes=10):
    """The copy rules with a short time limit, so a test needs only a few candles."""
    copy = CopyConfig()
    return DeskConfig(copy=replace(copy, exits=replace(copy.exits, max_hold=timedelta(minutes=minutes))))


def cut(d, last):
    """Nobody trades the coin after minute ``last``: GeckoTerminal then has no candles for it."""
    h = d.prices[MINT]
    d.prices[MINT] = History(h.symbol, h.interval, h.candles[:last + 1], (), 0)
    return d.prices[MINT].candles


def test_a_coin_nobody_trades_any_more_is_sold_at_the_last_price_when_its_time_limit_passes():
    d = data([trade(Side.BUY, 0)], [0.001, 0.001, 0.0011] + [0.0011] * 27)   # 30 minutes in the test
    left = cut(d, 2)
    cr = replay(d, short_limit(10), "late")
    t, = cr.run.trades
    bought = T0 + timedelta(seconds=70)                       # the buy (minute 0 + 10 s) copied 1 minute late
    assert t.opened_at == bought and t.closed_at == bought + timedelta(minutes=15)   # the limit + 5 minutes
    assert t.exit_reasons == ["time_limit"] and t.pnl > 0 and cr.closed_without_candle == 1
    assert cr.run.in_market[-1] is False and cr.run.audit_findings == []
    assert left[-1].close == D("0.0011")
    held = replay(data([trade(Side.BUY, 0)], [0.001] * 30), short_limit(60), "late")   # within its limit
    assert held.run.trades[0].closed_at is None and held.closed_without_candle == 0   # stays open, like live


def test_a_late_copy_bought_after_the_last_candle_is_sold_too():
    d = data([trade(Side.BUY, 2)], [0.001] * 30)
    cut(d, 2)                                                  # the trader's buy is the coin's last trade
    cr = replay(d, short_limit(10), "late")
    t, = cr.run.trades
    assert t.opened_at == T0 + 2 * M + timedelta(seconds=70) and t.closed_at == t.opened_at + timedelta(minutes=15)
    assert cr.closed_without_candle == 1 and cr.run.in_market[-1] is False


def test_a_late_copy_of_a_sell_uses_the_last_price_when_nobody_traded_for_minutes():
    d = data([trade(Side.BUY, 0), trade(Side.SELL, 20)], [0.001, 0.001, 0.0012] + [0.0012] * 27)
    cut(d, 2)                                                  # no candle near the trader's sell at minute 20
    cr = replay(d, DeskConfig(), "late")
    t, = cr.run.trades
    assert t.exit_reasons == ["trader_exit"] and t.closed_at == T0 + 20 * M + timedelta(seconds=70)
    assert t.pnl > 0 and cr.closed_without_candle == 0


def test_a_copy_stop_sells_everything_in_a_thin_minute():  # D24
    prices = [0.001, 0.001, 0.0007, 0.0006, 0.0006]           # the stop (-20%) is hit in minute 2
    d = data([trade(Side.BUY, 0)], prices)
    h = d.prices[MINT]
    thin = tuple(c if i < 2 else c.model_copy(update={"volume": D(1)}) for i, c in enumerate(h.candles))
    d.prices[MINT] = History(h.symbol, h.interval, thin, (), 0)  # 1 USD traded a minute
    now = replay(d, DeskConfig(), "late")
    t, = now.run.trades
    assert t.closed_at == thin[2].close_time and t.exit_reasons == ["stop_loss"] and now.run.in_market[-1] is False
    capped = DeskConfig(copy=replace(CopyConfig(), broker=replace(CopyConfig().broker, participation_pct=D(5))))
    before = replay(d, capped, "late")                        # the old rule: 5% of the minute's volume
    b, = before.run.trades
    assert b.closed_at is None and before.run.in_market[-1] is True   # most of it was still unsold


def test_skip_reasons_keep_the_failed_risk_checks():
    assert _skip_reason("risk: daily_loss, frequency") == "risk: daily_loss, frequency"
    assert _skip_reason("failed safety checks: mint_authority_revoked") == "failed safety checks"
    assert _skip_reason("already 5 copy positions (maximum 5)") == "already 5 copy positions"


def test_the_traders_own_results_count_only_tokens_bought_and_sold_in_the_period():
    other, third = "Other1111111111111111111111111111111111pump", "Third111111111111111111111111111111111pump"
    trades = [trade(Side.BUY, 0, sol="1", tokens="1000000"), trade(Side.SELL, 3, sol="1.6", tokens="1000000"),
              trade(Side.SELL, 1, sig="x").model_copy(update={"mint": other}),       # bought before the period
              trade(Side.BUY, 2, sig="y").model_copy(update={"mint": third})]        # not sold yet
    own = traders_own_results(data(trades, [0.0001] * 6))["trader4"]
    assert own.tokens == 1 and own.wins == 1 and own.still_held == 1
    assert own.spent_usd == 100 and own.profit_usd == 60 and own.return_pct == 60.0   # SOL at 100 USD


def test_pools_come_from_the_top_pools_list_and_the_rest_are_looked_up_one_by_one():
    from scheme1.backtest.copyreplay import collect_market
    from scheme1.contracts import CandleBatch, DataKind, Provenance
    from scheme1.data.providers.base import FetchResult, ProviderError

    curve = "solana:Curve111111111111111111111111111111111"
    other = "Other111111111111111111111111111111111pump"

    def snap(symbol):
        return PoolSnapshot(symbol=symbol, provider="geckoterminal", retrieved_at=T0,
                            pool_created_at=T0 - timedelta(days=1), content_sha256="0" * 64)

    class Gecko:
        alone = []

        def top_pools(self, mints, network="solana"):
            return {m: [(snap(POOL), "pumpswap")] if m == MINT else [] for m in mints}

        def token_pools(self, mint, network="solana"):
            Gecko.alone.append(mint)
            return [(snap(curve), "pump-fun")]

    class Candles:
        name = "fake"

        def fetch_candles(self, symbol, interval, *, limit=300, end=None):
            prov = Provenance(provider="fake", kind=DataKind.FIXTURE, retrieved_at=T0, content_sha256="0" * 64)
            batch = CandleBatch(symbol=symbol, interval=interval, provenance=prov,
                                candles=minutes([0.001] * 10, symbol=symbol).candles)
            return FetchResult(batch=batch, raw=b"[]")

    class Rpc:
        def token_info(self, mint, with_holders=False):
            raise ProviderError("rpc", "offline", "test")

    trades = [trade(Side.BUY, 0), trade(Side.BUY, 1, sig="b2").model_copy(update={"mint": other})]
    d = collect_market(Rpc(), Gecko(), Candles(), trades, T0, T0 + 10 * M, DeskConfig(), log=lambda *_: None)
    assert d.pools == {MINT: POOL, other: curve} and Gecko.alone == [other]
    assert not d.safety[MINT].tradable                          # no mint data: unverified, so not copied
