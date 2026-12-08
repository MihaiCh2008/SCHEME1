"""Backtest the bot strategy on real history. Simulation only.

    python -m scheme1.backtest.cli --pools backtest_pools.txt --days 60

The pools file has one ``name pool_address`` per line. The command downloads the history (kept in memory
only, D11), checks each pool's safety today under holder rules b and c, runs the comparisons in
``scheme1.backtest.compare``, prints a report and writes the details (our own outputs: trades and
metrics, no candles) to ``--out``.

Read the results with their limits in mind: the pools are today's survivors (coins that died aren't in
the list), safety uses today's data for the whole period, and the costs are assumptions.
"""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

from scheme1.backtest.compare import HOLDER_RULES, by_pool, compare
from scheme1.backtest.engine import BacktestRun
from scheme1.backtest.history import History, fetch_history
from scheme1.backtest.metrics import Metrics, halves, summarize
from scheme1.contracts import Interval, SafetyReport, SafetyStatus
from scheme1.data.providers.geckoterminal import ATTRIBUTION, GeckoTerminalProvider, geckoterminal_client, pool_symbol


def load_pools(path: Path | str) -> dict[str, str]:
    """``name address`` per line -> {symbol: name}."""
    pools = {}
    for line in Path(path).read_text().splitlines():
        parts = line.split("#", 1)[0].split()
        if parts:
            name, address = (parts[0], parts[1]) if len(parts) > 1 else (parts[0][:6], parts[0])
            pools[pool_symbol("solana", address)] = name
    return pools


def _pct(x: float | None, signed: bool = True) -> str:
    return "-" if x is None else (f"{x:+.2f}%" if signed else f"{x:.1f}%")


def metrics_line(label: str, m: Metrics) -> str:
    ci = f"[{m.ci95_pct[0]:+.2f}%, {m.ci95_pct[1]:+.2f}%]" if m.ci95_pct else "-"
    pf = f"{m.profit_factor:.2f}" if m.profit_factor is not None else "-"
    flag = "  (too few trades to judge)" if m.insufficient_sample else ""
    if m.return_before_costs_pct is not None:
        flag = f"  before costs {_pct(m.return_before_costs_pct)}" + flag
    return (f"{label:32s} trades {m.closed_trades:4d}  won {_pct(m.win_rate_pct, False):>6s}  return {_pct(m.return_pct):>8s}"
            f"  max drawdown {_pct(m.max_drawdown_pct, False):>6s}  profit factor {pf:>5s}"
            f"  avg trade {_pct(m.avg_trade_pct):>7s} 95% {ci}{flag}")


def records_line(runs) -> str:
    """The Stage 9 record check of every run's desk, in one line."""
    found = [f for run in runs for f in run.audit_findings]
    return "records check (Stage 9): " + ("ok, every order explained, no look-ahead, costs exact" if not found
                                          else f"{len(found)} problems, first: {found[0]}")


def report(runs: dict[str, BacktestRun], admitted: dict[str, list[str]], names: dict[str, str],
           today: dict[str, dict[str, SafetyReport]], notes: list[str]) -> list[str]:
    lines = ["", "Safety today (used for the whole period; no history of it exists):"]
    for sym, name in names.items():
        cells = []
        for rule in HOLDER_RULES:
            rep = today.get(rule, {}).get(sym)
            if rep is None:
                cells.append(f"{rule}: no data")
            elif rep.tradable:
                cells.append(f"{rule}: pass")
            else:
                failed = [c.name for c in rep.checks if c.status is not SafetyStatus.PASS]
                cells.append(f"{rule}: blocked ({', '.join(failed)})")
        lines.append(f"  {name:10s} " + " | ".join(cells))
    lines += ["", "Results (the bot sleeve: half of 1000 USD):"]
    for label, run in runs.items():
        lines.append("  " + metrics_line(label, summarize(run)))
    lines += [f"  note: {n}" for n in notes]
    lines.append("  " + records_line(runs.values()))
    main = runs.get("all pools, jump limit off")
    if main is not None:
        first, second = halves(main)
        lines += ["", "Same run, first half vs second half (a strategy that works in only one half is fragile):",
                  "  " + metrics_line("first half", first), "  " + metrics_line("second half", second),
                  "", "Per pool (all pools, jump limit off):"]
        m = summarize(main)
        for sym, row in by_pool(main).items():
            pnl_pct = row["pnl"] / main.start_equity * 100
            lines.append(f"  {names.get(sym, sym):10s} trades {row['trades']:3d}, won {row['wins']:3d}, "
                         f"profit {row['pnl']:+.2f} USD ({pnl_pct:+.2f}% of the sleeve); "
                         f"buy and hold {m.buy_and_hold_pct[sym]:+.1f}%")
        lines.append(f"  exits: {m.exits}; time in the market {m.time_in_market_pct:.1f}%; fees {m.fees:.2f} USD; "
                     f"buy signals {main.buy_signals} of {main.decisions} decisions; risk rejections "
                     f"{dict(main.risk_rejections)}")
    return lines


def _json(runs: dict[str, BacktestRun], names: dict[str, str]) -> dict:
    out = {}
    for label, run in runs.items():
        m = summarize(run)
        out[label] = {
            "pools": [names.get(s, s) for s in run.symbols], "start": run.start.isoformat(), "end": run.end.isoformat(),
            "metrics": {k: (list(v) if isinstance(v, tuple) else v) for k, v in m.__dict__.items()},
            "trades": [{"pool": names.get(t.symbol, t.symbol), "opened": t.opened_at.isoformat(),
                        "closed": t.closed_at.isoformat() if t.closed_at else None,
                        "pnl": str(t.pnl) if t.closed_at else None,
                        "pnl_pct": str(t.pnl_pct) if t.closed_at else None, "exits": t.exit_reasons}
                       for t in run.trades],
        }
    return out


def main(argv: list[str] | None = None) -> int:
    from scheme1.data.providers.base import ProviderError
    from scheme1.safety.checks import evaluate
    from scheme1.safety.pools import DexScreenerPools, GeckoTerminalPools
    from scheme1.safety.solana import SolanaRpc

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--pools", required=True, help="file with one 'name pool_address' per line")
    parser.add_argument("--days", type=int, default=60)
    parser.add_argument("--interval", default="5m", choices=[i.value for i in Interval])
    parser.add_argument("--out", default="backtest_results", help="folder for the JSON details (git-ignored)")
    parser.add_argument("--workers", type=int, default=4, help="runs in parallel (one per CPU core)")
    args = parser.parse_args(argv)

    names = load_pools(args.pools)
    interval = Interval(args.interval)
    step = interval.duration.total_seconds()
    now = datetime.now(timezone.utc)
    end = datetime.fromtimestamp(now.timestamp() // step * step, timezone.utc)
    start = end - timedelta(days=args.days)
    client = geckoterminal_client()
    provider, gecko, dex, rpc = GeckoTerminalProvider(client), GeckoTerminalPools(client), DexScreenerPools(), SolanaRpc()
    print(f"Backtest (simulation only), {start:%Y-%m-%d %H:%M} → {end:%Y-%m-%d %H:%M} UTC, {interval.value} candles. "
          f"Market data: GeckoTerminal. {ATTRIBUTION}")

    histories: list[History] = []
    for sym, name in names.items():
        try:
            h = fetch_history(provider, sym, interval, start, end)
        except ProviderError as err:
            print(f"  {name}: no history ({err.reason})")
            continue
        histories.append(h)
        print(f"  {name}: {len(h.candles)} candles, {len(h.issue_times)} with data issues ({h.calls} requests)")

    today: dict[str, dict[str, SafetyReport]] = {rule: {} for rule in HOLDER_RULES}
    for h in histories:
        snaps = []
        for source in (gecko, dex):
            try:
                snaps.append(source.snapshot(h.symbol))
            except ProviderError:
                pass
        mints = {s.base_token_mint for s in snaps if s.base_token_mint}
        onchain = None
        if len(mints) == 1:
            try:
                onchain = rpc.token_info(mints.pop())
            except (ProviderError, ValueError):
                pass
        for rule, config in HOLDER_RULES.items():
            today[rule][h.symbol] = evaluate(h.symbol, snaps, datetime.now(timezone.utc), config, onchain=onchain)

    print("running the comparisons ...", flush=True)
    result = compare(histories, today, workers=args.workers)
    print("\n".join(report(result.runs, result.admitted, names, today, result.notes)))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"backtest_{end:%Y%m%d_%H%M}_{args.days}d.json"
    path.write_text(json.dumps({"start": start.isoformat(), "end": end.isoformat(), "interval": interval.value,
                                "admitted": {r: [names[s] for s in syms] for r, syms in result.admitted.items()},
                                "runs": _json(result.runs, names)}, indent=1, default=str))
    print(f"\ndetails: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
