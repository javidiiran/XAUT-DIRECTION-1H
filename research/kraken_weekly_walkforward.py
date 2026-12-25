#!/usr/bin/env python3
"""Thirty-day Kraken Futures daily pump/dump discovery replay.

Full currently tradeable PF/PI universe is labeled from Kraken Futures 5m trade
candles. Public taker executions are reconstructed for selected movers, matched
quiet controls and BTC. Historical L2/OI are explicitly marked unavailable.
"""
from __future__ import annotations
import csv, gzip, hashlib, json, math, os, statistics, time, sqlite3
from concurrent.futures import ThreadPoolExecutor, as_completed
from bisect import bisect_left, bisect_right
from datetime import datetime, timezone
from zoneinfo import ZoneInfo
from pathlib import Path
from urllib.parse import quote
import httpx

REST="https://futures.kraken.com/derivatives/api/v3"
CHARTS="https://futures.kraken.com/api/charts/v1"
HISTORY="https://futures.kraken.com/api/history/v3/market"
OUT=Path(os.getenv("RESEARCH_OUTPUT","research_output"))
TARGET=0.10  # forward continuation label; separate from the daily event cohort threshold
DAILY_EVENT_THRESHOLD=float(os.getenv("DAILY_EVENT_THRESHOLD","0.15"))
BAR_MS=300000
HORIZON_BARS=144
WARMUP_MS=18*3600000
MAX_EXECUTION_PAGES=100
CHECKPOINT_VERSION=3
HEADERS={"User-Agent":"NEXUS-Kraken-Futures-Research/1.0","Accept":"application/json"}

def clamp(x,lo=0.0,hi=1.0): return max(lo,min(hi,float(x)))
def median(xs): return statistics.median(xs) if xs else None

def request_json(client,url,params=None):
    last=None
    for attempt in range(5):
        try:
            r=client.get(url,params=params)
            if r.status_code==429:
                time.sleep(float(r.headers.get("Retry-After",2))*(attempt+1)); continue
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            last=exc; time.sleep(min(8,0.5*(2**attempt)))
    raise RuntimeError(f"request failed {url}: {last}")

def is_crypto_contract(instrument):
    symbol=str(instrument.get("symbol","")).upper()
    return (symbol.startswith(("PF_","PI_")) and instrument.get("tradeable") is True
        and instrument.get("isExpired") is not True and instrument.get("expired") is not True
        and instrument.get("tradfi") is not True)

def get_contracts(client):
    payload=request_json(client,f"{REST}/instruments")
    return sorted({str(x.get("symbol","")).upper() for x in payload.get("instruments",[])
                   if is_crypto_contract(x)})

def fetch_candles(client,symbol,start_s,end_s):
    url=f"{CHARTS}/trade/{quote(symbol,safe='_')}/5m"
    payload=request_json(client,url,{"from":int(start_s),"to":int(end_s),"count":5000})
    rows=[]
    for x in payload.get("candles",[]):
        try:
            ts=int(x["time"]); ts=ts*1000 if ts<10**12 else ts
            row={"time":ts,"open":float(x["open"]),"high":float(x["high"]),
                 "low":float(x["low"]),"close":float(x["close"]),"volume":float(x["volume"])}
            if row["close"]>0 and row["high"]>=row["low"] and row["volume"]>=0: rows.append(row)
        except (KeyError,TypeError,ValueError): pass
    out=sorted({x["time"]:x for x in rows}.values(),key=lambda x:x["time"])
    # The API may cap one response; continue from the last returned candle when flagged.
    cursor=(out[-1]["time"]//1000+1) if out else int(start_s)
    for _ in range(5):
        if not payload.get("more_candles") or cursor>=end_s: break
        nxt=request_json(client,url,{"from":cursor,"to":int(end_s),"count":5000})
        added=[]
        for x in nxt.get("candles",[]):
            try:
                ts=int(x["time"]); ts=ts*1000 if ts<10**12 else ts
                added.append({"time":ts,"open":float(x["open"]),"high":float(x["high"]),
                    "low":float(x["low"]),"close":float(x["close"]),"volume":float(x["volume"])})
            except (KeyError,TypeError,ValueError): pass
        out=sorted({x["time"]:x for x in out+added}.values(),key=lambda x:x["time"])
        if not added: break
        payload=nxt; cursor=out[-1]["time"]//1000+1
    return out


def _checkpoint_file(folder,name):
    safe="".join(ch if ch.isalnum() or ch in "_-." else "_" for ch in name)
    return folder/f"{safe}.json.gz"


def _checkpoint_load(path):
    try:
        with gzip.open(path,"rt",encoding="utf-8") as handle:
            return json.load(handle)
    except (OSError,ValueError,TypeError):
        return None


def _checkpoint_save(path,payload):
    path.parent.mkdir(parents=True,exist_ok=True)
    temporary=path.with_suffix(path.suffix+".tmp")
    with gzip.open(temporary,"wt",encoding="utf-8") as handle:
        json.dump(payload,handle,separators=(",",":"),allow_nan=False)
    temporary.replace(path)


def _pre_event_window(case,fetch_start):
    event_time=int(case["event_time_ms"])
    return {"start_ms":max(int(fetch_start),event_time-12*3600000),
            "end_ms":event_time}


def _windows_signature(windows):
    canonical=sorted((int(x["start_ms"]),int(x["end_ms"])) for x in windows)
    return hashlib.sha256(json.dumps(canonical,separators=(",",":")).encode()).hexdigest()


def _tehran_completed_day_end_ms():
    zone=ZoneInfo("Asia/Tehran")
    now=datetime.now(zone)
    midnight=datetime(now.year,now.month,now.day,tzinfo=zone)
    return int(midnight.timestamp()*1000)


def execution_fields(element):
    try:
        ev=element["event"]["Execution"]["execution"]
        taker=ev.get("takerOrder") or {}
        side=str(taker.get("direction","")).lower()
        qty=float(ev.get("quantity",taker.get("quantity")))
        price=float(ev.get("price",taker.get("limitPrice")))
        ts=int(ev.get("timestamp",element.get("timestamp")))
        if side not in ("buy","sell") or qty<=0 or price<=0:return None
        return ts,side,qty,price
    except (KeyError,TypeError,ValueError): return None

def fetch_executions(client,symbol,start_ms,end_ms):
    url=f"{HISTORY}/{quote(symbol,safe='_')}/executions"
    params={"since":int(start_ms),"before":int(end_ms),"sort":"asc","count":1000}
    out=[]; tokens=set(); pages=0; truncated=False
    while pages<MAX_EXECUTION_PAGES:
        payload=request_json(client,url,params)
        out.extend(x for x in (execution_fields(e) for e in payload.get("elements",[])) if x)
        pages+=1
        token=payload.get("continuationToken") or payload.get("continuation_token")
        if not token or token in tokens: break
        tokens.add(token); params={"sort":"asc","count":1000,"continuation_token":token}
        time.sleep(0.08)
    else: truncated=True
    return out,{"pages":pages,"truncated":truncated,"trades":len(out)}


def order_event_fields(element):
    try:
        event=element["event"]
        name,payload=next(iter(event.items()))
        order=payload.get("order") or payload.get("oldOrder") or {}
        side=str(order.get("direction","")).lower()
        qty=float(order.get("quantity",payload.get("reducedQuantity",0)))
        price=float(order.get("limitPrice",0))
        ts=int(order.get("timestamp",element.get("timestamp")))
        lower=name.lower()
        kind="place" if "placed" in lower else "cancel" if ("cancel" in lower or "delete" in lower or "remove" in lower) else "other"
        if side not in ("buy","sell") or qty<=0 or price<=0:return None
        if kind=="other":return None
        return ts,kind,side,qty,price
    except (KeyError,TypeError,ValueError,StopIteration):return None


def fetch_order_events(client,symbol,start_ms,end_ms):
    url=f"{HISTORY}/{quote(symbol,safe='_')}/orders"
    params={"since":int(start_ms),"before":int(end_ms),"sort":"asc","count":1000}
    out=[]; tokens=set(); pages=0; truncated=False
    while pages<MAX_EXECUTION_PAGES:
        payload=request_json(client,url,params)
        out.extend(x for x in (order_event_fields(e) for e in payload.get("elements",[])) if x)
        pages+=1
        token=payload.get("continuationToken") or payload.get("continuation_token")
        if not token or token in tokens:break
        tokens.add(token);params={"sort":"asc","count":1000,"continuation_token":token}
        time.sleep(0.05)
    else:truncated=True
    return out,{"pages":pages,"truncated":truncated,"events":len(out)}


def aggregate_order_events(events):
    bins={}
    for ts,kind,side,qty,price in events:
        row=bins.setdefault(ts//BAR_MS*BAR_MS,{
            "placed_buy":0.0,"placed_sell":0.0,"cancel_buy":0.0,"cancel_sell":0.0,
            "place_count":0,"cancel_count":0})
        key=("placed_" if kind=="place" else "cancel_")+side
        row[key]+=qty*price
        row["place_count" if kind=="place" else "cancel_count"]+=1
    for row in bins.values():
        placed=row["placed_buy"]+row["placed_sell"]
        cancelled=row["cancel_buy"]+row["cancel_sell"]
        gross=placed+cancelled
        signed=row["placed_buy"]-row["placed_sell"]-row["cancel_buy"]+row["cancel_sell"]
        row["signed_order_pressure"]=signed/gross if gross>0 else None
        row["order_event_notional"]=gross
    return bins


def aggregate_executions(trades):
    bins={}
    for ts,side,qty,price in trades:
        row=bins.setdefault(ts//BAR_MS*BAR_MS,{"buy":0.0,"sell":0.0,"count":0,"notionals":[]})
        notional=qty*price
        row[side]+=notional; row["count"]+=1; row["notionals"].append(notional)
    for row in bins.values():
        total=row["buy"]+row["sell"]
        row["imbalance"]=(row["buy"]-row["sell"])/total if total else None
        row["cvd_delta"]=row["buy"]-row["sell"]
    return bins

def robust_z(value,history):
    if len(history)<20:return None
    center=median(history); mad=median([abs(x-center) for x in history])
    if mad is None or mad<=1e-12:return 0.0 if abs(value-center)<=1e-12 else None
    return (value-center)/(1.4826*mad)

def returns_map(rows):
    out={}
    for a,b in zip(rows,rows[1:]):
        if b["time"]-a["time"]==BAR_MS and a["close"]>0 and b["close"]>0:
            out[b["time"]]=math.log(b["close"]/a["close"])
    return out

def beta_corr(asset_ret,btc_ret,ts):
    keys=sorted(t for t in set(asset_ret).intersection(btc_ret) if t<=ts)
    pairs=[(asset_ret[t],btc_ret[t]) for t in keys[-144:]]
    if len(pairs)<24:return None,None
    ax=[x for x,_ in pairs]; bx=[y for _,y in pairs]
    am,bm=statistics.mean(ax),statistics.mean(bx)
    av=statistics.variance(ax); bv=statistics.variance(bx)
    if av<=1e-16 or bv<=1e-16:return None,None
    cov=sum((x-am)*(y-bm) for x,y in pairs)/(len(pairs)-1)
    return max(-5,min(5,cov/bv)),max(-1,min(1,cov/math.sqrt(av*bv)))


def rolling_beta_corr(asset_ret,btc_ret,window=144):
    """Compute the same trailing aligned-return beta/correlation in one linear pass."""
    from collections import deque
    keys=sorted(set(asset_ret).intersection(btc_ret))
    q=deque()
    sx=sy=sxx=syy=sxy=0.0
    out={}
    for ts in keys:
        x=float(asset_ret[ts]); y=float(btc_ret[ts])
        if len(q)>=window:
            ox,oy=q.popleft()
            sx-=ox; sy-=oy; sxx-=ox*ox; syy-=oy*oy; sxy-=ox*oy
        q.append((x,y))
        sx+=x; sy+=y; sxx+=x*x; syy+=y*y; sxy+=x*y
        n=len(q)
        if n<24:
            out[ts]=(None,None)
            continue
        xx=sxx-sx*sx/n
        yy=syy-sy*sy/n
        xy=sxy-sx*sy/n
        if xx<=1e-16 or yy<=1e-16:
            out[ts]=(None,None)
            continue
        out[ts]=(max(-5.0,min(5.0,xy/yy)),
                 max(-1.0,min(1.0,xy/math.sqrt(xx*yy))))
    return out


def future_label(rows,i,direction,horizon):
    start=rows[i]["close"]
    if start<=0 or i+horizon>=len(rows):return None,False,None
    if any(rows[k]["time"]-rows[k-1]["time"]!=BAR_MS for k in range(i+1,i+horizon+1)):
        return None,False,None
    up=down=None
    for j in range(i+1,i+horizon+1):
        hit_up=rows[j]["high"]/start-1>=TARGET
        hit_down=rows[j]["low"]/start-1<=-TARGET
        if hit_up and up is None:up=j
        if hit_down and down is None:down=j
        if hit_up or hit_down:break
    if up is not None and down is not None and up==down:return None,True,None
    first=up if direction>0 else down
    opposite=down if direction>0 else up
    hit=first is not None and (opposite is None or first<opposite)
    return hit,False,((first-i)*5 if hit else None)

def build_coin_rows(symbol,candles,trade_bins,order_bins,btc_rows,btc_ret,btc_trade_bins,start_ms,end_ms):
    if len(candles)<180:return []
    asset_ret=returns_map(candles); beta_corr_by_time=rolling_beta_corr(asset_ret,btc_ret)
    btc_by_time={x["time"]:x for x in btc_rows}; out=[]
    btc_volume_by_time={}
    for bi in range(12,len(btc_rows)):
        current=btc_rows[bi]; baseline=median([x["volume"] for x in btc_rows[bi-12:bi]])
        btc_volume_by_time[current["time"]]=(current["volume"]/baseline if baseline and baseline>0 else None)
    for i,bar in enumerate(candles):
        ts=bar["time"]
        if ts<start_ms or ts>end_ms-HORIZON_BARS*BAR_MS or i<145:continue
        prior_vol=[x["volume"] for x in candles[i-84:i]]
        vol_1h=[x["volume"] for x in candles[i-12:i]]
        if len(vol_1h)<10 or len(prior_vol)<60:continue
        med1,med7=median(vol_1h),median(prior_vol)
        rel1=bar["volume"]/med1 if med1 and med1>0 else None
        rel7=bar["volume"]/med7 if med7 and med7>0 else None
        vz=robust_z(bar["volume"],prior_vol)
        p3=[x["volume"] for x in candles[i-3:i]]
        accel=bar["volume"]/statistics.mean(p3) if p3 and statistics.mean(p3)>0 else None
        tr=trade_bins.get(ts,{})
        imbalance=tr.get("imbalance"); count=tr.get("count")
        order_pressure=order_bins.get(ts,{}).get("signed_order_pressure")
        prior_counts=[trade_bins.get(candles[k]["time"],{}).get("count",0) for k in range(i-12,i)]
        cm=median(prior_counts)
        rel_count=count/cm if count is not None and cm and cm>0 else None
        cz=robust_z(float(count),[float(x) for x in prior_counts]) if count is not None else None
        ratios=[x for x in (rel1,rel7,rel_count,accel) if x is not None and x>0]
        strongest_ratio=max(ratios) if ratios else None
        strongest_z=max([x for x in (vz,cz) if x is not None],default=None)
        components=[]
        if ratios:components.append(math.tanh(max(0.0,math.log2(max(1.0,median(ratios)))/3.0)))
        zs=[x for x in (vz,cz) if x is not None]
        if zs:components.append(math.tanh(max(0.0,max(zs))/10.0))
        current_sizes=tr.get("notionals",[])
        prior_sizes=[size for k in range(i-12,i)
                     for size in trade_bins.get(candles[k]["time"],{}).get("notionals",[])]
        rush_score=None
        if len(prior_sizes)>=20 and current_sizes:
            threshold=sorted(prior_sizes)[min(len(prior_sizes)-1,int(0.95*(len(prior_sizes)-1)))]
            rush=[size for size in current_sizes if size>threshold]
            current_total=sum(current_sizes)
            if current_total>0:
                rush_score=max(clamp(len(rush)/max(1,len(current_sizes))/0.30),
                               clamp(sum(rush)/current_total/0.50))
                components.append(rush_score)
        activity=median(components)
        btc_rel_volume=btc_volume_by_time.get(ts)
        if activity is not None and btc_rel_volume is not None and btc_rel_volume>1 and rel1 is not None:
            relative=clamp(math.log2(max(1.0,rel1/btc_rel_volume))/math.log2(3.0))
            activity=0.80*activity+0.20*relative
        past3=bar["close"]/candles[i-36]["close"]-1
        btc_now=btc_by_time.get(ts); btc1=btc_by_time.get(ts-12*BAR_MS); btc4=btc_by_time.get(ts-48*BAR_MS)
        br1=btc_now["close"]/btc1["close"]-1 if btc_now and btc1 and btc1["close"] else None
        br4=btc_now["close"]/btc4["close"]-1 if btc_now and btc4 and btc4["close"] else None
        ar1=bar["close"]/candles[i-12]["close"]-1
        beta,corr=beta_corr_by_time.get(ts,(None,None))
        residual=ar1-beta*br1 if beta is not None and br1 is not None else None
        btc_trade=btc_trade_bins.get(ts,{})
        btc_imbalance=btc_trade.get("imbalance")
        for direction,label in ((1,"up"),(-1,"down")):
            directional_initial_move=direction*past3
            # Allow an early directional move up to +5%; tolerate up to 2% counter-move.
            # The forward target remains +10% from this decision price over the next 12h.
            # Require positive directional movement in both the 1h and 3h
            # as-of paths: counter-moves are not treated as an already-started move.
            move_started=(directional_initial_move > 0 and direction*ar1 > 0)
            early_move_eligible=(move_started and directional_initial_move <= 0.05)
            if directional_initial_move < 0:
                initial_move_stage="counter_move"
            elif directional_initial_move <= 0.02:
                initial_move_stage="0_2pct"
            elif directional_initial_move <= 0.05:
                initial_move_stage="2_5pct"
            else:
                initial_move_stage="over_5pct"
            flow=clamp((imbalance*direction+0.10)/0.70) if imbalance is not None else None
            if activity is None:continue
            expected=beta*br1 if beta is not None and br1 is not None else None
            btc_score=None
            if expected is not None and corr is not None:
                raw=clamp(0.5+direction*expected*(1.25 if expected<0 else 1.0)/0.03)
                price_transmission=0.5+(raw-0.5)*abs(corr)
                btc_parts=[(price_transmission,0.70)]
                if residual is not None:btc_parts.append((clamp(0.5+direction*residual/0.04),0.15))
                if btc_imbalance is not None:btc_parts.append((clamp(0.5+direction*btc_imbalance/1.5),0.15))
                btc_score=sum(v*w for v,w in btc_parts)/sum(w for _,w in btc_parts)
            extreme=(strongest_ratio is not None and strongest_ratio>=2.5) or (
                strongest_ratio is not None and strongest_ratio>=1.8
                and strongest_z is not None and strongest_z>=3.0)
            eligible=(early_move_eligible and extreme and activity>=0.30
                      and flow is not None and flow>=0.62)
            orders_aligned=(order_pressure is not None and order_pressure*direction>=0.20)
            orders_confirmed=eligible and orders_aligned
            score_no_btc=100*(0.46*activity+0.54*flow) if flow is not None else 100*activity
            score=0.92*score_no_btc+8*btc_score if btc_score is not None else score_no_btc
            labels={}; ambiguous=False
            for hours in (3,6,12):
                y,amb,minutes=future_label(candles,i,direction,hours*12)
                labels[f"hit_{hours}h"]=y
                labels[f"minutes_to_hit_{hours}h"]=minutes
                ambiguous=ambiguous or amb
            if ambiguous:continue
            out.append({"symbol":symbol,"timestamp_ms":ts,"direction":label,
                "activity_score":activity,"relative_volume_1h":rel1,"relative_volume_7h":rel7,
                "relative_trade_count_1h":rel_count,"volume_robust_z":vz,
                "trade_count_robust_z":cz,"activity_acceleration_ratio":accel,
                "trade_count_acceleration_ratio":(count/cm if count is not None and cm and cm>0 else None),
                "taker_buy_notional":tr.get("buy"),"taker_sell_notional":tr.get("sell"),
                "cvd_delta":tr.get("cvd_delta"),
                "rush_trade_concentration_score":rush_score,
                "strongest_relative_activity":strongest_ratio,
                "strongest_activity_robust_z":strongest_z,"extreme_participation":extreme,
                "taker_imbalance":imbalance,"directional_flow_score":flow,
                "signed_order_pressure":order_pressure,
                "directional_order_pressure":(order_pressure*direction if order_pressure is not None else None),
                "directional_taker_imbalance":(imbalance*direction if imbalance is not None else None),
                "order_event_notional":order_bins.get(ts,{}).get("order_event_notional"),
                "order_placement_count":order_bins.get(ts,{}).get("place_count"),
                "order_cancellation_count":order_bins.get(ts,{}).get("cancel_count"),
                "orders_aligned":orders_aligned,
                "btc_return_1h":br1,"btc_return_4h":br4,"btc_beta_12h":beta,
                "btc_correlation_12h":corr,"relative_strength_residual_1h":residual,
                "btc_relative_volume_1h":btc_rel_volume,"btc_taker_imbalance":btc_imbalance,
                "btc_context_score":btc_score,"past_return_3h":past3,
                "directional_initial_move_3h":directional_initial_move,
                "initial_move_stage":initial_move_stage,
                "move_started":move_started,
                "early_move_eligible":early_move_eligible,"pre_move":early_move_eligible,
                "candidate_score_no_btc":score_no_btc,"candidate_score":score,
                "activity_only":early_move_eligible and activity>=0.45,
                "activity_plus_flow":eligible,"activity_flow_orders":orders_confirmed,
                "daily_candidate":orders_confirmed,**labels})
    return out

def build_universe_volume_rows(data,btc_symbol,start_ms,end_ms):
    """Full-universe OHLCV baseline for genuine chronological walk-forward splits."""
    rows=[]; btc=data.get(btc_symbol,[]); btc_by={x["time"]:x for x in btc}
    for symbol,candles in data.items():
        if len(candles)<HORIZON_BARS+145:continue
        for i in range(145,len(candles)-HORIZON_BARS,3):
            bar=candles[i]; ts=bar["time"]
            if ts<start_ms or ts>end_ms-HORIZON_BARS*BAR_MS:continue
            base1=median([x["volume"] for x in candles[i-12:i]])
            base7=median([x["volume"] for x in candles[i-84:i]])
            if not base1 or not base7 or base1<=0 or base7<=0:continue
            rel1=bar["volume"]/base1; rel7=bar["volume"]/base7
            z=robust_z(bar["volume"],[x["volume"] for x in candles[i-84:i]])
            ratios=[rel1,rel7]
            strongest=max(ratios)
            activity=0.65*math.tanh(max(0.0,math.log2(max(1.0,median(ratios)))/3.0)) \
                     +0.35*math.tanh(max(0.0,(z or 0.0))/10.0)
            extreme=strongest>=2.5 or (strongest>=1.8 and z is not None and z>=3.0)
            past1=bar["close"]/candles[i-12]["close"]-1
            past3=bar["close"]/candles[i-36]["close"]-1
            if abs(past1)<0.001:continue
            direction=1 if past1>0 else -1
            directional_initial_move=direction*past3
            move_started=(directional_initial_move > 0)
            early_move_eligible=(move_started and directional_initial_move <= 0.05)
            if directional_initial_move < 0:
                initial_move_stage="counter_move"
            elif directional_initial_move <= 0.02:
                initial_move_stage="0_2pct"
            elif directional_initial_move <= 0.05:
                initial_move_stage="2_5pct"
            else:
                initial_move_stage="over_5pct"
            btc_now=btc_by.get(ts); btc_old=btc_by.get(ts-12*BAR_MS)
            btc1=btc_now["close"]/btc_old["close"]-1 if btc_now and btc_old and btc_old["close"] else None
            signal=early_move_eligible and extreme and activity>=0.30
            labels={}; ambiguous=False
            for hours in (3,6,12):
                y,amb,minutes=future_label(candles,i,direction,hours*12)
                labels[f"hit_{hours}h"]=y
                labels[f"minutes_to_hit_{hours}h"]=minutes
                ambiguous=ambiguous or amb
            if ambiguous:continue
            rows.append({"symbol":symbol,"timestamp_ms":ts,
                "direction":"up" if direction>0 else "down",
                "activity_score":activity,"strongest_relative_activity":strongest,
                "activity_robust_z":z,"extreme_participation":extreme,
                "past_return_1h":past1,"past_return_3h":past3,
                "directional_initial_move_3h":directional_initial_move,
                "initial_move_stage":initial_move_stage,
                "move_started":move_started,
                "early_move_eligible":early_move_eligible,"pre_move":early_move_eligible,
                "btc_return_1h":btc1,"candidate_score":100*activity,
                "candidate_score_no_btc":100*activity,
                "activity_only":signal,"activity_plus_flow":False,
                "daily_candidate":signal,**labels})
    return rows


def classify_market_regime(day_returns, btc_day_return):
    """Regime from BTC daily move plus cross-sectional futures breadth."""
    valid=[x for x in day_returns if x is not None and math.isfinite(x)]
    if not valid or btc_day_return is None:
        return "unknown", {"btc_daily_return":btc_day_return,"breadth_up":None,"breadth_down":None}
    breadth_up=sum(x>0 for x in valid)/len(valid)
    breadth_down=sum(x<0 for x in valid)/len(valid)
    if btc_day_return<=-0.03 and breadth_down>=0.65:
        regime="bear"
    elif btc_day_return>=0.03 and breadth_up>=0.65:
        regime="bull"
    else:
        regime="neutral"
    return regime, {"btc_daily_return":btc_day_return,
        "breadth_up":breadth_up,"breadth_down":breadth_down}

def select_case_control(data,btc_symbol,start_ms,daily_threshold=DAILY_EVENT_THRESHOLD):
    """Return every daily intraday +/-threshold event plus matched quiet controls.

    Pump/dump cohort membership is based on the Tehran-day high/low excursion
    from that day's open, not only the closing return. A symbol can qualify in
    both directions on the same day. No top-N cap is applied to research cases.
    """
    zone=ZoneInfo("Asia/Tehran")
    daily_by_symbol={}
    for symbol,rows in data.items():
        if len(rows)<HORIZON_BARS+145:continue
        grouped={}
        for i,bar in enumerate(rows):
            if bar["time"]<start_ms:continue
            day=datetime.fromtimestamp(bar["time"]/1000,zone).date().isoformat()
            grouped.setdefault(day,[]).append(i)
        for day,indices in grouped.items():
            day_rows=[rows[k] for k in indices]
            if len(day_rows)<275 or day_rows[-1]["time"]-day_rows[0]["time"]<23*3600000:continue
            day_open=day_rows[0]["open"]
            if day_open<=0:continue
            daily_ret=day_rows[-1]["close"]/day_open-1
            max_up=max(x["high"]/day_open-1 for x in day_rows)
            max_down=min(x["low"]/day_open-1 for x in day_rows)
            daily_by_symbol[(day,symbol)]={"indices":indices,"return":daily_ret,
                "max_up":max_up,"max_down":max_down,"day_open":day_open,
                "rows":rows,"day_rows":day_rows,
                "day_start_ms":day_rows[0]["time"],
                "day_end_ms":day_rows[-1]["time"]+BAR_MS}
    days=sorted({day for day,_ in daily_by_symbol})
    selected_by_day={}
    for day in days:
        returns=[v["return"] for (d,sym),v in daily_by_symbol.items()
                 if d==day and sym!=btc_symbol]
        btc=daily_by_symbol.get((day,btc_symbol))
        regime,context=classify_market_regime(returns,btc["return"] if btc else None)
        selected_by_day[day]=(regime,context)
    daily={}
    for (day,symbol),info in daily_by_symbol.items():
        # BTC remains part of the full mover universe; it is excluded only from
        # cross-sectional breadth and quiet-control selection.
        regime,context=selected_by_day[day]
        for direction in ("up","down"):
            if direction=="up" and info["max_up"]<daily_threshold:continue
            if direction=="down" and info["max_down"]>-daily_threshold:continue
            indices=info["indices"];rows=info["rows"];day_open=info["day_open"]
            threshold_i=None
            for i in indices:
                excursion=(rows[i]["high"]/day_open-1) if direction=="up" else (rows[i]["low"]/day_open-1)
                if (direction=="up" and excursion>=daily_threshold) or (direction=="down" and excursion<=-daily_threshold):
                    threshold_i=i;break
            if threshold_i is None:continue
            bar=rows[threshold_i]
            crossing_excursion=(bar["high"]/day_open-1) if direction=="up" else (bar["low"]/day_open-1)
            directional_extreme=info["max_up"] if direction=="up" else info["max_down"]
            prior_notional=[x["volume"]*x["close"] for x in rows[max(0,threshold_i-144):threshold_i]]
            item={"symbol":symbol,"event_time_ms":bar["time"],
                "first_threshold_crossing_ms":bar["time"],"event_direction":direction,
                "tehran_date":day,"day_start_ms":info["day_start_ms"],
                "day_end_ms":info["day_end_ms"],"daily_return_fraction":directional_extreme,
                "daily_return_pct":round(directional_extreme*100,4),
                "daily_close_return_pct":round(info["return"]*100,4),
                "daily_high_excursion_pct":round(info["max_up"]*100,4),
                "daily_low_excursion_pct":round(info["max_down"]*100,4),
                "intraday_threshold_crossing_pct":round(crossing_excursion*100,4),
                "median_event_notional_proxy":median(prior_notional),
                "daily_open":day_open,"daily_close":info["day_rows"][-1]["close"],
                "market_regime":regime,**context}
            daily.setdefault((day,direction),[]).append(item)
    ups=[];downs=[];controls=[];used=set()
    for (day,direction),cohort in sorted(daily.items()):
        cohort.sort(key=lambda x:abs(x["daily_return_fraction"]),reverse=True)
        (ups if direction=="up" else downs).extend(cohort)
        quiet=[]
        for (quiet_day,symbol),info in daily_by_symbol.items():
            if quiet_day!=day or symbol==btc_symbol:continue
            if info["max_up"]>=daily_threshold or info["max_down"]<=-daily_threshold:continue
            rows=info["rows"];indices=info["indices"];event_i=indices[len(indices)//2]
            if event_i+HORIZON_BARS>=len(rows):continue
            up=max(x["high"]/rows[event_i]["close"]-1 for x in rows[event_i+1:event_i+HORIZON_BARS+1])
            down=min(x["low"]/rows[event_i]["close"]-1 for x in rows[event_i+1:event_i+HORIZON_BARS+1])
            if up<TARGET and down>-TARGET:
                notional=median([x["volume"]*x["close"] for x in rows[max(0,event_i-144):event_i]])
                quiet.append({"symbol":symbol,"event_time_ms":rows[event_i]["time"],
                    "max_forward_up_12h":up,"max_forward_down_12h":down,
                    "median_event_notional_proxy":notional,"tehran_date":day})
        for case in cohort:
            target=case["median_event_notional_proxy"] or 0
            pool=[x for x in quiet if (day,x["symbol"]) not in used
                  and x["symbol"].split("_",1)[0]==case["symbol"].split("_",1)[0]]
            if not pool:pool=[x for x in quiet if (day,x["symbol"]) not in used]
            if not pool:continue
            match=min(pool,key=lambda x:abs(math.log(
                max(1e-12,x["median_event_notional_proxy"] or 1e-12)/
                max(1e-12,target or 1e-12))))
            controls.append({**match,"matched_event_time_ms":case["event_time_ms"],
                "matched_case_symbol":case["symbol"],"matched_case_direction":direction,
                "matched_tehran_date":day,"market_regime":case["market_regime"]})
            used.add((day,match["symbol"]))
    return ups,downs,controls


def top_five_daily_cases(cases):
    """Presentation-only top five per Tehran day and direction; never censors research."""
    grouped={}
    for case in cases:
        grouped.setdefault((case["tehran_date"],case["event_direction"]),[]).append(case)
    out=[]
    for key,items in sorted(grouped.items()):
        out.extend(sorted(items,key=lambda x:abs(x["daily_return_fraction"]),reverse=True)[:5])
    return out


def build_full_day_event_timeline(cases,replay,data):
    """Persist every 5m candle and as-of feature row for each qualifying asset-day."""
    feature_by_key={(x["symbol"],x["direction"],x["timestamp_ms"]):x for x in replay}
    output=[]
    for case in cases:
        symbol=case["symbol"]; direction=case["event_direction"]
        for bar in data.get(symbol,[]):
            ts=bar["time"]
            if not case["day_start_ms"]<=ts<case["day_end_ms"]:
                continue
            feature=feature_by_key.get((symbol,direction,ts),{})
            row={**bar,"symbol":symbol,"direction":direction,
                 "tehran_date":case["tehran_date"],
                 "daily_return_pct":case["daily_return_pct"],
                 "market_regime":case["market_regime"],
                 "first_threshold_crossing_ms":case["first_threshold_crossing_ms"],
                 "minutes_from_first_threshold_crossing":
                    round((ts-case["first_threshold_crossing_ms"])/60000,2),
                 "event_phase":("before_threshold" if ts<case["first_threshold_crossing_ms"]
                    else "threshold_bar" if ts==case["first_threshold_crossing_ms"]
                    else "after_threshold"),
                 "feature_row_available":bool(feature)}
            for key,value in feature.items():
                if key not in ("symbol","direction","timestamp_ms"):
                    row[key]=value
            output.append(row)
    return sorted(output,key=lambda x:(x["tehran_date"],x["symbol"],x["time"]))


def metric(rows,signal,label):
    vals=[x for x in rows if x.get(label) is not None]
    tp=fp=fn=tn=0
    for x in vals:
        p=bool(x.get(signal)); y=bool(x[label])
        if p and y:tp+=1
        elif p:fp+=1
        elif y:fn+=1
        else:tn+=1
    precision=tp/(tp+fp) if tp+fp else 0
    recall=tp/(tp+fn) if tp+fn else 0
    specificity=tn/(tn+fp) if tn+fp else 0
    return {"n":len(vals),"signals":tp+fp,"tp":tp,"fp":fp,"fn":fn,"tn":tn,
        "precision":precision,"recall":recall,"false_alert_rate":fp/(fp+tn) if fp+tn else 0,
        "balanced_accuracy":(recall+specificity)/2,
        "f1":2*precision*recall/(precision+recall) if precision+recall else 0,
        "mean_minutes_to_target":statistics.mean([x[f"minutes_to_hit_{label.split('_')[1]}"] for x in vals
            if x.get(signal) and x.get(label) and x.get(f"minutes_to_hit_{label.split('_')[1]}") is not None])
            if any(x.get(signal) and x.get(label) and x.get(f"minutes_to_hit_{label.split('_')[1]}") is not None for x in vals) else None}

def _rank_top_ten(subset):
    for x in subset:
        x["top10_btc_ranked"]=False
        x["top10_unadjusted"]=False
    local_zone=ZoneInfo("Asia/Tehran")
    days=sorted({datetime.fromtimestamp(x["timestamp_ms"]/1000,local_zone).date().isoformat()
                 for x in subset})
    for day in days:
        for direction in ("up","down"):
            cohort=[x for x in subset if
                datetime.fromtimestamp(x["timestamp_ms"]/1000,local_zone).date().isoformat()==day
                and x["direction"]==direction and x.get("daily_candidate",x["activity_plus_flow"])]
            best={}
            for x in cohort:
                symbol=x["symbol"]
                if symbol not in best or x["candidate_score"]>best[symbol]["candidate_score"]:
                    best[symbol]=x
            for x in sorted(best.values(),key=lambda z:z["candidate_score"],reverse=True)[:10]:
                x["top10_btc_ranked"]=True
            best_no_btc={}
            for x in cohort:
                symbol=x["symbol"]
                if symbol not in best_no_btc or x["candidate_score_no_btc"]>best_no_btc[symbol]["candidate_score_no_btc"]:
                    best_no_btc[symbol]=x
            for x in sorted(best_no_btc.values(),key=lambda z:z["candidate_score_no_btc"],reverse=True)[:10]:
                x["top10_unadjusted"]=True

def _daily_cohort_rows(subset):
    local_zone=ZoneInfo("Asia/Tehran")
    grouped={}
    for x in subset:
        day=datetime.fromtimestamp(x["timestamp_ms"]/1000,local_zone).date().isoformat()
        key=(day,x["symbol"],x["direction"])
        current=grouped.get(key)
        # Prefer the best eligible daily alert; otherwise retain the largest anomaly
        # observation so missed opportunities remain false negatives in daily metrics.
        priority=(1 if x.get("daily_candidate",False) else 0,x["candidate_score"])
        if current is None or priority>(1 if current.get("daily_candidate",False) else 0,current["candidate_score"]):
            grouped[key]=x
    return list(grouped.values())


def _summarize_split(subset):
    report={}
    daily=_daily_cohort_rows(subset)
    report["decision_rows"]=len(subset)
    report["symbol_direction_days"]=len(daily)
    report["daily_candidate_count"]=sum(1 for x in daily if x.get("daily_candidate",False))
    for h in (3,6,12):
        report[f"activity_only_{h}h"]=metric(subset,"activity_only",f"hit_{h}h")
        report[f"top10_activity_only_{h}h"]=metric(daily,"top10_unadjusted",f"hit_{h}h")
        report[f"activity_plus_taker_flow_{h}h"]=metric(subset,"activity_plus_flow",f"hit_{h}h")
        for direction in ("up","down"):
            directional=[x for x in subset if x["direction"]==direction]
            report[f"{direction}_activity_only_{h}h"]=metric(directional,"activity_only",f"hit_{h}h")
            report[f"{direction}_top10_activity_only_{h}h"]=metric(
                [x for x in daily if x["direction"]==direction],"top10_unadjusted",f"hit_{h}h")
        for regime,predicate in (
            ("btc_bull",lambda x:x.get("btc_return_1h") is not None and x["btc_return_1h"]>0.005),
            ("btc_bear",lambda x:x.get("btc_return_1h") is not None and x["btc_return_1h"]<-0.005),
            ("btc_neutral",lambda x:x.get("btc_return_1h") is not None and abs(x["btc_return_1h"])<=0.005)):
            report[f"{regime}_activity_only_{h}h"]=metric(
                [x for x in subset if predicate(x)],"activity_only",f"hit_{h}h")
    return report


def stage_analysis(rows, signal):
    """12h continuation performance by directional move already made at decision time."""
    result={}
    for stage in ("counter_move","0_2pct","2_5pct","over_5pct"):
        subset=[x for x in rows if x.get("initial_move_stage")==stage]
        result[stage]={
            "rows":len(subset),
            "signals":sum(bool(x.get(signal)) for x in subset),
            "forward_12h":metric(subset,signal,"hit_12h"),
        }
    return result


def _build_replay_index(replay):
    """Index replay rows once so each event reads only its own symbol/time window."""
    grouped={}
    for row in replay:
        grouped.setdefault((row["symbol"],row["direction"]),[]).append(row)
    index={}
    for key,rows in grouped.items():
        rows.sort(key=lambda x:x["timestamp_ms"])
        index[key]=([x["timestamp_ms"] for x in rows],rows)
    return index


def _replay_window(index,symbol,direction,start_ms,end_ms):
    item=index.get((symbol,direction))
    if item is None:return []
    times,rows=item
    return rows[bisect_left(times,start_ms):bisect_left(times,end_ms)]


def daily_top_five_leadup(cases, replay):
    """Summarize as-of indicator states before the threshold crossing for all daily cases."""
    fields=("activity_score","relative_volume_1h","relative_volume_7h",
            "relative_trade_count_1h","volume_robust_z","trade_count_robust_z",
            "activity_acceleration_ratio","trade_count_acceleration_ratio",
            "strongest_relative_activity","strongest_activity_robust_z",
            "rush_trade_concentration_score","directional_flow_score",
            "directional_taker_imbalance","cvd_delta","directional_order_pressure",
            "order_event_notional","order_placement_count","order_cancellation_count",
            "btc_return_1h","btc_return_4h","relative_strength_residual_1h",
            "btc_relative_volume_1h")
    index=_build_replay_index(replay)
    output=[]
    for case in cases:
        event_time=case["event_time_ms"]; direction=case["event_direction"]
        observations=_replay_window(index,case["symbol"],direction,event_time-12*3600000,event_time)
        by_stage={}
        for x in observations:by_stage.setdefault(x.get("initial_move_stage"),[]).append(x)
        for stage in ("counter_move","0_2pct","2_5pct","over_5pct"):
            subset=by_stage.get(stage,[])
            row={"tehran_date":case["tehran_date"],"symbol":case["symbol"],
                 "direction":direction,"event_time_ms":event_time,
                 "stage":stage,"observations":len(subset),
                 "daily_close_return_pct":case.get("daily_return_pct")}
            for field in fields:
                vals=[float(x[field]) for x in subset if isinstance(x.get(field),(int,float))]
                row[f"{field}_median"]=statistics.median(vals) if vals else None
                row[f"{field}_max"]=max(vals) if vals else None
            output.append(row)
    return output



def compare_pre_move_features(cases,controls,replay):
    """Compare per-event pre-move medians with matched quiet controls (no bar pseudoreplication)."""
    fields=("activity_score","relative_volume_1h","relative_volume_7h",
        "relative_trade_count_1h","volume_robust_z","trade_count_robust_z",
        "activity_acceleration_ratio","strongest_relative_activity",
        "strongest_activity_robust_z","rush_trade_concentration_score",
        "directional_flow_score","directional_taker_imbalance",
        "directional_order_pressure","order_event_notional",
        "order_placement_count","order_cancellation_count",
        "btc_return_1h","btc_return_4h","relative_strength_residual_1h",
        "btc_relative_volume_1h")
    index=_build_replay_index(replay)
    output=[]
    for direction in ("up","down"):
        for stage in ("counter_move","0_2pct","2_5pct"):
            case_values={field:[] for field in fields}
            control_values={field:[] for field in fields}
            for case in cases:
                if case["event_direction"]!=direction:continue
                t=case["event_time_ms"]
                obs=[x for x in _replay_window(index,case["symbol"],direction,t-12*3600000,t)
                     if x.get("initial_move_stage")==stage]
                for field in fields:
                    vals=[float(x[field]) for x in obs if isinstance(x.get(field),(int,float))]
                    if vals:case_values[field].append(median(vals))
            for control in controls:
                if control["matched_case_direction"]!=direction:continue
                t=control["matched_event_time_ms"]
                obs=[x for x in _replay_window(index,control["symbol"],direction,t-12*3600000,t)
                     if x.get("initial_move_stage")==stage]
                for field in fields:
                    vals=[float(x[field]) for x in obs if isinstance(x.get(field),(int,float))]
                    if vals:control_values[field].append(median(vals))
            stage_rows=[]
            for field in fields:
                a=case_values[field]; b=control_values[field]
                am,bm=median(a),median(b)
                mad=median([abs(x-bm) for x in b]) if b and bm is not None else None
                scale=1.4826*mad if mad is not None else None
                effect=(am-bm)/scale if am is not None and bm is not None and scale is not None and scale>1e-12 else None
                row={"direction":direction,"stage":stage,"feature":field,
                    "case_events":len(a),"control_events":len(b),
                    "case_median":am,"control_median":bm,
                    "median_difference":(am-bm) if am is not None and bm is not None else None,
                    "robust_effect_size":effect,
                    "relative_change":((am-bm)/abs(bm)) if am is not None and bm is not None and abs(bm)>1e-12 else None,
                    "candidate_rank":None,
                    "research_status":"insufficient_sample" if min(len(a),len(b))<5 else
                        "exploratory_small_sample" if min(len(a),len(b))<10 else
                        "effect_not_estimable" if effect is None else "research_candidate"}
                stage_rows.append(row)
            ranked=sorted([x for x in stage_rows if x["research_status"] in
                          ("research_candidate","exploratory_small_sample")
                          and isinstance(x["robust_effect_size"],(int,float))],
                          key=lambda x:abs(x["robust_effect_size"]),reverse=True)
            for rank,row in enumerate(ranked,1):row["candidate_rank"]=rank
            output.extend(stage_rows)
    return output


def build_transition_patterns(cases,controls,replay):
    """Build causal early->late pre-move state transitions and control contrasts."""
    features=("activity_score","directional_taker_imbalance",
              "directional_order_pressure","relative_volume_1h",
              "relative_trade_count_1h","rush_trade_concentration_score")
    def state(field,value,direction):
        if value is None:return "missing"
        if field=="activity_score":
            return "surge" if value>=0.70 else "elevated" if value>=0.40 else "normal"
        if field in ("directional_taker_imbalance","directional_order_pressure"):
            aligned=value*direction
            return "aligned" if aligned>=0.20 else "opposed" if aligned<=-0.20 else "neutral"
        if field in ("relative_volume_1h","relative_trade_count_1h"):
            return "surge" if value>=3 else "elevated" if value>=1.8 else "normal"
        return "concentrated" if value>=0.5 else "ordinary"
    replay_index=_build_replay_index(replay)
    def event_pattern(symbol,direction,event_time):
        row={"symbol":symbol,"direction":"up" if direction>0 else "down",
             "event_time_ms":event_time}
        signatures=[]
        observations=_replay_window(replay_index,symbol,row["direction"],event_time-12*3600000,event_time)
        for field in features:
            early=[x.get(field) for x in observations if event_time-x["timestamp_ms"]>6*3600000]
            late=[x.get(field) for x in observations if event_time-x["timestamp_ms"]<=6*3600000]
            a=[float(v) for v in early if isinstance(v,(int,float))]
            b=[float(v) for v in late if isinstance(v,(int,float))]
            av=median(a);bv=median(b)
            sa=state(field,av,direction);sb=state(field,bv,direction)
            row[f"{field}_early_state"]=sa;row[f"{field}_late_state"]=sb
            row[f"{field}_transition"]=f"{sa}->{sb}"
            if sa!="missing" or sb!="missing":signatures.append(f"{field}:{sa}>{sb}")
        row["transition_pattern"]=" | ".join(signatures) if signatures else "insufficient_data"
        return row
    patterns=[]
    for case in cases:
        patterns.append({**event_pattern(case["symbol"],1 if case["event_direction"]=="up" else -1,
                                        case["event_time_ms"]),
                         "sample_type":"pump_dump_case","tehran_date":case["tehran_date"],
                         "market_regime":case["market_regime"],
                         "daily_return_pct":case["daily_return_pct"]})
    for control in controls:
        patterns.append({**event_pattern(control["symbol"],1 if control["matched_case_direction"]=="up" else -1,
                                        control["matched_event_time_ms"]),
                         "sample_type":"matched_quiet_control","tehran_date":control["tehran_date"],
                         "market_regime":control["market_regime"],
                         "matched_case_symbol":control["matched_case_symbol"]})
    counts={}
    for p in patterns:
        key=(p["sample_type"],p["direction"],p["market_regime"],p["transition_pattern"])
        counts[key]=counts.get(key,0)+1
    summary=[]
    for (kind,direction,regime,pattern),count in sorted(counts.items(),key=lambda z:-z[1]):
        summary.append({"sample_type":kind,"direction":direction,"market_regime":regime,
                        "transition_pattern":pattern,"events":count})
    return patterns,summary



def build_indicator_effect_database(discovery_rows,transition_rows):
    """Create per-indicator effect estimates and case-vs-control state-transition lift."""
    effects=[]
    for row in discovery_rows:
        ncase=int(row.get("case_events") or 0); ncontrol=int(row.get("control_events") or 0)
        effect=row.get("robust_effect_size")
        if min(ncase,ncontrol)<5:
            grade="insufficient_sample"
        elif min(ncase,ncontrol)<10:
            grade="exploratory_small_sample"
        elif effect is None:
            grade="not_estimable"
        elif abs(effect)>=1.0:
            grade="strong_research_candidate"
        elif abs(effect)>=0.5:
            grade="research_candidate"
        else:
            grade="weak_or_negligible"
        association=("higher_in_pump_dump_cases" if effect is not None and effect>0 else
                     "lower_in_pump_dump_cases" if effect is not None and effect<0 else
                     "not_estimable")
        effects.append({**row,"effect_grade":grade,"association":association,
            "effect_interpretation":"association only; not causal and not production-calibrated"})
    groups={}
    for row in transition_rows:
        sample=row.get("sample_type"); direction=row.get("direction"); regime=row.get("market_regime")
        for key,value in row.items():
            if not key.endswith("_transition"):continue
            feature=key[:-11]
            group=(direction,regime,feature,value)
            item=groups.setdefault(group,{"case_events":0,"control_events":0})
            if sample=="pump_dump_case":item["case_events"]+=1
            elif sample=="matched_quiet_control":item["control_events"]+=1
    transitions=[]
    for (direction,regime,feature,state_change),counts in sorted(groups.items()):
        ncase=sum(1 for x in transition_rows if x.get("sample_type")=="pump_dump_case"
                  and x.get("direction")==direction and x.get("market_regime")==regime)
        ncontrol=sum(1 for x in transition_rows if x.get("sample_type")=="matched_quiet_control"
                     and x.get("direction")==direction and x.get("market_regime")==regime)
        cr=counts["case_events"]/ncase if ncase else None
        nr=counts["control_events"]/ncontrol if ncontrol else None
        lift=(cr/nr if cr is not None and nr is not None and nr>0 else None)
        diff=(cr-nr if cr is not None and nr is not None else None)
        transitions.append({"direction":direction,"market_regime":regime,"indicator":feature,
            "state_transition":state_change,"case_events":counts["case_events"],
            "control_events":counts["control_events"],"case_total":ncase,
            "control_total":ncontrol,"case_rate":cr,"control_rate":nr,
            "prevalence_lift":lift,"rate_difference":diff,
            "effect_grade":"insufficient_sample" if min(ncase,ncontrol)<5 else
                "small_sample_pattern" if min(ncase,ncontrol)<10 else
                "enriched_in_cases" if lift is not None and lift>=1.5 else
                "depleted_in_cases" if lift is not None and lift<=0.67 else
                "no_clear_enrichment",
            "effect_interpretation":"descriptive prevalence association; not causal"})
    return effects,transitions

def write_pattern_database(path,cases,controls,effects,transitions,transition_rows):
    """Persist a reproducible SQLite pattern bank for later scanner consumption."""
    with sqlite3.connect(path) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS daily_cases (
            tehran_date TEXT, symbol TEXT, direction TEXT, regime TEXT,
            daily_return_pct REAL, event_time_ms INTEGER, payload_json TEXT);
        CREATE TABLE IF NOT EXISTS matched_controls (
            tehran_date TEXT, symbol TEXT, matched_case_symbol TEXT,
            direction TEXT, regime TEXT, payload_json TEXT);
        CREATE TABLE IF NOT EXISTS indicator_effects (
            direction TEXT, stage TEXT, indicator TEXT, case_events INTEGER,
            control_events INTEGER, case_median REAL, control_median REAL,
            robust_effect_size REAL, association TEXT, effect_grade TEXT,
            payload_json TEXT);
        CREATE TABLE IF NOT EXISTS state_transition_effects (
            direction TEXT, regime TEXT, indicator TEXT, state_transition TEXT,
            case_events INTEGER, control_events INTEGER, case_total INTEGER,
            control_total INTEGER, case_rate REAL, control_rate REAL,
            prevalence_lift REAL, rate_difference REAL, effect_grade TEXT,
            payload_json TEXT);
        CREATE TABLE IF NOT EXISTS event_state_transitions (
            sample_type TEXT, tehran_date TEXT, symbol TEXT, direction TEXT,
            regime TEXT, transition_pattern TEXT, payload_json TEXT);
        CREATE INDEX IF NOT EXISTS idx_cases_day ON daily_cases(tehran_date,direction);
        CREATE INDEX IF NOT EXISTS idx_effects ON indicator_effects(direction,stage,indicator);
        CREATE INDEX IF NOT EXISTS idx_transitions ON state_transition_effects(direction,regime,indicator);
        """)
        db.execute("DELETE FROM daily_cases");db.execute("DELETE FROM matched_controls")
        db.execute("DELETE FROM indicator_effects");db.execute("DELETE FROM state_transition_effects")
        db.execute("DELETE FROM event_state_transitions")
        db.executemany("INSERT INTO daily_cases VALUES (?,?,?,?,?,?,?)",[
            (x.get("tehran_date"),x.get("symbol"),x.get("event_direction"),x.get("market_regime"),
             x.get("daily_return_pct"),x.get("event_time_ms"),json.dumps(x,allow_nan=False))
            for x in cases])
        db.executemany("INSERT INTO matched_controls VALUES (?,?,?,?,?,?)",[
            (x.get("tehran_date"),x.get("symbol"),x.get("matched_case_symbol"),
             x.get("matched_case_direction"),x.get("market_regime"),json.dumps(x,allow_nan=False))
            for x in controls])
        db.executemany("INSERT INTO indicator_effects VALUES (?,?,?,?,?,?,?,?,?,?,?)",[
            (x.get("direction"),x.get("stage"),x.get("feature"),x.get("case_events"),
             x.get("control_events"),x.get("case_median"),x.get("control_median"),
             x.get("robust_effect_size"),x.get("association"),x.get("effect_grade"),
             json.dumps(x,allow_nan=False)) for x in effects])
        db.executemany("INSERT INTO state_transition_effects VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",[
            (x.get("direction"),x.get("market_regime"),x.get("indicator"),x.get("state_transition"),
             x.get("case_events"),x.get("control_events"),x.get("case_total"),x.get("control_total"),
             x.get("case_rate"),x.get("control_rate"),x.get("prevalence_lift"),
             x.get("rate_difference"),x.get("effect_grade"),json.dumps(x,allow_nan=False))
            for x in transitions])
        db.executemany("INSERT INTO event_state_transitions VALUES (?,?,?,?,?,?,?)",[
            (x.get("sample_type"),x.get("tehran_date"),x.get("symbol"),x.get("direction"),
             x.get("market_regime"),x.get("transition_pattern"),json.dumps(x,allow_nan=False))
            for x in transition_rows])
    return {"daily_cases":len(cases),"matched_controls":len(controls),
        "indicator_effects":len(effects),"state_transition_effects":len(transitions),
        "event_state_transitions":len(transition_rows)}


def walk_forward(rows):
    times=sorted({x["timestamp_ms"] for x in rows})
    if len(times)<500:
        return {"error":"not enough unique decision timestamps for two purged walk-forward folds"}
    purge=24*3600000
    folds=[]
    pooled_test=[]
    # Anchored expanding windows; two disjoint out-of-sample test windows.
    for index,(train_end_fraction,val_end_fraction,test_end_fraction) in enumerate(
        ((0.40,0.65,0.80),(0.55,0.80,1.00)),start=1):
        train_end=times[int(len(times)*train_end_fraction)]
        val_end=times[int(len(times)*val_end_fraction)]
        test_end=times[min(len(times)-1,int(len(times)*test_end_fraction))]
        train=[x for x in rows if x["timestamp_ms"]<train_end-purge]
        validation=[x for x in rows if train_end<=x["timestamp_ms"]<val_end-purge]
        test=[x for x in rows if val_end<=x["timestamp_ms"]<test_end]
        for subset in (train,validation,test):
            _rank_top_ten(subset)
        pooled_test.extend(test)
        folds.append({
            "fold":index,
            "cutoffs_utc_ms":{"train_end":train_end,"validation_end":val_end,"test_end":test_end},
            "counts":{"train":len(train),"validation":len(validation),"test":len(test)},
            "train":_summarize_split(train),
            "validation":_summarize_split(validation),
            "test":_summarize_split(test),
        })
    _rank_top_ten(rows)
    _rank_top_ten(pooled_test)
    return {"method":"anchored expanding walk-forward; two disjoint test windows; 12h label purge plus 12h embargo",
            "folds":folds,"pooled_out_of_sample_test":_summarize_split(pooled_test),
            "all_case_control":_summarize_split(rows)}

def main():
    OUT.mkdir(parents=True,exist_ok=True)
    study_days=int(os.getenv("RESEARCH_DAYS","30"))
    end_ms=_tehran_completed_day_end_ms()
    start_ms=end_ms-study_days*24*3600000; fetch_start=start_ms-WARMUP_MS
    window_key=f"{study_days}d_{start_ms}_{end_ms}_v{CHECKPOINT_VERSION}"
    checkpoint_root=OUT/"checkpoints"/window_key
    candle_cache=checkpoint_root/"candles"
    event_cache=checkpoint_root/"events"
    manifest_path=checkpoint_root/"manifest.json"
    manifest={"version":CHECKPOINT_VERSION,"study_days":study_days,
              "start_ms":start_ms,"end_ms":end_ms,"timezone":"Asia/Tehran"}
    checkpoint_root.mkdir(parents=True,exist_ok=True)
    if manifest_path.exists():
        try:
            old=json.loads(manifest_path.read_text(encoding="utf-8"))
            if old!=manifest:
                import shutil
                shutil.rmtree(checkpoint_root)
                checkpoint_root.mkdir(parents=True,exist_ok=True)
        except (OSError,ValueError):
            import shutil
            shutil.rmtree(checkpoint_root)
            checkpoint_root.mkdir(parents=True,exist_ok=True)
    manifest_path.write_text(json.dumps(manifest,indent=2),encoding="utf-8")
    print(f"Research window locked to {study_days} completed Tehran days: {manifest}",flush=True)
    with httpx.Client(timeout=25,headers=HEADERS) as client:
        contracts=get_contracts(client)
        if not contracts:raise RuntimeError("Kraken returned no currently tradeable PF/PI contracts")
        print(f"Kraken Futures universe loaded: {len(contracts)} tradeable PF/PI contracts",flush=True)
        data={}; failures={}; candle_cache_hits=0
        def one(symbol):
            cached=_checkpoint_load(_checkpoint_file(candle_cache,symbol))
            if isinstance(cached,dict) and cached.get("symbol")==symbol and isinstance(cached.get("candles"),list):
                return symbol,cached["candles"],True
            with httpx.Client(timeout=httpx.Timeout(25.0,connect=10.0),headers=HEADERS) as c:
                rows=fetch_candles(c,symbol,fetch_start//1000,end_ms//1000)
            _checkpoint_save(_checkpoint_file(candle_cache,symbol),{"symbol":symbol,"candles":rows})
            return symbol,rows,False
        with ThreadPoolExecutor(max_workers=8) as pool:
            jobs={pool.submit(one,s):s for s in contracts}
            for job in as_completed(jobs):
                symbol=jobs[job]
                try:
                    k,v,from_cache=job.result(); data[k]=v
                    candle_cache_hits+=int(from_cache)
                except Exception as exc:failures[symbol]=f"{type(exc).__name__}: {exc}"
                completed=len(data)+len(failures)
                if completed%5==0 or completed==len(contracts):
                    print(f"candle histories completed: {completed}/{len(contracts)}; cached={candle_cache_hits}; failures={len(failures)}",flush=True)
        btc=next((s for s in ("PF_XBTUSD","PI_XBTUSD") if s in data),None)
        if btc is None:raise RuntimeError("BTC Futures candles unavailable")
        ups,downs,controls=select_case_control(data,btc,start_ms)
        daily_cases=ups+downs
        selected=sorted({btc,*(x["symbol"] for x in daily_cases+controls)})
        print(f"{study_days}-day daily pump/dump selection: up={len(ups)}, down={len(downs)}, quiet_controls={len(controls)}; execution symbols={len(selected)}",flush=True)
        # Strictly pre-threshold 12h windows only; exclude the threshold candle and all later data.
        event_windows={}
        for case in ups+downs:
            event_windows.setdefault(case["symbol"],[]).append(_pre_event_window(case,fetch_start))
        for control in controls:
            event_windows.setdefault(control["symbol"],[]).append({
                "start_ms":max(start_ms,int(control["matched_event_time_ms"])-12*3600000),
                "end_ms":min(end_ms,int(control["matched_event_time_ms"])+BAR_MS)})
        bins={}; order_bins={}; coverage={}
        def fetch_exec_one(symbol,windows):
            signature=_windows_signature(windows)
            cached=_checkpoint_load(_checkpoint_file(event_cache,symbol))
            if isinstance(cached,dict) and cached.get("signature")==signature:
                return symbol,cached.get("trades",[]),cached.get("orders",[]),cached.get("coverage",{}),True
            combined=[]; statuses=[]; order_combined=[]; order_statuses=[]
            with httpx.Client(timeout=httpx.Timeout(20.0,connect=10.0),headers=HEADERS) as local:
                ordered=sorted({(int(x["start_ms"]),int(x["end_ms"])) for x in windows if int(x["end_ms"])>int(x["start_ms"])})
                merged=[]
                for left,right in ordered:
                    if merged and left<=merged[-1][1]:
                        merged[-1]=(merged[-1][0],max(merged[-1][1],right))
                    else:merged.append((left,right))
                for left,right in merged:
                    trades,status=fetch_executions(local,symbol,left,right)
                    orders,order_status=fetch_order_events(local,symbol,left,right)
                    combined.extend(trades); statuses.append(status)
                    order_combined.extend(orders);order_statuses.append(order_status)
            dedup={(t[0],t[1],t[2],t[3]):t for t in combined}
            order_dedup={(t[0],t[1],t[2],t[3],t[4]):t for t in order_combined}
            coverage_row={
                "windows":len(statuses),"pages":sum(x["pages"] for x in statuses),
                "trades":len(dedup),"truncated":any(x["truncated"] for x in statuses),
                "order_event_pages":sum(x["pages"] for x in order_statuses),
                "order_events":len(order_dedup),
                "order_events_truncated":any(x["truncated"] for x in order_statuses)}
            trade_rows=list(dedup.values()); order_rows=list(order_dedup.values())
            if not coverage_row["truncated"] and not coverage_row["order_events_truncated"]:
                _checkpoint_save(_checkpoint_file(event_cache,symbol),{
                    "signature":signature,"trades":trade_rows,"orders":order_rows,"coverage":coverage_row})
            return symbol,trade_rows,order_rows,coverage_row,False
        event_cache_hits=0
        with ThreadPoolExecutor(max_workers=6) as pool:
            jobs={pool.submit(fetch_exec_one,s,w):s for s,w in event_windows.items()}
            for job in as_completed(jobs):
                symbol=jobs[job]
                try:
                    key,trades,orders,status,from_cache=job.result()
                    bins[key]=aggregate_executions(trades)
                    order_bins[key]=aggregate_order_events(orders)
                    coverage[key]=status
                    event_cache_hits+=int(from_cache)
                except Exception as exc:
                    coverage[symbol]={"error":f"{type(exc).__name__}: {exc}","trades":0,"truncated":True}
                print(f"event-window execution history {symbol}: {coverage.get(symbol)}; cached={event_cache_hits}",flush=True)
        coverage[btc]={"status":"not_fetched","reason":"BTC trend/volume context uses full 5m candles; BTC taker history is not required for this first event-window replay"}
        btc_rows=data[btc]; btc_ret=returns_map(btc_rows); replay=[]
        for symbol in selected:
            replay.extend(build_coin_rows(symbol,data[symbol],bins.get(symbol,{}),
                order_bins.get(symbol,{}),btc_rows,btc_ret,bins.get(btc,{}),start_ms,end_ms))
        leadup_rows=daily_top_five_leadup(daily_cases,replay)
        full_day_timeline=build_full_day_event_timeline(daily_cases,replay,data)
        top_five_ups=top_five_daily_cases(ups)
        top_five_downs=top_five_daily_cases(downs)
        discovery_rows=compare_pre_move_features(daily_cases,controls,replay)
        transition_rows,transition_summary=build_transition_patterns(daily_cases,controls,replay)
        indicator_effects,transition_effects=build_indicator_effect_database(discovery_rows,transition_rows)
        database_counts=write_pattern_database(OUT/"pump_dump_pattern_bank.sqlite",daily_cases,
            controls,indicator_effects,transition_effects,transition_rows)
        with (OUT/"indicator_effect_database.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(indicator_effects[0]) if indicator_effects else ["direction","stage","feature","effect_grade"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(indicator_effects)
        with (OUT/"state_transition_effect_database.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(transition_effects[0]) if transition_effects else ["direction","market_regime","indicator","state_transition","effect_grade"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(transition_effects)
        with (OUT/"indicator_state_transitions.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(transition_rows[0]) if transition_rows else ["sample_type","direction","transition_pattern"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(transition_rows)
        with (OUT/"discovered_transition_patterns.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(transition_summary[0]) if transition_summary else ["sample_type","direction","market_regime","transition_pattern","events"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(transition_summary)
        with (OUT/"daily_top_five_feature_discovery.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(discovery_rows[0]) if discovery_rows else ["direction","stage","feature"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(discovery_rows)
        with (OUT/"all_daily_mover_feature_discovery.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(discovery_rows[0]) if discovery_rows else ["direction","stage","feature"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(discovery_rows)
        with (OUT/"indicator_discovery_candidates.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(discovery_rows[0]) if discovery_rows else ["direction","stage","feature"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
            writer.writerows(sorted(discovery_rows,key=lambda x:(
                x["direction"],x["stage"],x["candidate_rank"] is None,
                x["candidate_rank"] if x["candidate_rank"] is not None else 10**9)))
        with (OUT/"daily_top_five_feature_leadup.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(leadup_rows[0]) if leadup_rows else ["tehran_date","symbol","direction","stage"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(leadup_rows)
        with (OUT/"all_daily_mover_feature_leadup.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(leadup_rows[0]) if leadup_rows else ["tehran_date","symbol","direction","stage"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(leadup_rows)
        # Full-universe OHLCV baseline provides enough chronological observations
        # for proper train/validation/test folds; taker-flow event sample is separate.
        volume_rows=build_universe_volume_rows(data,btc,start_ms,end_ms)
        wf=walk_forward(volume_rows)
        event_study={}
        for h in (3,6,12):
            event_study[f"selected_event_sample_activity_flow_{h}h"]=metric(replay,"activity_plus_flow",f"hit_{h}h")
            event_study[f"selected_event_sample_activity_flow_orders_{h}h"]=metric(replay,"activity_flow_orders",f"hit_{h}h")
        with (OUT/"daily_top_five_cases.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(top_five_ups[0] if top_five_ups else top_five_downs[0] if top_five_downs else
                        {"tehran_date":"","symbol":"","event_direction":""})
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader()
            writer.writerows(top_five_ups+top_five_downs)
        with (OUT/"daily_all_cases.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(daily_cases[0]) if daily_cases else ["tehran_date","symbol","event_direction"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(daily_cases)
        with (OUT/"daily_event_timeline.csv").open("w",newline="",encoding="utf-8") as f:
            fields=list(full_day_timeline[0]) if full_day_timeline else ["tehran_date","symbol","direction","time"]
            writer=csv.DictWriter(f,fieldnames=fields);writer.writeheader();writer.writerows(full_day_timeline)
        with (OUT/"volume_only_full_universe.csv").open("w",newline="",encoding="utf-8") as f:
            writer=csv.DictWriter(f,fieldnames=list(volume_rows[0]) if volume_rows else ["symbol"])
            writer.writeheader();writer.writerows(volume_rows)
        with (OUT/"case_control_features.csv").open("w",newline="",encoding="utf-8") as f:
            writer=csv.DictWriter(f,fieldnames=list(replay[0]) if replay else ["symbol"])
            writer.writeheader();writer.writerows(replay)
        universe=[]
        for symbol,rows in data.items():
            if len(rows)<HORIZON_BARS+145:continue
            up=down=0.0
            for i in range(145,len(rows)-HORIZON_BARS):
                base=rows[i]["close"]; future=rows[i+1:i+HORIZON_BARS+1]
                up=max(up,max(x["high"]/base-1 for x in future))
                down=min(down,min(x["low"]/base-1 for x in future))
            universe.append({"symbol":symbol,"candles":len(rows),"max_up_12h":up,
                "max_down_12h":down,"up_10pct":up>=TARGET,"down_10pct":down<=-TARGET})
        universe.sort(key=lambda x:max(x["max_up_12h"],abs(x["max_down_12h"])),reverse=True)
        with (OUT/"universe_outcomes.csv").open("w",newline="",encoding="utf-8") as f:
            w=csv.DictWriter(f,fieldnames=list(universe[0]) if universe else ["symbol"])
            w.writeheader();w.writerows(universe)
        report={"window_utc":{"start":datetime.fromtimestamp(start_ms/1000,timezone.utc).isoformat(),
                              "end":datetime.fromtimestamp(end_ms/1000,timezone.utc).isoformat()},
            "universe":{"tradeable_contracts":len(contracts),"downloaded":len(data),"failures":failures,
                        "candle_checkpoint_cache_hits":candle_cache_hits},
            "btc_contract":btc,"daily_top_five_up_cases":top_five_ups,
            "daily_top_five_down_cases":top_five_downs,
            "daily_all_up_cases":ups,"daily_all_down_cases":downs,
            "daily_event_timeline_rows":len(full_day_timeline),
            "daily_top_five_feature_leadup_rows":len(leadup_rows),
            "daily_top_five_feature_discovery_rows":len(discovery_rows),
            "all_daily_mover_feature_discovery_rows":len(discovery_rows),
            "all_daily_mover_feature_leadup_rows":len(leadup_rows),
            "indicator_state_transition_rows":len(transition_rows),
            "discovered_transition_pattern_count":len(transition_summary),
            "pattern_database":database_counts,
            "indicator_effect_database_rows":len(indicator_effects),
            "state_transition_effect_database_rows":len(transition_effects),
            "study_days":study_days,
            "daily_mover_filter":f"All eligible current Kraken Futures crypto contracts with Tehran-day high/open excursion >= +{DAILY_EVENT_THRESHOLD*100:.2f}% or low/open excursion <= -{DAILY_EVENT_THRESHOLD*100:.2f}%, in both directions and every BTC regime. A symbol may qualify in both directions on one day. Regime is retained as context only; no top-N cap. Event timestamp is first intraday high/low touch of the configured threshold from that day's open.",
            "daily_event_threshold_pct":DAILY_EVENT_THRESHOLD*100,
            "daily_all_case_count":len(daily_cases),
            "prospective_signal_target":"At each as-of decision timestamp after a positive directional 3h move has begun and while the move remains within the early-entry range, predict first same-direction +/-10% target touch from the decision close within the next 12h. Daily cohort labels are not predictive features.",

            "matched_quiet_controls":controls,
            "execution_coverage":coverage,
            "execution_checkpoint_cache_hits":event_cache_hits,
            "data_quality":{
                "candle_failures":len(failures),
                "execution_failures":sum(1 for x in coverage.values() if x.get("error")),
                "execution_pages_truncated":sum(1 for x in coverage.values() if x.get("truncated") or x.get("order_events_truncated")),
                "complete":not failures and all(not x.get("error") and not x.get("truncated") and not x.get("order_events_truncated")
                    for x in coverage.values() if x.get("status")!="not_fetched")
            },
            "walk_forward_full_universe_volume_baseline":wf,
            "event_centered_taker_flow_study":event_study,
            "market_regime_method":"Context label only: bear when BTC Tehran-day return <= -3% and at least 65% of crypto futures contracts are down; bull when BTC >= +3% and at least 65% are up; otherwise neutral. All qualifying up and down movers are retained in every regime and analyzed separately/stratified by regime.",
            "transition_pattern_method":"For each case/control, compare medians of first six hours versus last six hours of the 12h pre-event window; encode activity, directional taker/order pressure, relative volume/trade count and large-trade concentration as state transitions. For each transition, store case/control prevalence, prevalence lift and rate difference.",
            "indicator_effect_method":"Per-event medians are compared with matched quiet controls using control median absolute deviation scaled by 1.4826. At least five independent case events and five controls are shown as exploratory patterns; ten or more in each group are required for a stronger research-candidate grade. Effects are associations, not causal effects or calibrated predictive weights.",

            "daily_top_five_feature_discovery":{
                "rows":len(discovery_rows),
                "description":"Per-event medians for every qualifying daily mover versus matched quiet controls, split by direction and pre-move stage. Five independent cases and controls are the minimum exploratory sample; ten or more are preferred. These remain research candidates, not validated production weights."
            },
            "daily_top_five_feature_leadup":{
                "rows":len(leadup_rows),
                "description":"Per qualifying daily mover, medians and maxima of volume/trade activity, large-trade concentration, taker flow, public order pressure and BTC context by initial directional move stage in the 12 hours before the threshold crossing."
            },
            "initial_move_stage_analysis":{
                "full_universe_volume_only":stage_analysis(volume_rows,"activity_only"),
                "selected_event_activity_plus_flow":stage_analysis(replay,"activity_plus_flow"),
                "definition":"Directional 3h move at decision: counter_move=-2% to 0%; 0_2pct=0% to 2%; 2_5pct=2% to 5%; over_5pct>5%. The forward +10% target is measured from the decision close over the next 12h.",
                "eligible_early_range":"-2% counter-move through +5% in signal direction"
            },
            "limitations":["5m OHLC trade candles cover the full currently tradeable PF/PI universe.",
              "Taker executions and public order events are reconstructed from 12h before each qualifying Tehran day through the end of that day for every qualifying daily mover; matched quiet controls retain event-centered windows. API pagination coverage is reported per symbol.",
            "Only completed Tehran calendar days with at least 23 hours of 5m candles qualify. Daily event cohorts use an intraday high/open excursion >= +15% or low/open excursion <= -15%; event time is the first threshold-crossing candle. No post-crossing data is used in the 12h pre-event execution/order-flow window.",
            "Current tradeable contract universe is used; delisted or expired contracts absent from today's instrument list can be missing from the retrospective sample.",
            "Public order-event pressure is a placement/cancellation proxy, not a full reconstructed L2 order book.",
            "Historical public execution-event schema does not expose the live trade type field used to label liquidations; liquidation backtests require forward WebSocket capture.",
              "Historical L2 order-book depth/checksum, OI and funding snapshots are not reconstructed; live L2 risk gate is not replayed.",
              "This validates the pre-move activity plus taker-flow core, not every production gate.",
              "Feature medians and case-control differences are exploratory; no production weights or thresholds are inferred until walk-forward validation confirms stability.",
            "Walk-forward sample is limited to event-centered 12h pre-move windows for selected movers and matched crypto controls; validation/test metrics are cohort-specific.",
              "Same-5m-bar double target touches are excluded as ambiguous.",
              "Contracts no longer tradeable today may be absent from this retrospective universe."]}
        (OUT/"walk_forward_report.json").write_text(json.dumps(report,indent=2,allow_nan=False),encoding="utf-8")
        lines=["# Kraken Futures daily top-five case-control replay","",
            f"Daily case count: {len(daily_cases)} (up={len(ups)}, down={len(downs)}); every qualifying asset is retained. Top-five lists are presentation-only.","",
            f"UTC window: {report['window_utc']['start']} — {report['window_utc']['end']}","",
            f"Universe: {len(contracts)} current PF/PI contracts; {len(data)} candle histories downloaded; {len(failures)} failures.",
            f"Data quality: {report['data_quality']}; execution cache hits={event_cache_hits}; candle cache hits={candle_cache_hits}.",
            f"BTC contract: {btc}","","## Up movers",json.dumps(ups,indent=2),"",
            "## Down movers",json.dumps(downs,indent=2),"",
            "## Matched quiet controls",json.dumps(controls,indent=2),"",
            "## Full-universe volume-only walk-forward metrics",json.dumps(wf,indent=2),"",
            "## Indicator effect database",json.dumps({"rows":len(indicator_effects),"sample_rule":"minimum 10 independent case events and 10 controls","method":"robust median difference scaled by control MAD"},indent=2),"",
            "## Event-centered taker-flow study (exploratory; not full-universe walk-forward)",json.dumps(event_study,indent=2),"",
            "## Execution and public order-event coverage",json.dumps(coverage,indent=2),"",
            "## Limitations",*[f"- {x}" for x in report["limitations"]]]
        (OUT/"walk_forward_report.md").write_text("\n".join(lines),encoding="utf-8")
        print(json.dumps({"window_utc":report["window_utc"],"universe":report["universe"],
            "daily_top_five_up_cases":top_five_ups,"daily_top_five_down_cases":top_five_downs,
            "daily_all_case_count":len(daily_cases),"full_day_timeline_rows":len(full_day_timeline),
            "controls":controls,
            "full_universe_volume_walk_forward":wf,"event_taker_flow_study":event_study,
            "execution_coverage":coverage},indent=2))
        if not report["data_quality"]["complete"]:
            raise RuntimeError(
                "Research outputs were written, but source coverage is incomplete. "
                "Inspect execution_coverage and universe.failures before treating findings as complete."
            )

if __name__=="__main__":main()
