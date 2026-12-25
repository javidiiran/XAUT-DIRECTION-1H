#!/usr/bin/env python3
"""Compact event-centred 10-indicator timeline. Raw Kraken records stay in memory only."""
from __future__ import annotations
import csv, json, math, os, statistics, time
from collections import defaultdict
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import httpx
from research import kraken_weekly_walkforward as core

SOURCE=Path(os.getenv("SOURCE_OUTPUT","research_output"))
OUT=Path(os.getenv("INDICATOR_OUTPUT","event_indicator_output"))
BAR=300_000
PRE=10*60*60*1000
NAMES=("large_trade_volume","cvd","order_book_imbalance","liquidity_pulling",
       "buy_sell_volume_ratio","trade_count_delta","rvol","open_interest_delta",
       "vpin","atr_expansion")

def pct_change(a,b):
    if a is None or b is None or not math.isfinite(float(a)) or not math.isfinite(float(b)) or abs(float(a))<1e-12:return None
    return (float(b)/float(a)-1.0)*100.0

def safe_mean(xs):
    xs=[float(x) for x in xs if x is not None and math.isfinite(float(x))]
    return statistics.mean(xs) if xs else None

def features(candles,trades,orders,direction):
    bybar=core.aggregate_executions(trades)
    obars=core.aggregate_order_events(orders)
    trade_by_bar=defaultdict(list)
    for t in trades: trade_by_bar[t[0]//BAR*BAR].append(t)
    rows=[]
    for i,c in enumerate(candles):
        ts=c["time"]
        if i<12: continue
        recent=candles[i-11:i+1]
        keys=[x["time"] for x in recent]
        rec=[t for k in keys for t in trade_by_bar.get(k,[])]
        prior_keys=[x["time"] for x in candles[max(0,i-120):i-11]]
        prior=[t for k in prior_keys for t in trade_by_bar.get(k,[])]
        notionals=[float(t[2])*float(t[3]) for t in prior]
        threshold=statistics.quantiles(notionals,n=20)[18] if len(notionals)>=20 else None
        large=sum(float(t[2])*float(t[3]) for t in rec if threshold is not None and float(t[2])*float(t[3])>=threshold) if threshold is not None else 0.0
        buy=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="buy")
        sell=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="sell")
        aligned=buy if direction>0 else sell
        opposed=sell if direction>0 else buy
        gross=0.0; signed=0.0; cb=cs=0.0
        for k in keys:
            o=obars.get(k,{})
            pb=o.get("placed_buy",0.0); ps=o.get("placed_sell",0.0)
            xb=o.get("cancel_buy",0.0); xs=o.get("cancel_sell",0.0)
            gross+=pb+ps+xb+xs
            signed+=pb-ps-xb+xs
            cb+=xb; cs+=xs
        prior_vol=[x["volume"] for x in candles[max(0,i-120):i-11]]
        current_vol=sum(x["volume"] for x in recent)
        base_vol=statistics.median(prior_vol) * len(recent) if prior_vol else None
        counts=len(rec)
        prior_counts=[bybar.get(k,{}).get("count",0) for k in prior_keys]
        count_base=safe_mean(prior_counts)
        vpin= None
        qty=sum(float(t[2]) for t in rec)
        if len(rec)>=20 and qty>0:
            bucket=qty/50; used=b=s=0.0; vals=[]
            for t in rec:
                rem=float(t[2])
                while rem>1e-12:
                    take=min(rem,bucket-used)
                    if t[1]=="buy": b+=take
                    else: s+=take
                    used+=take; rem-=take
                    if used>=bucket-1e-10:
                        vals.append(abs(b-s)/bucket); used=b=s=0.0
            if len(vals)>=20:vpin=safe_mean(vals)
        atr=core.atr14(candles,i) if hasattr(core,"atr14") else None
        if atr is None:
            trs=[]
            for j in range(max(1,i-13),i+1):
                p=candles[j-1]["close"]; q=candles[j]
                trs.append(max(q["high"]-q["low"],abs(q["high"]-p),abs(q["low"]-p)))
            atr=safe_mean(trs)
        base_atrs=[]
        for j in range(max(14,i-120),i-12,6):
            p=candles[j-1]["close"]; q=candles[j]
            base_atrs.append(max(q["high"]-q["low"],abs(q["high"]-p),abs(q["low"]-p)))
        base_atr=safe_mean(base_atrs)
        values={
          "large_trade_volume":large,
          "cvd":direction*(buy-sell),
          "order_book_imbalance":direction*signed/gross if gross>0 else None,
          "liquidity_pulling":direction*(cs-cb)/(cs+cb) if cs+cb>0 else None,
          "buy_sell_volume_ratio":aligned/opposed if opposed>0 else None,
          "trade_count_delta":counts-count_base if count_base is not None else None,
          "rvol":current_vol/base_vol if base_vol and base_vol>0 else None,
          "open_interest_delta":None,
          "vpin":vpin,
          "atr_expansion":atr/base_atr if atr is not None and base_atr and base_atr>0 else None,
        }
        rows.append({"timestamp_ms":ts,**values})
    return rows

def main():
    report=json.loads((SOURCE/"walk_forward_report.json").read_text())
    events=[e for e in report.get("event_windows",[]) if e.get("sample_type","case")=="case"]
    events=[e for e in events if abs(float(e.get("daily_return_pct",0) or 0))>15]
    if not events: raise RuntimeError("No qualifying >15% pump/dump events in discovery report")
    grouped=defaultdict(list)
    for e in events:
        start=int(e["move_start_ms"])-PRE
        end=int(e["first_5pct_ms"])
        grouped[e["symbol"]].append((start,end))
    fetched={}
    def fetch(symbol,windows):
        candles={}; trades=[]; orders=[]; states=[]
        with httpx.Client(timeout=30,headers={"User-Agent":"Kraken-Compact-Indicator-Study/1.0"}) as client:
            for left,right in core.merge_windows([(a//1000,b//1000) for a,b in windows]):
                candles.update({x["time"]:x for x in core.fetch_candles(client,symbol,left,right)})
            for left,right in core.merge_windows(windows):
                t,ts=core.fetch_executions(client,symbol,left,right)
                o,os=core.fetch_order_events(client,symbol,left,right)
                trades.extend(t); orders.extend(o); states.append({"trade_pages":ts["pages"],"order_pages":os["pages"],"truncated":ts["truncated"] or os["truncated"]})
                time.sleep(.05)
        return symbol,sorted(candles.values(),key=lambda x:x["time"]),trades,orders,states
    with ThreadPoolExecutor(max_workers=4) as pool:
        fs=[pool.submit(fetch,s,w) for s,w in grouped.items()]
        for f in as_completed(fs):
            s,c,t,o,st=f.result(); fetched[s]=(c,t,o,st)
    OUT.mkdir(parents=True,exist_ok=True)
    timeline=[]; coverage={}
    for e in events:
        s=e["symbol"]; c,t,o,st=fetched[s]
        left=int(e["move_start_ms"])-PRE; right=int(e["first_5pct_ms"])
        relevant=[x for x in c if left<=x["time"]<=right]
        d=1 if e.get("direction")=="up" else -1
        vals=features(relevant,t,o,d)
        base=next((x for x in vals if x["timestamp_ms"]>=int(e["move_start_ms"])),None)
        first={k:(base or {}).get(k) for k in NAMES}
        for v in vals:
            ts=v["timestamp_ms"]
            if ts<left or ts>right:continue
            row={"event_id":e["event_id"],"symbol":s,"direction":e["direction"],
                 "daily_return_pct":e.get("daily_return_pct"),"move_start_ms":e["move_start_ms"],
                 "first_5pct_ms":e["first_5pct_ms"],"timestamp_ms":ts,
                 "minutes_from_move_start":round((ts-int(e["move_start_ms"]))/60000,2),
                 "phase":"pre_move" if ts<int(e["move_start_ms"]) else "early_move_to_5pct"}
            for k in NAMES:
                row[k]=v.get(k); row[k+"_change_vs_first_pct"]=pct_change(first.get(k),v.get(k))
            timeline.append(row)
        coverage[e["event_id"]]={"symbol":s,"bars_in_10h_to_5pct":len(relevant),
          "timeline_rows":len(vals),"raw_trade_count_in_memory":len(t),
          "raw_order_event_count_in_memory":len(o),"fetch_partitions":st,
          "open_interest_delta":"unavailable_from_historical_public_endpoint; preserved as null"}
    fields=list(timeline[0]) if timeline else ["event_id"]
    with (OUT/"indicator_timeline.csv").open("w",newline="",encoding="utf-8") as f:
        w=csv.DictWriter(f,fieldnames=fields);w.writeheader();w.writerows(timeline)
    summary={"status":"complete" if timeline and all(x["timeline_rows"]>0 for x in coverage.values()) else "partial",
      "qualifying_events":len(events),"pump_events":sum(e["direction"]=="up" for e in events),
      "dump_events":sum(e["direction"]=="down" for e in events),"indicator_count":10,
      "sampling_interval_minutes":5,"pre_move_hours":10,"post_start_limit":"first 5% move",
      "raw_records_persisted":False,"open_interest_available":False,
      "coverage":coverage,"output_rows":len(timeline)}
    (OUT/"coverage.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in summary.items() if k!="coverage"},indent=2))
    if summary["status"]!="complete":raise RuntimeError("Indicator timeline incomplete; inspect coverage.json")

if __name__=="__main__":main()
