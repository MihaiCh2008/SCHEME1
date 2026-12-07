"""Stage 8: backtesting. Replays history through the same desk code as live paper trading."""

from scheme1.backtest.engine import BacktestRun, assumed_safe, run_backtest
from scheme1.backtest.history import History, fetch_history
from scheme1.backtest.metrics import MIN_TRADES, Metrics, halves, summarize

__all__ = ["MIN_TRADES", "BacktestRun", "History", "Metrics", "assumed_safe", "fetch_history", "halves",
           "run_backtest", "summarize"]
