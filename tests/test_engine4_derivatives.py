from app.engine4_derivatives import DerivativesEngine
from app.models import MarketSnapshot

def test_oi_change_uses_prior_snapshot():
    s=MarketSnapshot("PF_TESTUSD",2000,open_interest=110,funding_rate=0.002)
    history=[{"open_interest":100,"funding_rate":0.001}]
    r=DerivativesEngine().evaluate(s,history)
    assert abs(r.values["open_interest_change_fraction"]-0.1)<1e-9
    assert abs(r.values["funding_rate_change"]-0.001)<1e-9


def test_derivatives_calculate_distinct_5m_15m_and_1h_changes():
    now = 10_000_000
    history = [
        {"timestamp_ms": now - 3_600_000, "open_interest": 100.0, "funding_rate": 0.001},
        {"timestamp_ms": now - 900_000, "open_interest": 110.0, "funding_rate": 0.002},
        {"timestamp_ms": now - 300_000, "open_interest": 120.0, "funding_rate": 0.003},
    ]
    snapshot = MarketSnapshot("PF_TESTUSD", now, open_interest=132.0, funding_rate=0.004)
    result = DerivativesEngine().evaluate(snapshot, history)
    assert abs(result.values["open_interest_change_5m"] - 0.1) < 1e-9
    assert abs(result.values["open_interest_change_15m"] - 0.2) < 1e-9
    assert abs(result.values["open_interest_change_1h"] - 0.32) < 1e-9
