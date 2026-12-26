#!/usr/bin/env python3
"""Compact event-centred 10-indicator timeline. Raw Kraken records stay in memory only."""
from __future__ import annotations
import csv, json, math, os, statistics, time, sys, subprocess, hashlib
from datetime import datetime, timezone
from collections import defaultdict
from pathlib import Path
ROOT=Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0,str(ROOT))
from concurrent.futures import ThreadPoolExecutor, as_completed, wait, FIRST_COMPLETED
import httpx
from research import kraken_weekly_walkforward as core

SOURCE=Path(os.getenv("SOURCE_OUTPUT","research_output"))
OUT=Path(os.getenv("INDICATOR_OUTPUT","event_indicator_output"))
BAR=300_000
PRE=10*60*60*1000
STUDY_VERSION=4
PERCENT_CHANGE_NAMES=frozenset(("large_trade_volume","buy_sell_volume_ratio","rvol","vpin","atr_expansion"))

def indicator_percent_change(name,before,after):
    if name not in PERCENT_CHANGE_NAMES or before is None or after is None or before<=1e-12:
        return None
    return (after/before-1.0)*100.0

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
    # Each source and each indicator is isolated. A failure in one calculation
    # is recorded against that indicator and does not discard the event or peers.
    try:
        bybar=core.aggregate_executions(trades)
    except Exception:
        bybar={}
    try:
        obars=core.aggregate_order_events(orders)
    except Exception:
        obars={}
    trade_by_bar=defaultdict(list)
    for trade in trades:
        try:
            trade_by_bar[int(trade[0])//BAR*BAR].append(trade)
        except (TypeError,ValueError,IndexError):
            continue

    def calculate(name, fn, errors):
        try:
            return fn()
        except Exception as exc:
            errors[name]=f"{type(exc).__name__}: {exc}"
            return None

    rows=[]
    for i,candle in enumerate(candles):
        if i<120:
            continue
        recent=candles[i-11:i+1]
        keys=[x["time"] for x in recent]
        rec=[t for key in keys for t in trade_by_bar.get(key,[])]
        prior_keys=[x["time"] for x in candles[i-119:i-11]]
        prior=[t for key in prior_keys for t in trade_by_bar.get(key,[])]
        errors={}
        def large_trade_volume():
            notionals=[float(t[2])*float(t[3]) for t in prior]
            if len(notionals)<20 or not rec:
                return None
            threshold=statistics.quantiles(notionals,n=20)[18]
            return sum(float(t[2])*float(t[3]) for t in rec
                       if float(t[2])*float(t[3])>=threshold)
        def cvd():
            if not rec:
                return None
            buy=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="buy")
            sell=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="sell")
            return direction*(buy-sell)
        def order_metrics():
            gross=signed=cancel_buy=cancel_sell=0.0
            count=0
            for key in keys:
                order=obars.get(key,{})
                pb=order.get("placed_buy",0.0); ps=order.get("placed_sell",0.0)
                xb=order.get("cancel_buy",0.0); xs=order.get("cancel_sell",0.0)
                gross+=pb+ps+xb+xs
                signed+=pb-ps-xb+xs
                cancel_buy+=xb; cancel_sell+=xs
                count+=order.get("place_count",0)+order.get("cancel_count",0)
            return gross,signed,cancel_buy,cancel_sell,count
        def order_book_imbalance():
            gross,signed,_,_,count=order_metrics()
            return direction*signed/gross if count and gross>0 else None
        def liquidity_pulling():
            _,_,cancel_buy,cancel_sell,count=order_metrics()
            return direction*(cancel_sell-cancel_buy)/(cancel_sell+cancel_buy) if count and cancel_sell+cancel_buy>0 else None
        def buy_sell_volume_ratio():
            if not rec:
                return None
            buy=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="buy")
            sell=sum(float(t[2])*float(t[3]) for t in rec if t[1]=="sell")
            aligned=buy if direction>0 else sell
            opposed=sell if direction>0 else buy
            return aligned/opposed if opposed>0 else None
        def trade_count_delta():
            if not rec:
                return None
            current=len(rec)
            prior_windows=[candles[j-11:j+1] for j in range(i-12,i-120,-12)]
            prior_counts=[sum(bybar.get(x["time"],{}).get("count",0) for x in window)
                          for window in prior_windows if len(window)==12]
            baseline=safe_mean(prior_counts)
            return current-baseline if baseline is not None else None
        def rvol():
            prior_windows=[candles[j-11:j+1] for j in range(i-12,i-120,-12)]
            volumes=[sum(x["volume"] for x in window) for window in prior_windows if len(window)==12]
            baseline=statistics.median(volumes) if volumes else None
            current=sum(x["volume"] for x in recent)
            return current/baseline if baseline and baseline>0 else None
        def vpin():
            if len(rec)<20:
                return None
            qty=sum(float(t[2]) for t in rec)
            if qty<=0:
                return None
            bucket=qty/50; used=buy=sell=0.0; vals=[]
            for trade in rec:
                remaining=float(trade[2])
                while remaining>1e-12:
                    take=min(remaining,bucket-used)
                    if trade[1]=="buy": buy+=take
                    else: sell+=take
                    used+=take; remaining-=take
                    if used>=bucket-1e-10:
                        vals.append(abs(buy-sell)/bucket)
                        used=buy=sell=0.0
            return safe_mean(vals) if len(vals)>=20 else None
        def atr_expansion():
            true_ranges=[]
            for j in range(i-13,i+1):
                previous=candles[j-1]["close"]; bar=candles[j]
                true_ranges.append(max(bar["high"]-bar["low"],
                    abs(bar["high"]-previous),abs(bar["low"]-previous)))
            current_atr=safe_mean(true_ranges)
            baselines=[]
            for j in range(max(14,i-119),i-13,6):
                window=[]
                for k in range(j-13,j+1):
                    previous=candles[k-1]["close"]; bar=candles[k]
                    window.append(max(bar["high"]-bar["low"],
                        abs(bar["high"]-previous),abs(bar["low"]-previous)))
                value=safe_mean(window)
                if value is not None:
                    baselines.append(value)
            baseline=statistics.median(baselines) if baselines else None
            return current_atr/baseline if current_atr is not None and baseline and baseline>0 else None

        values={
            "large_trade_volume":calculate("large_trade_volume",large_trade_volume,errors),
            "cvd":calculate("cvd",cvd,errors),
            "order_book_imbalance":calculate("order_book_imbalance",order_book_imbalance,errors),
            "liquidity_pulling":calculate("liquidity_pulling",liquidity_pulling,errors),
            "buy_sell_volume_ratio":calculate("buy_sell_volume_ratio",buy_sell_volume_ratio,errors),
            "trade_count_delta":calculate("trade_count_delta",trade_count_delta,errors),
            "rvol":calculate("rvol",rvol,errors),
            "open_interest_delta":None,
            "vpin":calculate("vpin",vpin,errors),
            "atr_expansion":calculate("atr_expansion",atr_expansion,errors),
        }
        rows.append({"timestamp_ms":candle["time"]+BAR,**values,
                     "indicator_errors":json.dumps(errors,ensure_ascii=False,sort_keys=True)})
    return rows

def apply_feed_quality(snapshot, feed_state):
    """Exclude metrics whose source window was truncated or unavailable."""
    errors=json.loads(snapshot.get("indicator_errors","{}") or "{}")
    trade_metrics=("large_trade_volume","cvd","buy_sell_volume_ratio","trade_count_delta","vpin")
    order_metrics=("order_book_imbalance","liquidity_pulling")
    if feed_state.get("trade_truncated"):
        reason="Kraken trades feed truncated at its page limit; partial values excluded"
        for name in trade_metrics:
            snapshot[name]=None
            errors[name]=reason
    elif feed_state.get("trade_status") not in ("ok",):
        reason=f"Kraken trades feed unavailable: {feed_state.get('trade_status','unknown')}"
        for name in trade_metrics:
            snapshot[name]=None
            errors[name]=reason
    if feed_state.get("order_truncated"):
        reason="Kraken order-events feed truncated at its page limit; partial values excluded"
        for name in order_metrics:
            snapshot[name]=None
            errors[name]=reason
    elif feed_state.get("order_status") not in ("ok",):
        reason=f"Kraken order-events feed unavailable: {feed_state.get('order_status','unknown')}"
        for name in order_metrics:
            snapshot[name]=None
            errors[name]=reason
    if feed_state.get("open_interest_status")!="ok":
        snapshot["open_interest_delta"]=None
        errors["open_interest_delta"]=(f"Kraken historical open-interest feed unavailable: "
            f"{feed_state.get('open_interest_status','unknown')}")
    snapshot["indicator_errors"]=json.dumps(errors,ensure_ascii=False,sort_keys=True)
    return snapshot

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
    # Derive comparison statistics in memory; persist only the 20 requested
    # indicator values (10 indicators x 2 snapshots) for each event.
    delta={"event_id":rows[0]["event_id"],"symbol":rows[0]["symbol"],
           "direction":rows[0]["direction"],"daily_move_pct":rows[0].get("daily_move_pct")}
    for name in NAMES:
        try:
            before=float(rows[0][name]) if rows[0].get(name) not in (None,"") else None
            after=float(rows[1][name]) if rows[1].get(name) not in (None,"") else None
        except (TypeError,ValueError):
            before=after=None
        delta[name+"_absolute_change_vs_10h"]=(after-before) if before is not None and after is not None else None
        delta[name+"_percent_change_vs_10h"]=indicator_percent_change(name,before,after)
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
    # Motor 3 can run as ten independently checkpointed shards per direction.
    shard_direction=os.getenv("INDICATOR_DIRECTION")
    shard_index=os.getenv("INDICATOR_SHARD_INDEX")
    shard_count=int(os.getenv("INDICATOR_SHARD_COUNT","10"))
    if shard_direction:
        if shard_direction not in ("up","down") or shard_index is None:
            raise RuntimeError("Invalid motor-3 shard configuration")
        shard_index=int(shard_index)
        if shard_count!=10 or not 0<=shard_index<shard_count:
            raise RuntimeError("Motor 3 requires shard index 0..9 and shard count 10")
        events=[e for e in events if e.get("event_direction")==shard_direction
                and int(hashlib.sha256(str(e.get("event_id") or
                    f'{e.get("tehran_date")}|{e.get("symbol")}|{e.get("event_direction")}|{e.get("event_time_ms")}').encode()).hexdigest(),16)%shard_count==shard_index]
    if not events:
        if shard_direction:
            OUT.mkdir(parents=True,exist_ok=True)
            empty={"status":"complete","phase":"empty_shard","qualifying_events_total":0,
              "events_with_valid_two_snapshot_windows":0,"events_with_two_snapshots_completed":0,
              "records_completed":0,"records_total":0,"records_remaining":0,
              "persisted_event_files":0,"pump_events_over_15pct":0,"dump_events_over_15pct":0,
              "pump_events_with_two_snapshots":0,"dump_events_with_two_snapshots":0,
              "snapshots_per_event":2,"indicator_count":10,"indicator_names":list(NAMES),
              "motor3_shard":{"direction":shard_direction,"index":int(shard_index),"count":shard_count},
              "coverage":{}}
            (OUT/"coverage.json").write_text(json.dumps(empty,indent=2),encoding="utf-8")
            print(json.dumps(empty,indent=2),flush=True)
            return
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
    current_event_id=None
    current_event_symbol=None
    active_events=[]

    def persisted_record_count():
        # Count only valid two-row checkpoints belonging to this exact discovery cohort.
        files=sum(1 for event in events if load_completed_event(event) is not None)
        return files*2,files

    def write_progress(phase="collecting_indicator_windows"):
        completed=counts["up"]+counts["down"]
        persisted_records,persisted_files=persisted_record_count()
        progress={
          "status":"running","phase":phase,"qualifying_events_total":len(events),
          "events_with_valid_two_snapshot_windows":len(eligible),
          "events_with_two_snapshots_completed":completed,
          "records_completed":persisted_records,
          "records_total":len(events)*2,
          "records_remaining":max(0,len(events)*2-persisted_records),
          "persisted_event_files":persisted_files,
          "last_updated_utc":datetime.now(timezone.utc).isoformat(),
          "current_event_id":current_event_id,
          "current_event_symbol":current_event_symbol,
          "active_events":active_events,
          "events_remaining":len(events)-completed,
          "events_with_windows_downloaded":events_with_windows_downloaded,
          "symbols_total":symbols_total,"symbols_fetched":symbols_fetched,
          "progress_percent":round(persisted_records/(len(events)*2)*100,2) if events else 100,
          "pump_events_over_15pct":sum(e["event_direction"]=="up" for e in events),
          "dump_events_over_15pct":sum(e["event_direction"]=="down" for e in events),
          "pump_events_with_two_snapshots":counts["up"],
          "dump_events_with_two_snapshots":counts["down"],
          "snapshots_per_event":2,"indicator_count":10,
          "indicator_names":list(NAMES),
          "motor3_shard":{"direction":shard_direction,"index":int(shard_index) if shard_index is not None else None,
                          "count":shard_count if shard_direction else None},
          "coverage":coverage}
        (OUT/"coverage.json").write_text(json.dumps(progress,indent=2),encoding="utf-8")

    write_progress()

    def publish_live_checkpoint(reason):
        # In shard mode the parent publishes the merged bundle once, after all shards finish.
        if shard_direction:
            return True
        # Publish compact event CSVs and current coverage manifest to main.
        try:
            subprocess.run(["git","config","user.name","github-actions[bot]"],check=True,
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
            subprocess.run(["git","config","user.email","41898282+github-actions[bot]@users.noreply.github.com"],
                           check=True,stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
            candidates=[OUT/"pump",OUT/"dump",OUT/"coverage.json",
                        OUT/"pump_indicator_analysis.csv",OUT/"dump_indicator_analysis.csv"]
            paths=[str(path) for path in candidates if path.exists()]
            subprocess.run(["git","add","-f","--",*paths],check=True,
                           stdout=subprocess.DEVNULL,stderr=subprocess.PIPE,text=True)
            changed=subprocess.run(["git","diff","--cached","--quiet"])
            if changed.returncode==0:
                print(f"LIVE_PUBLISH unchanged reason={reason}",flush=True)
                return True
            if changed.returncode!=1:
                raise RuntimeError("git diff --cached failed")
            subprocess.run(["git","commit","-m",f"Live research checkpoint: {reason}"],
                           check=True,capture_output=True,text=True)
            # Rebase only after committing the updated coverage file; otherwise
            # every heartbeat would fail because coverage.json is modified.
            subprocess.run(["git","fetch","origin","main"],check=True,capture_output=True,text=True)
            subprocess.run(["git","rebase","origin/main"],check=True,capture_output=True,text=True)
            subprocess.run(["git","push","origin","HEAD:main"],check=True,
                           capture_output=True,text=True)
            print(f"LIVE_PUBLISH success reason={reason} files=event_csv+coverage",flush=True)
            return True
        except Exception as exc:
            print(f"LIVE_PUBLISH_ERROR reason={reason} error={type(exc).__name__}: {exc}",flush=True)
            return False

    # Publish a discoverable baseline immediately, before the first long market-data request.
    publish_live_checkpoint("initial-live-progress")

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
            candle_states=[]
            for left,right in merged_candle_windows:
                try:
                    candles.update({x["time"]:x for x in core.fetch_candles(client,symbol,left,right)})
                    candle_states.append({"window_start_ms":left*1000,"window_end_ms":right*1000,"status":"ok"})
                except Exception as exc:
                    candle_states.append({"window_start_ms":left*1000,"window_end_ms":right*1000,
                                          "status":f"{type(exc).__name__}: {exc}"})
            def fetch_trade_feed(left,right):
                started=time.monotonic()
                result,meta=core.fetch_executions(client,symbol,left,right)
                return "trades",left,right,result,meta,round(time.monotonic()-started,2)

            def fetch_order_feed(left,right):
                started=time.monotonic()
                result,meta=core.fetch_order_events(client,symbol,left,right)
                return "orders",left,right,result,meta,round(time.monotonic()-started,2)

            # Fetch the two independent 10h snapshot windows concurrently.
            # Each window still fetches executions and order events concurrently;
            # this halves per-event wall time without adding samples or changing metrics.
            def fetch_one_window(left,right):
                state={"window_start_ms":left,"window_end_ms":right,
                       "candle_status":"ok" if candles else "unavailable",
                       "candle_fetch_details":candle_states,
                       "trade_pages":0,"order_pages":0,
                       "trade_truncated":False,"order_truncated":False,
                       "trade_status":"not_requested","order_status":"not_requested",
                       "trade_seconds":None,"order_seconds":None,
                       "open_interest_status":"unavailable"}
                window_trades=[]; window_orders=[]; window_oi=[]
                with ThreadPoolExecutor(max_workers=2) as feed_pool:
                    futures=[feed_pool.submit(fetch_trade_feed,left,right),
                             feed_pool.submit(fetch_order_feed,left,right)]
                    for future in as_completed(futures):
                        try:
                            kind,feed_left,feed_right,result,meta,elapsed=future.result()
                            if kind=="trades":
                                window_trades.extend(result)
                                state.update({"trade_pages":meta["pages"],
                                  "trade_truncated":meta["truncated"],
                                  "trade_status":"ok" if result else "empty_response",
                                  "trade_seconds":elapsed})
                            else:
                                window_orders.extend(result)
                                state.update({"order_pages":meta["pages"],
                                  "order_truncated":meta["truncated"],
                                  "order_status":"ok" if result else "empty_response",
                                  "order_seconds":elapsed})
                            print(f"FEED_PROGRESS symbol={symbol} window_start_ms={feed_left} "
                                  f"feed={kind} pages={meta['pages']} records={len(result)} "
                                  f"seconds={elapsed} truncated={meta['truncated']}",flush=True)
                        except Exception as exc:
                            failed_kind="trades" if future is futures[0] else "orders"
                            state[f"{'trade' if failed_kind=='trades' else 'order'}_status"]=(
                                f"{type(exc).__name__}: {exc}")
                            print(f"FEED_ERROR symbol={symbol} window_start_ms={left} "
                                  f"feed={failed_kind} error={type(exc).__name__}: {exc}",flush=True)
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
                    window_oi.extend((stamp+60*60*1000,value) for stamp,value in parsed)
                    state["open_interest_status"]="ok" if parsed else "empty_response"
                except Exception as exc:
                    state["open_interest_status"]=f"{type(exc).__name__}: {exc}"
                return left,window_trades,window_orders,window_oi,state

            window_results={}
            with ThreadPoolExecutor(max_workers=min(2,len(merge_windows(windows)))) as window_pool:
                futures={window_pool.submit(fetch_one_window,left,right):(left,right)
                         for left,right in merge_windows(windows)}
                for future in as_completed(futures):
                    left,right=futures[future]
                    try:
                        result_left,window_trades,window_orders,window_oi,state=future.result()
                        window_results[result_left]=(window_trades,window_orders,window_oi,state)
                    except Exception as exc:
                        window_results[left]=([],[],[],{
                          "window_start_ms":left,"window_end_ms":right,
                          "trade_status":f"{type(exc).__name__}: {exc}",
                          "order_status":f"{type(exc).__name__}: {exc}",
                          "open_interest_status":"unavailable"})
            for left,right in merge_windows(windows):
                window_trades,window_orders,window_oi,state=window_results.get(left,([],[],[],{}))
                trades.extend(window_trades); orders.extend(window_orders); oi_rows.extend(window_oi)
                states.append(state)
        # Empty candle history is a missing source for candle-derived indicators,
        # not a reason to discard the coin or the other independently fetched feeds.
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
            trade_rows=[]
            for trade in trades_all:
                try:
                    if left<=int(trade[0])<right:
                        trade_rows.append(trade)
                except (TypeError,ValueError,IndexError):
                    continue
            order_rows=[]
            for order in orders_all:
                try:
                    if left<=int(order[0])<right:
                        order_rows.append(order)
                except (TypeError,ValueError,IndexError):
                    continue
            values=features(candle_rows,trade_rows,order_rows,sign)
            eligible_values=[x for x in values if x["timestamp_ms"]<=target]
            snapshot=eligible_values[-1] if eligible_values else None
            if snapshot is None:
                # Preserve the event's two measurement rows even when this
                # window has no completed OHLCV candle. Nulls belong to the
                # unavailable indicators, not to the whole coin record.
                missing_reason="no completed 5m OHLCV candle available in this snapshot window"
                snapshot={"timestamp_ms":(int(target)//BAR)*BAR,
                          **{name:None for name in NAMES},
                          "indicator_errors":json.dumps({name:missing_reason for name in NAMES},ensure_ascii=False)}
            if snapshot is not None:
                oi_sorted=sorted((ts,value) for ts,value in oi_all if left-60*60*1000<=ts<=right)
                oi_now=[value for ts,value in oi_sorted if ts<=snapshot["timestamp_ms"]]
                oi_prev=[value for ts,value in oi_sorted if ts<=snapshot["timestamp_ms"]-60*60*1000]
                snapshot["open_interest_delta"]=pct_change(oi_prev[-1],oi_now[-1]) if oi_prev and oi_now else None
                feed_state=next((state for state in states
                    if int(state.get("window_start_ms",-1))==left
                    and int(state.get("window_end_ms",-1))==right),{})
                apply_feed_quality(snapshot,feed_state)
            snapshots.append(snapshot)
        baseline,at_three=snapshots
        event_id=str(event["event_id"])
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
            row["indicator_errors"]=snapshot.get("indicator_errors","{}")
            error_reasons=json.loads(snapshot.get("indicator_errors","{}") or "{}")
            row["indicator_missing_reasons"]=json.dumps(
                {name:error_reasons.get(name,"insufficient source records or baseline for calculation")
                 for name in NAMES if snapshot.get(name) is None},
                ensure_ascii=False,sort_keys=True)
            rows.append(row)
        delta={"event_id":event_id,"symbol":symbol,"direction":direction,
               "daily_move_pct":event.get("daily_return_pct")}
        for name in NAMES:
            before,after=rows[0][name],rows[1][name]
            try:
                before_num=float(before) if before not in (None,"") else None
                after_num=float(after) if after not in (None,"") else None
            except (TypeError,ValueError):
                before_num=after_num=None
            delta[name+"_absolute_change_vs_10h"]=(after_num-before_num) if before_num is not None and after_num is not None else None
            delta[name+"_percent_change_vs_10h"]=pct_change(before_num,after_num)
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
          "indicators_with_missing_values":{name:sum(1 for row in rows if row.get(name) in (None,"")) for name in NAMES},
          "open_interest_delta":"historical_hourly_percent_change" if rows[0]["open_interest_delta"] is not None and rows[1]["open_interest_delta"] is not None else "missing_from_kraken_analytics_endpoint"}
        write_progress("writing_event_checkpoints")
        publish_live_checkpoint(f"event-{event_id}")
        completed_now=counts["up"]+counts["down"]
        pct=round((completed_now*2)/(len(events)*2)*100,2) if events else 100
        print(f"RECORD_PROGRESS records={completed_now*2}/{len(events)*2} ({pct}%) events={completed_now}/{len(events)} pump_events={counts['up']} dump_events={counts['down']} skipped={sum(1 for x in coverage.values() if x.get('status')=='skipped_after_5_attempts')}",flush=True)
        return True

    write_progress("downloading_and_recording_per_event")
    if pending:
        # Retry each failed event independently up to five times.
        # Successful event checkpoints are retained while other events retry.
        def completed_with_heartbeat(futures):
            nonlocal active_events, current_event_id, current_event_symbol
            remaining=set(futures)
            while remaining:
                finished,remaining=wait(remaining,timeout=30,return_when=FIRST_COMPLETED)
                if not finished:
                    active_events=[{"event_id":str(futures[item]["event_id"]),
                                    "symbol":futures[item]["symbol"],
                                    "direction":futures[item]["event_direction"]}
                                   for item in remaining if item.running()]
                    current_event_id=active_events[0]["event_id"] if len(active_events)==1 else None
                    current_event_symbol=active_events[0]["symbol"] if len(active_events)==1 else None
                    write_progress("fetching_market_data")
                    published=publish_live_checkpoint("collection-heartbeat")
                    print(f"COLLECTION_HEARTBEAT active={len(active_events)} live_publish={published}",flush=True)
                    continue
                for item in finished:
                    yield item

        with ThreadPoolExecutor(max_workers=3) as pool:
            future_events={pool.submit(fetch,e["symbol"],targets[str(e["event_id"])][2]):e
                           for e in pending}
            done=0
            for future in completed_with_heartbeat(future_events):
                event=future_events[future]
                symbol=event["symbol"]
                event_id=str(event["event_id"])
                current_event_id=event_id
                current_event_symbol=symbol
                coverage[event_id]={"status":"fetch_completed_processing",
                  "symbol":symbol,"direction":event["event_direction"],"snapshots":0,
                  "attempt":0,"attempts_limit":5}
                write_progress("event_fetch_completed_processing")
                publish_live_checkpoint(f"event-start-{event_id}")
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
                        publish_live_checkpoint(f"event-retry-{event_id}-attempt-{attempt}")
                        print(f"EVENT_ERROR event={event_id} attempt={attempt}/5 reason={last_error}",flush=True)
                    if attempt<5:
                        time.sleep(min(2*attempt,8))
                if not succeeded:
                    coverage[event_id]={"status":"skipped_after_5_attempts",
                      "symbol":symbol,"direction":event["event_direction"],"snapshots":0,
                      "attempts":5,"reason":last_error or "snapshot extraction incomplete after five attempts"}
                    write_progress("event_skipped_after_5_attempts")
                    publish_live_checkpoint(f"skipped-{event_id}")
                    print(f"EVENT_SKIPPED event={event_id} attempts=5 reason={coverage[event_id]['reason']}",flush=True)
                current_event_id=None
                current_event_symbol=None
                active_events=[]
                write_progress("event_finished")
                publish_live_checkpoint(f"event-finished-{event_id}")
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
      "motor3_shard":{"direction":shard_direction,"index":int(shard_index) if shard_index is not None else None,
                      "count":shard_count if shard_direction else None},
      "raw_trades_or_orders_persisted":False,
      "pump_analysis_rows":len(pump_summary),"dump_analysis_rows":len(dump_summary),
      "open_interest_available_events":sum(1 for item in coverage.values() if item.get("status")=="complete" and item.get("open_interest_delta")=="historical_hourly_percent_change"),"coverage":coverage}
    (OUT/"coverage.json").write_text(json.dumps(summary,indent=2),encoding="utf-8")
    publish_live_checkpoint("final-summary")
    print(json.dumps({k:v for k,v in summary.items() if k!="coverage"},indent=2),flush=True)
    if summary["status"]!="complete":
        print("PARTIAL COVERAGE: incomplete events are retained in coverage.json for retry.",flush=True)


if __name__=="__main__": main()
