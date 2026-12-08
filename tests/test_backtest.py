import math
import random
from datetime import datetime, timedelta, timezone
from decimal import Decimal as D

import pytest

from scheme1.backtest import History, assumed_safe, fetch_history, halves, run_backtest, summarize
from scheme1.contracts import CandleBatch, DataKind, Interval, Provenance, Signal
from scheme1.data.providers.base import FetchResult
from scheme1.desk.desk import DeskConfig
from data_helpers import SYMBOL, make_candle
from test_desk import TRADE

STEP = timedelta(minutes=5)
T0 = datetime(2026, 9, 1, tzinfo=timezone.utc)


def walk(n, drift=0.0, vol=0.006, seed=3, start=T0):
    rng, p, out = random.Random(seed), 1.0, []
    for i in range(n):
        o = p
        p *= math.exp(rng.gauss(drift, vol))
        out.append(make_candle(start + i * STEP, open=D(f"{o:.10f}"), high=D(f"{max(o, p) * 1.002:.10f}"),
                               low=D(f"{min(o, p) * 0.998:.10f}"), close=D(f"{p:.10f}"), volume=D(50000)))
    return out


def history(candles, issues=()):
    return History(SYMBOL, Interval.M5, tuple(candles), tuple(sorted(issues)), 0)


def backtest(candles, issues=(), config=None):
    return run_backtest([history(candles, issues)], config or DeskConfig(), {SYMBOL: assumed_safe(SYMBOL, T0)}, "t")


# ----------------------------------------------------------------- history

class PagedProvider:
    """GeckoTerminal-like: newest ``limit`` candles that opened before ``end``; one candle missing."""

    name = "fake"

    def __init__(self, candles):
        self.candles, self.calls = candles, []

    def fetch_candles(self, symbol, interval, *, limit=300, end=None):
        self.calls.append(end)
        shown = [c for c in self.candles if end is None or c.open_time < end][-limit:]
        prov = Provenance(provider="fake", kind=DataKind.FIXTURE, retrieved_at=end or T0, content_sha256="0" * 64)
        return FetchResult(batch=CandleBatch(symbol=symbol, interval=interval, provenance=prov, candles=tuple(shown)),
                           raw=b"[]")


def test_history_is_read_in_pages_back_to_the_start_and_gaps_are_found():
    candles = walk(2500)
    del candles[1700]                                  # a missing candle
    provider = PagedProvider(candles)
    start, end = candles[100].open_time, candles[-1].close_time
    h = fetch_history(provider, SYMBOL, Interval.M5, start, end)
    assert len(provider.calls) == 3                     # 1000 + 1000 + the rest
    assert h.candles[0].open_time == start and h.candles[-1].close_time == end
    assert len(h.candles) == 2500 - 1 - 100
    assert h.issue_times == (T0 + 1700 * STEP,)
    assert h.has_issue(T0 + 1690 * STEP, T0 + 1700 * STEP) and not h.has_issue(T0, T0 + 1699 * STEP)


def test_a_pool_younger_than_the_period_is_read_in_one_request():
    candles = walk(300)                                 # the pool started after the period's start
    provider = PagedProvider(candles)
    h = fetch_history(provider, SYMBOL, Interval.M5, T0 - 10 * 1000 * STEP, candles[-1].close_time)
    assert len(provider.calls) == 1 and len(h.candles) == 300   # a short page: nothing older to ask for


# ------------------------------------------------------------------ replay

def test_replay_uses_the_real_desk_and_is_repeatable():
    first, second = backtest(TRADE), backtest(TRADE)
    assert [(t.opened_at, t.pnl) for t in first.trades] == [(t.opened_at, t.pnl) for t in second.trades]
    trade, = first.trades
    assert trade.exit_reasons == ["stop_loss"] and first.buy_signals >= 1
    assert first.end_equity == first.start_equity + trade.pnl and first.start_equity == 500
    assert first.audit_findings == []                  # Stage 9: the desk's records agree with each other


def test_no_look_ahead_the_future_never_changes_the_past():
    candles = walk(1500, drift=0.0003)
    full, cut = backtest(candles), backtest(candles[:1000])
    cut_off = candles[999].close_time
    early = [(t.opened_at, t.closed_at, t.pnl) for t in full.trades if t.closed_at and t.closed_at <= cut_off]
    assert early == [(t.opened_at, t.closed_at, t.pnl) for t in cut.trades if t.closed_at]
    assert len(early) > 5


def test_data_issues_block_entries_for_the_next_80_candles():
    candles = TRADE
    clean, broken = backtest(candles), backtest(candles, issues=[candles[20].open_time])
    assert clean.trades and broken.trades == []         # the buy at candle 63 sits within 80 candles of the issue
    assert broken.buy_signals == 0


# ----------------------------------------------------------------- metrics

def test_metrics_of_a_single_trade_say_the_sample_is_too_small():
    run = backtest(TRADE)
    m = summarize(run)
    assert m.closed_trades == 1 and m.insufficient_sample and m.ci95_pct is None
    assert m.exits == {"stop_loss": 1} and m.win_rate_pct in (0.0, 100.0)
    assert m.return_pct == pytest.approx(float((run.end_equity / 500 - 1) * 100))
    assert 0 < m.time_in_market_pct < 10 and m.buy_and_hold_pct[SYMBOL] > 0


def test_halves_split_the_trades():
    run = backtest(walk(3000, drift=0.0002))
    whole, (a, b) = summarize(run), halves(run)
    assert a.closed_trades + b.closed_trades == whole.closed_trades
    assert not whole.insufficient_sample and whole.ci95_pct[0] < whole.avg_trade_pct < whole.ci95_pct[1]


def test_on_random_prices_the_strategy_loses_about_its_costs():
    """A backtester that finds profit in pure noise is broken. Zero drift: the costs must show."""
    run = backtest(walk(3000, drift=0.0, seed=11))
    m = summarize(run)
    assert m.closed_trades >= 30 and m.return_pct < 0 and run.audit_findings == []
    assert m.ci95_pct[0] < 0                            # no proof of an edge


def test_jump_limit_variant_skips_a_buy_after_a_jump_and_off_buys_anyway():
    from scheme1.broker import BrokerConfig
    jumped = list(TRADE)
    c63, c64 = jumped[63], jumped[64]                  # buy decided at 63's close; 64 opens 3% higher
    o = c63.close * D("1.03")
    jumped[64] = c64.model_copy(update={"open": o, "high": max(o, c64.high), "low": min(o, c64.low)})
    off = backtest(jumped)
    limited = backtest(jumped, config=DeskConfig(broker=BrokerConfig(entry_tolerance_pct=D(2))))
    assert off.trades and off.trades[0].opened_at == c64.open_time      # FOMO: bought at the higher open
    assert limited.trades == [] and limited.orders["EXPIRED"] == 1       # 2% limit: skipped


# ------------------------------------------------------------- comparisons

def test_comparisons_run_every_variant_and_respect_todays_holder_rules():
    from scheme1.backtest.cli import report
    from scheme1.backtest.compare import compare
    from scheme1.contracts import SafetyCheck, SafetyReport, SafetyStatus

    def rep(ok):
        status = SafetyStatus.PASS if ok else SafetyStatus.FAIL
        return SafetyReport(symbol=SYMBOL, checked_at=T0, safety_config_version="s", tradable=ok,
                            checks=(SafetyCheck(name="holder_concentration", status=status, observed="", limit=""),))

    h = history(TRADE)
    result = compare([h], {"b": {SYMBOL: rep(False)}, "c": {SYMBOL: rep(True)}})
    assert set(result.runs) == {"all pools, jump limit off", "all pools, jump limit 2%", "all pools, jump limit 5%",
                                "holder rule c"}
    assert result.admitted == {"b": [], "c": [SYMBOL]} and "holder rule b: no pool passes" in result.notes[0]
    text = "\n".join(report(result.runs, result.admitted, {SYMBOL: "test"}, {"b": {SYMBOL: rep(False)},
                                                                              "c": {SYMBOL: rep(True)}}, result.notes))
    assert "b: blocked (holder_concentration)" in text and "c: pass" in text and "too few trades" in text
