from datetime import timedelta
from decimal import Decimal as D

from scheme1.contracts import Fill, Order, OrderReason, OrderStatus, OrderType, Side
from scheme1.desk.audit import audit
from scheme1.desk.desk import PaperDesk
from scheme1.desk.store import DeskStore
from data_helpers import SYMBOL
from test_copytrade_desk import NOW, bought_desk, trade
from test_desk import T0, TRADE, run


def bot_desk(stop=None):
    desk = PaperDesk(DeskStore(), now=T0)
    run(desk, TRADE, stop=stop)                     # bought at candle 64, stopped out at 66
    return desk


def the_buy(desk):
    return next(o for o in desk.store.orders().values() if o.side is Side.BUY)


def add(desk, *records):
    with desk.store.transaction():
        for r in records:
            kind, rid, at = ("order", r.order_id, r.updated_at) if isinstance(r, Order) else ("fill", r.fill_id, r.filled_at)
            desk.store.append(kind, rid, at, r, symbol=r.symbol)


def order(symbol=SYMBOL, at=T0, sleeve="bot", **changes):
    values = dict(intent_id="int_none", decision_id="dec_none", symbol=symbol, side=Side.BUY,
                  order_type=OrderType.MARKET, reason=OrderReason.SIGNAL, quantity=D(1), reference_price=D(1),
                  status=OrderStatus.OPEN, created_at=at, updated_at=at, not_before=at, sleeve=sleeve)
    return Order(**{**values, **changes})


def fill(o, **changes):
    values = dict(order_id=o.order_id, symbol=o.symbol, side=o.side, quantity=o.quantity, price=D("1.0025"),
                  reference_price=D(1), fee=D("0.00250625").quantize(D("1e-8")), candle_open_time=o.not_before,
                  filled_at=o.created_at, liquidity="taker")
    return Fill(**{**values, **changes})


def found(rep, text):
    return any(text in f for f in rep.findings)


def test_a_bot_trade_and_a_copy_trade_pass_the_audit():
    desk = bot_desk()
    rep = audit(desk.store, desk.config)
    assert rep.ok, rep.findings
    assert rep.counts["orders bot signal"] == 1 and rep.counts["orders bot stop_loss"] == 1
    assert rep.counts["fills"] == 2 and rep.counts["decisions BUY"] == 1
    copy, _ = bought_desk()
    later = NOW + timedelta(minutes=7)
    copy.on_trader_trade(trade(Side.SELL, sig="sig9", at=later), later, exit_price=D("0.0013"))
    rep = audit(copy.store, copy.config)
    assert rep.ok, rep.findings
    assert rep.counts["orders copy signal"] == 1 and rep.counts["orders copy trader_exit"] == 1


def test_a_copy_bought_and_sold_in_the_same_pass_keeps_its_order_in_time():
    """Stage 9, 2026-12-10 01:14: trader1 bought and sold within a minute. The copy buy was dated when its price was
    read, 2 seconds into the pass, and the sale at the start of the pass: the records showed the sale first."""
    from test_copytrade_desk import market
    desk = PaperDesk(DeskStore(), now=NOW)
    desk.on_trader_trade(trade(), NOW, market(at=NOW + timedelta(seconds=2)))
    desk.on_trader_trade(trade(Side.SELL, sig="sig9"), NOW, exit_price=D("0.0009"))
    buy, sell = sorted(desk.store.fills(), key=lambda f: f.side is Side.SELL)
    assert sell.filled_at == buy.filled_at == NOW + timedelta(seconds=2)
    rep = audit(desk.store, desk.config)
    assert rep.ok, rep.findings


def test_an_order_without_an_intent_a_verdict_or_a_decision_is_found():
    desk = bot_desk()
    add(desk, order(symbol="solana:Other", at=T0 + timedelta(days=1)))
    rep = audit(desk.store, desk.config)
    assert found(rep, "no order intent")


def test_look_ahead_wrong_costs_and_selling_more_than_held_are_found():
    desk = bot_desk(stop=66)                        # holding the position bought at candle 64
    buy = the_buy(desk)
    early = buy.not_before - timedelta(minutes=5)   # a candle that opened before the decision's candle closed
    add(desk, fill(buy, candle_open_time=early, filled_at=buy.created_at - timedelta(minutes=1),
                   price=D("1.01"), fee=D("0.5")))
    sell = order(at=buy.created_at + timedelta(hours=1), side=Side.SELL, reason=OrderReason.STOP_LOSS,
                 quantity=D(10_000))
    add(desk, sell, fill(sell, side=Side.SELL, price=D("0.9975"), fee=D("24.94")))
    rep = audit(desk.store, desk.config)
    assert found(rep, "filled before the order existed")
    assert found(rep, "opened before the decision's candle closed")
    assert found(rep, "with 0.25% slippage") and found(rep, "is not 0.25% of the fill")
    assert found(rep, "held only")


def test_a_token_in_two_sleeves_and_broken_limits_are_found():
    desk = bot_desk(stop=66)
    buy = the_buy(desk)
    copy_buy = order(at=buy.created_at + timedelta(minutes=30), sleeve="copy", decision_id="copy_x")
    add(desk, copy_buy, fill(copy_buy, price=D("1.01"), fee=D("0.0101")))
    soon = order(at=buy.created_at + timedelta(minutes=5))             # same token, 5 minutes later
    many = [order(symbol=f"solana:Pool{i}", at=T0 + timedelta(days=1, minutes=i)) for i in range(21)]
    add(desk, soon, *many)
    rep = audit(desk.store, desk.config)
    assert found(rep, "the bot sleeve already holds this token")
    assert found(rep, "after the last order on the token")
    assert found(rep, "20 orders already that day (limit 20)")


def test_a_live_desk_with_a_waiting_exit_or_a_position_past_its_limit_is_stuck():
    desk = bot_desk(stop=66)                                   # holding since candle 64 (05:20)
    buy = the_buy(desk)
    assert audit(desk.store, desk.config, now=buy.created_at + timedelta(hours=2)).ok   # within 2 h + 15 min
    late = audit(desk.store, desk.config, now=buy.created_at + timedelta(hours=3))
    assert any("past its 2-hour limit" in f for f in late.findings)
    waiting = order(at=buy.created_at + timedelta(minutes=30), side=Side.SELL, reason=OrderReason.STOP_LOSS)
    add(desk, waiting)
    rep = audit(desk.store, desk.config, now=buy.created_at + timedelta(minutes=100))
    assert any("waiting since" in f and "70 minutes" in f for f in rep.findings)
