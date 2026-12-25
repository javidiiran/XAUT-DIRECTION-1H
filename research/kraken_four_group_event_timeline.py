#!/usr/bin/env python3
"""Collect timestamped Kraken 5m analytics for every >=15% daily mover.

The study keeps each event's complete early path from the first 0.5% directional
excursion to its first 5% excursion. It also retains the preceding 24h as a
per-contract baseline. Raw time buckets are preserved; no event-level averaging
is used in the collection artifact.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import sys
import time
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote

import httpx

SOURCE = Path(os.getenv("SOURCE_OUTPUT", "research_output"))
OUT = Path(os.getenv("FOUR_GROUP_OUTPUT", "four_group_event_output"))
BAR_MS = 300_000
BASELINE_MS = 24 * 3_600_000
INTERVAL_SECONDS = 300
MAX_PAGES = 100
HEADERS = {"User-Agent": "NEXUS-Kraken-Four-Group-Event-Study/1.0", "Accept": "application/json"}
TEHRAN = ZoneInfo("Asia/Tehran")


def tehran_iso(timestamp_ms):
    return datetime.fromtimestamp(timestamp_ms / 1000, tz=timezone.utc).astimezone(TEHRAN).isoformat()

GROUPS = {
    "activity": ("trade-volume", "trade-count"),
    "order_flow": ("aggressor-differential", "cvd"),
    "liquidity": ("orderbook", "spreads", "liquidity", "slippage"),
    "derivatives": ("open-interest", "funding"),
}
ANALYTICS_TYPES = tuple(kind for values in GROUPS.values() for kind in values)
CORE_ANALYTICS_TYPES = ("orderbook", "spreads", "liquidity", "slippage")
OPTIONAL_ANALYTICS_TYPES = tuple(kind for kind in ANALYTICS_TYPES if kind not in CORE_ANALYTICS_TYPES)


def request_json(client, url, params):
    last_error = None
    for attempt in range(5):
        try:
            response = client.get(url, params=params)
            if response.status_code == 429:
                time.sleep(float(response.headers.get("Retry-After", 2)) * (attempt + 1))
                continue
            response.raise_for_status()
            return response.json()
        except Exception as exc:
            last_error = exc
            if attempt < 4:
                time.sleep(min(8.0, 0.5 * (2 ** attempt)))
    raise RuntimeError(f"Kraken request failed: {url}: {last_error}")


def _timestamp_ms(value):
    stamp = int(value)
    return stamp * 1000 if stamp < 10**12 else stamp


def _at_index(value, index, length):
    """Select one time bucket recursively from analytics data's columnar shape."""
    if isinstance(value, dict):
        return {key: _at_index(item, index, length) for key, item in value.items()}
    if isinstance(value, list):
        if len(value) == length:
            return value[index]
        return [_at_index(item, index, length) for item in value]
    return value


def unpack_analytics(payload):
    result = payload.get("result") or {}
    stamps = result.get("timestamp") or []
    data = result.get("data")
    n = len(stamps)
    rows = []
    for i, stamp in enumerate(stamps):
        value = _at_index(data, i, n)
        rows.append({"timestamp_ms": _timestamp_ms(stamp), "data": value})
    return rows, bool(result.get("more", False))


def unpack_funding_history(payload, start_ms, end_ms):
    rates = {}
    for item in payload.get("rates") or []:
        raw_time = item.get("timestamp")
        if not raw_time:
            continue
        stamp = datetime.fromisoformat(raw_time.replace("Z", "+00:00"))
        timestamp_ms = int(stamp.timestamp() * 1000)
        if start_ms <= timestamp_ms <= end_ms:
            rates[timestamp_ms] = {
                "fundingRate": item.get("fundingRate"),
                "relativeFundingRate": item.get("relativeFundingRate"),
            }
    return rates


def fetch_analytics_series(client, symbol, analytics_type, start_ms, end_ms):
    url = (
        "https://futures.kraken.com/api/charts/v1/analytics/"
        + quote(symbol, safe="_") + "/" + quote(analytics_type, safe="-")
    )
    cursor_s = max(0, int(start_ms) // 1000)
    end_s = int(end_ms) // 1000
    collected = {}
    pages = 0
    while cursor_s < end_s and pages < MAX_PAGES:
        payload = request_json(client, url, {
            "since": cursor_s, "to": end_s, "interval": INTERVAL_SECONDS,
        })
        rows, more = unpack_analytics(payload)
        pages += 1
        for row in rows:
            if start_ms <= row["timestamp_ms"] <= end_ms:
                collected[row["timestamp_ms"]] = row["data"]
        if not more:
            break
        if not rows:
            raise RuntimeError(f"{analytics_type}: Kraken reported more data but returned no timestamps")
        next_cursor = max(row["timestamp_ms"] for row in rows) // 1000 + INTERVAL_SECONDS
        if next_cursor <= cursor_s:
            raise RuntimeError(f"{analytics_type}: pagination cursor did not advance")
        cursor_s = next_cursor
        time.sleep(0.04)
    truncated = cursor_s < end_s and pages >= MAX_PAGES
    return collected, {
        "pages": pages, "points": len(collected), "truncated": truncated,
        "error": None,
    }


def load_csv(path):
    with path.open("r", newline="", encoding="utf-8-sig") as handle:
        return list(csv.DictReader(handle))


def find_event_windows(cases, timeline):
    by_key = defaultdict(list)
    for row in timeline:
        key = (row.get("symbol"), row.get("tehran_date"))
        by_key[key].append(row)

    events = []
    for case in cases:
        symbol = case["symbol"]
        day = case["tehran_date"]
        direction = case.get("event_direction", case.get("direction", ""))
        sign = 1 if direction in ("up", "pump") else -1
        try:
            day_open = float(case["daily_open"])
            threshold = float(case.get("daily_return_pct", 0))
            day_start = int(case["day_start_ms"])
            day_end = int(case["day_end_ms"])
        except (TypeError, ValueError, KeyError):
            continue
        bars = sorted(by_key.get((symbol, day), []), key=lambda x: int(x["time"]))
        start_bar = end_bar = None
        for bar in bars:
            ts = int(bar["time"])
            if not day_start <= ts < day_end:
                continue
            extreme = float(bar["high"] if sign > 0 else bar["low"])
            excursion = sign * (extreme / day_open - 1.0) * 100.0
            if start_bar is None and excursion >= 0.5:
                start_bar = bar
            if start_bar is not None and excursion >= 5.0:
                end_bar = bar
                break
        if start_bar is None or end_bar is None:
            continue
        start_ms = int(start_bar["time"])
        end_ms = int(end_bar["time"])
        event_id = f"{day}|{symbol}|{direction}|{start_ms}"
        events.append({
            "event_id": event_id, "symbol": symbol, "tehran_date": day,
            "direction": direction, "daily_excursion_pct": threshold,
            "daily_open": day_open, "day_start_ms": day_start, "day_end_ms": day_end,
            "move_start_ms": start_ms, "first_5pct_ms": end_ms,
            "intrabar_order_ambiguous": start_ms == end_ms,
            "move_start_price": float(start_bar["open"]),
            "first_5pct_close": float(end_bar["close"]),
            "baseline_start_ms": max(day_start - BASELINE_MS, start_ms - BASELINE_MS),
            "baseline_end_ms": start_ms - BAR_MS,
            "window_end_ms": end_ms,
        })
    return events


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def merge_windows(windows):
    merged = []
    for left, right in sorted(windows):
        if not merged or left > merged[-1][1]:
            merged.append([left, right])
        else:
            merged[-1][1] = max(merged[-1][1], right)
    return [(x[0], x[1]) for x in merged]


def _symbol_checkpoint_path(symbol):
    safe = "".join(ch if ch.isalnum() or ch in "_-." else "_" for ch in symbol)
    directory = OUT / "checkpoints" / safe
    directory.mkdir(parents=True, exist_ok=True)
    return directory / "four_group_symbol.json.gz"


def _symbol_checkpoint_signature(symbol, windows):
    payload = {"version": 1, "symbol": symbol, "windows": merge_windows(windows),
               "analytics_types": list(ANALYTICS_TYPES)}
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _load_symbol_checkpoint(path, signature):
    if not path.exists():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if value.get("signature") == signature else None
    except (OSError, ValueError, TypeError):
        return None


def _save_symbol_checkpoint(path, payload):
    temp = path.with_name(path.name + ".tmp.gz")
    with gzip.open(temp, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"), allow_nan=False)
    temp.replace(path)


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    report_path = SOURCE / "walk_forward_report.json"
    if not report_path.exists():
        raise FileNotFoundError(f"Required discovery manifest missing: {report_path}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    source_events = report.get("event_windows") or []
    if not source_events:
        raise RuntimeError("Discovery manifest has no selected case/control windows")

    events = []
    for source in source_events:
        direction = source.get("event_direction", source.get("matched_case_direction"))
        day = source.get("tehran_date", source.get("matched_tehran_date"))
        required = (
            "event_id", "symbol", "move_start_ms", "first_5pct_ms",
            "window_start_ms", "window_end_ms", "fetch_start_ms", "fetch_end_ms",
        )
        missing = [key for key in required if source.get(key) in (None, "")]
        if missing:
            raise RuntimeError(f"Event {source.get('event_id')} lacks window fields: {missing}")
        events.append({
            **source,
            "direction": direction,
            "tehran_date": day,
            "baseline_start_ms": int(source["fetch_start_ms"]),
            "baseline_end_ms": int(source["window_start_ms"]),
            "move_start_ms": int(source["move_start_ms"]),
            "first_5pct_ms": int(source["first_5pct_ms"]),
            "window_end_ms": int(source["window_end_ms"]),
        })

    windows_by_symbol = defaultdict(list)
    btc_symbol = report.get("btc_contract")
    for event in events:
        window = (
            int(event["fetch_start_ms"]), int(event["window_end_ms"]),
        )
        windows_by_symbol[event["symbol"]].append(window)
        if btc_symbol:
            windows_by_symbol[btc_symbol].append(window)

    series_by_symbol = {}
    coverage = {}
    symbols = sorted(windows_by_symbol)

    def collect_symbol(symbol):
        merged = merge_windows(windows_by_symbol[symbol])
        checkpoint_path = _symbol_checkpoint_path(symbol)
        signature = _symbol_checkpoint_signature(symbol, merged)
        cached = _load_symbol_checkpoint(checkpoint_path, signature)
        result = {kind: {} for kind in ANALYTICS_TYPES}
        status = {kind: {
            "pages": 0, "points": 0, "truncated": False,
            "error": None, "source": "charts-analytics",
        } for kind in ANALYTICS_TYPES}
        if cached:
            for kind in ANALYTICS_TYPES:
                result[kind] = {int(ts): value for ts, value in cached.get("series", {}).get(kind, {}).items()}
                status[kind].update(cached.get("status", {}).get(kind, {}))
        resumed = bool(cached)
        with httpx.Client(timeout=30, headers=HEADERS) as client:
            for analytics_type in ANALYTICS_TYPES:
                old = status[analytics_type]
                if not old.get("error") and not old.get("truncated") and result[analytics_type]:
                    continue
                status[analytics_type]["error"] = None
                status[analytics_type]["truncated"] = False
                for left, right in merged:
                    try:
                        values, state = fetch_analytics_series(client, symbol, analytics_type, left, right)
                        if analytics_type == "funding" and not values:
                            raise RuntimeError("charts funding endpoint returned no points")
                        result[analytics_type].update(values)
                        status[analytics_type]["pages"] += state["pages"]
                        status[analytics_type]["points"] = len(result[analytics_type])
                        status[analytics_type]["truncated"] |= state["truncated"]
                    except Exception as exc:
                        if analytics_type == "funding":
                            try:
                                payload = request_json(client,
                                    "https://futures.kraken.com/derivatives/api/v3/historical-funding-rates",
                                    {"symbol": symbol})
                                fallback = unpack_funding_history(payload, left, right)
                                if not fallback:
                                    raise RuntimeError("historical funding fallback returned no points")
                                result[analytics_type].update(fallback)
                                status[analytics_type]["pages"] += 1
                                status[analytics_type]["points"] = len(result[analytics_type])
                                status[analytics_type]["source"] = "historical-funding-rates-fallback"
                                status[analytics_type]["error"] = None
                                continue
                            except Exception as fallback_exc:
                                exc = RuntimeError(f"charts funding failed ({exc}); historical fallback failed ({fallback_exc})")
                        prior = status[analytics_type]["error"]
                        message = f"{type(exc).__name__}: {exc}"
                        status[analytics_type]["error"] = f"{prior}; {message}" if prior else message
                    time.sleep(0.03)
                snapshot = {
                    "signature": signature, "symbol": symbol,
                    "complete": all(not status[k].get("error") and not status[k].get("truncated")
                                    and bool(result[k]) for k in ANALYTICS_TYPES),
                    "series": {k: {str(ts): value for ts, value in result[k].items()} for k in ANALYTICS_TYPES},
                    "status": status,
                }
                _save_symbol_checkpoint(checkpoint_path, snapshot)
        snapshot = {
            "signature": signature, "symbol": symbol,
            "complete": all(not status[k].get("error") and not status[k].get("truncated")
                            and bool(result[k]) for k in ANALYTICS_TYPES),
            "series": {k: {str(ts): value for ts, value in result[k].items()} for k in ANALYTICS_TYPES},
            "status": status,
        }
        _save_symbol_checkpoint(checkpoint_path, snapshot)
        print(f"symbol checkpoint {symbol}: complete={snapshot['complete']} resumed={resumed}", flush=True)
        return symbol, result, status

    # Pass 1: collect each contract independently. Failed contracts are
    # quarantined so they cannot block progress for the remaining universe.
    deferred_symbols = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {pool.submit(collect_symbol, symbol): symbol for symbol in symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                key, values, state = future.result()
                series_by_symbol[key] = values
                coverage[key] = state
                complete = all(
                    isinstance(state.get(kind), dict)
                    and not state[kind].get("error")
                    and not state[kind].get("truncated")
                    and bool(values.get(kind))
                    for kind in ANALYTICS_TYPES
                )
                if not complete:
                    deferred_symbols.append(symbol)
                print(f"raw four-group analytics {key}: " + json.dumps({
                    name: {"points": info["points"], "truncated": info["truncated"],
                           "error": info["error"]}
                    for name, info in state.items()
                }), flush=True)
            except Exception as exc:
                coverage[symbol] = {"fatal_error": f"{type(exc).__name__}: {exc}",
                                    "deferred_to_final_retry": True}
                series_by_symbol[symbol] = {}
                deferred_symbols.append(symbol)

    # Final pass: revisit only quarantined contracts after every other
    # contract has had its first collection attempt. Checkpoints retain all
    # successful metrics, so this pass fetches only missing/failed metrics.
    print("deferred contracts for final retry: " + json.dumps(sorted(set(deferred_symbols))), flush=True)
    for symbol in sorted(set(deferred_symbols)):
        try:
            key, values, state = collect_symbol(symbol)
            series_by_symbol[key] = values
            coverage[key] = state
            coverage[key]["final_retry_attempted"] = True
            coverage[key]["final_retry_complete"] = all(
                not state.get(kind, {}).get("error")
                and not state.get(kind, {}).get("truncated")
                and bool(values.get(kind))
                for kind in ANALYTICS_TYPES
            )
        except Exception as exc:
            previous = coverage.get(symbol, {})
            previous["final_retry_attempted"] = True
            previous["final_retry_error"] = f"{type(exc).__name__}: {exc}"
            coverage[symbol] = previous

    event_rows = []
    raw_rows = []
    btc_context_rows = []
    for event in events:
        symbol = event["symbol"]
        data = series_by_symbol.get(symbol, {})
        start_ms = int(event["fetch_start_ms"])
        move_start_ms = int(event["move_start_ms"])
        end_ms = int(event["window_end_ms"])
        analytics_times = {
            ts for values in data.values() for ts in values
            if start_ms <= ts <= end_ms
        }
        grid_start = (start_ms // BAR_MS) * BAR_MS
        expected_grid = set(range(grid_start, end_ms + 1, BAR_MS))
        all_times = sorted(analytics_times | expected_grid)
        for ts in all_times:
            phase = (
                "baseline_48h" if ts < int(event["window_start_ms"])
                else "pre_move_context_1h" if ts < move_start_ms
                else "early_move_0p5_to_5pct"
            )
            group_values = {}
            row = {
                "event_id": event["event_id"], "sample_type": event.get("sample_type", "case"),
                "symbol": symbol, "tehran_date": event["tehran_date"],
                "direction": event["direction"], "timestamp_ms": ts,
                "timestamp_tehran": tehran_iso(ts), "phase": phase,
                "move_start_ms": move_start_ms, "first_2pct_ms": event.get("first_2pct_ms"),
                "first_5pct_ms": int(event["first_5pct_ms"]),
            }
            for group, analytics_types in GROUPS.items():
                group_values[group] = {}
                for analytics_type in analytics_types:
                    value = data.get(analytics_type, {}).get(ts)
                    group_values[group][analytics_type] = value
                    if value is not None:
                        raw_rows.append({
                            "event_id": event["event_id"], "sample_type": event.get("sample_type", "case"),
                            "symbol": symbol, "direction": event["direction"],
                            "timestamp_ms": ts, "timestamp_tehran": tehran_iso(ts),
                            "phase": phase, "group": group,
                            "analytics_type": analytics_type,
                            "raw_value_json": json.dumps(value, separators=(",", ":"), allow_nan=False),
                        })
                row[group + "_json"] = json.dumps(
                    group_values[group], separators=(",", ":"), allow_nan=False
                )
            event_rows.append(row)

        if btc_symbol:
            btc_data = series_by_symbol.get(btc_symbol, {})
            for analytics_type in ANALYTICS_TYPES:
                for ts, value in btc_data.get(analytics_type, {}).items():
                    if start_ms <= ts <= end_ms and value is not None:
                        group = next(
                            name for name, types in GROUPS.items()
                            if analytics_type in types
                        )
                        btc_context_rows.append({
                            "event_id": event["event_id"],
                            "event_symbol": event["symbol"],
                            "sample_type": event.get("sample_type", "case"),
                            "direction": event["direction"],
                            "btc_symbol": btc_symbol,
                            "timestamp_ms": ts,
                            "timestamp_tehran": tehran_iso(ts),
                            "phase": (
                                "baseline_48h" if ts < int(event["window_start_ms"])
                                else "pre_move_context_1h" if ts < move_start_ms
                                else "early_move_0p5_to_5pct"
                            ),
                            "group": group,
                            "analytics_type": analytics_type,
                            "raw_value_json": json.dumps(
                                value, separators=(",", ":"), allow_nan=False
                            ),
                        })

    event_summary = []
    for event in events:
        event_summary.append({
            **event,
            "move_start_tehran": tehran_iso(event["move_start_ms"]),
            "first_5pct_tehran": tehran_iso(event["first_5pct_ms"]),
            "move_duration_minutes": round(
                (event["first_5pct_ms"] - event["move_start_ms"]) / 60_000, 2
            ),
        })

    write_csv(OUT / "event_windows.csv", event_summary)
    write_csv(OUT / "four_group_timestamped_timeline.csv", event_rows)
    write_csv(OUT / "four_group_raw_analytics_long.csv", raw_rows)
    write_csv(OUT / "btc_context_raw_analytics_long.csv", btc_context_rows)

    missing_metrics = {}
    optional_missing_metrics = {}
    for event in events:
        state = coverage.get(event["symbol"], {})
        start_ms = int(event["fetch_start_ms"])
        end_ms = int(event["window_end_ms"])
        symbol_values = series_by_symbol.get(event["symbol"], {})
        absent = [
            kind for kind in CORE_ANALYTICS_TYPES
            if not isinstance(state.get(kind), dict)
            or state[kind].get("error")
            or state[kind].get("truncated")
            or not any(start_ms <= ts <= end_ms
                       for ts in symbol_values.get(kind, {}))
        ]
        optional_absent = [
            kind for kind in OPTIONAL_ANALYTICS_TYPES
            if not any(start_ms <= ts <= end_ms
                       for ts in symbol_values.get(kind, {}))
        ]
        if absent:
            missing_metrics[event["event_id"]] = absent
        if optional_absent:
            optional_missing_metrics[event["event_id"]] = optional_absent

    btc_missing_metrics = {}
    if btc_symbol:
        btc_state = coverage.get(btc_symbol, {})
        btc_values = series_by_symbol.get(btc_symbol, {})
        for event in events:
            left, right = int(event["fetch_start_ms"]), int(event["window_end_ms"])
            absent = [
                kind for kind in CORE_ANALYTICS_TYPES
                if not isinstance(btc_state.get(kind), dict)
                or btc_state[kind].get("error")
                or btc_state[kind].get("truncated")
                or not any(left <= ts <= right for ts in btc_values.get(kind, {}))
            ]
            if absent:
                btc_missing_metrics[event["event_id"]] = absent

    coverage_report = {
        "collection_status": "complete" if not missing_metrics and not optional_missing_metrics and not btc_missing_metrics else "incomplete",
        "optional_analytics_gaps": bool(optional_missing_metrics),
        "study_days": report.get("study_days"),
        "daily_event_threshold_pct": report.get("daily_event_threshold_pct"),
        "event_count": len(events),
        "case_count": sum(x.get("sample_type") == "case" for x in events),
        "control_count": sum(x.get("sample_type") == "control" for x in events),
        "symbols": len(symbols),
        "movement_start_definition": "first 5m directional high/low excursion >=0.5% from Tehran-day open",
        "movement_end_definition": "first 5m directional high/low excursion >=5% from Tehran-day open",
        "collection_window": "48h feature warm-up + 1h pre-move context + 0.5%-to-5% move",
        "forward_outcome_window": "12h OHLCV only; no predictor analytics fetched after 5% touch",
        "interval_seconds": INTERVAL_SECONDS,
        "display_timezone": "Asia/Tehran",
        "groups": {key: list(value) for key, value in GROUPS.items()},
        "analytics_coverage": coverage,
        "events_with_missing_core_metrics": missing_metrics,
        "events_with_missing_optional_metrics": optional_missing_metrics,
        "btc_context_missing_core_metrics": btc_missing_metrics,
        "btc_context_symbol": btc_symbol,
        "analysis_performed": False,
        "indicator_weights_or_scores_applied": False,
        "limitations": [
            "The orderbook analytics endpoint is a time-bucketed order-book/liquidity measure, not a complete historical L2 message replay.",
            "Funding and some derivatives analytics may update less frequently than 5m; original timestamps and nulls are preserved.",
            "Only contracts present in the current Kraken Futures instrument universe can be discovered retrospectively.",
            "The 0.5% start is an operational anchor relative to Tehran-day open, not a claim about the true local swing origin.",
        ],
    }
    (OUT / "four_group_coverage.json").write_text(
        json.dumps(coverage_report, indent=2, allow_nan=False), encoding="utf-8",
    )
    (OUT / "four_group_method.md").write_text(
        "# Raw timestamped four-group dataset\n\n"
        "This stage only collects and preserves data. It does not rank indicators, "
        "fit a model, calculate indicator weights, or select a winning pattern. "
        "For each selected pump, dump, and matched quiet control, it retains the "
        "48h warm-up and 1h pre-move context through the first 5% touch. Predictor "
        "analytics are not fetched after the 5% touch; the separate microstructure "
        "collector retains OHLCV for the 12h forward outcome window.\n\n"
        "Raw values are preserved per timestamp and Kraken analytics type. The "
        "separate microstructure collector stores selected-window 5m OHLCV, trade "
        "records/distributions, order-event aggregates and hourly open interest. "
        "No scoring, weighting, ranking or pattern analysis is performed in this "
        "stage. Inspect four_group_coverage.json; missing or unavailable series "
        "are reported explicitly and never converted to zero.\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "events": len(events), "symbols": len(symbols),
        "timeline_rows": len(event_rows), "raw_analytics_rows": len(raw_rows),
        "btc_context_raw_rows": len(btc_context_rows),
        "events_with_missing_metrics": len(missing_metrics),
        "output": str(OUT),
    }, indent=2), flush=True)

    if missing_metrics or optional_missing_metrics or btc_missing_metrics:
        raise RuntimeError(
            "Four-group raw analytics coverage is incomplete. Partial files were "
            "preserved; inspect four_group_coverage.json before analysis."
        )


if __name__ == "__main__":
    main()
