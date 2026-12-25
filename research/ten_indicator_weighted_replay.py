#!/usr/bin/env python3
"""Weighted 10-indicator Kraken Futures pump/dump replay.

Consumes the preceding 30-day discovery artifact, then reconstructs event-centred
trade/order features with a same-contract, same-time-previous-day baseline.
Historical OI is deliberately left missing because the public archive does not
provide a timestamped historical OI series.
"""
from __future__ import annotations

import csv
import json
import math
import os
import statistics
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from urllib.parse import quote

import httpx
from research import kraken_weekly_walkforward as core

OUT = Path(os.getenv("WEIGHTED_OUTPUT", "ten_indicator_weighted_output"))
SOURCE = Path(os.getenv("SOURCE_OUTPUT", "research_output"))
BAR_MS = 300_000
HOUR_BARS = 12
DAY_BARS = 288
PRE_EVENT_MS = 36 * 3_600_000  # include the full Tehran day plus one hour of pre-move context
POST_EVENT_MS = 12 * 3_600_000
FETCH_BACK_MS = 86 * 3_600_000  # 50h feature warmup plus 36h daily lead-in
FETCH_FORWARD_MS = 24 * 3_600_000
WEIGHTS = {
    "large_trade_volume": 0.12,
    "cvd": 0.14,
    "order_book_imbalance": 0.12,
    "liquidity_pulling": 0.08,
    "buy_sell_volume_ratio": 0.10,
    "trade_count_delta": 0.08,
    "rvol": 0.10,
    "open_interest_delta": 0.08,
    "vpin": 0.10,
    "atr_expansion": 0.08,
}
AVAILABLE_WEIGHT = sum(v for k, v in WEIGHTS.items() if k != "open_interest_delta")
HEADERS = {"User-Agent": "NEXUS-Kraken-Futures-Weighted-Research/1.0", "Accept": "application/json"}


def percentile(values, p):
    vals = sorted(float(x) for x in values if x is not None and math.isfinite(float(x)))
    if not vals:
        return None
    pos = (len(vals) - 1) * p
    lo = int(math.floor(pos)); hi = int(math.ceil(pos))
    if lo == hi:
        return vals[lo]
    return vals[lo] * (hi - pos) + vals[hi] * (pos - lo)


def safe_ratio(now, baseline):
    if now is None or baseline is None:
        return None
    if not math.isfinite(float(now)) or not math.isfinite(float(baseline)) or float(baseline) <= 0:
        return None
    return max(0.0, float(now)) / float(baseline)


def merge_windows(windows):
    result = []
    for left, right in sorted(windows):
        if not result or left > result[-1][1]:
            result.append([left, right])
        else:
            result[-1][1] = max(result[-1][1], right)
    return [(x[0], x[1]) for x in result]


def load_events(report):
    events = []
    for direction, key in (("up", "daily_all_up_cases"), ("down", "daily_all_down_cases")):
        for case in report.get(key, []):
            events.append({
                "symbol": case["symbol"], "direction": direction,
                "event_time_ms": int(case["event_time_ms"]), "sample_type": "case",
                "event_id": f'{case.get("tehran_date","")}|{case["symbol"]}|{direction}|{case["event_time_ms"]}',
                "tehran_date": case.get("tehran_date"),
                "market_regime": case.get("market_regime"),
                "daily_return_pct": case.get("daily_return_pct"),
                "daily_open": case.get("daily_open"),
                "day_start_ms": case.get("day_start_ms"),
                "day_end_ms": case.get("day_end_ms"),
            })
    for control in report.get("matched_quiet_controls", []):
        direction = control.get("matched_case_direction")
        if direction not in ("up", "down"):
            continue
        events.append({
            "symbol": control["symbol"], "direction": direction,
            "event_time_ms": int(control["matched_event_time_ms"]), "sample_type": "control",
            "event_id": f'{control.get("matched_tehran_date","")}|{control["symbol"]}|{direction}|{control["matched_event_time_ms"]}',
            "tehran_date": control.get("matched_tehran_date"),
            "market_regime": control.get("market_regime"),
            "daily_return_pct": None,
            "daily_open": control.get("daily_open"),
            "day_start_ms": control.get("day_start_ms"),
            "day_end_ms": control.get("day_end_ms"),
        })
    return events


def aggregate_trades(trades):
    bins = {}
    for ts, side, qty, price in trades:
        key = int(ts) // BAR_MS * BAR_MS
        row = bins.setdefault(key, {"buy": 0.0, "sell": 0.0, "count": 0, "records": []})
        notional = float(qty) * float(price)
        row[side] += notional
        row["count"] += 1
        row["records"].append((float(qty), side, float(price), notional))
    return bins


def aggregate_orders(events):
    bins = {}
    for ts, kind, side, qty, price in events:
        key = int(ts) // BAR_MS * BAR_MS
        row = bins.setdefault(key, {
            "placed_buy": 0.0, "placed_sell": 0.0, "cancel_buy": 0.0, "cancel_sell": 0.0,
            "place_count": 0, "cancel_count": 0,
        })
        prefix = "placed_" if kind == "place" else "cancel_"
        row[prefix + side] += float(qty) * float(price)
        row["place_count" if kind == "place" else "cancel_count"] += 1
    return bins


def flatten_records(trade_bins, candles, indices):
    out = []
    for j in indices:
        out.extend(trade_bins.get(candles[j]["time"], {}).get("records", []))
    return out


def vpin(records, bucket_count=50):
    if len(records) < 20:
        return None
    total_qty = sum(x[0] for x in records)
    if total_qty <= 0:
        return None
    bucket_size = total_qty / bucket_count
    used = buy = sell = 0.0
    values = []
    for qty, side, _price, _notional in records:
        remaining = qty
        while remaining > 1e-12:
            take = min(remaining, bucket_size - used)
            if side == "buy":
                buy += take
            else:
                sell += take
            used += take
            remaining -= take
            if used >= bucket_size - 1e-10:
                values.append(abs(buy - sell) / bucket_size)
                used = buy = sell = 0.0
    return statistics.mean(values) if len(values) >= 20 else None


def atr14(candles, end_idx):
    if end_idx < 14:
        return None
    trs = []
    for j in range(end_idx - 13, end_idx + 1):
        prev_close = candles[j - 1]["close"]
        row = candles[j]
        trs.append(max(row["high"] - row["low"], abs(row["high"] - prev_close),
                       abs(row["low"] - prev_close)))
    return statistics.mean(trs) if trs else None


def hour_values(candles, trade_bins, order_bins, end_idx, direction):
    if end_idx < 300:
        return None
    current_idx = range(end_idx - HOUR_BARS + 1, end_idx + 1)
    prior_idx = range(end_idx - DAY_BARS + 1, end_idx - HOUR_BARS + 1)
    current_records = flatten_records(trade_bins, candles, current_idx)
    prior_records = flatten_records(trade_bins, candles, prior_idx)
    current_buy = sum(x[3] for x in current_records if x[1] == "buy")
    current_sell = sum(x[3] for x in current_records if x[1] == "sell")
    current_count = len(current_records)
    current_notional = current_buy + current_sell
    prior_sizes = [x[3] for x in prior_records]
    large_threshold = percentile(prior_sizes, 0.95)
    large_notional = (sum(x[3] for x in current_records if x[3] > large_threshold)
                      if large_threshold is not None else None)

    baseline_end = end_idx - DAY_BARS
    baseline_idx = range(baseline_end - HOUR_BARS + 1, baseline_end + 1)
    baseline_records = flatten_records(trade_bins, candles, baseline_idx)
    base_buy = sum(x[3] for x in baseline_records if x[1] == "buy")
    base_sell = sum(x[3] for x in baseline_records if x[1] == "sell")
    base_count = len(baseline_records)
    base_prior_idx = range(baseline_end - DAY_BARS + 1, baseline_end - HOUR_BARS + 1)
    base_prior_records = flatten_records(trade_bins, candles, base_prior_idx)
    base_threshold = percentile([x[3] for x in base_prior_records], 0.95)
    base_large = (sum(x[3] for x in baseline_records if x[3] > base_threshold)
                  if base_threshold is not None else None)

    def order_sums(indices):
        keys = ("placed_buy", "placed_sell", "cancel_buy", "cancel_sell")
        totals = {k: 0.0 for k in keys}
        places = cancels = 0
        for j in indices:
            row = order_bins.get(candles[j]["time"], {})
            for k in keys:
                totals[k] += row.get(k, 0.0)
            places += row.get("place_count", 0)
            cancels += row.get("cancel_count", 0)
        gross = sum(totals.values())
        signed = totals["placed_buy"] - totals["placed_sell"] - totals["cancel_buy"] + totals["cancel_sell"]
        cancel_total = totals["cancel_buy"] + totals["cancel_sell"]
        directional_cancel = (totals["cancel_sell"] - totals["cancel_buy"]) * direction
        return {
            "obi": max(0.0, direction * signed / gross) if gross > 0 else None,
            "liquidity_pulling": max(0.0, directional_cancel / cancel_total) if cancel_total > 0 else None,
            "order_gross": gross, "placements": places, "cancellations": cancels,
        }

    current_orders = order_sums(current_idx)
    base_orders = order_sums(baseline_idx)
    current_cvd = max(0.0, direction * (current_buy - current_sell))
    base_cvd = max(0.0, direction * (base_buy - base_sell))
    aligned = current_buy if direction > 0 else current_sell
    opposed = current_sell if direction > 0 else current_buy
    base_aligned = base_buy if direction > 0 else base_sell
    base_opposed = base_sell if direction > 0 else base_buy
    bs_ratio = (aligned / opposed) if opposed > 0 else None
    base_bs_ratio = (base_aligned / base_opposed) if base_opposed > 0 else None
    current_volume = sum(candles[j]["volume"] for j in current_idx)
    base_volume = sum(candles[j]["volume"] for j in baseline_idx)
    current_vpin = vpin(current_records)
    base_vpin = vpin(baseline_records)
    current_atr = atr14(candles, end_idx)
    base_atr = atr14(candles, baseline_end)

    return {
        "large_trade_volume": large_notional,
        "cvd": current_cvd,
        "order_book_imbalance": current_orders["obi"],
        "liquidity_pulling": current_orders["liquidity_pulling"],
        "buy_sell_volume_ratio": bs_ratio,
        "trade_count_delta": float(current_count),
        "rvol": current_volume,
        "open_interest_delta": None,
        "vpin": current_vpin,
        "atr_expansion": current_atr,
        "baseline_large_trade_volume": base_large,
        "baseline_cvd": base_cvd,
        "baseline_order_book_imbalance": base_orders["obi"],
        "baseline_liquidity_pulling": base_orders["liquidity_pulling"],
        "baseline_buy_sell_volume_ratio": base_bs_ratio,
        "baseline_trade_count_delta": float(base_count),
        "baseline_rvol": base_volume,
        "baseline_open_interest_delta": None,
        "baseline_vpin": base_vpin,
        "baseline_atr_expansion": base_atr,
        "buy_notional": current_buy, "sell_notional": current_sell,
        "trade_count": current_count, "order_gross": current_orders["order_gross"],
        "order_placements": current_orders["placements"],
        "order_cancellations": current_orders["cancellations"],
    }


def score_row(values):
    ratios = {}
    for name in WEIGHTS:
        ratios[name] = safe_ratio(values.get(name), values.get("baseline_" + name))
    weighted = sum(WEIGHTS[k] * ratios[k] for k in WEIGHTS
                   if ratios[k] is not None)
    used_weight = sum(WEIGHTS[k] for k in WEIGHTS if ratios[k] is not None)
    score_available = (100.0 * weighted / used_weight) if used_weight >= 0.70 else None
    return ratios, score_available, (100.0 * weighted), used_weight


def fetch_symbol_data(symbol, windows, trade_windows=None):
    candles = {}
    trades = []
    orders = []
    status = {"execution_pages": 0, "execution_trades": 0, "execution_truncated": False,
              "order_pages": 0, "order_events": 0, "order_truncated": False}
    trade_windows = windows if trade_windows is None else trade_windows
    with httpx.Client(timeout=25, headers=HEADERS) as client:
        for left, right in merge_windows(windows):
            rows = core.fetch_candles(client, symbol, left // 1000, right // 1000)
            for row in rows:
                candles[row["time"]] = row
        for left, right in merge_windows(trade_windows):
            trows, ts = core.fetch_executions(client, symbol, left, right)
            orows, os = core.fetch_order_events(client, symbol, left, right)
            trades.extend(trows); orders.extend(orows)
            status["execution_pages"] += ts["pages"]
            status["execution_trades"] += ts["trades"]
            status["execution_truncated"] = status["execution_truncated"] or ts["truncated"]
            status["order_pages"] += os["pages"]
            status["order_events"] += os["events"]
            status["order_truncated"] = status["order_truncated"] or os["truncated"]
            time.sleep(0.05)
    tdedup = {(x[0], x[1], x[2], x[3]): x for x in trades}
    odedup = {(x[0], x[1], x[2], x[3], x[4]): x for x in orders}
    return symbol, sorted(candles.values(), key=lambda x: x["time"]), aggregate_trades(list(tdedup.values())), aggregate_orders(list(odedup.values())), status


def build_event_rows(event, candles, trade_bins, order_bins):
    if len(candles) < 600:
        return []
    by_time = {x["time"]: i for i, x in enumerate(candles)}
    rows = []
    event_time = event["event_time_ms"]
    direction = 1 if event["direction"] == "up" else -1
    left = int(event.get("window_start_ms", event_time - PRE_EVENT_MS))
    right = int(event.get("window_end_ms", event_time))
    for i, bar in enumerate(candles):
        ts = bar["time"]
        if ts < left or ts > right or i < 576 or i + 144 >= len(candles):
            continue
        if any(candles[j]["time"] - candles[j - 1]["time"] != BAR_MS
               for j in range(i - 575, i + 1)):
            continue
        current = hour_values(candles, trade_bins, order_bins, i, direction)
        if current is None:
            continue
        ratios, score_available, score_full, used_weight = score_row(current)
        if not ratios or sum(v is not None for v in ratios.values()) < 4:
            continue
        past3_idx = i - 36
        past3 = bar["close"] / candles[past3_idx]["close"] - 1 if candles[past3_idx]["close"] else None
        stage_move = direction * past3 if past3 is not None else None
        stage = ("counter_move" if stage_move is not None and stage_move < 0 else
                 "0_2pct" if stage_move is not None and stage_move <= 0.02 else
                 "2_5pct" if stage_move is not None and stage_move <= 0.05 else "over_5pct")
        hit, ambiguous, minutes = core.future_label(candles, i, direction, 144)
        if ambiguous:
            continue
        daily_open = event.get("daily_open")
        daily_directional_move_pct = (
            direction * (bar["close"] / float(daily_open) - 1.0) * 100.0
            if daily_open not in (None, 0, "0") else None
        )
        directional_excursion_pct = (
            direction * ((bar["high"] if direction > 0 else bar["low"]) / float(daily_open) - 1.0) * 100.0
            if daily_open not in (None, 0, "0") else None
        )
        row = {
            "symbol": event["symbol"], "direction": event["direction"],
            "timestamp_ms": ts, "event_time_ms": event_time,
            "event_phase": "before" if ts < event_time else "at" if ts == event_time else "after",
            "sample_type": event["sample_type"], "event_id": event["event_id"],
            "tehran_date": event.get("tehran_date"), "market_regime": event.get("market_regime"),
            "daily_return_pct": event.get("daily_return_pct"),
            "day_start_ms": event.get("day_start_ms"),
            "move_start_ms": event.get("move_start_ms"),
            "first_2pct_ms": event.get("first_2pct_ms"),
            "first_5pct_ms": event.get("first_5pct_ms"),
            "window_start_ms": event.get("window_start_ms"),
            "window_end_ms": event.get("window_end_ms"),
            "matched_case_event_id": event.get("matched_case_event_id"),
            "daily_open": daily_open,
            "daily_directional_move_pct": daily_directional_move_pct,
            "daily_directional_excursion_pct": directional_excursion_pct,
            "initial_move_stage": stage, "directional_move_3h": stage_move,
            "hit_12h": hit, "minutes_to_hit_12h": minutes,
            "score_available_9_pct": score_available,
            "score_10_weight_contribution_pct": score_full,
            "indicator_weight_coverage_pct": 100.0 * used_weight,
            "indicators_available": sum(v is not None for v in ratios.values()),
            "indicators_passed": None,
            "passed_indicators": "",
        }
        row.update(current)
        for key, value in ratios.items():
            row[key + "_ratio"] = value
        rows.append(row)
    return rows


def add_pass_thresholds(rows):
    event_times = sorted({x["event_time_ms"] for x in rows})
    if len(event_times) < 4:
        raise RuntimeError("Too few independent event timestamps for a purged train/test split")
    cutoff = event_times[max(1, min(len(event_times) - 2, int(len(event_times) * 0.70)))]
    purge_ms = 12 * 3_600_000
    train = [x for x in rows if x["event_time_ms"] < cutoff - purge_ms]
    test = [x for x in rows if x["event_time_ms"] >= cutoff + purge_ms]
    if not train or not test:
        raise RuntimeError("Purged event-level split left an empty training or test set")
    thresholds = {}
    global_thresholds = {}
    score_thresholds = {}
    for direction in ("up", "down"):
        global_thresholds[direction] = {}
        for indicator in WEIGHTS:
            vals = [x.get(indicator + "_ratio") for x in train if x["direction"] == direction]
            global_thresholds[direction][indicator] = percentile(vals, 0.80)
        scores = [x.get("score_available_9_pct") for x in train
                  if x["direction"] == direction and x.get("score_available_9_pct") is not None]
        score_thresholds[direction] = percentile(scores, 0.90)
    for symbol in sorted({x["symbol"] for x in rows}):
        for direction in ("up", "down"):
            subset = [x for x in train if x["symbol"] == symbol and x["direction"] == direction]
            for indicator in WEIGHTS:
                vals = [x.get(indicator + "_ratio") for x in subset]
                thresholds[(symbol, direction, indicator)] = (
                    percentile(vals, 0.80) if len([v for v in vals if v is not None]) >= 20
                    else global_thresholds[direction][indicator]
                )
    for row in rows:
        passed = []
        for indicator in WEIGHTS:
            value = row.get(indicator + "_ratio")
            threshold = thresholds.get((row["symbol"], row["direction"], indicator))
            if value is not None and threshold is not None and value >= threshold:
                passed.append(indicator)
        row["indicators_passed"] = len(passed)
        row["passed_indicators"] = "|".join(passed)
    return {"train_cutoff_event_ms": cutoff, "purge_hours": 12,
            "test_start_event_ms": cutoff + purge_ms,
            "train_rows": len(train), "test_rows": len(test),
            "global_80th_percentile_thresholds": global_thresholds,
            "score_90th_percentile_thresholds": score_thresholds,
            "per_coin_direction_threshold_count": len(thresholds)}


def metric(subset, predicate):
    valid = [x for x in subset if x.get("hit_12h") is not None]
    signals = [x for x in valid if predicate(x)]
    hits = sum(bool(x["hit_12h"]) for x in signals)
    total_hits = sum(bool(x["hit_12h"]) for x in valid)
    return {
        "rows": len(valid), "signals": len(signals), "hits": hits,
        "precision": hits / len(signals) if signals else None,
        "recall": hits / total_hits if total_hits else None,
        "baseline_hit_rate": total_hits / len(valid) if valid else None,
        "lift": (hits / len(signals)) / (total_hits / len(valid))
                if signals and valid and total_hits else None,
    }


def summarize(rows, split_info):
    test = [x for x in rows if split_info["test_start_event_ms"] is not None
            and x["event_time_ms"] >= split_info["test_start_event_ms"]]
    result = {"split": split_info, "test_rows": len(test), "directions": {}}
    for direction in ("up", "down"):
        subset = [x for x in test if x["direction"] == direction and x["event_phase"] == "before"]
        direction_result = {
            "early_pre_event_rows": len(subset),
            "baseline": metric(subset, lambda _x: True),
            "score_top_decile": metric(subset, lambda x: x.get("score_available_9_pct") is not None
                                       and split_info["score_90th_percentile_thresholds"].get(direction) is not None
                                       and x["score_available_9_pct"] >=
                                       split_info["score_90th_percentile_thresholds"][direction]),
            "pass_count": {},
            "individual_indicators": {},
            "phase_comparison": {},
        }
        for k in range(1, 10):
            direction_result["pass_count"][str(k)] = metric(
                subset, lambda x, k=k: x.get("indicators_passed") is not None
                and x["indicators_passed"] >= k)
        for indicator in WEIGHTS:
            direction_result["individual_indicators"][indicator] = metric(
                subset, lambda x, indicator=indicator: x.get(indicator + "_ratio") is not None
                and x[indicator + "_ratio"] >=
                split_info["global_80th_percentile_thresholds"].get(direction, {}).get(indicator, float("inf")))
        for phase in ("before", "at", "after"):
            phase_rows = [x for x in test if x["direction"] == direction and x["event_phase"] == phase]
            direction_result["phase_comparison"][phase] = {
                "rows": len(phase_rows),
                "mean_score_available_9_pct": statistics.mean(
                    [x["score_available_9_pct"] for x in phase_rows if x["score_available_9_pct"] is not None]
                ) if any(x["score_available_9_pct"] is not None for x in phase_rows) else None,
                "mean_indicators_passed": statistics.mean(
                    [x["indicators_passed"] for x in phase_rows if x["indicators_passed"] is not None]
                ) if any(x["indicators_passed"] is not None for x in phase_rows) else None,
                "forward_12h": metric(phase_rows, lambda _x: True),
            }
        direction_result["pass_patterns"] = []
        patterns = defaultdict(lambda: {"rows": 0, "hits": 0})
        for x in subset:
            key = x.get("passed_indicators", "")
            patterns[key]["rows"] += 1
            patterns[key]["hits"] += int(bool(x.get("hit_12h")))
        for key, value in sorted(patterns.items(), key=lambda z: z[1]["rows"], reverse=True)[:30]:
            direction_result["pass_patterns"].append({
                "indicators": key.split("|") if key else [],
                "rows": value["rows"], "hits": value["hits"],
                "precision": value["hits"] / value["rows"] if value["rows"] else None,
            })
        result["directions"][direction] = direction_result
    return result


def write_csv(path, rows):
    if not rows:
        return
    fields = list(dict.fromkeys(k for row in rows for k in row.keys()))
    with path.open("w", newline="", encoding="utf-8") as f:
        writer = csv.DictWriter(f, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    report_path = SOURCE / "walk_forward_report.json"
    if not report_path.exists():
        raise FileNotFoundError(f"Missing prior workflow artifact: {report_path}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    events = load_events(report)
    if not events:
        raise RuntimeError("The source artifact contains no daily cases or matched controls")

    windows_by_symbol = defaultdict(list)
    trade_windows_by_symbol = defaultdict(list)
    for event in events:
        t = event["event_time_ms"]
        fetch_start = int(event.get("fetch_start_ms", t - FETCH_BACK_MS))
        fetch_end = int(event.get("fetch_end_ms", t + FETCH_FORWARD_MS))
        trade_end = int(event.get("trade_fetch_end_ms", event.get("window_end_ms", t)))
        windows_by_symbol[event["symbol"]].append((fetch_start, fetch_end))
        trade_windows_by_symbol[event["symbol"]].append((fetch_start, trade_end))
    core.MAX_EXECUTION_PAGES = 100
    data = {}
    coverage = {}
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {
            pool.submit(fetch_symbol_data, symbol, merge_windows(windows),
                        merge_windows(trade_windows_by_symbol[symbol])): symbol
            for symbol, windows in windows_by_symbol.items()
        }
        for job in as_completed(jobs):
            symbol = jobs[job]
            try:
                key, candles, trades, orders, status = job.result()
                data[key] = (candles, trades, orders)
                coverage[key] = status
                print(f"weighted replay data {key}: {status}", flush=True)
            except Exception as exc:
                coverage[symbol] = {"error": f"{type(exc).__name__}: {exc}"}
                print(f"weighted replay data failed {symbol}: {exc}", flush=True)

    all_rows = []
    for event in events:
        if event["symbol"] not in data:
            continue
        candles, trades, orders = data[event["symbol"]]
        fetch_start = int(event.get("fetch_start_ms", event["event_time_ms"] - FETCH_BACK_MS))
        fetch_end = int(event.get("fetch_end_ms", event["event_time_ms"] + FETCH_FORWARD_MS))
        event_candles = [x for x in candles if fetch_start <= x["time"] <= fetch_end]
        event_trades = {ts: row for ts, row in trades.items() if fetch_start <= ts <= fetch_end}
        event_orders = {ts: row for ts, row in orders.items() if fetch_start <= ts <= fetch_end}
        all_rows.extend(build_event_rows(event, event_candles, event_trades, event_orders))
    if not all_rows:
        raise RuntimeError("No complete event-centred weighted indicator rows were reconstructed")

    split_info = add_pass_thresholds(all_rows)
    summary = summarize(all_rows, split_info)
    summary.update({
        "method": "event-centred replay; event-level chronological 70/30 split with 12h purge; per-coin/direction 80th-percentile pass thresholds and training-only score decile threshold",
        "weights": WEIGHTS,
        "baseline": "same contract, same 1-hour clock window 24 hours earlier",
        "score_formula": "100 * sum(weight_i * current_i / prior_day_baseline_i); comparable available-indicator score is shown only when at least 70% of the total weight is observed and is normalized by observed weight",
        "available_weight_pct": round(AVAILABLE_WEIGHT * 100, 2),
        "minimum_score_coverage_pct": 70.0,
        "missing_indicator": "open_interest_delta",
        "missing_indicator_reason": "No timestamped historical public OI series was found for Kraken Futures; live ticker OI is not a valid historical substitute.",
        "proxy_limitations": {
            "order_book_imbalance": "historical signed placement/cancellation pressure proxy, not reconstructed L2 depth imbalance",
            "liquidity_pulling": "directional cancellation-share proxy from public order events",
            "large_trade_volume": "executed notional above the contract-specific trailing-24h 95th percentile",
            "vpin": "equal-volume trade buckets reconstructed from historical executions",
            "atr_expansion": "5m ATR(14) ratio versus same-hour previous-day ATR(14)",
        },
        "event_count": len(events),
        "symbols_with_data": len(data),
        "rows": len(all_rows),
        "data_coverage_by_symbol": coverage,
    })
    write_csv(OUT / "ten_indicator_weighted_rows.csv", all_rows)
    (OUT / "ten_indicator_weighted_summary.json").write_text(
        json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8")
    lines = [
        "# Weighted 10-indicator Kraken Futures replay",
        "",
        f"Events: {len(events)}; symbols with reconstructed data: {len(data)}; decision rows: {len(all_rows)}.",
        f"Available weight coverage: {AVAILABLE_WEIGHT * 100:.0f}% (OI Delta unavailable historically).",
        "",
        "## Fixed agreed weights",
        *[f"- {k}: {v * 100:.0f}%" for k, v in WEIGHTS.items()],
        "",
        "## Out-of-sample results",
        json.dumps(summary["directions"], indent=2),
        "",
        "## Data limitations",
        "- OI Delta is missing and is not fabricated from current ticker values.",
        "- Historical Order Book Imbalance and Liquidity Pulling are order-event proxies, not true historical L2 book snapshots.",
        "- All ratios compare each contract with its own same-hour prior-day baseline.",
        "- Pump and dump are evaluated separately; the score is not a production signal.",
    ]
    (OUT / "ten_indicator_weighted_report.md").write_text("\n".join(lines), encoding="utf-8")
    print(json.dumps({
        "events": len(events), "symbols": len(data), "rows": len(all_rows),
        "available_weight_pct": AVAILABLE_WEIGHT * 100,
        "test_summary": summary["directions"],
        "coverage": coverage,
    }, indent=2))


if __name__ == "__main__":
    main()
