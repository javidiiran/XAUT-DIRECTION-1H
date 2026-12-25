#!/usr/bin/env python3
"""Stage 1: discover every completed-Tehran-day +/-15% Kraken Futures mover.

Only 5m OHLCV is downloaded for the full current PF/PI universe. No trades,
orders, analytics snapshots, or full-universe candle archive are persisted.
The output is a compact event/control manifest with exact 0.5%-to-5% windows.
"""
from __future__ import annotations

import csv
import json
import os
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import httpx
from research import kraken_weekly_walkforward as core

OUT = Path(os.getenv("RESEARCH_OUTPUT", "research_output"))
TEHRAN = ZoneInfo("Asia/Tehran")
BAR_MS = core.BAR_MS
WARMUP_MS = 48 * 3_600_000
PRE_MOVE_MS = 60 * 60_000
POST_MOVE_MS = 12 * 3_600_000


def completed_tehran_window(days: int):
    now = datetime.now(TEHRAN)
    midnight = datetime(now.year, now.month, now.day, tzinfo=TEHRAN)
    end_ms = int(midnight.timestamp() * 1000)
    return end_ms - days * 24 * 3_600_000, end_ms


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


def _day_rows(rows, day_start, day_end):
    return [x for x in rows if day_start <= int(x["time"]) < day_end]


def find_early_window(case, candles):
    """First 0.5%, 2%, and 5% directional excursions from the Tehran-day open."""
    sign = 1 if case["event_direction"] == "up" else -1
    day_open = float(case["daily_open"])
    rows = _day_rows(candles, int(case["day_start_ms"]), int(case["day_end_ms"]))
    start = first_two = first_five = None
    for bar in rows:
        extreme = float(bar["high"] if sign > 0 else bar["low"])
        excursion = sign * (extreme / day_open - 1.0) * 100.0
        if start is None and excursion >= 0.5:
            start = bar
        if start is not None and first_two is None and excursion >= 2.0:
            first_two = bar
        if start is not None and excursion >= 5.0:
            first_five = bar
            break
    if start is None or first_five is None:
        return None
    start_ms = int(start["time"])
    two_ms = int(first_two["time"]) if first_two else int(first_five["time"])
    five_ms = int(first_five["time"])
    event_time = int(case["event_time_ms"])
    return {
        "move_start_ms": start_ms,
        "first_2pct_ms": two_ms,
        "first_5pct_ms": five_ms,
        "window_start_ms": start_ms - PRE_MOVE_MS,
        "window_end_ms": five_ms,
        "fetch_start_ms": start_ms - PRE_MOVE_MS - WARMUP_MS,
        "fetch_end_ms": five_ms + POST_MOVE_MS,
        "move_duration_minutes": round((five_ms - start_ms) / 60_000, 2),
        "intrabar_order_ambiguous": start_ms == five_ms,
        "event_to_5pct_delay_minutes": round((event_time - five_ms) / 60_000, 2),
        "movement_start_definition": "first 5m high/low reaching 0.5% from Tehran-day open",
        "movement_end_definition": "first 5m high/low reaching 5% from Tehran-day open",
    }


def _control_day_context(control, data):
    rows = _day_rows(
        data.get(control["symbol"], []),
        int(control["event_time_ms"]) // 86_400_000 * 86_400_000,
        int(control["event_time_ms"]) // 86_400_000 * 86_400_000 + 86_400_000,
    )
    # The date boundary is Tehran-local, so resolve by the already matched date.
    from datetime import date
    day = date.fromisoformat(control["tehran_date"])
    start = int(datetime(day.year, day.month, day.day, tzinfo=TEHRAN).timestamp() * 1000)
    end = start + 24 * 3_600_000
    rows = _day_rows(data.get(control["symbol"], []), start, end)
    if not rows:
        return None
    return {
        "daily_open": float(rows[0]["open"]),
        "day_start_ms": start,
        "day_end_ms": end,
    }


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    days = int(os.getenv("RESEARCH_DAYS", "30"))
    start_ms, end_ms = completed_tehran_window(days)
    fetch_start_ms = start_ms - WARMUP_MS - PRE_MOVE_MS
    with httpx.Client(timeout=30, headers=core.HEADERS) as client:
        contracts = core.get_contracts(client)
    if not contracts:
        raise RuntimeError("Kraken returned no currently tradeable PF/PI contracts")
    print(f"Discovery universe: {len(contracts)} current PF/PI contracts", flush=True)

    data = {}
    failures = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            pool.submit(_fetch_one, symbol, fetch_start_ms, end_ms): symbol
            for symbol in contracts
        }
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                key, rows = future.result()
                data[key] = rows
            except Exception as exc:
                failures[symbol] = f"{type(exc).__name__}: {exc}"
            completed = len(data) + len(failures)
            if completed % 10 == 0 or completed == len(contracts):
                print(
                    f"Discovery candles {completed}/{len(contracts)}; "
                    f"failures={len(failures)}",
                    flush=True,
                )

    coverage = []
    for symbol in contracts:
        rows = data.get(symbol, [])
        valid_days = set()
        gaps = 0
        for a, b in zip(rows, rows[1:]):
            if int(b["time"]) - int(a["time"]) > BAR_MS:
                gaps += 1
        for row in rows:
            local = datetime.fromtimestamp(row["time"] / 1000, TEHRAN).date().isoformat()
            valid_days.add(local)
        coverage.append({
            "symbol": symbol,
            "candles_5m": len(rows),
            "first_candle_ms": rows[0]["time"] if rows else None,
            "last_candle_ms": rows[-1]["time"] if rows else None,
            "days_with_candles": len(valid_days),
            "gaps_over_5m": gaps,
            "request_error": failures.get(symbol),
        })
    write_csv(OUT / "universe_coverage.csv", coverage)
    if failures or any(not data.get(symbol) for symbol in contracts):
        raise RuntimeError(
            f"Discovery is incomplete: request failures={len(failures)}, "
            f"empty histories={sum(not data.get(s) for s in contracts)}. "
            "See universe_coverage.csv; no partial discovery is accepted."
        )

    btc = next((s for s in ("PF_XBTUSD", "PI_XBTUSD") if s in data), None)
    if btc is None:
        raise RuntimeError("BTC Futures candles unavailable")
    ups, downs, controls = core.select_case_control(data, btc, start_ms)
    cases = ups + downs
    cases_by_key = {
        (x["tehran_date"], x["symbol"], x["event_direction"]): x
        for x in cases
    }

    enriched_cases = []
    missing_windows = []
    for case in cases:
        window = find_early_window(case, data.get(case["symbol"], []))
        event_id = (
            f'{case["tehran_date"]}|{case["symbol"]}|'
            f'{case["event_direction"]}|{case["event_time_ms"]}'
        )
        if window is None:
            missing_windows.append(event_id)
            enriched_cases.append({**case, "event_id": event_id, "window_status": "missing_0p5_to_5"})
            continue
        enriched_cases.append({
            **case, **window, "event_id": event_id,
            "sample_type": "case", "window_status": "complete",
        })

    enriched_controls = []
    unmatched_controls = []
    for control in controls:
        key = (
            control["matched_tehran_date"],
            control["matched_case_symbol"],
            control["matched_case_direction"],
        )
        case = cases_by_key.get(key)
        if case is None:
            unmatched_controls.append(control)
            continue
        case_id = (
            f'{case["tehran_date"]}|{case["symbol"]}|'
            f'{case["event_direction"]}|{case["event_time_ms"]}'
        )
        case_window = next(
            (x for x in enriched_cases if x["event_id"] == case_id), None
        )
        context = _control_day_context({
            **control, "tehran_date": control["matched_tehran_date"],
            "event_time_ms": control["matched_event_time_ms"],
        }, data)
        if case_window is None or case_window.get("window_status") != "complete" or context is None:
            unmatched_controls.append(control)
            continue
        case_event_time = int(case["event_time_ms"])
        case_five = int(case_window["first_5pct_ms"])
        control_end = int(control["matched_event_time_ms"]) - (case_event_time - case_five)
        duration = case_five - int(case_window["move_start_ms"])
        control_start = control_end - duration
        control_two = control_start + (
            int(case_window["first_2pct_ms"]) - int(case_window["move_start_ms"])
        )
        event_id = (
            f'{control["matched_tehran_date"]}|{control["symbol"]}|'
            f'{control["matched_case_direction"]}|{control["matched_event_time_ms"]}'
        )
        enriched_controls.append({
            **control, **context,
            "event_id": event_id, "sample_type": "control",
            "direction": control["matched_case_direction"],
            "tehran_date": control["matched_tehran_date"],
            "event_time_ms": int(control["matched_event_time_ms"]),
            "move_start_ms": control_start,
            "first_2pct_ms": control_two,
            "first_5pct_ms": control_end,
            "window_start_ms": control_start - PRE_MOVE_MS,
            "window_end_ms": control_end,
            "fetch_start_ms": control_start - PRE_MOVE_MS - WARMUP_MS,
            "fetch_end_ms": control_end + POST_MOVE_MS,
            "move_duration_minutes": round(duration / 60_000, 2),
            "intrabar_order_ambiguous": False,
            "event_to_5pct_delay_minutes": round(
                (int(control["matched_event_time_ms"]) - control_end) / 60_000, 2
            ),
            "matched_case_event_id": case_id,
            "window_status": "complete",
        })

    valid_cases = [x for x in enriched_cases if x.get("window_status") == "complete"]
    if missing_windows:
        raise RuntimeError(
            f"{len(missing_windows)} qualifying daily movers have no complete 0.5%-to-5% "
            "window. See event_windows.csv; discovery is not marked complete."
        )
    if unmatched_controls:
        raise RuntimeError(
            f"{len(unmatched_controls)} matched controls could not be aligned to a case window."
        )

    all_events = valid_cases + enriched_controls

    # Fetch only missing warm-up/forward extensions for selected case/control symbols.
    extensions = {}
    for event in all_events:
        symbol = event["symbol"]
        left = int(event["fetch_start_ms"])
        right = int(event["fetch_end_ms"])
        current = extensions.setdefault(symbol, [left, right])
        current[0] = min(current[0], left)
        current[1] = max(current[1], right)

    def fetch_extension(symbol, left, right):
        rows = []
        with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), headers=core.HEADERS) as client:
            if left < fetch_start_ms:
                rows.extend(core.fetch_candles(client, symbol, left // 1000, fetch_start_ms // 1000))
            if right > end_ms:
                rows.extend(core.fetch_candles(client, symbol, end_ms // 1000, right // 1000))
        return symbol, rows

    with ThreadPoolExecutor(max_workers=6) as pool:
        jobs = {
            pool.submit(fetch_extension, symbol, bounds[0], bounds[1]): symbol
            for symbol, bounds in extensions.items()
            if bounds[0] < fetch_start_ms or bounds[1] > end_ms
        }
        for future in as_completed(jobs):
            symbol, extra = future.result()
            merged = {int(row["time"]): row for row in data.get(symbol, [])}
            merged.update({int(row["time"]): row for row in extra})
            data[symbol] = sorted(merged.values(), key=lambda row: int(row["time"]))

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
            "downloaded": len(data),
            "failures": failures,
            "symbols_with_eligible_daily_history": sum(
                1 for x in coverage if x["days_with_candles"] >= 1
            ),
        },
        "daily_all_up_cases": ups,
        "daily_all_down_cases": downs,
        "matched_quiet_controls": enriched_controls,
        "event_windows": all_events,
        "event_timeline_rows": len(timeline_rows),
        "event_window_counts": {
            "up_cases": len(ups), "down_cases": len(downs),
            "matched_controls": len(enriched_controls),
            "total_samples": len(all_events),
        },
        "collection_plan": {
            "discovery_source": "Kraken Futures 5m OHLCV for the current tradeable PF/PI universe",
            "full_universe_raw_candles_saved": False,
            "high_frequency_data_scope": "selected +/-15% cases and matched quiet controls only",
            "early_move_start": "first 5m directional high/low excursion >=0.5% from Tehran-day open",
            "early_move_end": "first 5m directional high/low excursion >=5% from Tehran-day open",
            "baseline": "48h feature warm-up before the 1h pre-move context",
            "forward_outcome": "12h after the 5% window end",
            "time_zone": "Asia/Tehran",
            "persisted_raw_ticks": False,
            "persisted_discovery_ohlcv": "only 5m OHLCV for event/control symbol-days; full-universe candles are not persisted",
            "indicator_weighting_or_pattern_analysis_performed": False,
        },
        "coverage": {
            "discovery_request_failures": len(failures),
            "cases_missing_early_window": len(missing_windows),
            "unmatched_controls": len(unmatched_controls),
            "all_case_windows_complete": not missing_windows,
            "all_controls_aligned": not unmatched_controls,
        },
    }
    (OUT / "walk_forward_report.json").write_text(
        json.dumps(report, indent=2, allow_nan=False), encoding="utf-8"
    )
    write_csv(OUT / "daily_all_cases.csv", valid_cases)
    write_csv(OUT / "event_windows.csv", all_events)

    # Persist only exact selected case/control windows, including baseline and forward outcomes.
    timeline_rows = []
    for event in all_events:
        symbol = event["symbol"]
        left, right = int(event["fetch_start_ms"]), int(event["fetch_end_ms"])
        move_start = int(event["move_start_ms"])
        move_end = int(event["first_5pct_ms"])
        for bar in data.get(symbol, []):
            ts = int(bar["time"])
            if not left <= ts <= right:
                continue
            phase = (
                "pre_move_warmup" if ts < int(event["window_start_ms"])
                else "pre_move_context" if ts < move_start
                else "early_move_0p5_to_5pct" if ts <= move_end
                else "forward_outcome_12h"
            )
            timeline_rows.append({
                "event_id": event["event_id"], "sample_type": event["sample_type"],
                "symbol": symbol, "tehran_date": event["tehran_date"],
                "direction": event["direction"], "timestamp_ms": ts,
                "time": ts, "phase": phase,
                "open": bar["open"], "high": bar["high"], "low": bar["low"],
                "close": bar["close"], "volume": bar["volume"],
            })
    write_csv(OUT / "daily_event_timeline.csv", timeline_rows)
    (OUT / "discovery_method.md").write_text(
        "# Kraken 30-day targeted discovery\n\n"
        f"- Completed Tehran days: {days}\n"
        f"- Current tradeable PF/PI contracts scanned: {len(contracts)}\n"
        f"- Daily movers >=15%: up={len(ups)}, down={len(downs)}\n"
        f"- Matched quiet controls: {len(enriched_controls)}\n"
        "- Full-universe 5m candles were used in memory for discovery and were not saved.\n"
        "- Only selected case/control windows are persisted, with exact event IDs.\n"
        "- Each case window is the first 0.5% directional touch through the first 5% touch.\n"
        "- One hour of pre-move context, 48h warm-up, and 12h forward OHLCV outcome are included.\n"
        "- No indicator scoring, ranking, weighting, or pattern analysis is performed in this collection stage.\n",
        encoding="utf-8",
    )
    print(json.dumps({
        "up_cases": len(ups), "down_cases": len(downs),
        "matched_controls": len(enriched_controls),
        "symbols": len(contracts), "event_windows": len(all_events),
        "event_timeline_rows": len(timeline_rows),
        "output": str(OUT),
    }, indent=2), flush=True)


def _fetch_one(symbol, start_ms, end_ms):
    with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), headers=core.HEADERS) as client:
        rows = core.fetch_candles(client, symbol, start_ms // 1000, end_ms // 1000)
    if not rows:
        raise RuntimeError("Kraken returned an empty 5m candle history")
    return symbol, rows


if __name__ == "__main__":
    main()
