#!/usr/bin/env python3
"""Collect timestamped Kraken 5m analytics for every >=15% daily mover.

The study keeps each event's complete early path from the first 0.5% directional
excursion to its first 5% excursion. It also retains the preceding 24h as a
per-contract baseline. Raw time buckets are preserved; no event-level averaging
is used in the collection artifact.
"""
from __future__ import annotations

import csv
import json
import os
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
    "activity": ("trade-volume", "trade-count", "rolling-volatility"),
    "order_flow": ("aggressor-differential", "cvd"),
    "liquidity": ("orderbook", "spreads", "liquidity", "slippage"),
    "derivatives": ("open-interest", "funding", "long-short-ratio", "long-short-info", "future-basis", "liquidation-volume", "top-traders"),
}
ANALYTICS_TYPES = tuple(kind for values in GROUPS.values() for kind in values)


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


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    report_path = SOURCE / "walk_forward_report.json"
    cases_path = SOURCE / "daily_all_cases.csv"
    timeline_path = SOURCE / "daily_event_timeline.csv"
    for path in (report_path, cases_path, timeline_path):
        if not path.exists():
            raise FileNotFoundError(f"Required discovery artifact missing: {path}")

    report = json.loads(report_path.read_text(encoding="utf-8"))
    cases = load_csv(cases_path)
    timeline = load_csv(timeline_path)
    events = find_event_windows(cases, timeline)
    event_keys = {(event["symbol"], event["tehran_date"], event["direction"]) for event in events}
    missing_event_windows = [
        {"symbol": case.get("symbol"), "tehran_date": case.get("tehran_date"),
         "direction": case.get("event_direction", case.get("direction"))}
        for case in cases
        if (case.get("symbol"), case.get("tehran_date"),
            case.get("event_direction", case.get("direction"))) not in event_keys
    ]
    if not events:
        raise RuntimeError("No complete >=15% event windows reached both the 0.5% start and first 5% threshold")

    windows_by_symbol = defaultdict(list)
    for event in events:
        windows_by_symbol[event["symbol"]].append((
            event["baseline_start_ms"], event["window_end_ms"] + BAR_MS,
        ))

    series_by_symbol = {}
    coverage = {}
    symbols = sorted(windows_by_symbol)

    def collect_symbol(symbol):
        left = min(x[0] for x in windows_by_symbol[symbol])
        right = max(x[1] for x in windows_by_symbol[symbol])
        result = {}
        status = {}
        with httpx.Client(timeout=30, headers=HEADERS) as client:
            for analytics_type in ANALYTICS_TYPES:
                try:
                    values, state = fetch_analytics_series(
                        client, symbol, analytics_type, left, right,
                    )
                    state["source"] = "charts-analytics"
                    if analytics_type == "funding" and not values:
                        funding_payload = request_json(
                            client,
                            "https://futures.kraken.com/derivatives/api/v3/historical-funding-rates",
                            {"symbol": symbol},
                        )
                        values = unpack_funding_history(funding_payload, left, right)
                        state["source"] = "historical-funding-rates-fallback"
                        state["points"] = len(values)
                    result[analytics_type] = values
                    status[analytics_type] = state
                except Exception as exc:
                    if analytics_type == "funding":
                        try:
                            funding_payload = request_json(
                                client,
                                "https://futures.kraken.com/derivatives/api/v3/historical-funding-rates",
                                {"symbol": symbol},
                            )
                            values = unpack_funding_history(funding_payload, left, right)
                            result[analytics_type] = values
                            status[analytics_type] = {
                                "pages": 1, "points": len(values), "truncated": False,
                                "error": None, "source": "historical-funding-rates-fallback",
                            }
                            continue
                        except Exception as fallback_exc:
                            exc = RuntimeError(
                                f"charts funding failed ({exc}); historical fallback failed ({fallback_exc})"
                            )
                    result[analytics_type] = {}
                    status[analytics_type] = {
                        "pages": 0, "points": 0, "truncated": False,
                        "error": f"{type(exc).__name__}: {exc}",
                        "source": "charts-analytics",
                    }
        return symbol, result, status

    with ThreadPoolExecutor(max_workers=3) as pool:
        futures = {pool.submit(collect_symbol, symbol): symbol for symbol in symbols}
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                key, values, state = future.result()
                series_by_symbol[key] = values
                coverage[key] = state
                print(f"four-group analytics {key}: " + json.dumps({
                    name: {"points": info["points"], "truncated": info["truncated"], "error": info["error"]}
                    for name, info in state.items()
                }), flush=True)
            except Exception as exc:
                coverage[symbol] = {"fatal_error": f"{type(exc).__name__}: {exc}"}
                series_by_symbol[symbol] = {}

    event_rows = []
    raw_rows = []
    for event in events:
        symbol = event["symbol"]
        data = series_by_symbol.get(symbol, {})
        start_ms = event["move_start_ms"]
        baseline_start = event["baseline_start_ms"]
        end_ms = event["first_5pct_ms"]
        bars = [
            row for row in timeline
            if row.get("symbol") == symbol and row.get("tehran_date") == event["tehran_date"]
            and start_ms <= int(row["time"]) <= end_ms
        ]
        bars_by_time = {int(row["time"]): row for row in bars}
        analytics_times = {
            ts for values in data.values() for ts in values
            if baseline_start <= ts <= end_ms
        }
        timeline_times = set(bars_by_time)
        grid_start = (baseline_start // BAR_MS) * BAR_MS
        expected_5m_grid = set(range(grid_start, end_ms + 1, BAR_MS))
        all_times = sorted(analytics_times | timeline_times | expected_5m_grid)
        for ts in all_times:
            bar = bars_by_time.get(ts, {})
            sign = 1 if event["direction"] in ("up", "pump") else -1
            excursion = None
            if ts >= start_ms and bar:
                extreme = float(bar["high"] if sign > 0 else bar["low"])
                excursion = sign * (extreme / event["daily_open"] - 1.0) * 100.0
            phase = "baseline_24h" if ts < start_ms else "early_move_0p5_to_5pct"
            row = {
                "event_id": event["event_id"], "symbol": symbol,
                "tehran_date": event["tehran_date"], "direction": event["direction"],
                "timestamp_ms": ts, "timestamp_tehran": tehran_iso(ts),
                "minutes_from_move_start": round((ts - start_ms) / 60_000, 2),
                "phase": phase, "open": bar.get("open"), "high": bar.get("high"),
                "low": bar.get("low"), "close": bar.get("close"), "volume": bar.get("volume"),
                "directional_excursion_from_tehran_day_open_pct": round(excursion, 6) if excursion is not None else None,
                "at_or_after_first_5pct": ts >= end_ms,
            }
            group_values = {}
            for group, types in GROUPS.items():
                group_values[group] = {}
                for analytics_type in types:
                    value = data.get(analytics_type, {}).get(ts)
                    group_values[group][analytics_type] = value
                    if value is not None:
                        raw_rows.append({
                            "event_id": event["event_id"], "symbol": symbol,
                            "direction": event["direction"], "timestamp_ms": ts,
                            "timestamp_tehran": tehran_iso(ts), "phase": phase, "group": group,
                            "analytics_type": analytics_type,
                            "raw_value_json": json.dumps(value, separators=(",", ":"), allow_nan=False),
                        })
            for group, value in group_values.items():
                row[group + "_json"] = json.dumps(value, separators=(",", ":"), allow_nan=False)
            event_rows.append(row)

    event_summary = []
    for event in events:
        event_summary.append({
            **event,
            "move_start_tehran": tehran_iso(event["move_start_ms"]),
            "first_5pct_tehran": tehran_iso(event["first_5pct_ms"]),
            "move_duration_minutes": round((event["first_5pct_ms"] - event["move_start_ms"]) / 60_000, 2),
        })

    write_csv(OUT / "event_windows.csv", event_summary)
    write_csv(OUT / "four_group_timestamped_timeline.csv", event_rows)
    write_csv(OUT / "four_group_raw_analytics_long.csv", raw_rows)
    incomplete_analytics_events = [
        event["event_id"] for event in events
        if any(
            coverage.get(event["symbol"], {}).get(kind, {}).get("truncated")
            or coverage.get(event["symbol"], {}).get(kind, {}).get("error")
            or coverage.get(event["symbol"], {}).get(kind, {}).get("points", 0) == 0
            for kind in ANALYTICS_TYPES
        )
    ]
    coverage_report = {
        "collection_status": "complete" if not missing_event_windows and not incomplete_analytics_events else "incomplete",
        "input_daily_case_count": len(cases),
        "cases_with_timestamped_windows": len(events),
        "cases_missing_timestamped_windows": missing_event_windows,
        "study_days": report.get("study_days"),
        "daily_event_threshold_pct": report.get("daily_event_threshold_pct"),
        "event_count": len(events),
        "symbols": len(symbols),
        "movement_start_definition": "first 5m candle whose directional high/low from Tehran-day open reaches 0.5%",
        "movement_end_definition": "first 5m candle at or after start whose directional high/low from Tehran-day open reaches 5%",
        "baseline_definition": "up to 24h of preceding 5m analytics buckets, bounded by the available Tehran-day timeline",
        "interval_seconds": INTERVAL_SECONDS,
        "display_timezone": "Asia/Tehran",
        "groups": {key: list(value) for key, value in GROUPS.items()},
        "analytics_coverage": coverage,
        "events_without_complete_analytics": incomplete_analytics_events,
        "limitations": [
            "The orderbook analytics endpoint supplies time-bucketed order-book/liquidity metrics, not a replay of every individual L2 update.",
            "Funding and some derivatives analytics may update less frequently than the requested 5m bucket; original timestamps and nulls are preserved.",
            "Only contracts present in the current Kraken Futures instrument universe can be discovered retrospectively by the preceding discovery job.",
            "The 0.5% movement-start anchor is an explicit operational definition relative to Tehran-day open; it is not a claim that the market's true local swing began exactly there.",
        ],
    }
    (OUT / "four_group_coverage.json").write_text(
        json.dumps(coverage_report, indent=2, allow_nan=False), encoding="utf-8",
    )
    (OUT / "four_group_method.md").write_text(
        "# Four-group timestamped event study\n\n"
        "The collection preserves each 5-minute observation from the first 0.5% "
        "directional excursion to the first 5% excursion for every qualifying "
        "daily +/-15% event, plus up to 24 hours of pre-move baseline. No averaging "
        "is performed in the collection files. Raw analytics values are retained "
        "per timestamp and per Kraken analytics type.\n\n"
        "The 5-minute analytics types are grouped into activity, order flow, "
        "liquidity and derivatives. Inspect four_group_coverage.json before "
        "pattern mining; incomplete series must not be silently treated as zero.\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "events": len(events), "symbols": len(symbols),
        "timeline_rows": len(event_rows), "raw_analytics_rows": len(raw_rows),
        "incomplete_events": len(coverage_report["events_without_complete_analytics"]),
        "output": str(OUT),
    }, indent=2), flush=True)


if __name__ == "__main__":
    main()
