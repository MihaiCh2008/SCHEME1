"""The Stage 8 comparisons the user asked for, on the same downloaded history.

1. **Holder rule b vs c** (D21; the user's reminder): b leaves exchange wallets out with the top 10 ≤ 30%;
   c is b with the top-10 limit raised to 40%. Which pools each rule lets trade is decided with **today's**
   holder data, because no holder history exists. Each rule's pools are then replayed together, as the
   live desk would trade them (shared cash, exposure and daily limits).
2. **Price-jump limit on buys** (D20): off (current) vs 2% vs 5%, on every pool, safety assumed, so only
   the broker differs.
"""

from __future__ import annotations

from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from decimal import Decimal

from scheme1.backtest.engine import BacktestRun, assumed_safe, run_backtest
from scheme1.backtest.history import History
from scheme1.broker import BrokerConfig
from scheme1.contracts import SafetyReport
from scheme1.desk.desk import DeskConfig
from scheme1.safety.checks import SafetyConfig

HOLDER_RULES = {"b": SafetyConfig(), "c": SafetyConfig(max_top10_holders_pct=Decimal(40))}
JUMP_LIMITS = {"off": None, "2%": Decimal(2), "5%": Decimal(5)}


@dataclass
class Comparison:
    runs: dict[str, BacktestRun]  # label -> run
    admitted: dict[str, list[str]]  # holder rule -> pools that pass today's safety with it
    notes: list[str]


def compare(histories: list[History], today: dict[str, dict[str, SafetyReport]],
            base: DeskConfig | None = None, workers: int = 1) -> Comparison:
    """``today[rule][symbol]`` is today's safety report of the pool under holder rule ``rule``.
    With ``workers`` > 1 the runs go in parallel processes (each run is independent)."""
    base = base or DeskConfig()
    notes: list[str] = []
    usable = [h for h in histories if h.candles]
    start = min(h.candles[0].open_time for h in usable)
    jobs: dict[str, tuple] = {}

    for name, limit in JUMP_LIMITS.items():
        config = replace(base, broker=replace(base.broker, entry_tolerance_pct=limit))
        safe = {h.symbol: assumed_safe(h.symbol, start) for h in usable}
        jobs[f"all pools, jump limit {name}"] = (usable, config, safe)

    admitted: dict[str, list[str]] = {}
    for rule in HOLDER_RULES:
        passing = [h for h in usable if today.get(rule, {}).get(h.symbol) and today[rule][h.symbol].tradable]
        admitted[rule] = [h.symbol for h in passing]
        if not passing:
            notes.append(f"holder rule {rule}: no pool passes today's safety checks, so it would not trade")
            continue
        jobs[f"holder rule {rule}"] = (passing, base, {h.symbol: assumed_safe(h.symbol, start) for h in passing})

    if workers > 1:
        with ProcessPoolExecutor(max_workers=workers) as pool:
            futures = {label: pool.submit(run_backtest, *args, label) for label, args in jobs.items()}
            runs = {label: f.result() for label, f in futures.items()}
    else:
        runs = {label: run_backtest(*args, label) for label, args in jobs.items()}
    return Comparison(runs=runs, admitted=admitted, notes=notes)


def by_pool(run: BacktestRun) -> dict[str, dict[str, Decimal | int]]:
    """Closed trades and profit per pool."""
    out: dict[str, dict[str, Decimal | int]] = {s: {"trades": 0, "wins": 0, "pnl": Decimal(0)} for s in run.symbols}
    for t in run.trades:
        if t.closed_at is None:
            continue
        row = out[t.symbol]
        row["trades"] += 1
        row["wins"] += t.pnl > 0
        row["pnl"] += t.pnl
    return out
