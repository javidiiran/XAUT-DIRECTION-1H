"""Chronological label builder and walk-forward evaluator; never used for live features."""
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

def build_forward_labels(candles:Iterable[dict],horizons=(3,6,12),target=0.10):
    rows=sorted(candles,key=lambda x:x["time"])
    out=[]
    for i,row in enumerate(rows):
        start=float(row["close"])
        if start<=0: continue
        for hours in horizons:
            end=row["time"]+hours*3600000
            future=[x for x in rows[i+1:] if x["time"]<=end]
            if not future: continue
            highs=[float(x["high"])/start-1 for x in future]
            lows=[float(x["low"])/start-1 for x in future]
            closes=[float(x["close"])/start-1 for x in future]
            moves=[abs(float(future[j]["close"])/float(future[j-1]["close"])-1)
                   for j in range(1,len(future)) if float(future[j-1]["close"])>0]
            out.append(Label(int(row["time"]),int(hours),max(highs)>=target,
                min(lows)<=-target,max(highs),min(lows),max(moves,default=0.0)))
    return out

def chronological_splits(rows,train_fraction=0.6,validation_fraction=0.2):
    rows=sorted(rows,key=lambda x:x.decision_time_ms)
    n=len(rows); a=int(n*train_fraction); b=int(n*(train_fraction+validation_fraction))
    return rows[:a],rows[a:b],rows[b:]

def binary_metrics(actual,predicted):
    tp=sum(a and p for a,p in zip(actual,predicted)); tn=sum((not a) and (not p) for a,p in zip(actual,predicted))
    fp=sum((not a) and p for a,p in zip(actual,predicted)); fn=sum(a and (not p) for a,p in zip(actual,predicted))
    precision=tp/(tp+fp) if tp+fp else 0.0
    recall=tp/(tp+fn) if tp+fn else 0.0
    specificity=tn/(tn+fp) if tn+fp else 0.0
    f1=2*precision*recall/(precision+recall) if precision+recall else 0.0
    return {"precision":precision,"recall":recall,"specificity":specificity,
            "balanced_accuracy":(recall+specificity)/2,"f1":f1,
            "false_alert_rate":fp/(fp+tn) if fp+tn else 0.0}
