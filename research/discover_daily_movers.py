#!/usr/bin/env python3
"""Fast two-pass discovery: 1h full-universe scan, then targeted 5m windows.

No indicator scoring, ranking, model fitting, or pattern analysis is performed.
The only persistent outputs are the event/control manifest and selected windows.
"""
from __future__ import annotations

import csv
import gzip
import json
import os
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo
from urllib.parse import quote

import httpx
ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research import kraken_weekly_walkforward as core

OUT = Path(os.getenv("RESEARCH_OUTPUT", "research_output"))
TEHRAN = ZoneInfo("Asia/Tehran")
HOUR_MS = 3_600_000
BAR_MS = core.BAR_MS
WARMUP_MS = 48 * HOUR_MS
PRE_MOVE_MS = 10 * HOUR_MS
POST_MOVE_MS = 12 * HOUR_MS
DISCOVERY_INTERVAL = "1h"


def completed_tehran_window(days: int):
    now = datetime.now(TEHRAN)
    midnight = datetime(now.year, now.month, now.day, tzinfo=TEHRAN)
    end_ms = int(midnight.timestamp() * 1000)
    return end_ms - days * 24 * HOUR_MS, end_ms


def write_gzip_csv(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_bytes(b"")
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with gzip.open(path, "wt", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_csv(path: Path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(key for row in rows for key in row))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def tehran_day_bounds(day: str):
    local = datetime.fromisoformat(day).replace(tzinfo=TEHRAN)
    start = int(local.timestamp() * 1000)
    next_day = local + timedelta(days=1)
    return start, int(next_day.timestamp() * 1000)


def fetch_interval_candles(client, symbol, start_s, end_s, interval):
    url = f"{core.CHARTS}/trade/{quote(symbol, safe='_')}/{interval}"
    payload = core.request_json(client, url, {
        "from": int(start_s), "to": int(end_s), "count": 5000,
    })
    rows = []
    for item in payload.get("candles", []):
        try:
            ts = int(item["time"])
            ts = ts * 1000 if ts < 10**12 else ts
            row = {
                "time": ts, "open": float(item["open"]),
                "high": float(item["high"]), "low": float(item["low"]),
                "close": float(item["close"]), "volume": float(item["volume"]),
            }
            if row["close"] > 0 and row["high"] >= row["low"] and row["volume"] >= 0:
                rows.append(row)
        except (KeyError, TypeError, ValueError):
            continue
    output = {x["time"]: x for x in rows}
    cursor = max(output, default=0) // 1000 + (3600 if interval == "1h" else 300)
    for _ in range(5):
        if not payload.get("more_candles") or cursor >= end_s:
            break
        payload = core.request_json(client, url, {
            "from": cursor, "to": int(end_s), "count": 5000,
        })
        added = []
        for item in payload.get("candles", []):
            try:
                ts = int(item["time"])
                ts = ts * 1000 if ts < 10**12 else ts
                added.append({
                    "time": ts, "open": float(item["open"]),
                    "high": float(item["high"]), "low": float(item["low"]),
                    "close": float(item["close"]), "volume": float(item["volume"]),
                })
            except (KeyError, TypeError, ValueError):
                continue
        output.update({x["time"]: x for x in added})
        if added:
            cursor = max(x["time"] for x in added) // 1000 + (3600 if interval == "1h" else 300)
        else:
            break
    return sorted(output.values(), key=lambda x: x["time"])


def discover_daily_cohorts(hourly, btc_symbol, start_ms):
    zone = TEHRAN
    daily = {}
    for symbol, rows in hourly.items():
        grouped = defaultdict(list)
        for bar in rows:
            if bar["time"] < start_ms:
                continue
            day = datetime.fromtimestamp(bar["time"] / 1000, zone).date().isoformat()
            grouped[day].append(bar)
        for day, bars in grouped.items():
            bars.sort(key=lambda x: x["time"])
            if len(bars) < 20 or bars[-1]["time"] - bars[0]["time"] < 20 * HOUR_MS:
                continue
            day_open = float(bars[0]["open"])
            if day_open <= 0:
                continue
            max_up = max(float(x["high"]) / day_open - 1 for x in bars)
            max_down = min(float(x["low"]) / day_open - 1 for x in bars)
            daily_return = float(bars[-1]["close"]) / day_open - 1
            daily[(day, symbol)] = {
                "bars": bars, "open": day_open, "max_up": max_up,
                "max_down": max_down, "return": daily_return,
                "start_ms": tehran_day_bounds(day)[0],
                "end_ms": tehran_day_bounds(day)[1],
            }

    days = sorted({day for day, _ in daily})
    regimes = {}
    for day in days:
        returns = [
            value["return"] for (d, symbol), value in daily.items()
            if d == day and symbol != btc_symbol
        ]
        btc = daily.get((day, btc_symbol))
        regimes[day] = core.classify_market_regime(
            returns, btc["return"] if btc else None
        )

    ups, downs = [], []
    for (day, symbol), value in daily.items():
        regime, context = regimes[day]
        for direction in ("up", "down"):
            extreme = value["max_up"] if direction == "up" else value["max_down"]
            if direction == "up" and extreme < core.DAILY_EVENT_THRESHOLD:
                continue
            if direction == "down" and extreme > -core.DAILY_EVENT_THRESHOLD:
                continue
            crossing = None
            for bar in value["bars"]:
                excursion = (
                    float(bar["high"]) / value["open"] - 1
                    if direction == "up"
                    else float(bar["low"]) / value["open"] - 1
                )
                if ((direction == "up" and excursion >= core.DAILY_EVENT_THRESHOLD)
                        or (direction == "down" and excursion <= -core.DAILY_EVENT_THRESHOLD)):
                    crossing = bar
                    break
            if crossing is None:
                continue
            prior = [
                float(x["volume"]) * float(x["close"])
                for x in value["bars"] if x["time"] < crossing["time"]
            ][-24:]
            item = {
                "symbol": symbol, "event_time_ms": int(crossing["time"]),
                "first_threshold_crossing_ms": int(crossing["time"]),
                "event_direction": direction, "tehran_date": day,
                "day_start_ms": value["start_ms"], "day_end_ms": value["end_ms"],
                "daily_return_pct": round(extreme * 100, 4),
                "daily_close_return_pct": round(value["return"] * 100, 4),
                "daily_high_excursion_pct": round(value["max_up"] * 100, 4),
                "daily_low_excursion_pct": round(value["max_down"] * 100, 4),
                "daily_open": value["open"], "daily_close": value["bars"][-1]["close"],
                "median_event_notional_proxy": core.median(prior),
                "market_regime": regime, **context,
            }
            (ups if direction == "up" else downs).append(item)

    controls, used = [], set()
    for cohort in (ups, downs):
        for case in sorted(cohort, key=lambda x: abs(x["daily_return_pct"]), reverse=True):
            day = case["tehran_date"]
            quiet = []
            for (quiet_day, symbol), value in daily.items():
                if quiet_day != day or symbol == btc_symbol:
                    continue
                if value["max_up"] >= core.DAILY_EVENT_THRESHOLD or value["max_down"] <= -core.DAILY_EVENT_THRESHOLD:
                    continue
                bars = value["bars"]
                mid = max(0, len(bars) // 2 - 1)
                if mid + 12 >= len(bars):
                    continue
                price = float(bars[mid]["close"])
                future = bars[mid + 1:mid + 13]
                up = max(float(x["high"]) / price - 1 for x in future)
                down = min(float(x["low"]) / price - 1 for x in future)
                if up >= core.TARGET or down <= -core.TARGET:
                    continue
                prior = [
                    float(x["volume"]) * float(x["close"])
                    for x in bars[max(0, mid - 24):mid]
                ]
                quiet.append({
                    "symbol": symbol, "event_time_ms": int(bars[mid]["time"]),
                    "tehran_date": day, "daily_open": value["open"],
                    "day_start_ms": value["start_ms"], "day_end_ms": value["end_ms"],
                    "median_event_notional_proxy": core.median(prior),
                    "market_regime": case["market_regime"],
                    "max_forward_up_12h": up, "max_forward_down_12h": down,
                })
            target = case["median_event_notional_proxy"] or 0
            pool = [
                x for x in quiet
                if (day, x["symbol"]) not in used
                and x["symbol"].split("_", 1)[0] == case["symbol"].split("_", 1)[0]
            ] or [x for x in quiet if (day, x["symbol"]) not in used]
            if not pool:
                continue
            match = min(pool, key=lambda x: abs(__import__("math").log(
                max(1e-12, x["median_event_notional_proxy"] or 1e-12)
                / max(1e-12, target or 1e-12)
            )))
            controls.append({
                **match, "matched_event_time_ms": case["event_time_ms"],
                "matched_case_symbol": case["symbol"],
                "matched_case_direction": case["event_direction"],
                "matched_tehran_date": day,
            })
            used.add((day, match["symbol"]))
    return ups, downs, controls


def find_early_window(case, candles):
    sign = 1 if case["event_direction"] == "up" else -1
    day_open = float(case["daily_open"])
    day_rows = [
        x for x in candles
        if int(case["day_start_ms"]) <= int(x["time"]) < int(case["day_end_ms"])
    ]
    start = None
    for bar in day_rows:
        extreme = float(bar["high"] if sign > 0 else bar["low"])
        excursion = sign * (extreme / day_open - 1) * 100
        if excursion >= 0.5:
            start = bar
            break
    if start is None:
        return None

    # Anchor the 3% endpoint to the opening price of the first 5m bar
    # that begins the main move, not to the Tehran-day open.
    anchor_price = float(start["open"])
    if anchor_price <= 0:
        return None
    first_two = first_three = None
    for bar in day_rows:
        if int(bar["time"]) < int(start["time"]):
            continue
        extreme = float(bar["high"] if sign > 0 else bar["low"])
        excursion = sign * (extreme / anchor_price - 1) * 100
        if first_two is None and excursion >= 2.0:
            first_two = bar
        if excursion >= 3.0:
            first_three = bar
            break
    if first_three is None:
        return None
    start_ms = int(start["time"])
    two_ms = int(first_two["time"]) if first_two else int(first_three["time"])
    three_ms = int(first_three["time"])
    return {
        "move_start_ms": start_ms,
        "move_anchor_price": anchor_price,
        "first_2pct_ms": two_ms,
        "first_3pct_ms": three_ms,
        "window_start_ms": start_ms - PRE_MOVE_MS,
        "window_end_ms": three_ms,
        "fetch_start_ms": start_ms - PRE_MOVE_MS - WARMUP_MS,
        "fetch_end_ms": three_ms,
        "move_duration_minutes": round((three_ms - start_ms) / 60_000, 2),
        "intrabar_order_ambiguous": start_ms == three_ms,
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    days = int(os.getenv("RESEARCH_DAYS", "30"))
    start_ms, end_ms = completed_tehran_window(days)
    hourly_start = start_ms - 24 * HOUR_MS
    with httpx.Client(timeout=30, headers=core.HEADERS) as client:
        contracts = core.get_contracts(client)
    if not contracts:
        raise RuntimeError("Kraken returned no currently tradeable PF/PI contracts")
    print(f"Pass 1/2: scanning {len(contracts)} contracts with 1h candles", flush=True)

    hourly, failures = {}, {}
    with ThreadPoolExecutor(max_workers=10) as pool:
        futures = {
            pool.submit(_fetch_hourly, symbol, hourly_start, end_ms): symbol
            for symbol in contracts
        }
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                key, rows = future.result()
                hourly[key] = rows
            except Exception as exc:
                failures[symbol] = f"{type(exc).__name__}: {exc}"
            done = len(hourly) + len(failures)
            if done % 25 == 0 or done == len(contracts):
                print(f"Hourly discovery {done}/{len(contracts)}; failures={len(failures)}", flush=True)

    hourly_archive_rows = [
        {"symbol": symbol, **bar}
        for symbol, rows in hourly.items()
        for bar in rows
    ]
    write_gzip_csv(OUT / "universe_1h_ohlcv.csv.gz", hourly_archive_rows)

    coverage = [{
        "symbol": symbol, "hourly_candles": len(hourly.get(symbol, [])),
        "first_candle_ms": hourly[symbol][0]["time"] if hourly.get(symbol) else None,
        "last_candle_ms": hourly[symbol][-1]["time"] if hourly.get(symbol) else None,
        "request_error": failures.get(symbol),
    } for symbol in contracts]
    write_csv(OUT / "universe_coverage.csv", coverage)
    if failures or any(not hourly.get(symbol) for symbol in contracts):
        raise RuntimeError(
            f"Hourly universe scan incomplete: {len(failures)} failures/empty histories. "
            "See universe_coverage.csv; no partial discovery is accepted."
        )

    btc = next((x for x in ("PF_XBTUSD", "PI_XBTUSD") if x in hourly), None)
    if not btc:
        raise RuntimeError("BTC Futures hourly history is missing")
    ups, downs, controls = discover_daily_cohorts(hourly, btc, start_ms)
    cases = ups + downs
    if not cases:
        raise RuntimeError("No +/-15% daily pump/dump events found in the selected window")

    # Pass 2: 5m candles are fetched only for candidate and matched-control
    # symbol-days, with enough lead-in to guarantee a 48h warm-up.
    selected_days = {(row["symbol"], row["tehran_date"]) for row in cases}
    windows_by_symbol = defaultdict(list)
    for case in cases:
        day_start, _ = tehran_day_bounds(case["tehran_date"])
        # The 1h threshold-crossing candle is already >=15%; therefore the
        # first 0.5%, 2%, and 5% touches must occur no later than its close.
        # Fetch only through that hour, plus a conservative 50h lead-in.
        windows_by_symbol[case["symbol"]].append((
            day_start - 50 * HOUR_MS,
            int(case["event_time_ms"]) + HOUR_MS,
        ))
    print(
        f"Pass 2/2: targeted 5m windows for {len(selected_days)} case symbol-days "
        f"across {len(windows_by_symbol)} case symbols; controls need no discovery candles",
        flush=True,
    )

    five_minute = {}
    failures_5m = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futures = {
            pool.submit(_fetch_merged_5m, symbol, windows): symbol
            for symbol, windows in windows_by_symbol.items()
        }
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                key, rows = future.result()
                five_minute[key] = rows
            except Exception as exc:
                failures_5m[symbol] = f"{type(exc).__name__}: {exc}"
            done = len(five_minute) + len(failures_5m)
            if done % 10 == 0 or done == len(windows_by_symbol):
                print(f"Targeted 5m {done}/{len(windows_by_symbol)}; failures={len(failures_5m)}", flush=True)
    # Keep every discovered case in the manifest. If Kraken has no 5m
    # history for a candidate, mark it explicitly and continue collecting
    # every other event instead of discarding the whole research run.
    enriched_cases, missing = [], []
    cases_by_id = {}
    for case in cases:
        window = find_early_window(case, five_minute.get(case["symbol"], []))
        event_id = (
            f'{case["tehran_date"]}|{case["symbol"]}|'
            f'{case["event_direction"]}|{case["event_time_ms"]}'
        )
        if window is None:
            missing.append(event_id)
            enriched_cases.append({
                **case, "event_id": event_id, "sample_type": "case",
                "window_status": "missing_5m_history",
            })
            continue
        enriched = {
            **case, **window, "event_id": event_id,
            "sample_type": "case", "window_status": "complete",
        }
        enriched_cases.append(enriched)
        cases_by_id[event_id] = enriched

    enriched_controls, unmatched = [], []
    for control in controls:
        case_id = (
            f'{control["matched_tehran_date"]}|{control["matched_case_symbol"]}|'
            f'{control["matched_case_direction"]}|{control["matched_event_time_ms"]}'
        )
        case = cases_by_id.get(case_id)
        if case is None:
            unmatched.append(control)
            continue
        offset_start = int(case["event_time_ms"]) - int(case["move_start_ms"])
        offset_two = int(case["event_time_ms"]) - int(case["first_2pct_ms"])
        offset_end = int(case["event_time_ms"]) - int(case["first_3pct_ms"])
        control_start = int(control["event_time_ms"]) - offset_start
        control_two = int(control["event_time_ms"]) - offset_two
        control_end = int(control["event_time_ms"]) - offset_end
        enriched_controls.append({
            **control,
            "event_id": (
                f'{control["matched_tehran_date"]}|{control["symbol"]}|'
                f'{control["matched_case_direction"]}|{control["matched_event_time_ms"]}'
            ),
            "sample_type": "control",
            "event_direction": control["matched_case_direction"],
            "event_time_ms": int(control["event_time_ms"]),
            "move_start_ms": control_start, "first_2pct_ms": control_two,
            "first_3pct_ms": control_end,
            "window_start_ms": control_start - PRE_MOVE_MS,
            "window_end_ms": control_end,
            "fetch_start_ms": control_start - PRE_MOVE_MS - WARMUP_MS,
            "fetch_end_ms": control_end + POST_MOVE_MS,
            "move_duration_minutes": round((control_end - control_start) / 60_000, 2),
            "intrabar_order_ambiguous": False,
            "window_status": "complete",
            "matched_case_event_id": case_id,
        })
    valid_cases = [x for x in enriched_cases if x.get("window_status") == "complete"]
    all_events = valid_cases + enriched_controls
    if not valid_cases:
        raise RuntimeError("No candidate has a complete 0.5%-to-5% 5m window")
    report = {
        "study_days": days,
        "window_utc": {
            "start": datetime.fromtimestamp(start_ms / 1000, timezone.utc).isoformat(),
            "end": datetime.fromtimestamp(end_ms / 1000, timezone.utc).isoformat(),
        },
        "daily_event_threshold_pct": core.DAILY_EVENT_THRESHOLD * 100,
        "btc_contract": btc,
        "universe": {
            "tradeable_contracts": len(contracts),
            "hourly_histories_downloaded": len(hourly),
            "hourly_candle_rows_saved": len(hourly_archive_rows),
            "targeted_5m_symbols": len(five_minute),
            "targeted_5m_case_symbol_days": len(selected_days),
        },
        "daily_all_up_cases": ups,
        "daily_all_down_cases": downs,
        "matched_quiet_controls": enriched_controls,
        "unusable_matched_controls": unmatched,
        "event_windows": all_events,
        "event_window_counts": {
            "up_cases": len(ups), "down_cases": len(downs),
            "matched_controls": len(enriched_controls),
            "total_samples": len(all_events),
        },
        "collection_plan": {
            "pass_1": "1h OHLCV only across current tradeable PF/PI universe to identify +/-15% daily movers",
            "pass_2": "5m OHLCV only for selected case/control symbol-days to anchor 0.5%, 2%, and 5% timestamps",
            "predictor_window": "48h warm-up + 1h pre-move context + first 0.5%-to-5% path",
            "outcome_window": "12h 5m OHLCV after first 3% touch",
            "high_frequency_window": "trades and order events only from predictor-window start through first 3% touch",
            "time_zone": "Asia/Tehran",
            "full_universe_1h_ohlcv_saved_compressed": True,
            "full_universe_5m_candles_saved": False,
            "indicator_weighting_or_pattern_analysis_performed": False,
            "raw_ticks_persisted": False,
        },
        "coverage": {
            "hourly_universe_failures": len(failures),
            "targeted_5m_failures": len(failures_5m),
            "cases_missing_early_window": len(missing),
            "unmatched_controls": len(unmatched),
            "case_count": len(enriched_cases),
            "matched_control_count": len(enriched_controls),
            "all_case_windows_complete": not missing,
            "all_controls_aligned": not unmatched and len(enriched_controls) == len(valid_cases),
            "case_control_pairs_balanced": len(enriched_controls) == len(valid_cases),
        },
    }
    (OUT / "walk_forward_report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf-8"
    )
    write_csv(OUT / "daily_all_cases.csv", enriched_cases)
    write_csv(OUT / "event_windows.csv", all_events)
    (OUT / "discovery_method.md").write_text(
        "# Two-pass targeted discovery\n\n"
        f"- Completed Tehran days scanned: {days}\n"
        f"- Full universe scan: {len(contracts)} contracts using 1h OHLCV only.\n"
        f"- Targeted 5m collection: {len(selected_days)} event/control symbol-days.\n"
        f"- Qualifying daily movers: up={len(ups)}, down={len(downs)}.\n"
        f"- Matched quiet controls: {len(enriched_controls)}.\n"
        "- No full-universe 5m archive, raw tick archive, scores, or weights are produced.\n"
        "- The artifact contains exact event windows and compact source coverage.\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "up_cases": len(ups), "down_cases": len(downs),
        "matched_controls": len(enriched_controls),
        "contracts_scanned_1h": len(contracts),
        "symbols_fetched_5m": len(five_minute),
        "event_windows": len(all_events), "output": str(OUT),
    }, indent=2), flush=True)


def _fetch_hourly(symbol, start_ms, end_ms):
    with httpx.Client(timeout=30, headers=core.HEADERS) as client:
        rows = fetch_interval_candles(client, symbol, start_ms // 1000, end_ms // 1000, "1h")
    if not rows:
        raise RuntimeError("Kraken returned empty 1h history")
    return symbol, rows


def _fetch_merged_5m(symbol, windows):
    rows = {}
    with httpx.Client(timeout=30, headers=core.HEADERS) as client:
        for left, right in _merge_windows(windows):
            part = core.fetch_candles(client, symbol, left // 1000, right // 1000)
            rows.update({int(x["time"]): x for x in part})
    if not rows:
        raise RuntimeError("Kraken returned empty targeted 5m history")
    return symbol, sorted(rows.values(), key=lambda x: x["time"])


def _merge_windows(windows):
    result = []
    for left, right in sorted(windows):
        if not result or left > result[-1][1]:
            result.append([left, right])
        else:
            result[-1][1] = max(result[-1][1], right)
    return [(x[0], x[1]) for x in result]


if __name__ == "__main__":
    main()
