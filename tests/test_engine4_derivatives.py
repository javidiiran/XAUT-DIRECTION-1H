from app.engine4_derivatives import DerivativesEngine
from app.models import MarketSnapshot

def test_oi_change_uses_prior_snapshot():
    s=MarketSnapshot("PF_TESTUSD",2000,open_interest=110,funding_rate=0.002)
    history=[{"open_interest":100,"funding_rate":0.001}]
    r=DerivativesEngine().evaluate(s,history)
    assert abs(r.values["open_interest_change_fraction"]-0.1)<1e-9
    assert abs(r.values["funding_rate_change"]-0.001)<1e-9
