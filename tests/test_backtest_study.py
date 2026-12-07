import math
from datetime import timedelta

from scheme1.backtest.study import (
    HORIZONS, Row, block_mean_ci, load_histories, save_histories, score_rows, score_table, spearman, variants,
)
from scheme1.features import LOOKBACK
from data_helpers import SYMBOL
from test_backtest import T0, history, walk


def test_rows_start_after_the_warm_up_and_returns_run_from_the_next_open():
    candles = walk(200)
    rows = score_rows(history(candles))
    assert len(rows) == 200 - LOOKBACK + 1
    assert rows[0].at == candles[LOOKBACK - 1].close_time
    i = LOOKBACK - 1 + 10
    r = rows[10]
    assert r.at == candles[i].close_time
    for k, value in zip(HORIZONS, r.forward):  # bought at the next open, valued at the close k candles on
        assert value == float(candles[i + k].close / candles[i + 1].open - 1) * 100
    assert rows[-1].forward == (None, None, None)  # nothing after the last candle
    assert rows[-7].forward[0] is not None and rows[-6].forward[0] is None


def test_candles_with_a_recent_data_issue_are_left_out():
    candles = walk(300)
    rows = score_rows(history(candles, [candles[150].open_time]))
    times = {r.at for r in rows}
    assert candles[149].close_time in times
    assert candles[150].close_time not in times and candles[229].close_time not in times  # issue in the last 80
    assert candles[230].close_time in times


def test_the_range_is_wider_when_values_move_together():
    values = [(("pool", 1), 1.0)] * 50 + [(("pool", 2), -1.0)] * 50  # really two observations, not 100
    mean, ci = block_mean_ci(values)
    assert mean == 0
    naive_half_width = 1.96 * 1.0 / math.sqrt(100)
    assert ci[1] > 5 * naive_half_width
    assert spearman([1, 2, 3, 4], [10, 20, 30, 45]) == 1
    assert spearman([1, 2, 3, 4], [4, 3, 2, 1]) == -1


def test_score_bands_include_the_top_score_and_give_no_range_for_few_rows():
    rows = [Row(SYMBOL, T0, s, True, (0.5, 1.5, 2.0)) for s in (-1.0, -0.2, 0.36, 0.36, 1.0)]
    table = {g.label: g for g in score_table(rows, cost_pct=1.0)}
    assert table["-1.00 to -0.35"].rows == 1 and table["+0.65 to +1.00"].rows == 1
    band = table["+0.35 to +0.50"]
    assert band.rows == 2 and band.mean == (0.5, 1.5, 2.0) and band.beats_costs_pct == 100.0
    assert band.ci95 is None


def test_variants_change_one_rule_each_and_turn_the_stops_off():
    v = variants()
    assert list(v) == ["current rules", "entry bar 0.5", "no early exit on the score", "entry 0.5 and no score exit"]
    base = v["current rules"]
    assert base.risk.max_drawdown_pct == 100 and base.risk.max_daily_loss_pct == 100
    assert v["entry bar 0.5"].strategy.buy_threshold == 0.5 and v["entry bar 0.5"].strategy.exit_score == 0
    assert v["no early exit on the score"].strategy.exit_score < -1
    assert v["no early exit on the score"].exits == base.exits


def test_saved_history_is_deleted_after_24_hours(tmp_path):
    h = history(walk(70))
    path = tmp_path / "history.json"
    save_histories(path, [h], T0, T0 + timedelta(days=1), fetched_at=T0)
    loaded, start, end = load_histories(path, T0 + timedelta(hours=23))
    assert loaded[0].candles == h.candles and start == T0 and end == T0 + timedelta(days=1)
    assert load_histories(path, T0 + timedelta(hours=25)) is None  # D11
    assert not path.exists()
