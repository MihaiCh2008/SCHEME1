"""Download a pool's candle history for a backtest.

GeckoTerminal returns at most 1000 candles a call, newest first before ``before_timestamp``, so the history
is read in pages going back in time (5-minute candles: about 3.5 days a page). Each page is checked by
the same validator as live data, as of the page's own end (old data isn't "stale" for a backtest).

Kept in memory only: GeckoTerminal data may not be stored for more than 24 hours (D11), so a backtest
downloads the history it needs each time it runs.
"""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import datetime, timedelta

from scheme1.contracts import Candle, Interval
from scheme1.data.providers.base import MarketDataProvider
from scheme1.data.providers.geckoterminal import MAX_LIMIT
from scheme1.data.validate import ValidatorConfig, validate_batch


@dataclass(frozen=True)
class History:
    symbol: str
    interval: Interval
    candles: tuple[Candle, ...]  # closed, checked, oldest first
    issue_times: tuple[datetime, ...]  # open times of candles with a data issue (a gap before them, an outlier)
    calls: int  # provider requests made

    def has_issue(self, first: datetime, last: datetime) -> bool:
        """Is there a data issue at an open time between ``first`` and ``last`` (both included)?"""
        return bisect_right(self.issue_times, last) > bisect_left(self.issue_times, first)


def fetch_history(provider: MarketDataProvider, symbol: str, interval: Interval, start: datetime, end: datetime,
                  config: ValidatorConfig = ValidatorConfig()) -> History:
    """Closed candles with ``start <= open_time`` and ``close_time <= end``."""
    by_time: dict[datetime, Candle] = {}
    issues: set[datetime] = set()
    cursor, calls = end, 0
    while True:
        batch = provider.fetch_candles(symbol, interval, limit=MAX_LIMIT, end=cursor).batch
        calls += 1
        if not batch.candles:
            break
        as_of = max(c.close_time for c in batch.candles) + timedelta(seconds=1)
        result = validate_batch(batch, as_of, config)
        for c in result.clean:
            by_time.setdefault(c.open_time, c)
        issues |= {i.open_time for i in result.report.issues if i.open_time is not None}
        oldest = min(c.open_time for c in batch.candles)
        if oldest <= start or oldest >= cursor or len(batch.candles) < MAX_LIMIT:
            break  # reached the start, no progress, or a short page: the pool has no older candles
        cursor = oldest
    candles = sorted((c for t, c in by_time.items() if t >= start and c.close_time <= end), key=lambda c: c.open_time)
    for a, b in zip(candles, candles[1:]):  # pages can also miss candles between them
        if b.open_time - a.open_time > interval.duration:
            issues.add(a.open_time + interval.duration)
    return History(symbol=symbol, interval=interval, candles=tuple(candles),
                   issue_times=tuple(sorted(t for t in issues if start <= t <= end)), calls=calls)
