import json
from datetime import timedelta
from decimal import Decimal as D

import pytest

from scheme1.contracts import Side
from scheme1.desk.desk import PaperDesk
from scheme1.desk.replay import replay_check
from scheme1.desk.store import DeskStore
from test_copytrade_desk import NOW, feed, market, minute, trade
from test_desk import T0, TRADE, run


def test_a_recorded_run_with_a_restart_and_a_pause_replays_to_the_same_records(tmp_path):
    path = tmp_path / "desk.db"
    desk = PaperDesk(DeskStore(path), now=T0, record_inputs=True)
    run(desk, TRADE, stop=60)
    desk.store.close()
    at = TRADE[60].open_time
    again = PaperDesk(DeskStore(path), now=at, record_inputs=True)  # the machine restarted
    again.pause("a look", at)
    again.resume(at)
    run(again, TRADE, start=60)                                       # buys at 64, stopped out at 66
    diffs, counts = replay_check(again.store)
    assert diffs == [], diffs
    assert counts["open"] == 2 and counts["candle"] == len(TRADE) and counts["fills"] == 2
    assert counts["desk events"] == 2                                 # paused, resumed


def test_copy_trades_replay_to_the_same_records_too():
    desk = PaperDesk(DeskStore(), now=NOW, record_inputs=True)
    desk.on_trader_trade(trade(), NOW, market())
    feed(desk, minute(1, "0.001", h="0.0012"), minute(2, "0.0011"))
    later = NOW + timedelta(minutes=7)
    desk.on_trader_trade(trade(Side.SELL, sig="sig9", at=later), later, exit_price=D("0.0013"))
    diffs, counts = replay_check(desk.store)
    assert diffs == [] and counts["trade"] == 2 and counts["fills"] == 2


def test_a_changed_input_shows_up_as_a_difference():
    desk = PaperDesk(DeskStore(), now=T0, record_inputs=True)
    run(desk, TRADE)
    stop_candle = TRADE[66].open_time.isoformat().replace("+00:00", "Z")
    for seq, payload in desk.store._db.execute("SELECT seq, payload FROM desk_inputs WHERE kind = 'candle'").fetchall():
        p = json.loads(payload)
        if p["candle"]["open_time"] == stop_candle:          # the candle that hit the stop: make it calm
            p["candle"]["low"] = p["candle"]["close"] = p["candle"]["open"]
            desk.store._db.execute("UPDATE desk_inputs SET payload = ? WHERE seq = ?", (json.dumps(p), seq))
    diffs, _ = replay_check(desk.store)
    assert any(d.startswith("fills: live 2, replay 1") for d in diffs), diffs


def test_without_recording_or_after_24_hours_there_is_nothing_to_replay():
    plain = PaperDesk(DeskStore(), now=T0)
    run(plain, TRADE, stop=5)
    with pytest.raises(ValueError, match="no inputs recorded"):
        replay_check(plain.store)
    desk = PaperDesk(DeskStore(), now=T0, record_inputs=True)
    run(desk, TRADE)
    with desk.store.transaction():
        desk.store.purge_details(T0 + timedelta(days=2))               # D11: provider data goes after 24 hours
    assert desk.store.inputs() == []
    with pytest.raises(ValueError, match="24 hours"):
        replay_check(desk.store)


def test_replay_check_on_a_running_desk_compares_one_state(tmp_path):
    path = tmp_path / "desk.db"
    live = PaperDesk(DeskStore(path), now=NOW, record_inputs=True)
    live.on_trader_trade(trade(), NOW, market())
    checker = DeskStore(path)
    read_inputs = checker.inputs

    def inputs_then_the_desk_sells():
        out = read_inputs()
        if len(live.store.fills()) == 1:  # right after the check read the inputs, the trader sells: so do we
            later = NOW + timedelta(minutes=7)
            live.on_trader_trade(trade(Side.SELL, sig="sig9", at=later), later, exit_price=D("0.0013"))
        return out

    checker.inputs = inputs_then_the_desk_sells
    diffs, counts = replay_check(checker)
    assert diffs == [], diffs
    assert counts["trade"] == 1 and counts["fills"] == 1 and len(live.store.fills()) == 2
