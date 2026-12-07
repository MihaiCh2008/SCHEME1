"""Backtest copying the followed traders (Stage 8b). Simulation only.

    python -m scheme1.backtest.copy_cli --traders copy_traders.txt --days 5

Downloads the traders' trades (Helius) and the prices of the tokens they bought (GeckoTerminal), keeps
them in memory only (D11), replays them through the desk "1 minute late" (like live) and "instant" (at
the trader's own price), prints a report and writes the details to ``--out``. Also shown: a research run
whose sells are not limited by the candle's trading volume, and how the traders did on their own.

A long run can be made safe against a restart: ``--save-trades FILE`` first, then ``--load-trades FILE
--cache FILE2``. Started again with the same files, it reads what it already downloaded from FILE2
(kept at most 24 hours, D11) instead of asking again.
"""

from __future__ import annotations

import argparse
import json
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scheme1.backtest.cache import CachedPools, CachedProvider, CacheFile
from scheme1.backtest.cli import _json, metrics_line
from scheme1.backtest.copyreplay import collect, collect_trades, replay, traders_own_results
from scheme1.contracts import TraderTrade
from scheme1.backtest.metrics import halves, summarize
from scheme1.copytrade import load_traders
from scheme1.data.providers.geckoterminal import ATTRIBUTION, GeckoTerminalProvider, geckoterminal_client
from scheme1.desk.desk import DeskConfig


def main(argv: list[str] | None = None) -> int:
    from scheme1.safety.pools import GeckoTerminalPools
    from scheme1.safety.solana import SolanaRpc

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--traders", required=True)
    parser.add_argument("--days", type=int, default=5)
    parser.add_argument("--out", default="backtest_results")
    parser.add_argument("--save-trades", help="only download the traders' trades and save them to this file")
    parser.add_argument("--load-trades", help="use trades saved with --save-trades (same --days window)")
    parser.add_argument("--cache", help="keep the price downloads in this file for up to 24 hours (D11), "
                                        "so a run started again doesn't download them again")
    args = parser.parse_args(argv)

    traders = load_traders(args.traders)
    now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
    end = now - timedelta(minutes=5)
    start = end - timedelta(days=args.days)
    client = geckoterminal_client()
    config = DeskConfig()
    print(f"Copy backtest (simulation only), {start:%Y-%m-%d %H:%M} → {end:%Y-%m-%d %H:%M} UTC, {len(traders)} traders. "
          f"Market data: Solana RPC, GeckoTerminal. {ATTRIBUTION}", flush=True)
    log = lambda line: print(line, flush=True)  # noqa: E731
    if args.save_trades:
        trades, calls = collect_trades(SolanaRpc(), traders, start, end, log)
        Path(args.save_trades).write_text(json.dumps({"start": start.isoformat(), "end": end.isoformat(),
                                                      "trades": [t.model_dump(mode="json") for t in trades]}))
        print(f"saved {len(trades)} trades ({calls} requests) to {args.save_trades}")
        return 0
    loaded = None
    if args.load_trades:
        saved = json.loads(Path(args.load_trades).read_text())
        start, end = datetime.fromisoformat(saved["start"]), datetime.fromisoformat(saved["end"])
        loaded = [TraderTrade.model_validate(t) for t in saved["trades"]]
        print(f"loaded {len(loaded)} trades, {start:%Y-%m-%d %H:%M} → {end:%Y-%m-%d %H:%M} UTC", flush=True)
    pools, provider = GeckoTerminalPools(client), GeckoTerminalProvider(client)
    if args.cache:
        cache = CacheFile(args.cache)
        pools, provider = CachedPools(pools, cache), CachedProvider(provider, cache)
        print(f"downloads kept in {args.cache} for up to 24 hours ({len(cache)} already there)", flush=True)
    data = collect(SolanaRpc(), pools, provider, traders, start, end, config, log=log, trades=loaded)

    runs = {mode: replay(data, config, mode) for mode in ("late", "instant")}
    # research: sells not limited to 5% of a candle's volume (a pool takes a small sell at a worse price)
    no_cap = replace(config, copy=replace(config.copy, broker=replace(config.copy.broker, participation_pct=None)))
    runs["late, no volume cap"] = replay(data, no_cap, "late")
    runs["late, no volume cap"].run.label = "copy, 1 min late, no volume cap"
    lines = ["", "Results (the copy sleeve: half of 1000 USD):"]
    for mode, cr in runs.items():
        lines.append("  " + metrics_line(cr.run.label, summarize(cr.run)))
    late = runs["late"]
    first, second = halves(late.run)
    lines += ["", "1 minute late, first half vs second half:",
              "  " + metrics_line("first half", first), "  " + metrics_line("second half", second)]
    own = traders_own_results(data)
    lines += ["", "The traders on their own (their prices, no delay, none of our costs; tokens bought and sold "
                  "in the period):"]
    for trader in sorted(own):
        o = own[trader]
        ret = f"{o.return_pct:+.1f}%" if o.return_pct is not None else "-"
        lines.append(f"  {trader:10s} tokens {o.tokens:4d}, won {o.wins:4d}, spent {o.spent_usd:10.2f} USD, "
                     f"profit {o.profit_usd:+10.2f} USD ({ret}), still held {o.still_held}")
    for mode, cr in list(runs.items())[:2]:
        lines += ["", f"Per trader ({cr.run.label}):"]
        for trader in sorted(cr.followed_buys):
            row = cr.by_trader.get(trader, {"trades": 0, "wins": 0, "pnl": 0})
            lines.append(f"  {trader:10s} buys seen {cr.followed_buys[trader]:4d}, copied and closed {row['trades']:3d}, "
                         f"won {row['wins']:3d}, profit {row['pnl']:+.2f} USD")
    m = summarize(late.run)
    lines += ["", f"Why buys were not copied (1 minute late): {dict(late.skips.most_common())}",
              f"Exits: {m.exits}; time in the market {m.time_in_market_pct:.1f}%; fees {m.fees:.2f} USD",
              f"Sold at the last price because the token's price data ended: "
              f"{', '.join(f'{cr.run.label} {cr.closed_at_data_end}' for cr in runs.values())}",
              f"Requests: {data.rpc_calls} to Helius"]
    lines += [f"  note: {n}" for n in data.notes[:15]] + ([f"  ... {len(data.notes) - 15} more notes"]
                                                          if len(data.notes) > 15 else [])
    print("\n".join(lines))
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"copy_backtest_{end:%Y%m%d_%H%M}_{args.days}d.json"
    names = {}
    path.write_text(json.dumps({
        "start": start.isoformat(), "end": end.isoformat(), "traders": [t.name for t in traders],
        "runs": _json({cr.run.label: cr.run for cr in runs.values()}, names),
        "by_trader": {mode: {k: {kk: str(vv) for kk, vv in v.items()} for k, v in cr.by_trader.items()}
                      for mode, cr in runs.items()},
        "skips": {mode: dict(cr.skips) for mode, cr in runs.items()},
        "closed_at_data_end": {mode: cr.closed_at_data_end for mode, cr in runs.items()},
        "own": {t: {"tokens": o.tokens, "wins": o.wins, "spent_usd": str(o.spent_usd), "profit_usd": str(o.profit_usd),
                    "still_held": o.still_held} for t, o in own.items()},
        "notes": data.notes}, indent=1, default=str))
    print(f"\ndetails: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
