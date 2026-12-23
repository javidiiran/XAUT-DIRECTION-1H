from app.backtest import build_forward_labels,chronological_splits,binary_metrics

def test_forward_label_is_separate_from_live_features():
    rows=[]
    for i in range(37):
        p=100 if i<36 else 111
        rows.append({"time":i*300000,"open":p,"high":p,"low":p,"close":p,"volume":1})
    labels=build_forward_labels(rows,horizons=(3,))
    assert labels
    assert any(x.up_10pct for x in labels)

def test_metrics_and_chronological_split():
    class R:
        def __init__(self,t): self.decision_time_ms=t
    a,b,c=chronological_splits([R(i) for i in range(10)])
    assert max(x.decision_time_ms for x in a)<min(x.decision_time_ms for x in b)
    assert binary_metrics([1,0],[1,1])["false_alert_rate"]==1.0
