"""Chronological labels and purged walk-forward splits; offline only."""
from dataclasses import dataclass
from typing import Iterable
@dataclass
class Label:
    decision_time_ms:int
    horizon_hours:int
    up_10pct:bool
    down_10pct:bool
    max_favorable_return:float
    max_adverse_return:float
    largest_forward_bar_return:float
    up_target_time_ms:int|None=None
    down_target_time_ms:int|None=None
    up_time_to_target_hours:float|None=None
    down_time_to_target_hours:float|None=None

def build_forward_labels(candles:Iterable[dict],horizons=(3,6,12),target=0.10):
    rows=sorted(candles,key=lambda x:x["time"]);out=[]
    for i,row in enumerate(rows):
        start=float(row["close"])
        if start<=0:continue
        for hours in horizons:
            end=row["time"]+hours*3600000
            future=[x for x in rows[i+1:] if x["time"]<=end]
            if not future or future[-1]["time"]<end:continue
            highs=[float(x["high"])/start-1 for x in future]
            lows=[float(x["low"])/start-1 for x in future]
            jumps=[]
            for j,x in enumerate(future):
                previous=float(row["close"] if j==0 else future[j-1]["close"])
                if previous<=0:continue
                jumps.extend([abs(float(x["high"])/previous-1),abs(float(x["low"])/previous-1)])
            up_hit=next((x for x in future if float(x["high"])/start-1>=target),None)
            down_hit=next((x for x in future if float(x["low"])/start-1<=-target),None)
            decision=int(row["time"])
            up_time=int(up_hit["time"]) if up_hit is not None else None
            down_time=int(down_hit["time"]) if down_hit is not None else None
            out.append(Label(decision,int(hours),up_hit is not None,down_hit is not None,
                max(highs),min(lows),max(jumps,default=0.0),up_time,down_time,
                (up_time-decision)/3600000 if up_time is not None else None,
                (down_time-decision)/3600000 if down_time is not None else None))
    return out

def chronological_splits(rows,train_fraction=0.6,validation_fraction=0.2):
    rows=sorted(rows,key=lambda x:x.decision_time_ms);n=len(rows)
    a=int(n*train_fraction);b=int(n*(train_fraction+validation_fraction))
    return rows[:a],rows[a:b],rows[b:]

def purged_chronological_splits(rows,train_fraction=0.6,validation_fraction=0.2,embargo_hours=12):
    rows=sorted(rows,key=lambda x:x.decision_time_ms);n=len(rows)
    a=int(n*train_fraction);b=int(n*(train_fraction+validation_fraction))
    if a==0 or b<=a or b>=n:return [],[],[]
    validation_start=rows[a].decision_time_ms;test_start=rows[b].decision_time_ms
    embargo=int(embargo_hours*3600000)
    train=[x for x in rows[:a] if x.decision_time_ms+x.horizon_hours*3600000+embargo<=validation_start]
    validation=[x for x in rows[a:b] if x.decision_time_ms+x.horizon_hours*3600000+embargo<=test_start]
    return train,validation,rows[b:]

def binary_metrics(actual,predicted):
    tp=sum(a and p for a,p in zip(actual,predicted));tn=sum((not a) and (not p) for a,p in zip(actual,predicted))
    fp=sum((not a) and p for a,p in zip(actual,predicted));fn=sum(a and (not p) for a,p in zip(actual,predicted))
    precision=tp/(tp+fp) if tp+fp else 0.0;recall=tp/(tp+fn) if tp+fn else 0.0
    specificity=tn/(tn+fp) if tn+fp else 0.0;f1=2*precision*recall/(precision+recall) if precision+recall else 0.0
    return {"precision":precision,"recall":recall,"specificity":specificity,
        "balanced_accuracy":(recall+specificity)/2,"f1":f1,
        "false_alert_rate":fp/(fp+tn) if fp+tn else 0.0}
