from app.engine3_order_flow import OrderFlowEngine
from app.models import MarketSnapshot

def test_flow_imbalance_cvd_and_vpin():
    trades=[]
    for i in range(100):
        trades.append({"timestamp_ms":i,"side":"buy" if i%4 else "sell","qty":1,"price":100,"type":"fill"})
    s=MarketSnapshot("PF_TESTUSD",1000,trades=trades)
    r=OrderFlowEngine(bucket_count=10).evaluate(s)
    assert r.values["notional_imbalance"] is not None
    assert r.values["cvd_delta"] is not None
    assert r.values["vpin"] is not None
    assert 0 <= r.values["vpin"] <= 1

def test_no_trade_data_is_not_fabricated():
    r=OrderFlowEngine().evaluate(MarketSnapshot("PF_TESTUSD",1000))
    assert r.values["vpin"] is None
    assert r.values["ofi"] is None
