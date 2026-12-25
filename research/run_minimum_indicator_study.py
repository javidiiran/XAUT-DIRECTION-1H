#!/usr/bin/env python3
"""Strict, event-level validation wrapper for the weighted Kraken pump/dump replay.

Keeps the agreed ten weights and the existing feature reconstruction, but:
- rejects old/incomplete discovery artifacts instead of silently testing controls only;
- recursively splits truncated executions/order-event windows;
- excludes a symbol if any required event window remains truncated;
- derives pass thresholds from training-only, pre-event, <=5% move observations;
- scores each event once (first qualifying timestamp), preventing repeated 5m rows
  from inflating precision/recall;
- selects candidate indicator counts/combinations on training events and validates
  those candidates on a purged chronological holdout.
"""
from __future__ import annotations

import csv
import json
import math
import statistics
import time
from collections import defaultdict
from itertools import combinations

import httpx
import sys
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research import ten_indicator_weighted_replay as base

BAR_MS = 300_000
MIN_SPLIT_MS = 15 * 60_000
CHUNK_MS = 24 * 3_600_000
PURGE_MS = 12 * 3_600_000
EARLY_STAGES = {"counter_move", "0_2pct", "2_5pct"}
INDICATORS = list(base.WEIGHTS)
ORIGINAL_LOAD_EVENTS = base.load_events
ORIGINAL_HOUR_VALUES = base.hour_values
ORIGINAL_BUILD_EVENT_ROWS = base.build_event_rows
ORIGINAL_MAIN = base.main
OI_BY_SYMBOL = {}
CURRENT_OI_SERIES = {}


def parse_open_interest_payload(payload):
    result = payload.get("result") or {}
    timestamps = result.get("timestamp") or []
    rows = result.get("data") or []
    parsed = {}
    for stamp, row in zip(timestamps, rows):
        try:
            if isinstance(row, dict):
                open_value = row.get("open", row.get("o"))
                close_value = row.get("close", row.get("c"))
            else:
                open_value, close_value = row[0], row[3]
            stamp = int(stamp)
            stamp_ms = stamp * 1000 if stamp < 10**12 else stamp
            open_value, close_value = float(open_value), float(close_value)
            if open_value > 0 and close_value > 0:
                parsed[stamp_ms] = {"open": open_value, "close": close_value}
        except (IndexError, KeyError, TypeError, ValueError):
            continue
    return parsed, bool(result.get("more", False))


def oi_features_for_timestamp(series, timestamp_ms):
    # The OI candle's close is only known after its hour ends. Use the last
    # completed hourly candle, never the still-forming current hour.
    hour_open_ms = ((int(timestamp_ms) // 3_600_000) - 1) * 3_600_000
    current = series.get(hour_open_ms)
    previous = series.get(hour_open_ms - 24 * 3_600_000)
    if not current or not previous or current["open"] <= 0 or previous["open"] <= 0:
        return None, None, None
    signed = current["close"] / current["open"] - 1.0
    baseline_signed = previous["close"] / previous["open"] - 1.0
    current_magnitude = abs(signed)
    baseline_magnitude = abs(baseline_signed)
    return current_magnitude, baseline_magnitude, signed


def fetch_open_interest_series(client, symbol, windows):
    merged = base.merge_windows(windows)
    if not merged:
        return {}, {"points": 0, "error": "no event windows"}
    url = (
        "https://futures.kraken.com/api/charts/v1/analytics/"
        + quote(symbol, safe="_") + "/open-interest"
    )
    parsed_all = {}
    errors = []
    more_any = False
    requests = 0
    for left, right in merged:
        try:
            payload = base.core.request_json(
                client, url,
                {"since": int(left // 1000), "to": int(right // 1000),
                 "interval": 3600, "count": 2000},
            )
            parsed, more = parse_open_interest_payload(payload)
            parsed_all.update(parsed)
            requests += 1
            more_any = more_any or more
            if more:
                errors.append(f"OI history truncated for {left}-{right}")
        except Exception as exc:
            errors.append(f"{left}-{right}: {type(exc).__name__}: {exc}")
    return parsed_all, {
        "points": len(parsed_all), "more": more_any, "requests": requests,
        "error": "; ".join(errors) if errors else None,
    }

def hour_values_with_oi(candles, trade_bins, order_bins, end_idx, direction):
    values = ORIGINAL_HOUR_VALUES(candles, trade_bins, order_bins, end_idx, direction)
    if values is None:
        return None
    current, baseline, signed = oi_features_for_timestamp(
        CURRENT_OI_SERIES, candles[end_idx]["time"]
    )
    values["open_interest_delta"] = current
    values["baseline_open_interest_delta"] = baseline
    values["open_interest_delta_signed"] = signed
    values["open_interest_delta_pct"] = signed
    return values


def build_event_rows_with_oi(event, candles, trade_bins, order_bins):
    global CURRENT_OI_SERIES
    CURRENT_OI_SERIES = OI_BY_SYMBOL.get(event["symbol"], {})
    rows = ORIGINAL_BUILD_EVENT_ROWS(event, candles, trade_bins, order_bins)
    for row in rows:
        # Keep the legacy field as an internal compatibility alias while
        # exposing the correctly named full-formula score in the output.
        row["score_available_10_pct"] = row.get("score_available_9_pct")
    return rows


def load_events_strict(report):
    up = report.get("daily_all_up_cases") or []
    down = report.get("daily_all_down_cases") or []
    if not up and not down:
        raise RuntimeError(
            "Discovery artifact has no daily_all_up_cases/daily_all_down_cases. "
            "Refusing to run a controls-only or top-five-only replay."
        )
    events = ORIGINAL_LOAD_EVENTS(report)
    case_events = sum(x["sample_type"] == "case" for x in events)
    if case_events != len(up) + len(down):
        raise RuntimeError("Discovery case count mismatch; refusing incomplete replay.")

    windows = report.get("event_windows") or []
    by_id = {x.get("event_id"): x for x in windows}
    missing = [x["event_id"] for x in events if x["event_id"] not in by_id]
    if missing:
        raise RuntimeError(
            f"{len(missing)} case/control samples have no exact 0.5%-to-5% window; "
            "refusing broad fallback downloads."
        )
    required = (
        "move_start_ms", "first_2pct_ms", "first_5pct_ms",
        "window_start_ms", "window_end_ms", "fetch_start_ms", "fetch_end_ms",
    )
    for event in events:
        window = by_id[event["event_id"]]
        absent = [key for key in required if window.get(key) in (None, "")]
        if absent:
            raise RuntimeError(f"Event {event['event_id']} lacks window fields: {absent}")
        event.update(window)
        if int(event["fetch_start_ms"]) >= int(event["window_start_ms"]):
            raise RuntimeError(f"Event {event['event_id']} has no 48h indicator warm-up.")
        if int(event["fetch_end_ms"]) < int(event["window_end_ms"]) + 12 * 3_600_000:
            raise RuntimeError(f"Event {event['event_id']} has no 12h forward outcome window.")
    return events

def _collect_with_split(fetcher, start_ms, end_ms, symbol, kind):
    rows, stat = fetcher(symbol, start_ms, end_ms)
    if not stat.get("truncated"):
        return rows, stat, []
    if end_ms - start_ms <= MIN_SPLIT_MS:
        return [], stat, [(start_ms, end_ms, kind)]
    midpoint = (start_ms + end_ms) // 2
    left_rows, left_stat, left_bad = _collect_with_split(
        fetcher, start_ms, midpoint, symbol, kind
    )
    right_rows, right_stat, right_bad = _collect_with_split(
        fetcher, midpoint, end_ms, symbol, kind
    )
    combined = {
        "pages": left_stat.get("pages", 0) + right_stat.get("pages", 0),
        "trades": left_stat.get("trades", 0) + right_stat.get("trades", 0),
        "events": left_stat.get("events", 0) + right_stat.get("events", 0),
        "truncated": bool(left_bad or right_bad),
        "split_retries": 1 + left_stat.get("split_retries", 0) + right_stat.get("split_retries", 0),
    }
    return left_rows + right_rows, combined, left_bad + right_bad


def fetch_symbol_data_complete(symbol, windows, trade_windows=None, include_raw_records=False, oi_windows=None):
    candles = {}
    trades = []
    orders = []
    trade_windows = windows if trade_windows is None else trade_windows
    oi_windows = trade_windows if oi_windows is None else oi_windows
    status = {
        "candle_windows": len(base.merge_windows(windows)),
        "trade_order_windows": len(base.merge_windows(trade_windows)),
        "open_interest_windows": len(base.merge_windows(oi_windows)),
        "execution_pages": 0, "execution_trades": 0, "execution_truncated": False,
        "order_pages": 0, "order_events": 0, "order_truncated": False,
        "candle_points": 0, "candle_gaps_over_5m": 0,
        "chunks": 0, "split_retries": 0, "failed_chunks": [],
    }
    core = base.core
    with httpx.Client(timeout=30, headers=base.HEADERS) as client:
        for left, right in base.merge_windows(windows):
            cursor = left
            while cursor < right:
                chunk_end = min(cursor + CHUNK_MS, right)
                candle_rows = core.fetch_candles(
                    client, symbol, cursor // 1000, chunk_end // 1000
                )
                for row in candle_rows:
                    candles[row["time"]] = row
                status["chunks"] += 1
                cursor = chunk_end

        for left, right in base.merge_windows(trade_windows):
            cursor = left
            while cursor < right:
                chunk_end = min(cursor + CHUNK_MS, right)
                trows, ts, tbad = _collect_with_split(
                    lambda sym, a, b: core.fetch_executions(client, sym, a, b),
                    cursor, chunk_end, symbol, "executions",
                )
                orows, os, obad = _collect_with_split(
                    lambda sym, a, b: core.fetch_order_events(client, sym, a, b),
                    cursor, chunk_end, symbol, "orders",
                )
                trades.extend(trows)
                orders.extend(orows)
                status["execution_pages"] += ts.get("pages", 0)
                status["execution_trades"] += len(trows)
                status["execution_truncated"] |= bool(tbad)
                status["order_pages"] += os.get("pages", 0)
                status["order_events"] += len(orows)
                status["order_truncated"] |= bool(obad)
                status["failed_chunks"].extend(tbad + obad)
                status["split_retries"] += ts.get("split_retries", 0) + os.get("split_retries", 0)
                status["chunks"] += 1
                cursor = chunk_end
                time.sleep(0.02)

        oi_series, oi_status = fetch_open_interest_series(client, symbol, oi_windows)
        OI_BY_SYMBOL[symbol] = oi_series
        status["open_interest_points"] = len(oi_series)
        status["open_interest_more"] = oi_status.get("more", False)
        if oi_status.get("error"):
            status["open_interest_error"] = oi_status["error"]

    ordered_candles = sorted(candles.values(), key=lambda x: x["time"])
    status["candle_points"] = len(ordered_candles)
    status["candle_gaps_over_5m"] = 0
    for left, right in base.merge_windows(windows):
        interval_rows = [x for x in ordered_candles if left <= x["time"] <= right]
        status["candle_gaps_over_5m"] += sum(
            1 for a, b in zip(interval_rows, interval_rows[1:])
            if b["time"] - a["time"] > BAR_MS
        )
    if status["failed_chunks"]:
        # Preserve every successful candle/trade/order/OI record even when
        # one sub-window remains truncated. Coverage still marks this symbol
        # incomplete, and the checkpoint layer retries that partition later.
        status["excluded_reason"] = "historical executions/order events remained truncated after 15-minute splitting"

    trade_dedup = {(x[0], x[1], x[2], x[3]): x for x in trades}
    order_dedup = {(x[0], x[1], x[2], x[3], x[4]): x for x in orders}
    raw_trades = list(trade_dedup.values())
    raw_orders = list(order_dedup.values())
    result = (
        symbol, ordered_candles,
        base.aggregate_trades(raw_trades),
        base.aggregate_orders(raw_orders),
        status,
    )
    if include_raw_records:
        return (*result, raw_trades, raw_orders)
    return result

def early_row(row):
    stage = row.get("initial_move_stage")
    move = row.get("directional_move_3h")
    if stage not in EARLY_STAGES or move is None:
        return False
    if stage == "counter_move":
        return -0.02 <= float(move) < 0
    return 0 <= float(move) <= 0.05


def add_training_only_thresholds(rows):
    event_times = sorted({int(x["event_time_ms"]) for x in rows})
    if len(event_times) < 4:
        raise RuntimeError("Too few independent event timestamps for purged train/test.")
    cutoff = event_times[max(1, min(len(event_times) - 2, int(len(event_times) * 0.70)))]
    train = [
        x for x in rows
        if int(x["event_time_ms"]) < cutoff - PURGE_MS
        and x.get("event_phase") == "before" and early_row(x)
    ]
    test_start = cutoff + PURGE_MS
    test = [x for x in rows if int(x["event_time_ms"]) >= test_start]
    if not train or not test:
        raise RuntimeError("Purged pre-event train/test split is empty.")

    thresholds = {}
    global_thresholds = {}
    score_thresholds = {}
    for direction in ("up", "down"):
        global_thresholds[direction] = {
            name: base.percentile(
                [x.get(name + "_ratio") for x in train if x["direction"] == direction], 0.80
            )
            for name in INDICATORS
        }
        scores = [
            x.get("score_available_9_pct") for x in train
            if x["direction"] == direction and x.get("score_available_9_pct") is not None
        ]
        score_thresholds[direction] = base.percentile(scores, 0.90)

    symbols = sorted({x["symbol"] for x in rows})
    for symbol in symbols:
        for direction in ("up", "down"):
            subset = [x for x in train if x["symbol"] == symbol and x["direction"] == direction]
            for name in INDICATORS:
                vals = [x.get(name + "_ratio") for x in subset]
                valid = [v for v in vals if v is not None]
                thresholds[(symbol, direction, name)] = (
                    base.percentile(valid, 0.80) if len(valid) >= 20
                    else global_thresholds[direction][name]
                )

    for row in rows:
        passed = []
        for name in INDICATORS:
            value = row.get(name + "_ratio")
            threshold = thresholds.get((row["symbol"], row["direction"], name))
            if value is not None and threshold is not None and value >= threshold:
                passed.append(name)
        row["indicators_passed"] = len(passed)
        row["passed_indicators"] = "|".join(passed)

    return {
        "train_cutoff_event_ms": cutoff,
        "purge_hours": 12,
        "test_start_event_ms": test_start,
        "train_rows": len(train),
        "test_rows": len(test),
        "train_events": len({x["event_id"] for x in train}),
        "test_events": len({x["event_id"] for x in test}),
        "global_80th_percentile_thresholds": global_thresholds,
        "score_90th_percentile_thresholds": score_thresholds,
        "per_coin_direction_threshold_count": len(thresholds),
        "threshold_population": "training-only, pre-event, counter-move no worse than -2%, and 0-5% directional progress",
    }


def first_per_event(rows, predicate=lambda _x: True):
    grouped = defaultdict(list)
    for row in rows:
        if predicate(row):
            grouped[row["event_id"]].append(row)
    return [
        min(group, key=lambda x: int(x["timestamp_ms"]))
        for group in grouped.values()
    ]


def event_metric(signals, baseline):
    baseline_hits = sum(bool(x.get("hit_12h")) for x in baseline)
    hits = sum(bool(x.get("hit_12h")) for x in signals)
    precision = hits / len(signals) if signals else None
    base_rate = baseline_hits / len(baseline) if baseline else None
    return {
        "events": len(baseline),
        "signals": len(signals),
        "hits": hits,
        "baseline_hits": baseline_hits,
        "precision": precision,
        "recall": hits / baseline_hits if baseline_hits else None,
        "baseline_hit_rate": base_rate,
        "lift": precision / base_rate if precision is not None and base_rate else None,
    }


def _train_candidate_minimum(train_rows, direction):
    baseline = first_per_event(train_rows)
    for k in range(1, len(INDICATORS) + 1):
        selected = first_per_event(train_rows, lambda x, k=k: x.get("indicators_passed", 0) >= k)
        m = event_metric(selected, baseline)
        if m["signals"] >= 30 and (m["lift"] or 0) >= 1.15 and (m["recall"] or 0) >= 0.02:
            return k
    return None


def _combination_metrics(rows, baseline, names):
    wanted = set(names)
    selected = first_per_event(
        rows,
        lambda x: wanted.issubset(set(filter(None, x.get("passed_indicators", "").split("|")))),
    )
    return event_metric(selected, baseline)


def summarize_event_level(rows, split_info):
    test_start = int(split_info["test_start_event_ms"])
    cutoff = int(split_info["train_cutoff_event_ms"])
    train_all = [
        x for x in rows
        if int(x["event_time_ms"]) < cutoff - PURGE_MS
        and x.get("event_phase") == "before" and early_row(x)
    ]
    test_all = [
        x for x in rows
        if int(x["event_time_ms"]) >= test_start
        and x.get("event_phase") == "before" and early_row(x)
    ]
    result = {
        "split": split_info,
        "test_rows_all_phases": sum(int(x["event_time_ms"]) >= test_start for x in rows),
        "metric_unit": "one first qualifying alert per independent event_id; repeated 5-minute rows do not inflate sample size",
        "early_discovery_definition": "pre-event only; counter-move limited to -2% and directional progress limited to +5%",
        "minimum_count_rule": "candidate K is selected on training only: at least 30 event alerts, lift >=1.15, recall >=2%; its holdout result is reported separately",
        "directions": {},
    }

    for direction in ("up", "down"):
        tr = [x for x in train_all if x["direction"] == direction]
        te = [x for x in test_all if x["direction"] == direction]
        train_baseline = first_per_event(tr)
        test_baseline = first_per_event(te)
        direction_result = {
            "train_events": len(train_baseline),
            "test_events": len(test_baseline),
            "train_baseline": event_metric(train_baseline, train_baseline),
            "baseline": event_metric(test_baseline, test_baseline),
            "pass_count": {},
            "individual_indicators": {},
            "score_top_decile": {},
            "stage_comparison": {},
            "pass_patterns": [],
            "candidate_minimum_k_selected_on_train": _train_candidate_minimum(tr, direction),
            "train_selected_combinations": [],
            "holdout_selected_combinations": [],
        }

        for k in range(1, len(INDICATORS) + 1):
            train_signal = first_per_event(tr, lambda x, k=k: x.get("indicators_passed", 0) >= k)
            test_signal = first_per_event(te, lambda x, k=k: x.get("indicators_passed", 0) >= k)
            direction_result["pass_count"][str(k)] = {
                "train": event_metric(train_signal, train_baseline),
                "test": event_metric(test_signal, test_baseline),
            }

        for name in INDICATORS:
            threshold = split_info["global_80th_percentile_thresholds"][direction].get(name)
            train_signal = first_per_event(
                tr, lambda x, name=name, threshold=threshold:
                threshold is not None and x.get(name + "_ratio") is not None
                and x[name + "_ratio"] >= threshold
            )
            test_signal = first_per_event(
                te, lambda x, name=name, threshold=threshold:
                threshold is not None and x.get(name + "_ratio") is not None
                and x[name + "_ratio"] >= threshold
            )
            direction_result["individual_indicators"][name] = {
                "train": event_metric(train_signal, train_baseline),
                "test": event_metric(test_signal, test_baseline),
            }

        score_threshold = split_info["score_90th_percentile_thresholds"].get(direction)
        for label, subset, baseline in (
            ("train", tr, train_baseline), ("test", te, test_baseline)
        ):
            selected = first_per_event(
                subset, lambda x: score_threshold is not None
                and x.get("score_available_9_pct") is not None
                and x["score_available_9_pct"] >= score_threshold
            )
            direction_result["score_top_decile"][label] = event_metric(selected, baseline)

        for stage in ("counter_move", "0_2pct", "2_5pct"):
            stage_tr = [x for x in tr if x.get("initial_move_stage") == stage]
            stage_te = [x for x in te if x.get("initial_move_stage") == stage]
            btr, bte = first_per_event(stage_tr), first_per_event(stage_te)
            direction_result["stage_comparison"][stage] = {
                "train_baseline": event_metric(btr, btr),
                "test_baseline": event_metric(bte, bte),
                "pass_count": {},
            }
            for k in range(1, len(INDICATORS) + 1):
                str_ = first_per_event(stage_tr, lambda x, k=k: x.get("indicators_passed", 0) >= k)
                ste = first_per_event(stage_te, lambda x, k=k: x.get("indicators_passed", 0) >= k)
                direction_result["stage_comparison"][stage]["pass_count"][str(k)] = {
                    "train": event_metric(str_, btr),
                    "test": event_metric(ste, bte),
                }

        # Rank combinations on training events only; evaluate the selected list once on holdout.
        ranked = []
        for size in range(1, 6):
            for combo in combinations(INDICATORS, size):
                m = _combination_metrics(tr, train_baseline, combo)
                if m["signals"] >= 20 and m["lift"] is not None:
                    ranked.append({"indicators": list(combo), "count": size, "train": m})
        ranked.sort(
            key=lambda x: (x["train"]["lift"], x["train"]["precision"] or 0,
                           x["train"]["signals"]), reverse=True
        )
        for item in ranked[:20]:
            test_m = _combination_metrics(te, test_baseline, item["indicators"])
            direction_result["train_selected_combinations"].append(item)
            direction_result["holdout_selected_combinations"].append({
                "indicators": item["indicators"],
                "count": item["count"],
                "train": item["train"],
                "test": test_m,
            })

        # Exact co-occurring indicator sets at the first event-level alert.
        first_any = first_per_event(te, lambda x: x.get("indicators_passed", 0) >= 1)
        patterns = defaultdict(list)
        for row in first_any:
            patterns[row.get("passed_indicators", "")].append(row)
        for pattern, selected in sorted(patterns.items(), key=lambda kv: len(kv[1]), reverse=True)[:30]:
            direction_result["pass_patterns"].append({
                "indicators": pattern.split("|") if pattern else [],
                "events": len(selected),
                "hits": sum(bool(x.get("hit_12h")) for x in selected),
                "precision": sum(bool(x.get("hit_12h")) for x in selected) / len(selected),
            })

        result["directions"][direction] = direction_result

    # Compact CSVs for direct review.
    pass_rows = []
    combo_rows = []
    for direction, data in result["directions"].items():
        for k, metrics in data["pass_count"].items():
            pass_rows.append({
                "direction": direction, "minimum_pass_count": k,
                "train_signals": metrics["train"]["signals"],
                "train_precision": metrics["train"]["precision"],
                "train_recall": metrics["train"]["recall"],
                "train_lift": metrics["train"]["lift"],
                "test_signals": metrics["test"]["signals"],
                "test_precision": metrics["test"]["precision"],
                "test_recall": metrics["test"]["recall"],
                "test_lift": metrics["test"]["lift"],
            })
        for item in data["holdout_selected_combinations"]:
            combo_rows.append({
                "direction": direction, "indicator_count": item["count"],
                "indicators": "|".join(item["indicators"]),
                "train_precision": item["train"]["precision"],
                "train_lift": item["train"]["lift"],
                "test_signals": item["test"]["signals"],
                "test_precision": item["test"]["precision"],
                "test_recall": item["test"]["recall"],
                "test_lift": item["test"]["lift"],
            })
    base.write_csv(base.OUT / "event_level_minimum_indicator_counts.csv", pass_rows)
    base.write_csv(base.OUT / "train_selected_holdout_combinations.csv", combo_rows)
    return result



def write_early_move_outputs(output_dir):
    """Write event-by-event 0.5%-to-5% paths plus one hour of pre-move context."""
    source = output_dir / "ten_indicator_weighted_rows.csv"
    if not source.exists():
        return {"events_total": 0, "events_complete": 0, "rows": 0}
    grouped = defaultdict(list)
    with source.open(newline="", encoding="utf-8") as handle:
        for row in csv.DictReader(handle):
            if row.get("sample_type") == "case" and row.get("daily_open") and row.get("day_start_ms"):
                grouped[row["event_id"]].append(row)

    family = {
        "large_trade_volume": "activity",
        "trade_count_delta": "activity",
        "rvol": "activity",
        "cvd": "order_flow",
        "buy_sell_volume_ratio": "order_flow",
        "vpin": "order_flow",
        "order_book_imbalance": "liquidity_order_event_proxy",
        "liquidity_pulling": "liquidity_order_event_proxy",
        "open_interest_delta": "derivatives",
        "atr_expansion": "price_response_context",
    }
    raw_rows = []
    stage_rows = []
    coverage_rows = []
    ratio_columns = list(INDICATORS)
    for event_id, event_rows in grouped.items():
        event_rows.sort(key=lambda x: int(x["timestamp_ms"]))
        first = event_rows[0]
        direction = 1 if first["direction"] == "up" else -1
        day_start = int(float(first["day_start_ms"]))
        start_row = next((
            row for row in event_rows
            if int(row["timestamp_ms"]) >= day_start
            and row.get("daily_directional_move_pct") not in ("", None)
            and float(row["daily_directional_move_pct"]) >= 0.5
        ), None)
        end_row = None
        if start_row:
            start_ms = int(start_row["timestamp_ms"])
            end_row = next((
                row for row in event_rows
                if int(row["timestamp_ms"]) >= start_ms
                and row.get("daily_directional_excursion_pct") not in ("", None)
                and float(row["daily_directional_excursion_pct"]) >= 5.0
            ), None)
        if not start_row or not end_row:
            coverage_rows.append({
                "event_id": event_id, "symbol": first["symbol"],
                "direction": first["direction"], "tehran_date": first.get("tehran_date"),
                "daily_return_pct": first.get("daily_return_pct"),
                "status": "missing_move_start" if not start_row else "missing_5pct_touch",
                "observations": len(event_rows),
            })
            continue

        start_ms = int(start_row["timestamp_ms"])
        end_ms = int(end_row["timestamp_ms"])
        move_duration = max(0.0, (end_ms - start_ms) / 60_000)
        selected = [
            row for row in event_rows
            if start_ms - 60 * 60_000 <= int(row["timestamp_ms"]) <= end_ms
        ]
        for row in selected:
            move_pct = float(row["daily_directional_move_pct"])
            ts = int(row["timestamp_ms"])
            phase = (
                "pre_move_60m" if ts < start_ms
                else "move_0_2pct" if move_pct <= 2.0
                else "move_2_5pct"
            )
            raw_rows.append({
                **row,
                "early_window_phase": phase,
                "move_start_ms": start_ms,
                "first_5pct_touch_ms": end_ms,
                "minutes_from_move_start": round((ts - start_ms) / 60_000, 2),
                "minutes_to_5pct_touch": round((end_ms - ts) / 60_000, 2),
                "move_duration_minutes": round(move_duration, 2),
            })

        for stage in ("pre_move_60m", "move_0_2pct", "move_2_5pct"):
            stage_group = [row for row in raw_rows[-len(selected):] if row["early_window_phase"] == stage]
            if not stage_group:
                continue
            for indicator in ratio_columns:
                key = indicator + "_ratio"
                values = []
                for row in stage_group:
                    try:
                        value = float(row.get(key, ""))
                        if math.isfinite(value):
                            values.append(value)
                    except (TypeError, ValueError):
                        pass
                if not values:
                    continue
                stage_rows.append({
                    "event_id": event_id, "symbol": first["symbol"],
                    "direction": first["direction"], "tehran_date": first.get("tehran_date"),
                    "daily_return_pct": first.get("daily_return_pct"),
                    "move_start_ms": start_ms, "first_5pct_touch_ms": end_ms,
                    "move_duration_minutes": round(move_duration, 2),
                    "stage": stage, "feature": indicator,
                    "feature_family": family.get(indicator, "other"),
                    "observations": len(values),
                    "first_ratio": values[0], "last_ratio": values[-1],
                    "median_ratio": statistics.median(values),
                    "min_ratio": min(values), "max_ratio": max(values),
                    "delta_ratio": values[-1] - values[0],
                    "windows_above_baseline": sum(value > 1.0 for value in values),
                    "windows_above_baseline_pct": round(
                        100.0 * sum(value > 1.0 for value in values) / len(values), 2
                    ),
                })
        coverage_rows.append({
            "event_id": event_id, "symbol": first["symbol"],
            "direction": first["direction"], "tehran_date": first.get("tehran_date"),
            "daily_return_pct": first.get("daily_return_pct"),
            "status": "complete", "move_start_ms": start_ms,
            "first_5pct_touch_ms": end_ms,
            "move_duration_minutes": round(move_duration, 2),
            "observations": len(selected),
        })

    def write_rows(filename, rows, fallback_fields):
        path = output_dir / filename
        fields = list(rows[0]) if rows else fallback_fields
        with path.open("w", newline="", encoding="utf-8") as handle:
            writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
            writer.writeheader()
            writer.writerows(rows)

    write_rows("event_early_move_0_5pct.csv", raw_rows, [
        "event_id", "symbol", "direction", "timestamp_ms", "early_window_phase"
    ])
    write_rows("event_early_move_feature_stages.csv", stage_rows, [
        "event_id", "symbol", "direction", "stage", "feature", "feature_family",
        "observations", "first_ratio", "last_ratio", "median_ratio", "max_ratio"
    ])
    write_rows("event_early_move_coverage.csv", coverage_rows, [
        "event_id", "symbol", "direction", "status", "observations"
    ])
    return {
        "events_total": len(grouped),
        "events_complete": sum(x["status"] == "complete" for x in coverage_rows),
        "events_incomplete": sum(x["status"] != "complete" for x in coverage_rows),
        "raw_early_rows": len(raw_rows),
        "feature_stage_rows": len(stage_rows),
    }


def main():
    base.load_events = load_events_strict
    base.fetch_symbol_data = fetch_symbol_data_complete
    base.add_pass_thresholds = add_training_only_thresholds
    base.summarize = summarize_event_level
    base.hour_values = hour_values_with_oi
    base.build_event_rows = build_event_rows_with_oi
    base.AVAILABLE_WEIGHT = sum(base.WEIGHTS.values())
    ORIGINAL_MAIN()
    early_move_coverage = write_early_move_outputs(base.OUT)

    summary_path = base.OUT / "ten_indicator_weighted_summary.json"
    if summary_path.exists():
        summary = json.loads(summary_path.read_text(encoding="utf-8"))
        coverage = summary.get("data_coverage_by_symbol", {})
        usable = [
            item for item in coverage.values()
            if isinstance(item, dict) and not item.get("error") and not item.get("excluded_reason")
        ]
        oi_symbols = sum(
            1 for item in usable if item.get("open_interest_points", 0) > 0
        )
        total_symbols = len(usable)
        row_path = base.OUT / "ten_indicator_weighted_rows.csv"
        oi_rows = total_rows = 0
        if row_path.exists():
            with row_path.open(newline="", encoding="utf-8") as handle:
                for row in csv.DictReader(handle):
                    total_rows += 1
                    if row.get("open_interest_delta_ratio") not in ("", None):
                        oi_rows += 1
        summary.update({
            "early_move_0_5pct_analysis": early_move_coverage,
            "early_move_definition": "first close at least 0.5% directionally from Tehran-day open through the first 5% intraday high/low touch; includes one hour of pre-move context",
            "historical_data_limitations": {
                "order_book": "public order placement/cancellation proxy only; no historical L2 depth replay",
                "funding": "historical funding series not reconstructed",
                "open_interest": "hourly Kraken analytics series where available; coverage reported below",
            },
            "symbols_with_data": total_symbols,
            "symbols_excluded_data_quality": len(coverage) - total_symbols,
            "available_weight_pct": 100.0,
            "missing_indicator": None,
            "missing_indicator_reason": None,
            "open_interest_source": "Kraken Futures charts analytics /open-interest, interval=3600",
            "open_interest_interval_seconds": 3600,
            "open_interest_symbols_with_data": oi_symbols,
            "open_interest_symbol_coverage_pct": (
                100.0 * oi_symbols / total_symbols if total_symbols else 0.0
            ),
            "open_interest_rows_with_ratio": oi_rows,
            "open_interest_row_coverage_pct": (
                100.0 * oi_rows / total_rows if total_rows else 0.0
            ),
            "open_interest_delta_definition": (
                "absolute fractional close-open change in the last completed 1h OI candle; "
                "compared with the same UTC hour one day earlier. Signed change is retained "
                "as a diagnostic. The current unfinished OI hour is never used."
            ),
        })
        summary_path.write_text(
            json.dumps(summary, indent=2, allow_nan=False), encoding="utf-8"
        )
        report_path = base.OUT / "ten_indicator_weighted_report.md"
        if report_path.exists():
            report = report_path.read_text(encoding="utf-8")
            report = report.replace(
                "Available weight coverage: 100% (OI Delta unavailable historically).",
                "Available weight coverage: 100% (historical 1h OI analytics included).",
            )
            report = report.replace(
                "- OI Delta is missing and is not fabricated from current ticker values.",
                "- OI Delta uses Kraken's historical 1h open-interest analytics; only completed hourly candles are used.",
            )
            report += (
                "\\n\\n## Historical open-interest coverage\\n"
                f"- Symbols with OI history: {oi_symbols}/{total_symbols}.\\n"
                f"- Event decision rows with a valid OI ratio: {oi_rows}/{total_rows} "
                f"({summary['open_interest_row_coverage_pct']:.2f}%).\\n"
                "- OI delta is the absolute close/open percentage change of the last completed hour, "
                "compared with the same hour on the previous day; no current-hour look-ahead."
            )
            report_path.write_text(report, encoding="utf-8")


if __name__ == "__main__":
    main()
