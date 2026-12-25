#!/usr/bin/env python3
"""Compact event-centred 10-indicator timeline. Raw Kraken records stay in memory only."""
from __future__ import annotations
import csv, json, math, os, statistics, time, sys
from collections import defaultdict
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from concurrent.futures import ThreadPoolExecutor, as_completed
import httpx
from research import kraken_weekly_walkforward as core

SOURCE=Path(os.getenv("SOURCE_OUTPUT","research_output"))
OUT=Path(os.getenv("INDICATOR_OUTPUT","event_indicator_output"))
BAR=300_000
PRE=10*60*60*1000
STUDY_VERSION=3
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
    for t in trades:
        trade_by_bar[t[0]//BAR*BAR].append(t)
    rows=[]
    for i,c in enumerate(candles):
        if i<120:
            continue
        recent=candles[i-11:i+1]
        keys=[x["time"] for x in recent]
        rec=[t for k in keys for t in trade_by_bar.get(k,[])]
        prior_keys=[x["time"] for x in candles[i-119:i-11]]
        prior=[t for k in prior_keys for t in trade_by_bar.get(k,[])]
        notionals=[float(t[2])*float(t[3]) for t in prior]
        threshold=statistics.quantiles(notionals,n=20)[18] if len(notionals)>=20 else None
        buy=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="buy")
        sell=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="sell")
        aligned=buy if direction>0 else sell
        opposed=sell if direction>0 else buy
        gross=signed=cb=cs=0.0
        order_count=0
        for k in keys:
            o=obars.get(k,{})
            pb=o.get("placed_buy",0.0); ps=o.get("placed_sell",0.0)
            xb=o.get("cancel_buy",0.0); xs=o.get("cancel_sell",0.0)
            gross+=pb+ps+xb+xs
            signed+=pb-ps-xb+xs
            cb+=xb; cs+=xs
            order_count+=o.get("place_count",0)+o.get("cancel_count",0)
        prior_hour_windows=[candles[j-11:j+1] for j in range(i-12,i-120,-12)]
        prior_hour_volumes=[sum(x["volume"] for x in window) for window in prior_hour_windows if len(window)==12]
        current_vol=sum(x["volume"] for x in recent)
        base_vol=statistics.median(prior_hour_volumes) if prior_hour_volumes else None
        current_count=len(rec)
        prior_hour_counts=[]
        for window in prior_hour_windows:
            if len(window)==12:
                prior_hour_counts.append(sum(bybar.get(x["time"],{}).get("count",0) for x in window))
        count_base=safe_mean(prior_hour_counts)
        vpin=None
        qty=sum(float(t[2]) for t in rec)
        if len(rec)>=20 and qty>0:
            bucket=qty/50; used=b=sell_bucket=0.0; vals=[]
            for t in rec:
                rem=float(t[2])
                while rem>1e-12:
                    take=min(rem,bucket-used)
                    if t[1]=="buy": b+=take
                    else: sell_bucket+=take
                    used+=take; rem-=take
                    if used>=bucket-1e-10:
                        vals.append(abs(b-sell_bucket)/bucket)
                        used=b=sell_bucket=0.0
            if len(vals)>=20:
                vpin=safe_mean(vals)
        trs=[]
        for j in range(i-13,i+1):
            prev=candles[j-1]["close"]; bar=candles[j]
            trs.append(max(bar["high"]-bar["low"],abs(bar["high"]-prev),abs(bar["low"]-prev)))
        atr=safe_mean(trs)
        base_atrs=[]
        for j in range(max(14,i-119),i-13,6):
            window_tr=[]
            for k in range(j-13,j+1):
                prev=candles[k-1]["close"]; bar=candles[k]
                window_tr.append(max(bar["high"]-bar["low"],
                                     abs(bar["high"]-prev),abs(bar["low"]-prev)))
            value=safe_mean(window_tr)
            if value is not None:
                base_atrs.append(value)
        base_atr=statistics.median(base_atrs) if base_atrs else None
        values={
          "large_trade_volume":sum(float(t[2])*float(t[3]) for t in rec
             if threshold is not None and float(t[2])*float(t[3])>=threshold) if rec and threshold is not None else None,
          "cvd":direction*(buy-sell) if rec else None,
          "order_book_imbalance":direction*signed/gross if order_count and gross>0 else None,
          "liquidity_pulling":direction*(cs-cb)/(cs+cb) if order_count and cs+cb>0 else None,
          "buy_sell_volume_ratio":aligned/opposed if rec and opposed>0 else None,
          "trade_count_delta":current_count-count_base if rec and count_base is not None else None,
          "rvol":current_vol/base_vol if base_vol and base_vol>0 else None,
          "open_interest_delta":None,
          "vpin":vpin,
          "atr_expansion":atr/base_atr if atr is not None and base_atr and base_atr>0 else None,
        }
        rows.append({"timestamp_ms":c["time"]+BAR,**values})
    return rows

def event_csv_path(event):
    folder=OUT/("pump" if event["event_direction"]=="up" else "dump")
    safe_id="".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in str(event["event_id"]))
    return folder/(safe_id+".csv")

def load_completed_event(event):
    path=event_csv_path(event)
    if not path.is_file():
        return None
    try:
        with path.open(newline="",encoding="utf-8") as handle:
            rows=list(csv.DictReader(handle))
        if len(rows)!=2:
            return None
        expected=("10h_before_main_move","when_move_reaches_3pct")
        if [row.get("snapshot") for row in rows]!=list(expected):
            return None
        for row in rows:
            if any(name not in row for name in NAMES):
                return None
            if row.get("study_version") != str(STUDY_VERSION):
                return None
            if (row.get("event_id")!=str(event["event_id"])
                or int(row.get("move_start_ms",0))!=int(event["move_start_ms"])
                or int(row.get("first_3pct_ms",0))!=int(event["first_3pct_ms"])):
                return None
        return rows
    except (OSError,ValueError,TypeError):
        return None

def event_delta_from_rows(rows):
    delta={"event_id":rows[0]["event_id"],"symbol":rows[0]["symbol"],
           "direction":rows[0]["direction"],"daily_move_pct":rows[0].get("daily_move_pct")}
    for name in NAMES:
        for suffix in ("absolute_change_vs_10h","percent_change_vs_10h"):
            key=name+"_"+suffix
            value=rows[1].get(key)
            try:
                delta[key]=float(value) if value not in (None,"") else None
            except (TypeError,ValueError):
                delta[key]=None
    return delta

def summarize_direction(events, direction):
    selected=[e for e in events if e["direction"]==direction]
    result=[]
    for name in NAMES:
        absolute=[e[name+"_absolute_change_vs_10h"] for e in selected
                  if e.get(name+"_absolute_change_vs_10h") is not None]
        relative=[e[name+"_percent_change_vs_10h"] for e in selected
                  if e.get(name+"_percent_change_vs_10h") is not None]
        result.append({
          "direction":direction,"indicator":name,
          "events_total":len(selected),"events_with_absolute_delta":len(absolute),
          "events_with_percent_delta":len(relative),
          "median_absolute_change":statistics.median(absolute) if absolute else None,
          "mean_absolute_change":safe_mean(absolute),
          "median_percent_change":statistics.median(relative) if relative else None,
          "mean_percent_change":safe_mean(relative),
          "events_increased":sum(x>0 for x in absolute),
          "events_decreased":sum(x<0 for x in absolute),
          "events_unchanged":sum(x==0 for x in absolute),
        })
    return result

def snapshot_window(target):
    # Latest completed 5m candle whose close is at or before target,
    # plus exactly 120 preceding candles for the 10h indicator lookback.
    last_open=(int(target)//BAR)*BAR-BAR
    left=last_open-120*BAR
    right=last_open+BAR
    return left,right

def main():
    report=json.loads((SOURCE/"walk_forward_report.json").read_text())
    # Use full discovery cohorts, including cases with missing 5m windows.
    discovered=(report.get("daily_all_up_cases",[])+report.get("daily_all_down_cases",[]))
    resolved={e["event_id"]:e for e in report.get("event_windows",[])
              if e.get("sample_type","case")=="case" and e.get("event_id")}
    all_cases=[]
    for case in discovered:
        event_id=(f'{case["tehran_date"]}|{case["symbol"]}|'
                  f'{case["event_direction"]}|{case["event_time_ms"]}')
        all_cases.append(resolved.get(event_id,{
            **case,"event_id":event_id,"sample_type":"case",
            "window_status":"missing_5m_history"}))
    events=[e for e in all_cases if abs(float(e.get("daily_return_pct",0) or 0))>15
            and e.get("event_direction") in ("up","down")]
    if not events:
        raise RuntimeError("No qualifying >15% pump/dump events in discovery manifest")
    OUT.mkdir(parents=True,exist_ok=True)
    counts={"up":0,"down":0}; coverage={}; event_deltas={"up":[],"down":[]}
    eligible=[]
    for event in events:
        if (event.get("window_status")=="complete" and event.get("move_start_ms")
                and event.get("first_3pct_ms")):
            eligible.append(event)
        else:
            coverage[str(event.get("event_id") or event.get("symbol"))]={
              "status":"incomplete_discovery_window",
              "reason":event.get("window_status","missing_move_or_3pct_timestamp"),
              "symbol":event.get("symbol"),"direction":event.get("event_direction"),
              "snapshots":0}
    pending=[]
    for event in eligible:
        saved=load_completed_event(event)
        if saved:
            direction=event["event_direction"]
            event_deltas[direction].append(event_delta_from_rows(saved))
            counts[direction]+=1
            coverage[str(event["event_id"])]={"status":"complete","source":"event_checkpoint","snapshots":2}
        else:
            pending.append(event)

    # Fetch only two independent 10h lookback windows per event.
    # No data is fetched or sampled across the move between these two points.
    symbols_total=0
    symbols_fetched=0
    events_with_windows_downloaded=0
    for event in pending:
        coverage.setdefault(str(event["event_id"]), {"status":"queued_for_fetch",
          "symbol":event.get("symbol"), "direction":event.get("event_direction"), "snapshots":0})
    def write_progress(phase="collecting_indicator_windows"):
        completed=counts["up"]+counts["down"]
        progress={
          "status":"running","phase":phase,"qualifying_events_total":len(events),
          "events_with_valid_two_snapshot_windows":len(eligible),
          "events_with_two_snapshots_completed":completed,
          "records_completed":completed*2,
          "records_total":len(events)*2,
          "records_remaining":(len(events)-completed)*2,
          "events_remaining":len(events)-completed,
          "events_with_windows_downloaded":events_with_windows_downloaded,
          "symbols_total":symbols_total,"symbols_fetched":symbols_fetched,
          "progress_percent":round((completed*2)/(len(events)*2)*100,2) if events else 100,
          "pump_events_over_15pct":sum(e["event_direction"]=="up" for e in events),
          "dump_events_over_15pct":sum(e["event_direction"]=="down" for e in events),
          "pump_events_with_two_snapshots":counts["up"],
          "dump_events_with_two_snapshots":counts["down"],
          "snapshots_per_event":2,"indicator_count":10,
          "indicator_names":list(NAMES),"coverage":coverage}
        (OUT/"coverage.json").write_text(json.dumps(progress,indent=2),encoding="utf-8")

    write_progress()
    grouped=defaultdict(list)
    targets={}
    for event in pending:
        before=int(event["move_start_ms"])-PRE
        three=int(event["first_3pct_ms"])
        windows=[snapshot_window(before),snapshot_window(three)]
        targets[str(event["event_id"])]=(before,three,windows)
        grouped[event["symbol"]].extend(windows)

    fetched={}
    def fetch(symbol,windows):
        # OHLCV is the anchor source. Optional historical feeds must never
        # prevent an event checkpoint from being written.
        candles={}; trades=[]; orders=[]; oi_rows=[]; states=[]
        with httpx.Client(timeout=30,headers={"User-Agent":"Kraken-Two-Snapshot-Indicator-Study/3.0"}) as client:
            merged_candle_windows=merge_windows([(a//1000,b//1000) for a,b in windows])
            for left,right in merged_candle_windows:
                candles.update({x["time"]:x for x in core.fetch_candles(client,symbol,left,right)})
            for left,right in merge_windows(windows):
                state={"window_start_ms":left,"window_end_ms":right,
                       "trade_pages":0,"order_pages":0,
                       "trade_truncated":False,"order_truncated":False,
                       "trade_status":"not_requested","order_status":"not_requested",
                       "open_interest_status":"unavailable"}
                try:
                    t,ts=core.fetch_executions(client,symbol,left,right)
                    trades.extend(t)
                    state.update({"trade_pages":ts["pages"],"trade_truncated":ts["truncated"],
                                  "trade_status":"ok" if t else "empty_response"})
                except Exception as exc:
                    state["trade_status"]=f"{type(exc).__name__}: {exc}"
                try:
                    o,os=core.fetch_order_events(client,symbol,left,right)
                    orders.extend(o)
                    state.update({"order_pages":os["pages"],"order_truncated":os["truncated"],
                                  "order_status":"ok" if o else "empty_response"})
                except Exception as exc:
                    state["order_status"]=f"{type(exc).__name__}: {exc}"
                try:
                    url=f"{core.CHARTS}/analytics/{symbol}/open-interest"
                    payload=core.request_json(client,url,{
                        "interval":3600,"since":max(0,left//1000-3600),"to":right//1000})
                    points=payload.get("candles",payload.get("data",[]))
                    parsed=[]
                    for point in points:
                        try:
                            stamp=int(point.get("time",point.get("timestamp")))
                            stamp=stamp*1000 if stamp<10**12 else stamp
                            value=float(point.get("close",point.get("value")))
                            if math.isfinite(value) and value>0:
                                parsed.append((stamp,value))
                        except (AttributeError,TypeError,ValueError):
                            continue
                    oi_rows.extend((stamp+60*60*1000,value) for stamp,value in parsed)
                    state["open_interest_status"]="ok" if parsed else "empty_response"
                except Exception as exc:
                    state["open_interest_status"]=f"{type(exc).__name__}: {exc}"
                states.append(state)
                time.sleep(.03)
        if not candles:
            raise RuntimeError("Kraken returned no 5m OHLCV candles for either required snapshot window")
        return symbol,candles,trades,orders,oi_rows,states

    symbols_total=len(grouped)
    write_progress("downloading_two_snapshot_windows")
    event_index={str(e["event_id"]):i for i,e in enumerate(pending,1)}

    def collect_event(event, fetched_data):
        symbol=event["symbol"]; direction=event["event_direction"]
        sign=1 if direction=="up" else -1
        move_start=int(event["move_start_ms"]); first3=int(event["first_3pct_ms"])
        baseline_target,three_target,windows=targets[str(event["event_id"])]
        candles_map,trades_all,orders_all,oi_all,states=fetched_data
        snapshots=[]
        for target,(left,right) in zip((baseline_target,three_target),windows):
            candle_rows=sorted((c for ts,c in candles_map.items() if left<=ts<right),
                               key=lambda x:x["time"])
            trade_rows=[t for t in trades_all if left<=int(t[0])<right]
            order_rows=[o for o in orders_all if left<=int(o[0])<right]
            values=features(candle_rows,trade_rows,order_rows,sign)
            eligible_values=[x for x in values if x["timestamp_ms"]<=target]
            snapshot=eligible_values[-1] if eligible_values else None
            if snapshot is not None:
                oi_sorted=sorted((ts,value) for ts,value in oi_all if left-60*60*1000<=ts<=right)
                oi_now=[value for ts,value in oi_sorted if ts<=snapshot["timestamp_ms"]]
                oi_prev=[value for ts,value in oi_sorted if ts<=snapshot["timestamp_ms"]-60*60*1000]
                snapshot["open_interest_delta"]=pct_change(oi_prev[-1],oi_now[-1]) if oi_prev and oi_now else None
            snapshots.append(snapshot)
        baseline,at_three=snapshots
        event_id=str(event["event_id"])
        if baseline is None or at_three is None:
            coverage[event_id]={"status":"missing_snapshot",
              "baseline_found":baseline is not None,"three_pct_found":at_three is not None,
              "reason":"insufficient completed 5m candles in one of the two exact lookback windows"}
            write_progress("event_incomplete")
            return False
        rows=[]
        for label,target,snapshot in (("10h_before_main_move",baseline_target,baseline),
                                      ("when_move_reaches_3pct",three_target,at_three)):
            row={"study_version":STUDY_VERSION,"event_id":event_id,"symbol":symbol,"direction":direction,
                 "daily_move_pct":event.get("daily_return_pct"),
                 "move_start_ms":move_start,"first_3pct_ms":first3,
                 "snapshot":label,"target_timestamp_ms":target,
                 "actual_snapshot_timestamp_ms":snapshot["timestamp_ms"],
                 "timestamp_offset_ms":snapshot["timestamp_ms"]-target}
            for name in NAMES:
                row[name]=snapshot.get(name)
            rows.append(row)
        delta={"event_id":event_id,"symbol":symbol,"direction":direction,
               "daily_move_pct":event.get("daily_return_pct")}
        for name in NAMES:
            before,after=rows[0][name],rows[1][name]
            absolute=(after-before) if before is not None and after is not None else None
            relative=pct_change(before,after)
            delta[name+"_absolute_change_vs_10h"]=absolute
            delta[name+"_percent_change_vs_10h"]=relative
            rows[1][name+"_absolute_change_vs_10h"]=absolute
            rows[1][name+"_percent_change_vs_10h"]=relative
        path=event_csv_path(event); path.parent.mkdir(parents=True,exist_ok=True)
        fields=list(rows[0])+[k for k in rows[1] if k not in rows[0]]
        temp=path.with_suffix(".csv.tmp")
        with temp.open("w",newline="",encoding="utf-8") as handle:
            writer=csv.DictWriter(handle,fieldnames=fields); writer.writeheader(); writer.writerows(rows)
        temp.replace(path)
        event_deltas[direction].append(delta); counts[direction]+=1
        coverage[event_id]={"status":"complete","source":"new_collection","symbol":symbol,"snapshots":2,
          "baseline_actual_timestamp_ms":baseline["timestamp_ms"],
          "three_pct_actual_timestamp_ms":at_three["timestamp_ms"],
          "timestamp_offsets_ms":[rows[0]["timestamp_offset_ms"],rows[1]["timestamp_offset_ms"]],
          "fetch_pages":states,
          "indicator_names":list(NAMES),
          "open_interest_delta":"historical_hourly_percent_change" if rows[0]["open_interest_delta"] is not None and rows[1]["open_interest_delta"] is not None else "missing_from_kraken_analytics_endpoint"}
        write_progress("writing_event_checkpoints")
        completed_now=counts["up"]+counts["down"]
        pct=round((completed_now*2)/(len(events)*2)*100,2) if events else 100
        print(f"RECORD_PROGRESS records={completed_now*2}/{len(events)*2} ({pct}%) events={completed_now}/{len(events)} pump_events={counts['up']} dump_events={counts['down']} skipped={sum(1 for x in coverage.values() if x.get('status')=='skipped_after_5_attempts')}",flush=True)
        return True

    write_progress("downloading_and_recording_per_event")
    if pending:
        # Retry each failed event independently up to five times.
        # Successful event checkpoints are retained while other events retry.
        with ThreadPoolExecutor(max_workers=6) as pool:
            future_events={pool.submit(fetch,e["symbol"],targets[str(e["event_id"])][2]):e
                           for e in pending}
            done=0
            for future in as_completed(future_events):
                event=future_events[future]
                symbol=event["symbol"]
                event_id=str(event["event_id"])
                windows=targets[event_id][2]
                done+=1
                symbols_fetched=min(symbols_total, symbols_fetched+1)
                succeeded=False
                last_error=None
                for attempt in range(1,6):
                    try:
                        if attempt==1:
                            fetched_symbol=future.result()
                        else:
                            print(f"EVENT_RETRY event={event_id} attempt={attempt}/5",flush=True)
                            fetched_symbol=fetch(symbol,windows)
                        _,candles,trades,orders,oi_rows,states=fetched_symbol
                        fetched_data=(candles,trades,orders,oi_rows,states)
                        events_with_windows_downloaded+=1
                        coverage[event_id]={"status":"windows_downloaded_processing",
                          "symbol":symbol,"direction":event["event_direction"],
                          "snapshots":0,"attempt":attempt}
                        write_progress("processing_single_event")
                        if collect_event(event,fetched_data):
                            succeeded=True
                            coverage[event_id]["attempts_used"]=attempt
                            break
                        last_error="one or both required snapshots unavailable"
                    except Exception as exc:
                        last_error=f"{type(exc).__name__}: {exc}"
                        coverage[event_id]={"status":"retrying_event","symbol":symbol,
                          "direction":event["event_direction"],"snapshots":0,
                          "attempt":attempt,"last_error":last_error}
                        write_progress("event_retry")
                        print(f"EVENT_ERROR event={event_id} attempt={attempt}/5 reason={last_error}",flush=True)
                    if attempt<5:
                        time.sleep(min(2*attempt,8))
                if not succeeded:
                    coverage[event_id]={"status":"skipped_after_5_attempts",
                      "symbol":symbol,"direction":event["event_direction"],"snapshots":0,
                      "attempts":5,"reason":last_error or "snapshot extraction incomplete after five attempts"}
                    write_progress("event_skipped_after_5_attempts")
                    print(f"EVENT_SKIPPED event={event_id} attempts=5 reason={coverage[event_id]['reason']}",flush=True)
                fetch_pct=round(done/len(pending)*100,1) if pending else 100
                completed_events=counts["up"]+counts["down"]
                skipped=sum(1 for x in coverage.values() if x.get("status")=="skipped_after_5_attempts")
                print(f"EVENT_PROGRESS processed={done}/{len(pending)} ({fetch_pct}%) records={completed_events*2}/{len(events)*2} completed_events={completed_events}/{len(events)} pump={counts['up']} dump={counts['down']} skipped={skipped}",flush=True)

    pump_summary=summarize_direction(event_deltas["up"],"up")
    dump_summary=summarize_direction(event_deltas["down"],"down")
    for direction,rows in (("pump",pump_summary),("dump",dump_summary)):
        path=OUT/(direction+"_indicator_analysis.csv")
        with path.open("w",newline="",encoding="utf-8") as handle:
            writer=csv.DictWriter(handle,fieldnames=list(rows[0]) if rows else
              ["direction","indicator","events_total","events_with_absolute_delta"])
            writer.writeheader(); writer.writerows(rows)
    summary={"status":"complete" if counts["up"]+counts["down"]==len(events) else "partial",
      "qualifying_events_total":len(events),
      "pump_events_over_15pct":sum(e["event_direction"]=="up" for e in events),
      "dump_events_over_15pct":sum(e["event_direction"]=="down" for e in events),
      "events_with_valid_two_snapshot_windows":len(eligible),
      "events_incomplete_at_discovery":len(events)-len(eligible),
      "pump_events_with_two_snapshots":counts["up"],
      "dump_events_with_two_snapshots":counts["down"],
      "events_reused_from_checkpoint":len(eligible)-len(pending),
      "snapshots_per_event":2,
      "records_total":len(events)*2,
      "records_completed":(counts["up"]+counts["down"])*2,
      "events_skipped_after_5_attempts":sum(1 for item in coverage.values() if item.get("status")=="skipped_after_5_attempts"),
      "snapshot_definitions":["exactly 10 hours before main-move start","first 3% directional move from main-move anchor"],
      "indicator_count":10,"indicator_names":list(NAMES),
      "raw_trades_or_orders_persisted":False,
      "pump_analysis_rows":len(pump_summary),"dump_analysis_rows":len(dump_summary),
      "open_interest_available_events":sum(1 for item in coverage.values() if item.get("status")=="complete" and item.get("open_interest_delta")=="historical_hourly_percent_change"),"coverage":coverage}
    (OUT/"coverage.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    print(json.dumps({k:v for k,v in summary.items() if k!="coverage"},indent=2),flush=True)
    if summary["status"]!="complete":
        print("PARTIAL COVERAGE: incomplete events are retained in coverage.json for retry.",flush=True)


if __name__=="__main__": main()
