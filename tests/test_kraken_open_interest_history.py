from research.run_minimum_indicator_study import (
    oi_features_for_timestamp, parse_open_interest_payload,
)


def test_parse_kraken_parallel_open_interest_ohlc_arrays():
    payload = {
        "result": {
            "timestamp": [1_700_000_000, 1_700_003_600],
            "data": [
                ["100.0", "110.0", "95.0", "105.0"],
                ["105.0", "115.0", "100.0", "110.0"],
            ],
            "more": False,
        }
    }
    series, more = parse_open_interest_payload(payload)
    assert more is False
    assert series[1_700_000_000_000] == {"open": 100.0, "close": 105.0}
    assert series[1_700_003_600_000] == {"open": 105.0, "close": 110.0}


def test_oi_delta_uses_last_completed_hour_and_same_hour_previous_day():
    hour_ms = (1_700_000_000_000 // 3_600_000) * 3_600_000
    series = {
        hour_ms - 3_600_000: {"open": 100.0, "close": 102.0},
        hour_ms - 25 * 3_600_000: {"open": 100.0, "close": 101.0},
        # This is the still-forming 10:00 hour at a 10:35 decision time.
        hour_ms: {"open": 100.0, "close": 150.0},
    }
    current, baseline, signed = oi_features_for_timestamp(
        series, hour_ms + 35 * 60_000
    )
    assert abs(current - 0.02) < 1e-12
    assert abs(baseline - 0.01) < 1e-12
    assert abs(signed - 0.02) < 1e-12


def test_oi_features_are_missing_when_previous_day_baseline_is_unavailable():
    hour_ms = (1_700_000_000_000 // 3_600_000) * 3_600_000
    series = {hour_ms - 3_600_000: {"open": 100.0, "close": 102.0}}
    assert oi_features_for_timestamp(series, hour_ms + 35 * 60_000) == (
        None, None, None
    )


def test_open_interest_is_included_in_the_full_indicator_count():
    from research.run_minimum_indicator_study import INDICATORS

    assert len(INDICATORS) == 10
    assert "open_interest_delta" in INDICATORS
