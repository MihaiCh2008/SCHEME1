from datetime import timedelta

from scheme1.contracts import Interval, Side, Signal
from scheme1.data.providers.base import FetchResult
from scheme1.data.store import CandleStore
from scheme1.desk.cli import describe, main, run_step
from scheme1.desk.desk import PaperDesk
from scheme1.desk.store import DeskStore
from data_helpers import SYMBOL, make_batch
from test_desk import SAFE, TRADE, T0


class FakeProvider:
    """Serves the candles that have closed by ``now``, plus the one still open, like GeckoTerminal."""

    name = "fake"

    def __init__(self):
        self.now = T0

    def fetch_candles(self, symbol, interval, *, limit=300, end=None):
        shown = [c for c in TRADE if c.open_time < self.now]
        shown = [c if c.close_time <= self.now else c.model_copy(update={"closed": False}) for c in shown][-limit:]
        return FetchResult(batch=make_batch(shown, retrieved_at=self.now), raw=b"[]")


def test_run_step_starts_at_the_newest_candle_and_catches_up_without_deciding_on_old_ones():
    desk, candles, provider = PaperDesk(DeskStore(), now=T0), CandleStore(), FakeProvider()

    def at(i):  # 30 seconds after candle i closed
        provider.now = TRADE[i].close_time + timedelta(seconds=30)
        return run_step(desk, candles, provider, [SYMBOL], Interval.M5, provider.now, lambda sym: SAFE)

    first = at(63)
    assert len(first) == 1 and first[0].candle_open_time == TRADE[63].open_time   # no replay of the past
    assert first[0].decision.signal is Signal.BUY and first[0].verdict.approved
    assert at(63) == []                                                           # nothing new yet
    caught_up = at(65)                                                            # the desk missed candle 64
    assert [r.candle_open_time for r in caught_up] == [TRADE[64].open_time, TRADE[65].open_time]
    assert caught_up[0].decision is None and caught_up[0].fills[0].side is Side.BUY
    assert caught_up[1].decision is not None
    assert any("BUY" in line for line in describe(caught_up[0]))


def test_status_and_controls_from_the_command_line(tmp_path, capsys):
    db = str(tmp_path / "desk.db")
    assert main(["--db", db, "status"]) == 1 and "no paper desk" in capsys.readouterr().out  # nothing created
    PaperDesk(DeskStore(db), now=T0).store.close()
    assert main(["--db", db, "status"]) == 0
    out = capsys.readouterr().out
    assert "state: normal" in out and "integrity: ok" in out and "trades: 0 closed" in out
    assert main(["--db", db, "kill", "--reason", "test"]) == 0 and "emergency_stop" in capsys.readouterr().out
    assert main(["--db", db, "reset"]) == 0 and "state: normal" in capsys.readouterr().out
    assert main(["--db", db, "verify"]) == 0
    capsys.readouterr()
    assert main(["--db", db, "audit"]) == 0 and "result: ok" in capsys.readouterr().out
    assert main(["--db", db, "replay-check"]) == 1 and "no inputs recorded" in capsys.readouterr().out


def test_replay_check_from_the_command_line(tmp_path, capsys):
    db = str(tmp_path / "desk.db")
    from test_desk import TRADE, run
    desk = PaperDesk(DeskStore(db), now=T0, record_inputs=True)
    run(desk, TRADE)
    desk.store.close()
    assert main(["--db", db, "pause", "--reason", "check"]) == 0     # recorded too
    capsys.readouterr()
    assert main(["--db", db, "replay-check"]) == 0
    out = capsys.readouterr().out
    assert "2 start(s)" in out and "2 fills" in out and "the same records as the live run" in out


def test_status_verify_and_audit_only_look_even_at_a_running_desk(tmp_path, capsys):
    db = str(tmp_path / "desk.db")
    from test_desk import TRADE, run
    desk = PaperDesk(DeskStore(db), now=T0, record_inputs=True)     # still open: the desk is running
    run(desk, TRADE, stop=65)                                       # holding a position
    store = desk.store
    store._db.execute("DELETE FROM desk_state WHERE key = 'guards'")  # its saved protective exits are lost
    before = (len(store.records()), len(store.inputs()))
    for command in ("status", "verify", "audit"):
        assert main(["--db", db, command]) == 1
        assert "missing from the saved state" in capsys.readouterr().out
    assert (len(store.records()), len(store.inputs())) == before    # no emergency stop, no repair, no input
    assert store.get_state("guards") is None and desk.state.value == "normal"
    store.close()


# ---------------------------------------------------------------- copy loop

from datetime import datetime, timezone  # noqa: E402
from decimal import Decimal  # noqa: E402

from scheme1.contracts import CandleBatch, DataKind, Provenance  # noqa: E402
from scheme1.copytrade import PollResult  # noqa: E402
from scheme1.desk.cli import copy_step, describe_copy  # noqa: E402
from test_copytrade_desk import FOLLOWED, MINT, NOW, POOL, market, minute, trade  # noqa: E402


class FakeWatcher:
    def __init__(self, *rounds):
        self.rounds = list(rounds)

    def poll(self, cursors):
        trades = self.rounds.pop(0) if self.rounds else []
        return PollResult(trades=trades, cursors={FOLLOWED: trades[-1].signature if trades else "c0"})


class OneMinuteCandles:
    """Serves the copy pool's 1-minute candles that have closed by ``now``."""

    name = "fake"

    def __init__(self, candles):
        self.candles, self.now = candles, NOW

    def fetch_candles(self, symbol, interval, *, limit=300, end=None):
        shown = [c for c in self.candles if c.close_time <= self.now][-limit:]
        prov = Provenance(provider="fake", kind=DataKind.FIXTURE, retrieved_at=self.now, content_sha256="0" * 64)
        return FetchResult(batch=CandleBatch(symbol=symbol, interval=interval, provenance=prov, candles=tuple(shown)),
                           raw=b"[]")


def test_a_copy_past_its_time_limit_with_no_new_candle_is_sold_at_the_current_price():
    desk = PaperDesk(DeskStore(), now=NOW)
    provider = OneMinuteCandles([minute(i, "0.001") for i in range(0, 3)])   # then nobody trades the coin
    watcher, store = FakeWatcher([trade()]), CandleStore()
    resolve = lambda mint: (market(), "")  # noqa: E731
    copies, _, _ = copy_step(desk, watcher, store, provider, resolve, lambda s: None, NOW)
    assert copies[0].action == "bought"

    provider.now = almost = NOW + timedelta(hours=24, minutes=4)          # past the 24 hours, within 5 minutes
    _, steps, notes = copy_step(desk, watcher, store, provider, resolve, lambda s: Decimal("0.0009"), almost)
    assert len(steps) == 3 and desk.ledgers["copy"].quantity(POOL) > 0 and notes == []

    provider.now = due = NOW + timedelta(hours=24, minutes=5)
    _, _, notes = copy_step(desk, watcher, store, provider, resolve, lambda s: None, due)
    assert desk.ledgers["copy"].quantity(POOL) > 0 and "no current price" in notes[0]   # tries again next minute
    _, _, notes = copy_step(desk, watcher, store, provider, resolve, lambda s: Decimal("0.0009"), due)
    assert desk.ledgers["copy"].quantity(POOL) == 0 and "time limit with no new candle: SELL" in notes[0]
    trip, = desk.status()["sleeves"]["copy"]["trades"]
    assert trip.exit_reasons == ["time_limit"] and trip.closed_at == due and desk.check() == []


def test_copy_loop_buys_runs_the_positions_candles_and_sells_when_the_trader_does():
    desk = PaperDesk(DeskStore(), now=NOW)
    looked_up = []

    def resolve(mint):
        looked_up.append(mint)
        return market(), ""

    candles = [minute(i, "0.001", h="0.00105", lo="0.00098") for i in range(0, 4)]
    provider = OneMinuteCandles(candles)
    tiny = trade(sol="0.01", sig="tiny", mint="OtherMint")
    watcher = FakeWatcher([tiny, trade()], [], [trade(Side.SELL, sig="sell", at=NOW + timedelta(minutes=3))])
    store = CandleStore()

    copies, steps, _ = copy_step(desk, watcher, store, provider, resolve, lambda s: None, NOW)
    assert [c.action for c in copies] == ["skipped", "bought"] and looked_up == [trade().mint]  # tiny: no lookups
    assert "not looked up" in copies[0].reasons and desk.cursors == {FOLLOWED: "sig1"}
    assert any("bought" in line for line in describe_copy(copies[1]))

    provider.now = NOW + timedelta(minutes=2, seconds=30)
    _, steps, _ = copy_step(desk, watcher, store, provider, resolve, lambda s: None, provider.now)
    assert [s.candle_open_time.minute for s in steps] == [3, 4, 5]       # every 1-minute candle closed by now
    assert desk.ledgers["copy"].quantity(POOL) > 0                       # no stop hit

    provider.now = NOW + timedelta(minutes=3, seconds=30)
    copies, _, _ = copy_step(desk, watcher, store, provider, resolve, lambda s: Decimal("0.0012"), provider.now)
    assert copies[0].action == "sold" and desk.ledgers["copy"].quantity(POOL) == 0


class PoolCandles:
    """Serves each pool's 1-minute candles that have closed by ``now``."""

    name = "fake"

    def __init__(self, by_pool):
        self.by_pool, self.now, self.asked = by_pool, NOW, []

    def fetch_candles(self, symbol, interval, *, limit=300, end=None):
        self.asked.append((symbol, limit))
        shown = [c for c in self.by_pool.get(symbol, []) if c.close_time <= self.now][-limit:]
        prov = Provenance(provider="fake", kind=DataKind.FIXTURE, retrieved_at=self.now, content_sha256="0" * 64)
        return FetchResult(batch=CandleBatch(symbol=symbol, interval=interval, provenance=prov, candles=tuple(shown)),
                           raw=b"[]")


def test_a_copied_token_that_moves_to_a_new_pool_is_followed_there():
    from scheme1.desk.replay import replay_check
    new_pool = "solana:BjpwcdfcUrr6M1kqfLvcoRRYsJ1R9WrEUMrZd6GKCyNu"
    desk = PaperDesk(DeskStore(), now=NOW, record_inputs=True)
    curve = [minute(i, "0.001") for i in range(0, 2)]                  # the bonding curve: full after 2 minutes
    dex = [minute(i, "0.002", h="0.0024", lo="0.0019", symbol=new_pool) for i in range(2, 9)]
    provider = PoolCandles({POOL: curve, new_pool: dex})
    sell_at = NOW + timedelta(minutes=8)
    watcher = FakeWatcher([trade()], [], [], [], [], [trade(Side.SELL, sig="sell", at=sell_at)])
    store, asked, priced = CandleStore(), [], []

    def market_now(mint, pool):
        asked.append((mint, pool))
        return (None if len(asked) == 1 else new_pool), "the bonding curve is full"

    def price_of(pool):
        priced.append(pool)
        return Decimal("0.0021")

    def step(at):
        provider.now = at
        return copy_step(desk, watcher, store, provider, lambda mint: (market(), ""), price_of, at, market_now)

    assert step(NOW)[0][0].action == "bought"
    assert len(step(NOW + timedelta(minutes=1, seconds=53))[1]) == 2    # the curve's 2 candles
    assert step(NOW + timedelta(minutes=3, seconds=53))[1] == [] and asked == []   # quiet for 2:53: no look yet
    _, steps, notes = step(NOW + timedelta(minutes=4, seconds=53))      # quiet for 3:53: where does it trade?
    assert asked == [(MINT, POOL)] and steps == [] and notes == [] and desk.market_of(POOL) == POOL  # stays
    _, steps, notes = step(NOW + timedelta(minutes=5, seconds=53))      # now the token trades elsewhere
    assert len(asked) == 2 and desk.market_of(POOL) == new_pool and "trades in pool Bjpw…CyNu now" in notes[0]
    assert (new_pool, 6) in provider.asked                              # enough candles to catch up
    assert [(s.symbol, s.candle_open_time.minute) for s in steps] == [(POOL, m) for m in (5, 6, 7, 8)]
    assert desk.status()["sleeves"]["copy"]["positions"][0]["mark"] == Decimal("0.002")
    copies, _, _ = step(sell_at)                                        # the trader sells: at the new pool's price
    assert copies[0].action == "sold" and priced == [new_pool] and copies[0].fills[0].symbol == POOL
    assert desk.ledgers["copy"].quantity(POOL) == 0 and desk.check() == []
    diffs, counts = replay_check(desk.store)
    assert diffs == [] and counts["move"] == 1


def test_candles_a_late_provider_sends_at_once_are_all_run():
    """GeckoTerminal ran up to 50 minutes late on 2026-12-09. When it catches up, its newest 15 candles leave a
    hole after the desk's last candle: the desk asks again for every minute since, so a stop isn't skipped."""
    from scheme1.desk.replay import replay_check
    desk = PaperDesk(DeskStore(), now=NOW, record_inputs=True)
    candles = [minute(i, "0.001") for i in range(0, 40)]
    candles[20] = minute(20, "0.001", lo="0.0007")                     # a dip through the stop, 20% under the buy
    provider = PoolCandles({POOL: candles})
    watcher, store = FakeWatcher([trade()]), CandleStore()

    def step(at, provider_until):                                       # the provider may lag behind the clock
        provider.now = provider_until
        return copy_step(desk, watcher, store, provider, lambda mint: (market(), ""), lambda s: None, at)

    assert step(NOW, NOW)[0][0].action == "bought"
    late = NOW + timedelta(minutes=2, seconds=30)
    assert len(step(late, late)[1]) == 3                                # minutes 0-2
    assert step(NOW + timedelta(minutes=30), late)[1] == []             # the provider is stuck: nothing new
    provider.asked.clear()
    caught_up = NOW + timedelta(minutes=40, seconds=30)
    _, steps, _ = step(caught_up, caught_up)                            # then it sends minutes 25-39 at once
    assert provider.asked == [(POOL, 15), (POOL, 40)]                   # asked again for every minute since 3
    assert [s.candle_open_time for s in steps] == [c.open_time for c in candles[3:]]
    trip, = desk.status()["sleeves"]["copy"]["trades"]
    assert trip.exit_reasons == ["stop_loss"] and trip.closed_at == candles[20].close_time
    assert desk.check() == [] and replay_check(desk.store)[0] == []
    provider.asked.clear()
    step(caught_up + timedelta(minutes=1), caught_up + timedelta(minutes=1))
    assert provider.asked == []                                         # sold: nothing to watch any more



def test_the_pool_lookup_follows_a_full_bonding_curve_once_per_coin_every_10_minutes():
    from types import SimpleNamespace
    from scheme1.data.providers.base import ProviderError
    from scheme1.desk.cli import market_finder

    curve, dex, small = "solana:Curve", "solana:Dex", "solana:Small"
    listed = {
        "graduated": [(curve, "pump-fun"), (dex, "pumpswap"), (small, "meteora")],   # most traded first
        "on the curve": [(curve, "pump-fun")],
        "quiet": [(dex, "pumpswap"), (small, "meteora")],
        "gone": [(small, "meteora")],
    }

    class Gecko:
        calls = 0

        def token_pools(self, mint):
            Gecko.calls += 1
            if mint == "broken":
                raise ProviderError("geckoterminal", "http_429", "slow down")
            return [(SimpleNamespace(symbol=sym), dex_id) for sym, dex_id in listed[mint]]

    clock = [NOW]
    find = market_finder(Gecko(), clock=lambda: clock[0])
    pool, why = find("graduated", curve)
    assert pool == dex and "bonding curve is full" in why and "pumpswap" in why and Gecko.calls == 1
    clock[0] = NOW + timedelta(minutes=9)
    assert find("graduated", curve) == (None, "") and Gecko.calls == 1    # looked up 9 minutes ago: not again
    clock[0] = NOW + timedelta(minutes=10)
    assert find("graduated", curve)[0] == dex and Gecko.calls == 2
    assert find("on the curve", curve) == (None, "")                     # not full yet: nowhere else to go
    assert find("quiet", dex) == (None, "")                              # a quiet coin in a DEX pool stays
    pool, why = find("gone", dex)                                         # its pool is no longer listed
    assert pool == small and "no longer listed" in why
    assert find("broken", curve) == (None, "") and Gecko.calls == 6
