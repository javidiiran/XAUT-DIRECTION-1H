from app.backtest import build_forward_labels,chronological_splits,purged_chronological_splits,binary_metrics

def test_forward_label_is_separate_from_live_features_and_requires_full_horizon():
    rows=[]
    for i in range(37):
        p=100 if i<36 else 111
        rows.append({"time":i*300000,"open":p,"high":p,"low":p,"close":p,"volume":1})
    labels=build_forward_labels(rows,horizons=(3,))
    assert labels and any(x.up_10pct for x in labels)
    assert all(x.decision_time_ms+3*3600000<=rows[-1]["time"] for x in labels)

def test_metrics_and_chronological_split():
    class R:
        def __init__(self,t):self.decision_time_ms=t
    a,b,c=chronological_splits([R(i) for i in range(10)])
    assert max(x.decision_time_ms for x in a)<min(x.decision_time_ms for x in b)
    assert binary_metrics([1,0],[1,1])["false_alert_rate"]==1.0

def test_purged_split_removes_overlapping_forward_windows():
    class R:
        def __init__(self,t,h):self.decision_time_ms=t;self.horizon_hours=h
    rows=[R(i*3600000,1) for i in range(20)]
    train,validation,test=purged_chronological_splits(rows,0.6,0.2,embargo_hours=1)
    assert train and validation and test
    assert max(x.decision_time_ms+x.horizon_hours*3600000+3600000 for x in train)<=validation[0].decision_time_ms
    assert max(x.decision_time_ms+x.horizon_hours*3600000+3600000 for x in validation)<=test[0].decision_time_ms


def test_forward_labels_record_first_target_touch_for_lead_time_analysis():
    rows=[]
    for i in range(37):
        p=100 if i<35 else 105 if i==35 else 111
        rows.append({"time":i*300000,"open":p,"high":p,"low":p,"close":p,"volume":1})
    label=next(x for x in build_forward_labels(rows,horizons=(3,)) if x.decision_time_ms==0)
    assert label.up_10pct is True
    assert label.up_target_time_ms==36*300000
    assert label.up_time_to_target_hours==3.0
    assert label.down_target_time_ms is None
