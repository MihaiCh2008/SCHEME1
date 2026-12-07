"""Why does the bot lose? Its entry signal, and a few rule variants (Stage 8c). Research only.

    python -m scheme1.backtest.study --pools backtest_pools.txt --days 60

1. **Signal quality.** For every closed candle after the warm-up with clean data: the combined agent score,
   computed exactly as the desk does, and what a buy at the next open would have made 30, 60 and 120 minutes
   later, before costs. If a higher score doesn't come with a higher return, no buy threshold can make the
   strategy profitable: a round trip costs about 1%.
2. **Rule variants** through the real desk: the current rules, a higher entry bar, no early exit on the score,
   and both. The 20% drawdown stop and the 5% daily loss limit are off here, so each variant runs the whole
   period (with them, every variant stops at -20%). Nothing here changes the strategy: that is the user's
   decision (CLAUDE.md).

The 95% ranges treat each pool-day as one block: neighbouring candles share most of their future, so counting
every candle as independent would make the ranges far too narrow.

``--cache FILE`` keeps the downloaded history between runs for at most 24 hours (D11): an older file is
deleted and the history downloaded again. Put it in a git-ignored folder (``backtest_results/``).
"""

from __future__ import annotations

import argparse
import json
import math
from collections import defaultdict
from concurrent.futures import ProcessPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path
from statistics import fmean

from scheme1.agents import DEFAULT_AGENTS, AgentInputs, run_agents
from scheme1.backtest.engine import FETCH_WINDOW, assumed_safe, run_backtest
from scheme1.backtest.history import History, fetch_history
from scheme1.backtest.metrics import halves, summarize
from scheme1.contracts import Candle, DataStatus, Interval, Signal, ValidationReport
from scheme1.decision import combine, decide
from scheme1.desk.desk import DeskConfig
from scheme1.features import LOOKBACK, compute_features

HORIZONS = (6, 12, 24)  # candles after the decision candle: 30, 60 and 120 minutes on 5-minute candles
MAIN = 1  # index of the horizon used for the 95% range and the cost line (60 minutes)
BINS = (-1.0, -0.35, 0.0, 0.2, 0.35, 0.5, 0.65, 1.0)
MAX_CACHE_AGE = timedelta(hours=24)  # D11


@dataclass(frozen=True)
class Row:
    symbol: str
    at: datetime  # close of the decision candle
    score: float  # combined agent score, as the desk computes it
    entry_ok: bool  # every buy condition except the score holds (warm-up, risk agent, opinions, clean data)
    forward: tuple[float | None, ...]  # % from the next open to the close HORIZONS[i] candles on, before costs


def score_rows(h: History, config: DeskConfig = DeskConfig(), horizons: tuple[int, ...] = HORIZONS) -> list[Row]:
    """One row per closed candle with clean data after the warm-up (the candles the desk could buy on)."""
    step = h.interval.duration
    window = FETCH_WINDOW * step
    safe = assumed_safe(h.symbol, h.candles[0].open_time) if h.candles else None
    rows = []
    for i in range(LOOKBACK - 1, len(h.candles)):
        c = h.candles[i]
        if h.has_issue(c.close_time - window, c.open_time):
            continue  # DEGRADED: the desk doesn't buy then
        features = compute_features(h.candles[i - LOOKBACK + 1: i + 1], h.symbol, h.interval, c.close_time)
        report = ValidationReport(batch_id=f"study_{h.symbol}", status=DataStatus.OK, candles_in=FETCH_WINDOW,
                                  candles_out=FETCH_WINDOW, checked_at=c.close_time)
        x = AgentInputs(features, report, safe)
        outputs = run_agents(x, DEFAULT_AGENTS, config.agents)
        score = combine(outputs, config.strategy)[0]
        decision = decide(x, outputs, c.close_time, c.close, None, config.strategy)
        entry_ok = decision.signal is Signal.BUY or all(r.startswith("combined score")
                                                         for r in decision.rejection_reasons)
        forward = []
        nxt = h.candles[i + 1] if i + 1 < len(h.candles) else None
        for k in horizons:
            last = h.candles[i + k] if i + k < len(h.candles) else None
            if nxt is None or last is None or nxt.open_time != c.close_time or last.close_time != c.close_time + k * step:
                forward.append(None)  # the end of the data, or a missing candle on the way
            else:
                forward.append(float(last.close / nxt.open - 1) * 100)
        rows.append(Row(h.symbol, c.close_time, score, entry_ok, tuple(forward)))
    return rows


def block_mean_ci(values: list[tuple[object, float]]) -> tuple[float, tuple[float, float] | None]:
    """Mean of ``(block, value)`` pairs and its 95% range, with blocks of related values (cluster-robust)."""
    n = len(values)
    mean = sum(v for _, v in values) / n
    sums: dict[object, float] = defaultdict(float)
    for block, v in values:
        sums[block] += v - mean
    g = len(sums)
    if g < 2:
        return mean, None
    se = math.sqrt(sum(s * s for s in sums.values()) * g / (g - 1)) / n
    return mean, (mean - 1.96 * se, mean + 1.96 * se)


def _ranks(xs: list[float]) -> list[float]:
    order = sorted(range(len(xs)), key=xs.__getitem__)
    ranks = [0.0] * len(xs)
    i = 0
    while i < len(order):
        j = i
        while j + 1 < len(order) and xs[order[j + 1]] == xs[order[i]]:
            j += 1
        for k in range(i, j + 1):
            ranks[order[k]] = (i + j) / 2
        i = j + 1
    return ranks


def spearman(xs: list[float], ys: list[float]) -> float | None:
    """Rank correlation: 0 means the first tells nothing about the second, 1 a perfect rising link."""
    if len(xs) < 3:
        return None
    rx, ry = _ranks(xs), _ranks(ys)
    mx, my = fmean(rx), fmean(ry)
    cov = sum((a - mx) * (b - my) for a, b in zip(rx, ry))
    vx, vy = sum((a - mx) ** 2 for a in rx), sum((b - my) ** 2 for b in ry)
    return cov / math.sqrt(vx * vy) if vx and vy else None


@dataclass(frozen=True)
class Group:
    label: str
    rows: int
    mean: tuple[float | None, ...]  # per horizon, %
    ci95: tuple[float, float] | None  # of the 60-minute mean, pool-day blocks; None under 30 rows
    beats_costs_pct: float | None  # share of rows whose 60-minute return is above the round-trip cost


def group(label: str, rows: list[Row], cost_pct: float) -> Group:
    means = []
    for k in range(len(HORIZONS)):
        vals = [r.forward[k] for r in rows if r.forward[k] is not None]
        means.append(fmean(vals) if vals else None)
    main = [((r.symbol, r.at.date()), r.forward[MAIN]) for r in rows if r.forward[MAIN] is not None]
    ci = block_mean_ci(main)[1] if len(main) >= 30 else None
    beats = sum(1 for _, v in main if v > cost_pct) / len(main) * 100 if main else None
    return Group(label, len(rows), tuple(means), ci, beats)


def score_table(rows: list[Row], cost_pct: float, bins: tuple[float, ...] = BINS) -> list[Group]:
    """Forward returns by score band, plus the candles the strategy would actually buy on."""
    out = []
    for n, (low, high) in enumerate(zip(bins, bins[1:])):
        last = n == len(bins) - 2
        inside = [r for r in rows if low <= r.score < high or (last and r.score == high)]
        out.append(group(f"{low:+.2f} to {high:+.2f}", inside, cost_pct))
    return out


def correlation(rows: list[Row], horizon: int = MAIN) -> float | None:
    pairs = [(r.score, r.forward[horizon]) for r in rows if r.forward[horizon] is not None]
    return spearman([p[0] for p in pairs], [p[1] for p in pairs]) if pairs else None


def variants(base: DeskConfig | None = None) -> dict[str, DeskConfig]:
    """The current rules and three changes to them, with the drawdown and daily stops off (research only)."""
    base = base or DeskConfig()
    research = replace(base, risk=replace(base.risk, max_drawdown_pct=Decimal(100), max_daily_loss_pct=Decimal(100)))
    s = research.strategy
    never = -1.01  # the score is at least -1, so this early exit never fires
    return {
        "current rules": research,
        "entry bar 0.5": replace(research, strategy=replace(s, buy_threshold=0.5)),
        "no early exit on the score": replace(research, strategy=replace(s, exit_score=never)),
        "entry 0.5 and no score exit": replace(research, strategy=replace(s, buy_threshold=0.5, exit_score=never)),
    }


# ------------------------------------------------------------------- cache

def save_histories(path: Path, histories: list[History], start: datetime, end: datetime, fetched_at: datetime) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({
        "fetched_at": fetched_at.isoformat(), "start": start.isoformat(), "end": end.isoformat(),
        "histories": [{"symbol": h.symbol, "interval": h.interval.value, "calls": h.calls,
                       "issues": [t.isoformat() for t in h.issue_times],
                       "candles": [c.model_dump(mode="json") for c in h.candles]} for h in histories]}))


def load_histories(path: Path, now: datetime) -> tuple[list[History], datetime, datetime] | None:
    """The saved history, or None when there is none or it is older than 24 hours (then the file is deleted)."""
    if not path.exists():
        return None
    saved = json.loads(path.read_text())
    if now - datetime.fromisoformat(saved["fetched_at"]) > MAX_CACHE_AGE:
        path.unlink()  # D11: GeckoTerminal data isn't kept longer than 24 hours
        return None
    histories = [History(symbol=h["symbol"], interval=Interval(h["interval"]),
                         candles=tuple(Candle.model_validate(c) for c in h["candles"]),
                         issue_times=tuple(datetime.fromisoformat(t) for t in h["issues"]), calls=h["calls"])
                 for h in saved["histories"]]
    return histories, datetime.fromisoformat(saved["start"]), datetime.fromisoformat(saved["end"])


# ---------------------------------------------------------------- printing

def _p(x: float | None) -> str:
    return "-" if x is None else f"{x:+.3f}%"


def table_lines(groups: list[Group], cost_pct: float) -> list[str]:
    lines = [f"  {'score':16s} {'candles':>8s} {'30 min':>9s} {'60 min':>9s} {'120 min':>9s}   "
             f"{'60 min 95% range':22s} 60 min above +{cost_pct:g}%"]
    for g in groups:
        ci = f"[{g.ci95[0]:+.3f}%, {g.ci95[1]:+.3f}%]" if g.ci95 else "-"
        beats = "-" if g.beats_costs_pct is None else f"{g.beats_costs_pct:.1f}%"
        lines.append(f"  {g.label:16s} {g.rows:8d} {_p(g.mean[0]):>9s} {_p(g.mean[1]):>9s} {_p(g.mean[2]):>9s}   "
                     f"{ci:22s} {beats}")
    return lines


def main(argv: list[str] | None = None) -> int:
    from scheme1.backtest.cli import _json, load_pools, metrics_line
    from scheme1.data.providers.base import ProviderError
    from scheme1.data.providers.geckoterminal import ATTRIBUTION, GeckoTerminalProvider, geckoterminal_client

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pools", required=True, help="file with one 'name pool_address' per line")
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--workers", type=int, default=4)
    parser.add_argument("--out", default="backtest_results")
    parser.add_argument("--cache", help="keep the downloaded history in this file for up to 24 hours (D11)")
    args = parser.parse_args(argv)

    names = load_pools(args.pools)
    interval = Interval.M5
    step = interval.duration.total_seconds()
    now = datetime.now(timezone.utc)
    cached = load_histories(Path(args.cache), now) if args.cache else None
    if cached and {h.symbol for h in cached[0]} == set(names) and (cached[2] - cached[1]).days == args.days:
        histories, start, end = cached
        print(f"Using the history saved in {args.cache} (deleted after 24 hours).")
    else:
        end = datetime.fromtimestamp(now.timestamp() // step * step, timezone.utc)
        start = end - timedelta(days=args.days)
        provider = GeckoTerminalProvider(geckoterminal_client())
        histories = []
        for sym, name in names.items():
            try:
                h = fetch_history(provider, sym, interval, start, end)
            except ProviderError as err:
                print(f"  {name}: no history ({err.reason})", flush=True)
                continue
            histories.append(h)
            print(f"  {name}: {len(h.candles)} candles, {len(h.issue_times)} with data issues", flush=True)
        if args.cache:
            save_histories(Path(args.cache), histories, start, end, now)
    histories = [h for h in histories if len(h.candles) > LOOKBACK]
    print(f"Study (research only), {start:%Y-%m-%d %H:%M} → {end:%Y-%m-%d %H:%M} UTC, {len(histories)} pools, "
          f"5m candles. Market data: GeckoTerminal. {ATTRIBUTION}", flush=True)

    config = DeskConfig()
    cost = float(config.broker.round_trip_cost_pct)
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        rows = [r for rs in pool.map(score_rows, histories) for r in rs]
    middle = start + (end - start) / 2
    first, second = [r for r in rows if r.at < middle], [r for r in rows if r.at >= middle]
    entries = [r for r in rows if r.entry_ok and r.score >= config.strategy.buy_threshold]
    lines = ["", f"1. What a buy at the next open made, by combined score (before costs; a round trip costs ~{cost:g}%):"]
    lines += table_lines(score_table(rows, cost), cost)
    lines += ["", f"   Candles where the bot would buy (score >= {config.strategy.buy_threshold} and every other condition):"]
    lines += table_lines([group("all", entries, cost), group("first half", [r for r in entries if r.at < middle], cost),
                          group("second half", [r for r in entries if r.at >= middle], cost)], cost)
    ic = [correlation(rs) for rs in (rows, first, second, entries)]
    lines += ["", "   Rank correlation of the score with the 60-minute return (0 = no link, 1 = perfect):",
              f"   all candles {ic[0]:+.4f}, first half {ic[1]:+.4f}, second half {ic[2]:+.4f}; "
              f"among the bot's buy candles {ic[3]:+.4f}" if None not in ic else "   not enough data"]
    print("\n".join(lines), flush=True)

    safe = {h.symbol: assumed_safe(h.symbol, start) for h in histories}
    with ProcessPoolExecutor(max_workers=args.workers) as pool:
        futures = {label: pool.submit(run_backtest, histories, cfg, safe, label) for label, cfg in variants(config).items()}
        runs = {label: f.result() for label, f in futures.items()}
    lines = ["", "2. Rule variants on all pools, safety assumed, drawdown and daily stops off (bot sleeve, 500 USD):"]
    for label, run in runs.items():
        lines.append("  " + metrics_line(label, summarize(run)))
    for label, run in runs.items():
        a, b = halves(run)
        lines += [f"  {label}: first half {a.return_pct:+.2f}% ({a.closed_trades} trades), "
                  f"second half {b.return_pct:+.2f}% ({b.closed_trades} trades); exits {summarize(run).exits}"]
    print("\n".join(lines))

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"study_{end:%Y%m%d_%H%M}_{(end - start).days}d.json"
    bands = {"all": score_table(rows, cost), "first half": score_table(first, cost),
             "second half": score_table(second, cost)}
    path.write_text(json.dumps({
        "start": start.isoformat(), "end": end.isoformat(), "pools": [names.get(h.symbol, h.symbol) for h in histories],
        "horizons_minutes": [k * 5 for k in HORIZONS], "score_bands": {k: [g.__dict__ for g in v] for k, v in bands.items()},
        "entries": group("all", entries, cost).__dict__, "rank_correlation_60min": ic,
        "variants": _json(runs, names)}, indent=1, default=str))
    print(f"\ndetails: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
