import math

from research.ten_indicator_weighted_replay import (
    AVAILABLE_WEIGHT, WEIGHTS, percentile, safe_ratio, score_row, vpin,
)


def test_fixed_weights_sum_to_one_and_oi_is_the_only_unavailable_weight():
    assert math.isclose(sum(WEIGHTS.values()), 1.0, rel_tol=0, abs_tol=1e-12)
    assert math.isclose(AVAILABLE_WEIGHT, 0.92, rel_tol=0, abs_tol=1e-12)
    assert WEIGHTS["large_trade_volume"] == 0.12
    assert WEIGHTS["cvd"] == 0.14
    assert WEIGHTS["open_interest_delta"] == 0.08


def test_composite_score_uses_observed_weight_and_reports_coverage():
    values = {}
    for name in WEIGHTS:
        values[name] = None if name == "open_interest_delta" else 10.0
        values["baseline_" + name] = None if name == "open_interest_delta" else 10.0
    ratios, score_available, contribution, used_weight = score_row(values)
    assert math.isclose(score_available, 100.0, rel_tol=0, abs_tol=1e-10)
    assert math.isclose(contribution, 92.0, rel_tol=0, abs_tol=1e-10)
    assert math.isclose(used_weight, 0.92, rel_tol=0, abs_tol=1e-12)
    assert ratios["open_interest_delta"] is None


def test_score_is_not_reported_when_observed_weight_is_too_low():
    values = {name: None for name in WEIGHTS}
    values.update({"baseline_" + name: None for name in WEIGHTS})
    values["large_trade_volume"] = 20.0
    values["baseline_large_trade_volume"] = 10.0
    _ratios, score_available, _contribution, used_weight = score_row(values)
    assert math.isclose(used_weight, 0.12, rel_tol=0, abs_tol=1e-12)
    assert score_available is None


def test_safe_ratio_and_percentile():
    assert safe_ratio(30, 10) == 3.0
    assert safe_ratio(30, 0) is None
    assert percentile([1, 2, 3, 4, 5], 0.5) == 3.0


def test_vpin_equal_volume_buckets():
    balanced = [(1.0, "buy" if i % 2 == 0 else "sell", 100.0, 100.0) for i in range(100)]
    one_sided = [(1.0, "buy", 100.0, 100.0) for _ in range(100)]
    assert vpin(balanced, 50) == 0.0
    assert vpin(one_sided, 50) == 1.0



def test_trade_and_order_aggregates_align_to_candle_timestamps():
    from research.ten_indicator_weighted_replay import (
        aggregate_orders, aggregate_trades, flatten_records,
    )

    candles = [{"time": 300_000}, {"time": 600_000}]
    trade_bins = aggregate_trades([
        (301_000, "buy", 1.0, 100.0),
        (601_000, "sell", 2.0, 100.0),
    ])
    records = flatten_records(trade_bins, candles, range(2))
    assert len(records) == 2
    assert trade_bins[300_000]["buy"] == 100.0
    assert trade_bins[600_000]["sell"] == 200.0

    order_bins = aggregate_orders([
        (301_000, "place", "buy", 1.0, 100.0),
        (601_000, "cancel", "sell", 2.0, 100.0),
    ])
    assert order_bins[300_000]["placed_buy"] == 100.0
    assert order_bins[600_000]["cancel_sell"] == 200.0
