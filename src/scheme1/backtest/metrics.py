"""Numbers that describe a backtest run, and how sure they are.

- Returns are on the bot sleeve's equity (half the money), marked to market at the end.
- ``insufficient_sample``: fewer than ``min_trades`` closed trades. Then the averages are shown but
  mean little; no 95% range is given (ARCHITECTURE.md: never a made-up number).
- The 95% range of the average trade uses the normal approximation (mean ± 1.96 × std / √n). If it
  includes 0, the run doesn't show the strategy makes money, even if the average is positive.
- Buy-and-hold is context only: the strategy is out of the market most of the time.
"""

from __future__ import annotations

import math
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from statistics import fmean, stdev

from scheme1.backtest.engine import BacktestRun

MIN_TRADES = 30


@dataclass(frozen=True)
class Metrics:
    closed_trades: int
    open_trades: int
    wins: int
    win_rate_pct: float | None
    return_pct: float
    return_before_costs_pct: float | None  # closed trades with no fees and no slippage (whole run only)
    max_drawdown_pct: float
    profit_factor: float | None  # gross profit / gross loss; None without losing trades
    avg_trade_pct: float | None
    ci95_pct: tuple[float, float] | None  # 95% range of the average trade
    best_trade_pct: float | None
    worst_trade_pct: float | None
    avg_hold_min: float | None
    time_in_market_pct: float
    fees: float
    exits: dict[str, int]
    insufficient_sample: bool
    buy_and_hold_pct: dict[str, float]


def _drawdown_pct(equity: list[Decimal]) -> float:
    peak, worst = Decimal(0), Decimal(0)
    for e in equity:
        peak = max(peak, e)
        if peak > 0:
            worst = max(worst, (peak - e) / peak)
    return float(worst * 100)


def summarize(run: BacktestRun, since: datetime | None = None, until: datetime | None = None,
              min_trades: int = MIN_TRADES) -> Metrics:
    """Metrics for the whole run, or for the part between ``since`` and ``until`` (trades by close time)."""
    points = [(t, e, m) for (t, e), m in zip(run.equity, run.in_market)
              if (since is None or t >= since) and (until is None or t <= until)]
    if not points:
        raise ValueError("no equity points in that period")
    start_equity = run.start_equity if since is None else points[0][1]
    closed = [t for t in run.trades if t.closed_at and (since is None or t.closed_at >= since)
              and (until is None or t.closed_at <= until)]
    pcts = [float(t.pnl_pct) for t in closed]
    wins = [t for t in closed if t.pnl > 0]
    gross_win = sum((t.pnl for t in wins), Decimal(0))
    gross_loss = -sum((t.pnl for t in closed if t.pnl < 0), Decimal(0))
    enough = len(closed) >= min_trades
    ci = None
    if enough and len(pcts) > 1:
        half = 1.96 * stdev(pcts) / math.sqrt(len(pcts))
        ci = (fmean(pcts) - half, fmean(pcts) + half)
    holds = [(t.closed_at - t.opened_at).total_seconds() / 60 for t in closed]
    return Metrics(
        closed_trades=len(closed),
        open_trades=sum(1 for t in run.trades if t.closed_at is None) if until is None else 0,
        wins=len(wins),
        win_rate_pct=len(wins) / len(closed) * 100 if closed else None,
        return_pct=float((points[-1][1] / start_equity - 1) * 100),
        return_before_costs_pct=(float(run.gross_pnl / run.start_equity * 100)
                                 if since is None and until is None else None),
        max_drawdown_pct=_drawdown_pct([start_equity] + [e for _, e, _ in points]),
        profit_factor=float(gross_win / gross_loss) if gross_loss > 0 else None,
        avg_trade_pct=fmean(pcts) if pcts else None,
        ci95_pct=ci,
        best_trade_pct=max(pcts) if pcts else None,
        worst_trade_pct=min(pcts) if pcts else None,
        avg_hold_min=fmean(holds) if holds else None,
        time_in_market_pct=sum(1 for _, _, m in points if m) / len(points) * 100,
        fees=float(run.fees),
        exits=dict(Counter(r for t in closed for r in t.exit_reasons)),
        insufficient_sample=not enough,
        buy_and_hold_pct={s: float((last / first - 1) * 100) for s, (first, last) in run.first_last.items()},
    )


def halves(run: BacktestRun, min_trades: int = MIN_TRADES) -> tuple[Metrics, Metrics]:
    """The first and second half of the period: a strategy that only works in one half is fragile."""
    middle = run.start + (run.end - run.start) / 2
    return summarize(run, until=middle, min_trades=min_trades), summarize(run, since=middle, min_trades=min_trades)
