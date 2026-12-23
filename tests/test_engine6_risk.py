from app.engine6_risk import RiskClassificationEngine
from app.models import MarketSnapshot

def test_missing_market_depth_blocks_data_quality_gate():
    s=MarketSnapshot("PF_TESTUSD",1000,price=10,bid=9.9,ask=10.1)
    r=RiskClassificationEngine().evaluate(s)
    assert r.values["data_quality_gate"]=="blocked"
