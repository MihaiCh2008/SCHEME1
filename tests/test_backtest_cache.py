from datetime import timedelta

from scheme1.backtest.cache import CachedPools, CachedProvider, CacheFile
from scheme1.contracts import Interval, PoolSnapshot
from data_helpers import SYMBOL
from test_backtest import T0, PagedProvider, walk


class Clock:
    def __init__(self, now):
        self.now = now

    def __call__(self):
        return self.now


def test_candles_are_read_from_the_file_after_a_restart(tmp_path):
    candles = walk(50)
    path, clock = tmp_path / "cache.jsonl", Clock(T0)
    inner = PagedProvider(candles)
    first = CachedProvider(inner, CacheFile(path, clock))
    end = candles[-1].close_time
    batch = first.fetch_candles(SYMBOL, Interval.M5, limit=20, end=end).batch
    assert len(inner.calls) == 1

    again = CachedProvider(inner, CacheFile(path, clock))  # the machine restarted
    assert again.fetch_candles(SYMBOL, Interval.M5, limit=20, end=end).batch == batch
    assert len(inner.calls) == 1 and again.hits == 1
    again.fetch_candles(SYMBOL, Interval.M5, limit=20, end=end - timedelta(hours=1))  # another request
    again.fetch_candles(SYMBOL, Interval.M5, limit=20)  # "the latest": never cached
    assert len(inner.calls) == 3


def test_downloads_older_than_24_hours_are_dropped_and_the_empty_file_deleted(tmp_path):
    path, clock = tmp_path / "cache.jsonl", Clock(T0)
    candles = walk(30)
    CachedProvider(PagedProvider(candles), CacheFile(path, clock)).fetch_candles(
        SYMBOL, Interval.M5, limit=10, end=candles[-1].close_time)
    clock.now = T0 + timedelta(hours=23)
    assert len(CacheFile(path, clock)) == 1
    clock.now = T0 + timedelta(hours=25)  # D11
    assert len(CacheFile(path, clock)) == 0 and not path.exists()


def test_a_line_cut_short_by_a_crash_is_skipped_and_pools_are_kept_too(tmp_path):
    path, clock = tmp_path / "cache.jsonl", Clock(T0)
    snap = PoolSnapshot(symbol="solana:Amm", provider="geckoterminal", retrieved_at=T0,
                        pool_created_at=T0 - timedelta(days=1), content_sha256="0" * 64)

    class Pools:
        calls = 0

        def token_pools(self, mint, network="solana"):
            Pools.calls += 1
            return [(snap, "pumpswap")]

    assert CachedPools(Pools(), CacheFile(path, clock)).token_pools("Mint1") == [(snap, "pumpswap")]
    with path.open("a") as f:
        f.write('{"key": "pools|solana|Mint2", "at": ')  # the machine stopped mid-write
    assert CachedPools(Pools(), CacheFile(path, clock)).token_pools("Mint1") == [(snap, "pumpswap")]
    assert Pools.calls == 1


def test_top_pools_are_kept_per_token(tmp_path):
    path, clock = tmp_path / "cache.jsonl", Clock(T0)
    snap = PoolSnapshot(symbol="solana:Amm", provider="geckoterminal", retrieved_at=T0,
                        pool_created_at=T0 - timedelta(days=1), content_sha256="0" * 64)

    class Pools:
        asked = []

        def top_pools(self, mints, network="solana"):
            Pools.asked.append(list(mints))
            return {m: [(snap, "pumpswap")] if m == "A" else [] for m in mints}

    first = CachedPools(Pools(), CacheFile(path, clock)).top_pools(["A", "B"])
    again = CachedPools(Pools(), CacheFile(path, clock)).top_pools(["A", "B", "C"])  # after a restart
    assert first == {"A": [(snap, "pumpswap")], "B": []} and again["A"] == [(snap, "pumpswap")]
    assert Pools.asked == [["A", "B"], ["C"]]                 # only the new token is asked for
