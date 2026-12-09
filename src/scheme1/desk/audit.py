"""Stage 9: check every record of a paper desk, end to end (``python -m scheme1.desk.cli audit``).

``PaperDesk.check`` already proves the audit log's hash chain and the books (rebuilt from the fills). This
audit reads every record and checks that the story they tell holds together:

1. **Every order is explained.** A bot order by a BUY or SELL decision, a copy buy by a followed trader's
   trade, and both by an approved risk verdict whose checks all passed. An exit (stop, take profit, time
   limit, the trader's sell) only while the sleeve held the token.
2. **No look-ahead.** No fill before its order existed. A bot order fills in a candle that opened at or
   after the close of the candle it was decided on. A copy buy fills at or after the trader's trade.
3. **Costs.** Every fill pays its sleeve's slippage and fee (``DeskConfig.brokers``), to the last digit.
4. **Holdings.** A token is held by one sleeve at a time, and nothing is sold that wasn't held.
5. **Limits.** A new buy comes after fewer than ``max_orders_per_day`` orders of its sleeve that UTC day,
   and at least ``cooldown`` after the last order on the same token.
6. **Nothing stuck** (only with ``now``, for a live desk): no exit has waited more than an hour, and no
   position is held more than 15 minutes past its sleeve's time limit (2 hours bot, 24 hours copy).

Each finding names the record and says what is wrong in plain words. No finding: the records agree.
Costs and limits are checked against the ``DeskConfig`` given, which must be the one the desk ran with.
"""

from __future__ import annotations

from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal

from scheme1.accounting import fee_for
from scheme1.contracts import Fill, Order, OrderReason, Side
from scheme1.desk.desk import DeskConfig
from scheme1.desk.store import DeskStore, clean

ZERO = Decimal(0)


@dataclass
class AuditReport:
    counts: Counter = field(default_factory=Counter)
    findings: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.findings


def _when(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def _short(order_id: str) -> str:
    return order_id[:12]


def audit(store: DeskStore, config: DeskConfig | None = None, now: datetime | None = None) -> AuditReport:
    config = config or DeskConfig()
    rep = AuditReport()
    with store.snapshot():  # the desk may be running: read one state of its records
        ok, msg = store.verify_chain()
        records = store.records()
        latest = store.orders()
        fills = store.fills()
    if not ok:
        rep.findings.append(f"audit log: {msg}")
    rep.counts["records"] = len(records)

    decisions = {r["decision_id"]: r for r in records if r["_kind"] == "decision"}
    intents = {r["intent_id"]: r for r in records if r["_kind"] == "intent"}
    verdicts = {r["intent_id"]: r for r in records if r["_kind"] == "risk_verdict"}
    trades = {r["signature"]: r for r in records if r["_kind"] == "trader_trade"}
    first: dict[str, Order] = {}
    for r in records:
        if r["_kind"] == "order":
            o = Order.model_validate(clean(r))
            first.setdefault(o.order_id, o)
    for d in decisions.values():
        rep.counts[f"decisions {d['signal']}"] += 1
    for o in latest.values():
        rep.counts[f"orders {o.sleeve} {o.reason.value}"] += 1
    rep.counts["fills"] = len(fills)

    _explained(rep, latest, first, decisions, intents, verdicts, trades)
    _timing(rep, fills, latest, first, decisions, trades)
    _costs(rep, fills, latest, config)
    _holdings(rep, fills, latest)
    _limits(rep, first, config)
    if now is not None:
        _stuck(rep, fills, latest, config, now)
    return rep


def _copy_trade(order: Order, trades: dict[str, dict]) -> dict | None:
    prefix = order.decision_id.removeprefix("copy_")
    return next((t for sig, t in trades.items() if sig.startswith(prefix)), None) if prefix else None


def _explained(rep, latest, first, decisions, intents, verdicts, trades) -> None:
    for o in latest.values():
        if o.reason is not OrderReason.SIGNAL:
            continue  # exits are checked against the holdings
        name = f"order {_short(o.order_id)} ({o.sleeve} {o.side.value} {o.symbol})"
        if o.intent_id is None or o.intent_id not in intents:
            rep.findings.append(f"{name}: no order intent")
            continue
        v = verdicts.get(o.intent_id)
        if v is None:
            rep.findings.append(f"{name}: no risk verdict")
        elif v["approved"] is not True:
            rep.findings.append(f"{name}: the risk engine didn't approve it")
        else:
            failed = [c["name"] for c in v["checks"] if not c["passed"]]
            if failed:
                rep.findings.append(f"{name}: approved although these risk checks failed: {', '.join(failed)}")
        if o.sleeve == "bot":
            d = decisions.get(o.decision_id)
            if d is None:
                rep.findings.append(f"{name}: no decision behind it")
            elif d["signal"] != o.side.value:
                rep.findings.append(f"{name}: the decision said {d['signal']}")
        elif o.side is Side.BUY and _copy_trade(o, trades) is None:
            rep.findings.append(f"{name}: no followed trader's trade behind it")


def _timing(rep, fills, latest, first, decisions, trades) -> None:
    for f in fills:
        o = latest.get(f.order_id)
        if o is None:
            rep.findings.append(f"fill {f.fill_id[:13]}: no order")
            continue
        name = f"fill {f.fill_id[:13]} of order {_short(o.order_id)}"
        if f.filled_at < first[o.order_id].created_at:
            rep.findings.append(f"{name}: filled before the order existed")
        if f.candle_open_time < o.not_before and not (o.sleeve == "copy" and f.filled_at >= o.not_before):
            rep.findings.append(f"{name}: filled from a candle that opened before the order allowed")
        if o.reason is not OrderReason.SIGNAL:
            continue
        if o.sleeve == "bot":
            d = decisions.get(o.decision_id)
            if d is not None and f.candle_open_time < _when(d["features_as_of"]):
                rep.findings.append(f"{name}: filled in a candle that opened before the decision's candle closed")
        elif o.side is Side.BUY:
            t = _copy_trade(o, trades)
            if t is not None and f.filled_at < _when(t["block_time"]):
                rep.findings.append(f"{name}: bought before the trader did")


def _costs(rep, fills, latest, config: DeskConfig) -> None:
    for f in fills:
        o = latest.get(f.order_id)
        if o is None:
            continue
        cfg = config.brokers[o.sleeve]
        name = f"fill {f.fill_id[:13]} ({o.sleeve})"
        sign = 1 if f.side is Side.BUY else -1
        if f.price != f.reference_price * (1 + sign * cfg.slippage_pct / 100):
            rep.findings.append(f"{name}: price {f.price} is not {f.reference_price} with {cfg.slippage_pct}% slippage")
        if f.fee != fee_for(f.quantity, f.price, cfg.fee_pct):
            rep.findings.append(f"{name}: fee {f.fee} is not {cfg.fee_pct}% of the fill")


def _holdings(rep, fills: list[Fill], latest) -> None:
    held: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    for f in fills:
        o = latest.get(f.order_id)
        if o is None:
            continue
        key = (o.sleeve, f.symbol)
        name = f"fill {f.fill_id[:13]} ({o.sleeve} {f.side.value} {f.symbol})"
        if f.side is Side.BUY:
            others = [sl for (sl, sym), q in held.items() if sym == f.symbol and sl != o.sleeve and q > 0]
            if others:
                rep.findings.append(f"{name}: the {others[0]} sleeve already holds this token")
            held[key] += f.quantity
        else:
            if f.quantity > held[key]:
                rep.findings.append(f"{name}: sold {f.quantity}, held only {held[key]}")
            held[key] -= f.quantity


def _limits(rep, first: dict[str, Order], config: DeskConfig) -> None:
    by_day: dict[tuple[str, object], int] = defaultdict(int)
    last_on: dict[str, datetime] = {}
    for o in sorted(first.values(), key=lambda o: o.created_at):
        risk = config.risk_for(o.sleeve)
        name = f"order {_short(o.order_id)} ({o.sleeve} BUY {o.symbol})"
        if o.reason is OrderReason.SIGNAL and o.side is Side.BUY:
            day = (o.sleeve, o.created_at.date())
            if by_day[day] >= risk.max_orders_per_day:
                rep.findings.append(f"{name}: {by_day[day]} orders already that day (limit {risk.max_orders_per_day})")
            prev = last_on.get(o.symbol)
            if prev is not None and o.created_at - prev < risk.cooldown:
                rep.findings.append(f"{name}: only {o.created_at - prev} after the last order on the token "
                                    f"(at least {risk.cooldown})")
        if o.reason is OrderReason.SIGNAL:
            by_day[(o.sleeve, o.created_at.date())] += 1
        if o.symbol not in last_on or o.created_at > last_on[o.symbol]:
            last_on[o.symbol] = o.created_at


STUCK_EXIT = timedelta(hours=1)
LATE = timedelta(minutes=15)


def _stuck(rep, fills: list[Fill], latest, config: DeskConfig, now: datetime) -> None:
    for o in latest.values():
        if o.is_open and o.side is Side.SELL and now - o.created_at > STUCK_EXIT:
            rep.findings.append(f"order {_short(o.order_id)} ({o.sleeve} exit of {o.symbol}): waiting since "
                                f"{o.created_at:%m-%d %H:%M} UTC, {int((now - o.created_at).total_seconds() // 60)} minutes")
    held: dict[tuple[str, str], Decimal] = defaultdict(lambda: ZERO)
    since: dict[tuple[str, str], datetime] = {}
    for f in fills:
        o = latest.get(f.order_id)
        if o is None:
            continue
        key = (o.sleeve, f.symbol)
        if f.side is Side.BUY:
            if held[key] <= 0:
                since[key] = f.filled_at
            held[key] += f.quantity
        else:
            held[key] -= f.quantity
    for (sleeve, symbol), qty in held.items():
        limit = config.exits[sleeve].max_hold + LATE
        if qty > 0 and now - since[(sleeve, symbol)] > limit:
            hours = (now - since[(sleeve, symbol)]).total_seconds() / 3600
            rep.findings.append(f"{sleeve} position in {symbol}: held {hours:.1f} hours, past its "
                                f"{config.exits[sleeve].max_hold.total_seconds() / 3600:g}-hour limit")
