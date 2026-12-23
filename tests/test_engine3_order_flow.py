from app.engine3_order_flow import OrderFlowEngine
from app.models import MarketSnapshot

def test_flow_imbalance_cvd_and_vpin():
    trades=[{"timestamp_ms":i,"trade_id":i,"side":"buy" if i%4 else "sell","qty":1,"price":100,"type":"fill"} for i in range(100)]
    engine=OrderFlowEngine(bucket_count=10);s=MarketSnapshot("PF_TESTUSD",1000,trades=trades)
    r=engine.evaluate(s)
    assert r.values["notional_imbalance"] is not None and r.values["cvd_delta"] is not None
    assert r.values["vpin"] is not None and 0<=r.values["vpin"]<=1
    assert r.values["vpin_bucket_volume"]==10
    again=engine.evaluate(s)
    assert again.values["cvd_delta"] is None
    assert again.values["new_cvd_trades"]==0

def test_no_trade_data_is_not_fabricated():
    r=OrderFlowEngine().evaluate(MarketSnapshot("PF_TESTUSD",1000))
    assert r.values["vpin"] is None and r.values["ofi"] is None
