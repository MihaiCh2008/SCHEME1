"""Keep a backtest's downloads in a file for up to 24 hours, so an interrupted run can start again.

A long backtest makes hundreds of requests at a few a minute (GeckoTerminal's free limit), and a machine
restart loses everything held in memory. ``CachedProvider`` and ``CachedPools`` wrap the real sources: each
answer is added to a JSON-lines file as soon as it arrives, and a run started again over the same period
reads it from there instead of asking again.

D11: GeckoTerminal data is kept at most 24 hours. Older lines are dropped whenever the file is opened, and
the file is deleted when none is left. Only our parsed candles and pool data are stored, never the raw
responses. Keep the file out of git (the scratchpad, or the git-ignored ``backtest_results/``).
"""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

from scheme1.contracts import CandleBatch, Interval, PoolSnapshot
from scheme1.data.providers.base import FetchResult, MarketDataProvider

MAX_AGE = timedelta(hours=24)  # D11


def _utc_now() -> datetime:
    return datetime.now(timezone.utc)


class CacheFile:
    def __init__(self, path: Path | str, clock: Callable[[], datetime] = _utc_now, max_age: timedelta = MAX_AGE):
        self.path, self.clock = Path(path), clock
        self._entries: dict[str, Any] = {}
        if not self.path.exists():
            return
        now, kept = clock(), []
        for line in self.path.read_text().splitlines():
            try:
                entry = json.loads(line)
            except json.JSONDecodeError:
                continue  # a line cut short when the machine stopped
            if now - datetime.fromisoformat(entry["at"]) <= max_age:
                self._entries[entry["key"]] = entry["value"]
                kept.append(line)
        if kept:
            self.path.write_text("\n".join(kept) + "\n")
        else:
            self.path.unlink()

    def get(self, key: str) -> Any:
        return self._entries.get(key)

    def put(self, key: str, value: Any) -> None:
        self._entries[key] = value
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self.path.open("a") as f:
            f.write(json.dumps({"key": key, "at": self.clock().isoformat(), "value": value}) + "\n")

    def __len__(self) -> int:
        return len(self._entries)


class CachedProvider:
    """A candle provider whose answers for a fixed ``end`` are kept in a ``CacheFile``."""

    def __init__(self, inner: MarketDataProvider, cache: CacheFile):
        self.inner, self.cache, self.name = inner, cache, inner.name
        self.hits = 0

    def fetch_candles(self, symbol: str, interval: Interval, *, limit: int = 300,
                      end: datetime | None = None) -> FetchResult:
        if end is None:  # "the latest candles" changes every minute: never cached
            return self.inner.fetch_candles(symbol, interval, limit=limit, end=end)
        key = f"candles|{symbol}|{interval.value}|{limit}|{end.isoformat()}"
        saved = self.cache.get(key)
        if saved is not None:
            self.hits += 1
            return FetchResult(batch=CandleBatch.model_validate(saved), raw=b"")
        result = self.inner.fetch_candles(symbol, interval, limit=limit, end=end)
        self.cache.put(key, result.batch.model_dump(mode="json"))
        return result


class CachedPools:
    """``token_pools`` of a pool source, kept in a ``CacheFile``."""

    def __init__(self, inner: Any, cache: CacheFile):
        self.inner, self.cache = inner, cache

    def token_pools(self, mint: str, network: str = "solana") -> list[tuple[PoolSnapshot, str]]:
        key = f"pools|{network}|{mint}"
        saved = self.cache.get(key)
        if saved is not None:
            return _pools(saved)
        pools = self.inner.token_pools(mint, network)
        self.cache.put(key, _saved(pools))
        return pools

    def top_pools(self, mints: list[str], network: str = "solana") -> dict[str, list[tuple[PoolSnapshot, str]]]:
        """``top_pools`` of a pool source, kept per token: only the tokens not kept yet are asked for."""
        out = {m: _pools(self.cache.get(f"top|{network}|{m}")) for m in mints
               if self.cache.get(f"top|{network}|{m}") is not None}
        missing = [m for m in mints if m not in out]
        if missing:
            fetched = self.inner.top_pools(missing, network)
            for m in missing:
                self.cache.put(f"top|{network}|{m}", _saved(fetched.get(m, [])))
                out[m] = fetched.get(m, [])
        return out


def _saved(pools: list[tuple[PoolSnapshot, str]]) -> list:
    return [[snap.model_dump(mode="json"), dex] for snap, dex in pools]


def _pools(saved: list) -> list[tuple[PoolSnapshot, str]]:
    return [(PoolSnapshot.model_validate(snap), dex) for snap, dex in saved]
