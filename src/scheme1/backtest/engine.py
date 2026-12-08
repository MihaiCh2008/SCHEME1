"""Replay history through the real paper desk (ARCHITECTURE.md section 1: the backtest runs the same chain).

Every closed candle of every pool, in close-time order, goes through ``PaperDesk.on_candle`` exactly like
live paper trading: features from the last 64 candles, agents, decision, risk engine, broker, ledger.
The desk's clock is the candle's close time, so a decision fills at the next open (no look-ahead).

What a backtest can't reproduce, and how it is handled:
- **Data status.** Live, a fetch of 80 candles is DEGRADED while it contains a gap or an outlier. Here a
  candle's step is DEGRADED while a data issue lies within its last 80 candles: the same rule.
- **Token safety.** There is no history of liquidity, holders or mint settings. The caller passes one
  safety report per pool for the whole period: today's (with the caveat) or an assumption for research.
- Only the bot sleeve trades; the copy sleeve stays idle (its own backtest needs the traders' history).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from decimal import Decimal

from scheme1.accounting import RoundTrip, gross_pnl, round_trips
from scheme1.backtest.history import History
from scheme1.contracts import DataStatus, SafetyCheck, SafetyReport, SafetyStatus, Signal, ValidationReport
from scheme1.desk.audit import audit
from scheme1.desk.desk import CandleInputs, DeskConfig, PaperDesk
from scheme1.desk.store import DeskStore
from scheme1.features import LOOKBACK, compute_features

FETCH_WINDOW = LOOKBACK + 16  # candles the live loop fetches each pass


def assumed_safe(symbol: str, at: datetime) -> SafetyReport:
    """A safety report that lets the token trade, for research runs. Never used by the live desk."""
    return SafetyReport(symbol=symbol, checked_at=at, safety_config_version="backtest-assumption", tradable=True,
                        checks=(SafetyCheck(name="assumed_for_backtest", status=SafetyStatus.PASS,
                                            observed="no safety history exists", limit="research assumption"),))


@dataclass
class BacktestRun:
    label: str
    symbols: list[str]
    start: datetime
    end: datetime
    start_equity: Decimal  # the bot sleeve's
    end_equity: Decimal
    equity: list[tuple[datetime, Decimal]] = field(default_factory=list)  # bot sleeve, after each time step
    in_market: list[bool] = field(default_factory=list)  # holding something after each time step
    trades: list[RoundTrip] = field(default_factory=list)  # closed and still open (closed_at None)
    decisions: int = 0
    buy_signals: int = 0
    orders: Counter = field(default_factory=Counter)  # final order status counts
    risk_rejections: Counter = field(default_factory=Counter)  # failed check names
    fees: Decimal = Decimal(0)
    gross_pnl: Decimal = Decimal(0)  # closed trades with no fees and no slippage
    first_last: dict[str, tuple[Decimal, Decimal]] = field(default_factory=dict)  # first open, last close per pool
    audit_findings: list[str] = field(default_factory=list)  # Stage 9 record check of the desk that ran (empty: ok)


def run_backtest(histories: list[History], config: DeskConfig, safety: dict[str, SafetyReport],
                 label: str) -> BacktestRun:
    histories = [h for h in histories if h.candles]
    if not histories:
        raise ValueError("no candles to replay")
    interval = histories[0].interval
    if any(h.interval != interval for h in histories):
        raise ValueError("all pools must use the same candle interval")
    start = min(h.candles[0].open_time for h in histories)
    desk = PaperDesk(DeskStore(), config, now=start)
    bot = desk.ledgers["bot"]
    run = BacktestRun(label=label, symbols=[h.symbol for h in histories], start=start,
                      end=max(h.candles[-1].close_time for h in histories), start_equity=bot.initial_cash,
                      end_equity=bot.initial_cash)
    by_symbol = {h.symbol: h for h in histories}
    steps = sorted((c.close_time, h.symbol, i) for h in histories for i, c in enumerate(h.candles))
    window = FETCH_WINDOW * interval.duration

    for n, (close_time, sym, i) in enumerate(steps):
        h = by_symbol[sym]
        c = h.candles[i]
        features = compute_features(h.candles[max(0, i - LOOKBACK + 1): i + 1], sym, interval, close_time)
        degraded = h.has_issue(close_time - window, c.open_time)
        report = ValidationReport(batch_id=f"backtest_{sym}", status=DataStatus.DEGRADED if degraded else DataStatus.OK,
                                  candles_in=FETCH_WINDOW, candles_out=FETCH_WINDOW, checked_at=close_time)
        r = desk.on_candle(CandleInputs(c, report, safety[sym], features), now=close_time)
        if r.decision is not None:
            run.decisions += 1
            run.buy_signals += r.decision.signal is Signal.BUY
        if r.verdict is not None and not r.verdict.approved:
            run.risk_rejections.update(ch.name for ch in r.verdict.checks if not ch.passed)
        last_of_time = n + 1 == len(steps) or steps[n + 1][0] != close_time
        if last_of_time and r.snapshot is not None:
            run.equity.append((close_time, r.snapshot.equity))
            run.in_market.append(bool(bot.open_symbols()))

    orders = desk.store.orders()
    fills = [f for f in desk.store.fills() if orders[f.order_id].sleeve == "bot"]
    run.trades = round_trips(fills, orders)
    run.gross_pnl = gross_pnl(fills)
    run.orders = Counter(o.status.value for o in orders.values() if o.sleeve == "bot")
    run.fees = bot.fees_paid
    run.end_equity = run.equity[-1][1] if run.equity else bot.initial_cash
    run.first_last = {h.symbol: (h.candles[0].open, h.candles[-1].close) for h in histories}
    run.audit_findings = desk.check() + audit(desk.store, config).findings
    desk.store.close()
    return run
