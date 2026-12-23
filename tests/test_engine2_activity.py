from app.engine2_activity import ActivityAnomalyEngine
from app.models import MarketSnapshot

def make_snapshot(value, timestamp=1):
    return MarketSnapshot('PF_TESTUSD', timestamp, quote_volume=value)

def test_activity_uses_own_rolling_baseline():
    engine = ActivityAnomalyEngine(window=40, min_samples=3)
    for i in range(3): engine.evaluate(make_snapshot(100, i))
    result = engine.evaluate(make_snapshot(300, 4))
    assert result.status == 'ready'
    assert result.values['relative_volume'] == 3
