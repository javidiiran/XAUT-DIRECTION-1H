#!/usr/bin/env python3
"""Separate spot-market comparison at the same two event timestamps.

Kraken public spot OHLC is hourly and capped at 720 candles. Only metrics
supported by OHLCV/trade-count are calculated; unavailable microstructure
metrics are explicitly null, never copied from futures.
"""
from __future__ import annotations
import csv, json, math, statistics, time, sys
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed
import httpx

ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from research import kraken_weekly_walkforward as core

SOURCE=Path("research_output")
OUT=Path("event_indicator_output/spot")
BAR=60*60*1000
NAMES=("large_trade_volume","cvd","order_book_imbalance","liquidity_pulling",
       "buy_sell_volume_ratio","trade_count_delta","rvol","open_interest_delta",
       "vpin","atr_expansion")
AVAILABLE=("trade_count_delta","rvol","atr_expansion")

def pair_name(symbol):
    pair=str(symbol).upper().split("_",1)[-1]
    if pair.startswith("BTC"):
        pair="XBT"+pair[3:]
    return pair

def fetch_hourly(client,symbol):
    pair=pair_name(symbol)
    payload=core.request_json(client,"https://api.kraken.com/0/public/OHLC",
                              {"pair":pair,"interval":60})
    if payload.get("error"):
        raise RuntimeError("; ".join(payload["error"]))
    result=payload.get("result",{})
    key=next((k for k in result if k!="last"),None)
    if not key:
        raise RuntimeError("empty pair response")
    rows=[]
    for x in result[key]:
        try:
            rows.append({"time":int(x[0])*1000,"open":float(x[1]),
                         "high":float(x[2]),"low":float(x[3]),
                         "close":float(x[4]),"volume":float(x[6]),
                         "count":int(x[7])})
        except (ValueError,TypeError,IndexError):
            continue
    return pair,sorted(rows,key=lambda x:x["time"])

def snapshot(candles,target):
    # Completed hourly bars only; never use an unfinished candle.
    rows=[x for x in candles if x["time"]+BAR<=target]
    if len(rows)<10:
        return None
    current=rows[-1]
    prior=rows[-10:-1]
    volumes=[x["volume"] for x in prior]
    counts=[x["count"] for x in prior]
    ranges=[]
    start=max(1,len(rows)-10)
    for i in range(start,len(rows)):
        x=rows[i]; prev=rows[i-1]["close"]
        ranges.append(max(x["high"]-x["low"],abs(x["high"]-prev),
                          abs(x["low"]-prev)))
    baseline=statistics.median(ranges[:-1]) if len(ranges)>1 else None
    values={name:None for name in NAMES}
    values["trade_count_delta"]=current["count"]-statistics.mean(counts)
    med=statistics.median(volumes) if volumes else 0
    values["rvol"]=current["volume"]/med if med>0 else None
    values["atr_expansion"]=ranges[-1]/baseline if baseline and baseline>0 and ranges else None
    return {"actual_timestamp_ms":current["time"]+BAR,
            "timestamp_offset_ms":current["time"]+BAR-target,**values}

def main():
    report=json.loads((SOURCE/"walk_forward_report.json").read_text())
    discovered=report.get("daily_all_up_cases",[])+report.get("daily_all_down_cases",[])
    resolved={e.get("event_id"):e for e in report.get("event_windows",[])
              if e.get("sample_type","case")=="case" and e.get("event_id")}
    events=[]
    for case in discovered:
        if abs(float(case.get("daily_return_pct",0) or 0))<=15:
            continue
        event_id=f'{case["tehran_date"]}|{case["symbol"]}|{case["event_direction"]}|{case["event_time_ms"]}'
        event=resolved.get(event_id)
        if event and event.get("window_status")=="complete" and event.get("move_start_ms") and event.get("first_3pct_ms"):
            events.append(event)
    OUT.mkdir(parents=True,exist_ok=True)
    by_symbol={}
    for event in events:
        by_symbol.setdefault(event["symbol"],[]).append(event)
    spot_data={}; symbol_errors={}
    def one(symbol):
        with httpx.Client(timeout=25,headers={"User-Agent":"Kraken-Spot-Two-Snapshot-Study/1.0"}) as client:
            pair,rows=fetch_hourly(client,symbol)
        time.sleep(1.05)
        return symbol,pair,rows
    with ThreadPoolExecutor(max_workers=1) as pool:
        futures=[pool.submit(one,s) for s in sorted(by_symbol)]
        for n,future in enumerate(as_completed(futures),1):
            try:
                symbol,pair,rows=future.result()
                spot_data[symbol]=(pair,rows)
                print(f"Spot hourly candles {n}/{len(futures)}: {symbol}",flush=True)
            except Exception as exc:
                symbol_errors[symbol]=f"{type(exc).__name__}: {exc}"
                print(f"Spot unavailable {n}/{len(futures)}: {type(exc).__name__}: {exc}",flush=True)

    coverage={}; deltas={"up":[],"down":[]}; completed={"up":0,"down":0}
    for i,event in enumerate(events,1):
        symbol=event["symbol"]; direction=event["event_direction"]
        event_id=str(event["event_id"])
        if symbol not in spot_data:
            coverage[event_id]={"status":"spot_unavailable","reason":symbol_errors.get(symbol,"spot_pair_or_API_unavailable"),"snapshots":0}
            continue
        pair,candles=spot_data[symbol]
        targets=(int(event["move_start_ms"])-10*60*60*1000,int(event["first_3pct_ms"]))
        snaps=[snapshot(candles,t) for t in targets]
        if any(x is None for x in snaps):
            coverage[event_id]={"status":"spot_history_too_short","pair":pair,"snapshots":0,
                                "reason":"720-hourly-candle limit does not cover both target lookbacks"}
            continue
        rows=[]
        for label,target,snap in zip(("10h_before_main_move","when_move_reaches_3pct"),targets,snaps):
            row={"event_id":event_id,"symbol":symbol,"spot_pair":pair,"direction":direction,
                 "daily_move_pct":event.get("daily_return_pct"),"snapshot":label,
                 "target_timestamp_ms":target,"actual_snapshot_timestamp_ms":snap["actual_timestamp_ms"],
                 "timestamp_offset_ms":snap["timestamp_offset_ms"],"source":"kraken_spot_hourly_OHLC"}
            row.update(snap)
            rows.append(row)
        path=OUT/("pump" if direction=="up" else "dump")/(event_id.replace("/","_").replace("|","_")+".csv")
        path.parent.mkdir(parents=True,exist_ok=True)
        fields=list(dict.fromkeys(k for row in rows for k in row))
        tmp=path.with_suffix(".tmp")
        with tmp.open("w",newline="",encoding="utf-8") as h:
            w=csv.DictWriter(h,fieldnames=fields); w.writeheader(); w.writerows(rows)
        tmp.replace(path)
        delta={"event_id":event_id,"symbol":symbol,"direction":direction}
        for name in NAMES:
            a,b=rows[0].get(name),rows[1].get(name)
            delta[name+"_absolute_change_vs_10h"]=(b-a) if a is not None and b is not None else None
            delta[name+"_percent_change_vs_10h"]=((b/a-1)*100) if a not in (None,0) and b is not None else None
        deltas[direction].append(delta); completed[direction]+=1
        coverage[event_id]={"status":"complete","pair":pair,"snapshots":2,
          "resolution":"1h","available_indicators":list(AVAILABLE),
          "unavailable_indicators":[x for x in NAMES if x not in AVAILABLE]}
        if i%20==0 or i==len(events):
            (OUT/"coverage.json").write_text(json.dumps({"events_total":len(events),"coverage":coverage},indent=2))
            print(f"Spot events {i}/{len(events)}; complete={sum(completed.values())}",flush=True)

    for direction in ("up","down"):
        records=[]
        for name in NAMES:
            vals=[x[name+"_absolute_change_vs_10h"] for x in deltas[direction]
                  if x.get(name+"_absolute_change_vs_10h") is not None]
            records.append({"direction":direction,"indicator":name,
                "events_with_values":len(vals),
                "median_absolute_change":statistics.median(vals) if vals else None,
                "mean_absolute_change":statistics.mean(vals) if vals else None})
        with (OUT/(("pump" if direction=="up" else "dump")+"_indicator_analysis.csv")).open("w",newline="",encoding="utf-8") as h:
            w=csv.DictWriter(h,fieldnames=list(records[0])); w.writeheader(); w.writerows(records)
    summary={"status":"complete" if sum(completed.values())==len(events) else "partial",
      "events_with_valid_two_spot_snapshots":sum(completed.values()),
      "events_with_valid_windows":len(events),"pump_events_with_two_snapshots":completed["up"],
      "dump_events_with_two_snapshots":completed["down"],"snapshots_per_event":2,
      "spot_timeframe":"1h","spot_indicator_count":10,
      "spot_indicators_with_numeric_history":list(AVAILABLE),
      "spot_indicators_unavailable_from_OHLC_history":[x for x in NAMES if x not in AVAILABLE],
      "spot_symbol_errors":symbol_errors,"coverage":coverage}
    (OUT/"coverage.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in summary.items() if k!="coverage"},indent=2),flush=True)

if __name__=="__main__":
    main()
