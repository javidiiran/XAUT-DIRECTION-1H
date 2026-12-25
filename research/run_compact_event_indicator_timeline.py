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

def merge_windows(windows):
    merged=[]
    for left,right in sorted(windows):
        if not merged or left>merged[-1][1]:
            merged.append([left,right])
        else:
            merged[-1][1]=max(merged[-1][1],right)
    return [(x[0],x[1]) for x in merged]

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
    events=[e for e in events if abs(float(e.get("daily_return_pct",0) or 0))>15
            and e.get("window_status","complete")=="complete"
            and e.get("move_start_ms") and e.get("first_3pct_ms")]
    if not events: raise RuntimeError("No complete >15% events with verified 3% timestamps")
    grouped=defaultdict(list)
    for e in events:
        start=int(e["move_start_ms"])
        # Extra history is computational warm-up only; only two snapshots are persisted.
        grouped[e["symbol"]].append((start-PRE-10*60*60*1000,int(e["first_3pct_ms"])))
    fetched={}
    def fetch(symbol,windows):
        candles={}; trades=[]; orders=[]; states=[]
        with httpx.Client(timeout=30,headers={"User-Agent":"Kraken-Two-Snapshot-Indicator-Study/1.0"}) as client:
            for left,right in merge_windows([(a//1000,b//1000) for a,b in windows]):
                candles.update({x["time"]:x for x in core.fetch_candles(client,symbol,left,right)})
            for left,right in core.merge_windows(windows):
                t,ts=core.fetch_executions(client,symbol,left,right)
                o,os=core.fetch_order_events(client,symbol,left,right)
                trades.extend(t); orders.extend(o)
                states.append({"trade_pages":ts["pages"],"order_pages":os["pages"],
                               "trade_truncated":ts["truncated"],"order_truncated":os["truncated"]})
                time.sleep(.05)
        return symbol,sorted(candles.values(),key=lambda x:x["time"]),trades,orders,states
    with ThreadPoolExecutor(max_workers=4) as pool:
        futures=[pool.submit(fetch,s,w) for s,w in grouped.items()]
        for f in as_completed(futures):
            s,c,t,o,st=f.result(); fetched[s]=(c,t,o,st)
    OUT.mkdir(parents=True,exist_ok=True)
    counts={"up":0,"down":0}; coverage={}; all_rows=[]
    for e in events:
        symbol=e["symbol"]; direction=e.get("event_direction",e.get("direction"))
        sign=1 if direction=="up" else -1
        start=int(e["move_start_ms"]); t3=int(e["first_3pct_ms"])
        baseline_target=start-PRE
        candles,trades,orders,states=fetched[symbol]
        # Feature warm-up is available before the baseline timestamp.
        relevant=[x for x in candles if baseline_target-10*60*60*1000<=x["time"]<=t3]
        values=features(relevant,trades,orders,sign)
        def nearest(target):
            eligible=[x for x in values if x["timestamp_ms"]<=target]
            return eligible[-1] if eligible else None
        baseline=nearest(baseline_target)
        at_three=nearest(t3)
        if baseline is None or at_three is None:
            coverage[str(e["event_id"])]={"status":"missing_snapshot",
              "baseline_found":baseline is not None,"three_pct_found":at_three is not None}
            continue
        event_id=str(e["event_id"])
        rows=[]
        for label,target,snapshot in (("10h_before_start",baseline_target,baseline),
                                      ("at_first_3pct",t3,at_three)):
            row={"event_id":event_id,"symbol":symbol,"direction":direction,
                 "daily_return_pct":e.get("daily_return_pct"),
                 "move_start_ms":start,"first_3pct_ms":t3,
                 "snapshot":label,"target_timestamp_ms":target,
                 "actual_snapshot_timestamp_ms":snapshot["timestamp_ms"],
                 "timestamp_offset_ms":snapshot["timestamp_ms"]-target}
            for name in NAMES: row[name]=snapshot.get(name)
            rows.append(row); all_rows.append(row)
        for name in NAMES:
            rows[1][name+"_absolute_change_vs_10h"]=(
                rows[1][name]-rows[0][name]
                if rows[1][name] is not None and rows[0][name] is not None else None)
            rows[1][name+"_percent_change_vs_10h"]=pct_change(rows[0][name],rows[1][name])
        folder=OUT/("pump" if direction=="up" else "dump")
        folder.mkdir(parents=True,exist_ok=True)
        safe_id="".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in event_id)
        fields=list(rows[0])
        with (folder/(safe_id+".csv")).open("w",newline="",encoding="utf-8") as f:
            writer=csv.DictWriter(f,fieldnames=fields); writer.writeheader(); writer.writerows(rows)
        counts[direction]+=1
        coverage[event_id]={"status":"complete","symbol":symbol,"snapshots":2,
          "baseline_actual_timestamp_ms":baseline["timestamp_ms"],
          "three_pct_actual_timestamp_ms":at_three["timestamp_ms"],
          "raw_trade_records_used_in_memory":len(trades),
          "raw_order_records_used_in_memory":len(orders),
          "fetch_pages":states,
          "open_interest_delta":"unavailable_from_historical_public_endpoint; null"}
    summary={"status":"complete" if counts["up"]+counts["down"]==len(events) else "partial",
      "qualifying_events_total":len(events),"pump_events_over_15pct":sum(
       e.get("event_direction",e.get("direction"))=="up" for e in events),
      "dump_events_over_15pct":sum(e.get("event_direction",e.get("direction"))=="down" for e in events),
      "pump_events_with_two_snapshots":counts["up"],"dump_events_with_two_snapshots":counts["down"],
      "snapshots_per_event":2,"snapshot_definitions":["10 hours before move start","first 3% directional move"],
      "indicator_count":10,"raw_trades_or_orders_persisted":False,
      "open_interest_available":False,"coverage":coverage}
    (OUT/"coverage.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in summary.items() if k!="coverage"},indent=2))
    if summary["status"]!="complete": raise RuntimeError("Some events lack one or both snapshots; see coverage.json")

if __name__=="__main__": main()
