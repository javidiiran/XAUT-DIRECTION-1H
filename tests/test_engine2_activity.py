from app.engine2_activity import ActivityAnomalyEngine
from app.models import MarketSnapshot

def make_snapshot(timestamp_ms,volumes):
    candles=[{"time":i*300000,"open":1,"high":1,"low":1,"close":1,"volume":v,"resolution":"5m"}
        for i,v in enumerate(volumes)]
    return MarketSnapshot("PF_TESTUSD",timestamp_ms,candles=candles)

def test_activity_uses_prior_completed_candle_baseline():
    snapshot=make_snapshot(12*300000,[100]*10+[300])
    result=ActivityAnomalyEngine(resolution="5m",baseline_bars=10,min_samples=5).evaluate(snapshot)
    assert result.status=="ready" and result.values["relative_volume"]==3
    assert result.values["baseline_median_volume"]==100 and result.values["activity_score"]==50
    assert "latest_completed_bar_volume_at_least_2x_own_baseline" in result.reasons

def test_activity_ignores_still_open_candle():
    snapshot=make_snapshot(10*300000+60000,[100]*10+[1000])
    result=ActivityAnomalyEngine(resolution="5m",baseline_bars=10,min_samples=5).evaluate(snapshot)
    assert result.status=="ready" and result.values["current_bar_volume"]==100
    assert result.values["relative_volume"]==1

def test_micro_activity_uses_completed_30_second_bars():
    candles=[{"time":i*30000,"open":1,"high":1,"low":1,"close":1,
        "volume":300 if i==40 else 100,"trades":30 if i==40 else 10,"resolution":"30s"}
        for i in range(41)]
    snapshot=MarketSnapshot("PF_TESTUSD",41*30000,candles=candles)
    result=ActivityAnomalyEngine(resolution="1m",baseline_bars=60,min_samples=20,
        micro_baseline_bars=40,micro_min_samples=40).evaluate(snapshot)
    assert result.values["relative_volume_30s"]==3
    assert result.values["relative_trade_count_30s"]==3
    assert "30s_volume_anomaly" in result.reasons
