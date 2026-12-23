from app.engine2_activity import ActivityAnomalyEngine
from app.models import MarketSnapshot


def make_snapshot(timestamp_ms, volumes):
    candles = [
        {"time": i * 300_000, "open": 1, "high": 1, "low": 1,
         "close": 1, "volume": volume, "resolution": "5m"}
        for i, volume in enumerate(volumes)
    ]
    return MarketSnapshot("PF_TESTUSD", timestamp_ms, candles=candles)


def test_activity_uses_prior_completed_candle_baseline():
    # 10 completed baseline bars of 100, followed by a completed 300-volume bar.
    snapshot = make_snapshot(12 * 300_000, [100] * 10 + [300])
    result = ActivityAnomalyEngine(resolution="5m", baseline_bars=10, min_samples=5).evaluate(snapshot)
    assert result.status == "ready"
    assert result.values["relative_volume"] == 3
    assert result.values["baseline_median_volume"] == 100
    assert result.values["activity_score"] == 50
    assert "latest_completed_bar_volume_at_least_2x_own_baseline" in result.reasons


def test_activity_ignores_still_open_candle():
    # 10 completed bars; the 11th candle is still forming at snapshot time.
    snapshot = make_snapshot(10 * 300_000 + 60_000, [100] * 10 + [1000])
    result = ActivityAnomalyEngine(resolution="5m", baseline_bars=10, min_samples=5).evaluate(snapshot)
    assert result.status == "ready"
    assert result.values["current_bar_volume"] == 100
    assert result.values["relative_volume"] == 1
