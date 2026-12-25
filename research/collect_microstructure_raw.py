#!/usr/bin/env python3
"""Collect-only microstructure dataset for the selected +/-15% event windows.

No ranking, score, indicator weights, pattern mining, or model fitting occurs
here. The artifact preserves timestamped 5m OHLCV, compact trade distributions,
order-event aggregates, and hourly OI so those can be re-analysed repeatedly.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import shutil
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
import os
import sys
import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research import ten_indicator_weighted_replay as core
from research import run_minimum_indicator_study as collector

SOURCE = Path(os.getenv("SOURCE_OUTPUT", "research_output"))
OUT = Path(os.getenv("MICROSTRUCTURE_OUTPUT", "microstructure_raw_output"))


def write_csv(path, rows):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows:
        path.write_text("", encoding="utf-8")
        return
    fields = list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def write_csv_gzip(path, rows, fields):
    path.parent.mkdir(parents=True, exist_ok=True)
    with gzip.open(path, "wt", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _checkpoint_path(symbol, partition, root=None):
    safe = ''.join(ch if ch.isalnum() or ch in '_-.' else '_' for ch in symbol)
    directory = (Path(root) if root is not None else OUT) / 'checkpoints' / safe
    directory.mkdir(parents=True, exist_ok=True)
    return directory / (partition + '.json.gz')

def _split_windows(windows, chunk_ms=24 * 3_600_000):
    chunks = []
    for left, right in core.merge_windows(windows):
        cursor = int(left)
        while cursor < int(right):
            edge = min(cursor + chunk_ms, int(right))
            chunks.append((cursor, edge))
            cursor = edge
    return chunks

def _intersections(windows, left, right):
    return [(max(int(a), left), min(int(b), right))
            for a, b in core.merge_windows(windows)
            if max(int(a), left) < min(int(b), right)]

def _fetch_symbol_with_checkpoint(symbol, candle_windows, trade_windows, oi_windows, checkpoint_root=None):
    # Normalize all windows before signing so equivalent list/tuple inputs
    # always reuse the same checkpoints across workflow retries.
    candle_windows = core.merge_windows(candle_windows)
    trade_windows = core.merge_windows(trade_windows)
    oi_windows = core.merge_windows(oi_windows)
    signature_payload = {'symbol': symbol, 'candle_windows': candle_windows,
                         'trade_windows': trade_windows, 'oi_windows': oi_windows,
                         'partition_ms': 24 * 3_600_000, 'version': 4}
    signature = hashlib.sha256(json.dumps(signature_payload, sort_keys=True,
        separators=(',', ':')).encode()).hexdigest()
    all_windows = candle_windows + trade_windows + oi_windows
    chunks = _split_windows(all_windows)
    candles_by_time, trades_by_time, orders_by_time, oi_by_time = {}, {}, {}, {}
    raw_trades, raw_orders, partition_status = {}, {}, []
    checkpoint_hits = 0
    for index, (left, right) in enumerate(chunks):
        partition = f'{index:05d}_{left}_{right}'
        path = _checkpoint_path(symbol, partition, checkpoint_root)
        part_signature = hashlib.sha256(f'{signature}|{left}|{right}'.encode()).hexdigest()
        cached = None
        if path.exists():
            try:
                with gzip.open(path, 'rt', encoding='utf-8') as handle:
                    candidate = json.load(handle)
                if candidate.get('signature') == part_signature and candidate.get('complete'):
                    cached = candidate
                    checkpoint_hits += 1
            except (OSError, ValueError, KeyError, TypeError):
                cached = None
        if cached is None:
            cw = _intersections(candle_windows, left, right)
            tw = _intersections(trade_windows, left, right)
            ow = _intersections(oi_windows, left, right)
            last_error = None
            for attempt in range(3):
                try:
                    result = collector.fetch_symbol_data_complete(
                        symbol, cw, tw, oi_windows=ow, include_raw_records=True)
                    key, candles, trades, orders, status, raw_t, raw_o = result
                    oi = collector.OI_BY_SYMBOL.get(symbol, {})
                    complete = (not status.get('error') and not status.get('failed_chunks')
                        and not status.get('execution_truncated') and not status.get('order_truncated')
                        and not status.get('open_interest_error') and not status.get('open_interest_more')
                        and status.get('candle_gaps_over_5m', 0) == 0)
                    cached = {'signature': part_signature, 'complete': complete,
                        'candles': candles, 'trades': {str(k): v for k, v in trades.items()},
                        'orders': {str(k): v for k, v in orders.items()},
                        'raw_trades': raw_t, 'raw_orders': raw_o,
                        'oi': {str(k): v for k, v in oi.items()}, 'status': status}
                    if complete:
                        # Keep the temporary file beside the final checkpoint;
                        # atomic replace prevents partially-written cache entries.
                        temp = path.with_name(path.name + '.tmp.gz')
                        with gzip.open(temp, 'wt', encoding='utf-8') as handle:
                            json.dump(cached, handle, separators=(',', ':'), allow_nan=False)
                        temp.replace(path)
                    last_error = None
                    break
                except Exception as exc:
                    last_error = f'{type(exc).__name__}: {exc}'
                    print(f'partition retry {symbol} {partition} attempt={attempt+1}: {last_error}', flush=True)
            if cached is None:
                cached = {'complete': False, 'status': {'error': last_error or 'unknown failure'},
                          'candles': [], 'trades': {}, 'orders': {}, 'raw_trades': [],
                          'raw_orders': [], 'oi': {}}
        for row in cached.get('candles', []):
            candles_by_time[int(row['time'])] = row
        trades_by_time.update({int(k): v for k, v in cached.get('trades', {}).items()})
        orders_by_time.update({int(k): v for k, v in cached.get('orders', {}).items()})
        oi_by_time.update({int(k): v for k, v in cached.get('oi', {}).items()})
        for row in cached.get('raw_trades', []):
            raw_trades[tuple(row)] = row
        for row in cached.get('raw_orders', []):
            raw_orders[tuple(row)] = row
        partition_status.append({'partition': partition, 'start_ms': left, 'end_ms': right,
            'complete': bool(cached.get('complete')), 'status': cached.get('status', {})})
        print(f'partition {symbol} {index+1}/{len(chunks)} complete={bool(cached.get("complete"))}', flush=True)
    collector.OI_BY_SYMBOL[symbol] = oi_by_time
    failed = [p for p in partition_status if not p['complete']]
    status = {'partitions_total': len(chunks), 'partitions_complete': len(chunks)-len(failed),
        'checkpoint_hits': checkpoint_hits,
        'resumed_from_checkpoint': checkpoint_hits > 0,
        'partitions_failed': len(failed), 'partition_status': partition_status,
        'candle_gaps_over_5m': sum(p['status'].get('candle_gaps_over_5m', 0) for p in partition_status),
        'execution_truncated': any(p['status'].get('execution_truncated') for p in partition_status),
        'order_truncated': any(p['status'].get('order_truncated') for p in partition_status),
        'open_interest_error': '; '.join(p['status'].get('open_interest_error', '') for p in partition_status if p['status'].get('open_interest_error')) or None,
        'open_interest_more': any(p['status'].get('open_interest_more') for p in partition_status),
        'failed_chunks': [x for p in failed for x in p['status'].get('failed_chunks', [])],
        '_oi_series': oi_by_time}
    return (symbol, sorted(candles_by_time.values(), key=lambda x: int(x['time'])),
        trades_by_time, orders_by_time, status, list(raw_trades.values()), list(raw_orders.values()))

def fetch_btc_context(btc_symbol, events):
    windows = core.merge_windows([
        (int(event["fetch_start_ms"]), int(event["fetch_end_ms"]))
        for event in events
    ])
    candles = {}
    with httpx.Client(timeout=httpx.Timeout(30.0, connect=10.0), headers=core.HEADERS) as client:
        for left, right in _split_windows(windows):
            rows = core.core.fetch_candles(
                client, btc_symbol, left // 1000, right // 1000
            )
            candles.update({int(row["time"]): row for row in rows})
    output = []
    coverage = {}
    for event in events:
        left, right = int(event["fetch_start_ms"]), int(event["fetch_end_ms"])
        rows = [candles[ts] for ts in sorted(candles) if left <= ts <= right]
        gaps = sum(
            1 for a, b in zip(rows, rows[1:])
            if int(b["time"]) - int(a["time"]) > core.BAR_MS
        )
        coverage[event["event_id"]] = {
            "candles": len(rows), "gaps_over_5m": gaps,
            "complete": bool(rows) and gaps == 0,
        }
        for bar in rows:
            output.append({
                "event_id": event["event_id"],
                "event_symbol": event["symbol"],
                "sample_type": event["sample_type"],
                "event_direction": event.get("event_direction", event.get("matched_case_direction")),
                "btc_symbol": btc_symbol,
                "timestamp_ms": int(bar["time"]),
                "open": bar["open"], "high": bar["high"], "low": bar["low"],
                "close": bar["close"], "volume": bar["volume"],
            })
    return output, coverage


def main():
    report_path = SOURCE / "walk_forward_report.json"
    if not report_path.exists():
        raise FileNotFoundError(f"Missing discovery manifest: {report_path}")
    report = json.loads(report_path.read_text(encoding="utf-8"))
    events = report.get("event_windows") or []
    if not events:
        raise RuntimeError("Discovery manifest contains no event/control windows")

    candle_windows = {}
    trade_windows = {}
    oi_windows = {}
    for event in events:
        symbol = event["symbol"]
        left = int(event["fetch_start_ms"])
        move_start = int(event["window_start_ms"])
        move_end = int(event["window_end_ms"])
        right = int(event["fetch_end_ms"])
        candle_windows.setdefault(symbol, []).append((left, right))
        # Individual ticks are retained only for the 1h pre-move context
        # and early move. The 48h baseline stays in compact analytics and OI.
        trade_windows.setdefault(symbol, []).append((move_start, move_end))
        oi_windows.setdefault(symbol, []).append((left, move_end))

    symbols = sorted(candle_windows)
    collected = {}
    coverage = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = {
            pool.submit(
                _fetch_symbol_with_checkpoint,
                symbol,
                core.merge_windows(candle_windows[symbol]),
                core.merge_windows(trade_windows[symbol]),
                core.merge_windows(oi_windows[symbol]),
            ): symbol
            for symbol in symbols
        }
        for future in as_completed(futures):
            symbol = futures[future]
            try:
                key, candles, trades, orders, status, raw_trades, raw_orders = future.result()
                collected[key] = (candles, trades, orders, raw_trades, raw_orders)
                coverage[key] = status
                print(
                    f"raw microstructure {key}: "
                    + json.dumps(status, separators=(",", ":")),
                    flush=True,
                )
            except Exception as exc:
                coverage[symbol] = {"error": f"{type(exc).__name__}: {exc}"}
                print(f"raw microstructure failed {symbol}: {exc}", flush=True)

    candle_rows = []
    trade_rows = []
    order_rows = []
    oi_rows = []
    event_candle_coverage = {}
    raw_trade_rows = []
    raw_order_rows = []
    for event in events:
        symbol = event["symbol"]
        if symbol not in collected:
            continue
        candles, trades, orders, raw_trades, raw_orders = collected[symbol]
        left, right = int(event["fetch_start_ms"]), int(event["fetch_end_ms"])
        move_start = int(event["move_start_ms"])
        context_start = int(event["window_start_ms"])
        trade_right = int(event["window_end_ms"])
        event_candles = [bar for bar in candles if left <= int(bar["time"]) <= right]
        baseline_count = sum(int(bar["time"]) < context_start for bar in event_candles)
        context_count = sum(context_start <= int(bar["time"]) < move_start for bar in event_candles)
        move_count = sum(move_start <= int(bar["time"]) <= trade_right for bar in event_candles)
        forward_count = sum(trade_right < int(bar["time"]) <= right for bar in event_candles)
        candle_gaps = sum(1 for x, y in zip(event_candles, event_candles[1:])
                          if int(y["time"]) - int(x["time"]) > core.BAR_MS)
        first_candle_ms = min((int(x["time"]) for x in event_candles), default=None)
        last_candle_ms = max((int(x["time"]) for x in event_candles), default=None)
        start_edge_gap_ms = first_candle_ms - left if first_candle_ms is not None else None
        end_edge_gap_ms = right - last_candle_ms if last_candle_ms is not None else None
        oi = collector.OI_BY_SYMBOL.get(symbol, {})
        oi_count = sum(left <= int(ts) <= trade_right for ts in oi)
        raw_trade_count = sum(left <= int(row[0]) <= trade_right for row in raw_trades)
        raw_order_count = sum(left <= int(row[0]) <= trade_right for row in raw_orders)
        event_candle_coverage[event["event_id"]] = {
            "symbol": symbol, "baseline_48h_candles": baseline_count,
            "pre_move_1h_candles": context_count, "early_move_candles": move_count,
            "forward_12h_candles": forward_count, "candle_gaps_over_5m": candle_gaps,
            "start_edge_gap_ms": start_edge_gap_ms, "end_edge_gap_ms": end_edge_gap_ms,
            "open_interest_points": oi_count, "raw_trade_records": raw_trade_count,
            "raw_order_events": raw_order_count,
            "complete": all((baseline_count, context_count, move_count, forward_count, oi_count))
                        and candle_gaps == 0
                        and start_edge_gap_ms is not None and start_edge_gap_ms <= core.BAR_MS
                        and end_edge_gap_ms is not None and end_edge_gap_ms <= core.BAR_MS,
        }
        common = {
            "event_id": event["event_id"], "sample_type": event["sample_type"],
            "symbol": symbol,
            "direction": event.get("event_direction", event.get("matched_case_direction")),
            "tehran_date": event.get("tehran_date", event.get("matched_tehran_date")),
            "move_start_ms": event["move_start_ms"],
            "first_2pct_ms": event["first_2pct_ms"],
            "first_5pct_ms": event["first_5pct_ms"],
            "window_start_ms": event["window_start_ms"],
            "window_end_ms": event["window_end_ms"],
            "fetch_start_ms": left, "fetch_end_ms": right,
        }
        for bar in candles:
            ts = int(bar["time"])
            if left <= ts <= right:
                candle_rows.append({
                    **common, "timestamp_ms": ts,
                    "open": bar["open"], "high": bar["high"], "low": bar["low"],
                    "close": bar["close"], "volume": bar["volume"],
                })
        for ts, bucket in trades.items():
            if left <= int(ts) <= trade_right:
                records = bucket.get("records", [])
                notionals = sorted(float(x[3]) for x in records)
                trade_rows.append({
                    **common, "timestamp_ms": int(ts),
                    "buy_notional": bucket.get("buy", 0.0),
                    "sell_notional": bucket.get("sell", 0.0),
                    "trade_count": bucket.get("count", len(records)),
                    "largest_trade_notional": max(notionals) if notionals else None,
                })
        for ts, bucket in orders.items():
            if left <= int(ts) <= trade_right:
                order_rows.append({
                    **common, "timestamp_ms": int(ts), **bucket,
                })
        for ts, side, quantity, price in raw_trades:
            if left <= int(ts) <= trade_right:
                raw_trade_rows.append({
                    **common, "timestamp_ms": int(ts), "side": side,
                    "quantity": quantity, "price": price,
                    "notional": quantity * price,
                })
        for ts, kind, side, quantity, price in raw_orders:
            if left <= int(ts) <= trade_right:
                raw_order_rows.append({
                    **common, "timestamp_ms": int(ts), "event_type": kind,
                    "side": side, "quantity": quantity, "price": price,
                    "notional": quantity * price,
                })
        for ts, value in oi.items():
            if left <= int(ts) <= trade_right:
                oi_rows.append({
                    **common, "timestamp_ms": int(ts),
                    "open_interest_raw_json": json.dumps(
                        value, separators=(",", ":"), allow_nan=False
                    ),
                })

    # Event IDs are retained so overlapping windows remain independently
    # addressable; identical symbol/timestamp observations may repeat by event.
    btc_symbol = report.get("btc_contract")
    btc_rows, btc_coverage = fetch_btc_context(btc_symbol, events) if btc_symbol else ([], {})
    write_csv(OUT / "btc_context_5m.csv", btc_rows)
    write_csv(OUT / "ohlcv_5m.csv", candle_rows)
    write_csv(OUT / "trades_5m_distributions.csv", trade_rows)
    write_csv(OUT / "order_events_5m.csv", order_rows)
    write_csv(OUT / "open_interest_hourly.csv", oi_rows)
    write_csv_gzip(
        OUT / "raw_executions.csv.gz", raw_trade_rows,
        ["event_id", "sample_type", "symbol", "direction", "timestamp_ms",
         "side", "quantity", "price", "notional"],
    )
    write_csv_gzip(
        OUT / "raw_order_events.csv.gz", raw_order_rows,
        ["event_id", "sample_type", "symbol", "direction", "timestamp_ms",
         "event_type", "side", "quantity", "price", "notional"],
    )
    microstructure_complete = (
        len(coverage) == len(symbols)
        and bool(btc_symbol) and len(btc_coverage) == len(events)
        and all(x.get("complete") for x in btc_coverage.values())
        and len(event_candle_coverage) == len(events)
        and all(x.get("complete") for x in event_candle_coverage.values())
        and all(not x.get("error") and not x.get("failed_chunks")
                and not x.get("execution_truncated")
                and not x.get("order_truncated")
                and not x.get("open_interest_error")
                and not x.get("open_interest_more")
                and x.get("candle_gaps_over_5m", 0) == 0
                for x in coverage.values())
    )
    (OUT / "collection_coverage.json").write_text(
        json.dumps({
            "status": "complete" if microstructure_complete else "incomplete",
            "symbols_requested": len(symbols),
            "symbols_returned": len(collected),
            "event_windows": len(events),
            "rows": {
                "ohlcv_5m": len(candle_rows),
                "trades_5m_distributions": len(trade_rows),
                "order_events_5m": len(order_rows),
                "open_interest_hourly": len(oi_rows),
                "raw_executions": len(raw_trade_rows),
                "raw_order_events": len(raw_order_rows),
            },
            "raw_record_files": {
                "executions": "raw_executions.csv.gz",
                "order_events": "raw_order_events.csv.gz",
            },
            "coverage_by_symbol": coverage,
            "btc_context_coverage": btc_coverage,
            "event_candle_coverage": event_candle_coverage,
            "analysis_performed": False,
            "weights_or_scores_applied": False,
            "raw_trade_records_are_grouped_by_5m_bucket": True,
            "trade_records_are_collected_only_until_first_5pct_touch": True,
            "raw_trade_order_window": "1h pre-move context through first 5% touch; 48h baseline uses compact analytics and hourly OI",
            "ohlcv_includes_12h_forward_outcome_window": True,
            "btc_5m_context_collected_for_every_event_window": bool(btc_symbol) and len(btc_coverage) == len(events),
        }, indent=2, allow_nan=False),
        encoding="utf-8",
    )
    print(json.dumps({
        "symbols": len(symbols), "events": len(events),
        "ohlcv_rows": len(candle_rows), "trade_buckets": len(trade_rows),
        "order_buckets": len(order_rows), "oi_rows": len(oi_rows),
        "raw_executions": len(raw_trade_rows), "raw_order_events": len(raw_order_rows),
        "output": str(OUT),
    }, indent=2), flush=True)

    if microstructure_complete:
        shutil.rmtree(OUT / "checkpoints", ignore_errors=True)
    else:
        raise RuntimeError(
            "Microstructure collection is incomplete; inspect collection_coverage.json. "
            "Per-symbol checkpoints are preserved so a retry resumes completed symbols."
        )


if __name__ == "__main__":
    main()
