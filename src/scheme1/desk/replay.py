"""Stage 9: live = backtest. Replay a desk's recorded inputs through a fresh desk and compare the records.

The live loop and a backtest run the same code (ARCHITECTURE.md section 1). This check proves it on a real
run. A desk started with ``record_inputs=True`` keeps everything it was handed, in order, in
``desk_inputs``: candles with their data and safety checks, the followed traders' trades with the market
lookups, the pool moves of copied tokens, restarts and operator commands. A fresh desk in memory gets the
same inputs in the same order. Its decisions, orders, fills, desk events and final equity must equal the
live ones (record ids aside).

The inputs hold provider data, so they are kept 24 hours (D11): the check covers a run only while nothing
has been purged yet, so run it within the first 24 hours (``python -m scheme1.desk.cli replay-check``).
"""

from __future__ import annotations

from collections import Counter
from dataclasses import replace
from decimal import Decimal
from typing import Any

from scheme1.contracts import DataStatus, TraderTrade
from scheme1.desk.desk import DeskConfig, PaperDesk, candle_inputs_from, copy_market_from
from scheme1.desk.store import DeskStore


def replay(store: DeskStore, config: DeskConfig | None = None) -> tuple[DeskStore, Counter]:
    """A fresh in-memory desk store, after replaying ``store``'s recorded inputs."""
    if store.get_state("inputs_purged"):
        raise ValueError("inputs older than 24 hours were deleted (D11): replay a run younger than 24 hours")
    inputs = store.inputs()
    if not inputs or inputs[0][1] != "open":
        raise ValueError("no inputs recorded from the desk's start (run it with recording on, as `run` does)")
    opened = store.records("desk_opened")
    config = config or DeskConfig()
    if opened:  # the start cash and split the live desk began with
        weights = tuple((k, Decimal(v)) for k, v in opened[0]["weights"].items())
        config = replace(config, initial_cash=Decimal(opened[0]["initial_cash"]), weights=weights)
    fresh = DeskStore()
    desk: PaperDesk | None = None
    counts: Counter = Counter()
    for at, kind, p in inputs:
        counts[kind] += 1
        if kind == "open":
            desk = PaperDesk(fresh, config, now=at)  # a start, or a restart from the stored state
            continue
        assert desk is not None
        if kind == "candle":
            desk.on_candle(candle_inputs_from(p), now=at)
        elif kind == "trade":
            price = None if p["exit_price"] is None else Decimal(p["exit_price"])
            desk.on_trader_trade(TraderTrade.model_validate(p["trade"]), at, copy_market_from(p["market"]),
                                 market_note=p["market_note"], exit_price=price)
        elif kind == "close":
            desk.close_position(p["symbol"], Decimal(p["price"]), at, p["why"])
        elif kind == "move":
            desk.move_market(p["symbol"], p["market"], at, p["why"])
        elif kind == "data":
            desk.note_data(p["symbol"], DataStatus(p["status"]), at, p["detail"])
        elif kind == "pause":
            desk.pause(p["reason"], at)
        elif kind == "resume":
            desk.resume(at)
        elif kind == "kill":
            desk.kill(p["reason"], at)
        elif kind == "reset":
            desk.reset(at)
        else:
            raise ValueError(f"unknown recorded input {kind!r}")
    return fresh, counts


def _story(store: DeskStore) -> dict[str, list[tuple[Any, ...]]]:
    """What a run did, without record ids and write times."""
    snaps = store.records("snapshot")
    return {
        "decisions": [(r["symbol"], r["features_as_of"], r["signal"]) for r in store.records("decision")],
        "orders": [(o.sleeve, o.symbol, o.side.value, o.reason.value, o.quantity, o.reference_price, o.status.value,
                    o.filled_quantity, o.created_at) for o in store.orders().values()],
        "fills": [(f.symbol, f.side.value, f.quantity, f.price, f.fee, f.candle_open_time, f.filled_at)
                  for f in store.fills()],
        "desk events": [(r["event"], r["detail"]) for r in store.records("desk_event")],
        "final equity": [(snaps[-1]["equity"],)] if snaps else [],
    }


def replay_check(store: DeskStore, config: DeskConfig | None = None) -> tuple[list[str], Counter]:
    """Differences between the live records and the replayed ones (empty: the same), and what was replayed.
    The desk may still be running: its inputs and records are read from one state of the database."""
    with store.snapshot():
        fresh, counts = replay(store, config)
        live = _story(store)
    again = _story(fresh)
    diffs = []
    for name, a in live.items():
        b = again[name]
        counts[name] = len(a)
        if a != b:
            i = next((k for k, (x, y) in enumerate(zip(a, b)) if x != y), min(len(a), len(b)))
            first = (f"live {a[i] if i < len(a) else 'nothing'}, replay {b[i] if i < len(b) else 'nothing'}")
            diffs.append(f"{name}: live {len(a)}, replay {len(b)}; first difference at #{i + 1}: {first}")
    fresh.close()
    return diffs, counts
