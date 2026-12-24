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
    assert result.values["baseline_median_volume"]==100
    assert round(result.values["activity_score"],1)==48.4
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


def test_activity_exposes_robust_anomaly_and_longer_30s_context():
    candles = []
    for i in range(150):
        volume = 100.0 if i < 149 else 500.0
        trades = 10.0 if i < 149 else 45.0
        candles.append({"time": i * 30000, "open": 1, "high": 1, "low": 1,
                        "close": 1, "volume": volume, "trades": trades,
                        "resolution": "30s"})
    snapshot = MarketSnapshot("PF_TESTUSD", 150 * 30000, candles=candles)
    result = ActivityAnomalyEngine(
        resolution="1m", baseline_bars=60, min_samples=20,
        micro_baseline_bars=120, micro_min_samples=40,
        long_micro_baseline_bars=840
    ).evaluate(snapshot)
    assert result.values["relative_volume_30s"] == 5.0
    assert result.values["relative_trade_count_30s"] == 4.5
    assert result.values["relative_volume_30s_7h"] == 5.0
    assert result.values["volume_robust_z_30s"] is None or result.values["volume_robust_z_30s"] > 0
    assert result.values["baseline_design"].startswith("per_contract_median_and_MAD")



def test_trade_microstructure_measures_large_trade_notional_against_prior_only_baseline():
    trades=[]
    for i in range(30):
        trades.append({"timestamp_ms": 10000+i*1000, "qty": 1.0,
                       "price": 1.0, "side": "buy"})
    for i in range(10):
        qty=100.0 if i>=8 else 1.0
        trades.append({"timestamp_ms": 100000+i*1000, "qty": qty,
                       "price": 1.0, "side": "buy"})
    snapshot=MarketSnapshot("PF_TESTUSD", 160000, trades=trades)
    result=ActivityAnomalyEngine._trade_microstructure(snapshot)
    assert result["rush_trade_count_1m"] == 2
    assert result["rush_trade_share_1m"] == 0.20
    assert result["rush_trade_notional_share_1m"] > 0.80
    assert result["rush_baseline_samples"] == 30
    assert result["rush_baseline_source"] == "prior_trades_only"


def test_activity_score_preserves_rank_for_large_anomalies():
    engine=ActivityAnomalyEngine(resolution="5m",baseline_bars=10,min_samples=5)
    low=make_snapshot(12*300000,[100]*10+[500])
    high=make_snapshot(12*300000,[100]*10+[2000])
    low_score=engine.evaluate(low).values["activity_score"]
    high_score=engine.evaluate(high).values["activity_score"]
    assert high_score>low_score
    assert high_score<100.0
