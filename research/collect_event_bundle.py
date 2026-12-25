#!/usr/bin/env python3
"""Event-isolated raw collector.

Each pump/dump (event_id + symbol + direction) is an independent unit.
Every analytics metric and each microstructure partition is checkpointed;
a failed event cannot block or overwrite another event's data.
No scoring, ranking, weighting, or model fitting is performed.
"""
from __future__ import annotations

import csv
import gzip
import hashlib
import json
import os
import sys
import threading
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path

import httpx

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from research import kraken_four_group_event_timeline as analytics
from research import collect_microstructure_raw as micro

SOURCE = Path(os.getenv("SOURCE_OUTPUT", "research_output"))
OUT = Path(os.getenv("EVENT_OUTPUT", "event_collection_output"))
FOUR = Path(os.getenv("FOUR_GROUP_OUTPUT", "four_group_event_output"))
RAW = Path(os.getenv("MICROSTRUCTURE_OUTPUT", "microstructure_raw_output"))
VERSION = 2
_MICRO_LOCKS = {}
_MICRO_LOCKS_GUARD = threading.Lock()
_PROGRESS_LOCK = threading.Lock()

def _emit_progress(event, stage, status, metric=None, records=None, complete=None, error=None):
    snapshot = {
        "event_id": event["event_id"], "symbol": event["symbol"],
        "stage": stage, "status": status, "metric": metric,
        "records": records, "complete": complete, "error": error,
        "updated_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    path = OUT / "checkpoints" / _safe_id(event["event_id"]) / "progress.json"
    with _PROGRESS_LOCK:
        path.parent.mkdir(parents=True, exist_ok=True)
        temp = path.with_name(path.name + ".tmp")
        temp.write_text(json.dumps(snapshot, separators=(",", ":")), encoding="utf-8")
        temp.replace(path)
        print("LIVE_PROGRESS " + json.dumps(snapshot, separators=(",", ":")), flush=True)
    return snapshot



def _micro_lock_for_symbol(symbol):
    # The legacy collector stores OI in a process-global symbol dictionary.
    # Serialize same-symbol event windows so concurrent events cannot mix OI.
    with _MICRO_LOCKS_GUARD:
        return _MICRO_LOCKS.setdefault(symbol, threading.Lock())


def _safe_id(event_id: str) -> str:
    return hashlib.sha256(event_id.encode("utf-8")).hexdigest()


def event_checkpoint_path(event_id: str) -> Path:
    return OUT / "checkpoints" / _safe_id(event_id) / "event.json.gz"


def load_checkpoint(path: Path, signature: str):
    if not path.exists():
        return None
    try:
        with gzip.open(path, "rt", encoding="utf-8") as handle:
            value = json.load(handle)
        return value if value.get("signature") == signature else None
    except (OSError, ValueError, TypeError):
        return None


def save_checkpoint(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with gzip.open(temp, "wt", encoding="utf-8") as handle:
        json.dump(value, handle, separators=(",", ":"), allow_nan=False)
    temp.replace(path)


def write_csv(path: Path, rows, fields=None):
    path.parent.mkdir(parents=True, exist_ok=True)
    if not rows and not fields:
        path.write_text("", encoding="utf-8")
        return
    names = fields or list(dict.fromkeys(k for row in rows for k in row))
    with path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=names, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _event_signature(event, btc_symbol):
    payload = {
        "version": VERSION, "event_id": event["event_id"],
        "symbol": event["symbol"], "direction": event.get("event_direction", event.get("matched_case_direction")),
        "fetch_start_ms": int(event["fetch_start_ms"]),
        "window_start_ms": int(event["window_start_ms"]),
        "move_start_ms": int(event["move_start_ms"]),
        "window_end_ms": int(event["window_end_ms"]),
        "fetch_end_ms": int(event["fetch_end_ms"]),
        "btc_symbol": btc_symbol,
        "analytics_types": list(analytics.ANALYTICS_TYPES),
    }
    return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def _collect_analytics_metric(client, symbol, kind, event):
    left, right = int(event["fetch_start_ms"]), int(event["window_end_ms"])
    try:
        values, status = analytics.fetch_analytics_series(client, symbol, kind, left, right)
        if kind == "funding" and not values:
            raise RuntimeError("funding endpoint returned no points")
        return {str(k): v for k, v in values.items()}, {
            **status, "error": None, "source": "charts-analytics"
        }
    except Exception as exc:
        if kind == "funding":
            try:
                payload = analytics.request_json(
                    client,
                    "https://futures.kraken.com/derivatives/api/v3/historical-funding-rates",
                    {"symbol": symbol},
                )
                values = analytics.unpack_funding_history(payload, left, right)
                if values:
                    return {str(k): v for k, v in values.items()}, {
                        "pages": 1, "points": len(values), "truncated": False,
                        "error": None, "source": "historical-funding-rates-fallback",
                    }
            except Exception as fallback_exc:
                exc = RuntimeError(f"{exc}; funding fallback: {fallback_exc}")
        return {}, {
            "pages": 0, "points": 0, "truncated": False,
            "error": f"{type(exc).__name__}: {exc}", "source": "charts-analytics",
        }


def collect_event(event, btc_symbol):
    event_id = event["event_id"]
    signature = _event_signature(event, btc_symbol)
    path = event_checkpoint_path(event_id)
    cached = load_checkpoint(path, signature) or {
        "signature": signature, "event_id": event_id,
        "symbol": event["symbol"], "analytics": {}, "analytics_status": {},
        "btc_analytics": {}, "btc_analytics_status": {},
        "microstructure": None, "btc_ohlcv": None,
    }
    _emit_progress(event, "event", "started")
    symbols = [("coin", event["symbol"])]
    if btc_symbol and btc_symbol != event["symbol"]:
        symbols.append(("btc", btc_symbol))

    # Checkpoint after every metric: an interruption only repeats the
    # unfinished metric for this event, never another event or successful metric.
    with httpx.Client(timeout=30, headers=analytics.HEADERS) as client:
        for role, symbol in symbols:
            data_key = "analytics" if role == "coin" else "btc_analytics"
            status_key = "analytics_status" if role == "coin" else "btc_analytics_status"
            for kind in analytics.ANALYTICS_TYPES:
                existing = cached[data_key].get(kind)
                state = cached[status_key].get(kind, {})
                if existing and not state.get("error") and not state.get("truncated"):
                    _emit_progress(event, role + "_analytics", "reused_checkpoint", metric=kind, records=len(existing))
                    continue
                values, status = _collect_analytics_metric(client, symbol, kind, event)
                cached[data_key][kind] = values
                cached[status_key][kind] = status
                save_checkpoint(path, cached)
                _emit_progress(event, role + "_analytics", "complete" if not status.get("error") and not status.get("truncated") else "incomplete", metric=kind, records=len(values), error=status.get("error"))

    # The existing partition collector is scoped beneath this event's
    # checkpoint directory, so same-symbol events never collide.
    if cached.get("microstructure") is None or cached["microstructure"].get("status", {}).get("partitions_failed", 0) > 0:
        micro_root = OUT / "checkpoints" / _safe_id(event_id) / "micro"
        with _micro_lock_for_symbol(event["symbol"]):
            result = micro._fetch_symbol_with_checkpoint(
                event["symbol"],
                [(int(event["fetch_start_ms"]), int(event["fetch_end_ms"]))],
                [(int(event["window_start_ms"]), int(event["window_end_ms"]))],
                [(int(event["fetch_start_ms"]), int(event["window_end_ms"]))],
                checkpoint_root=micro_root,
            )
            key, candles, trades, orders, status, raw_trades, raw_orders = result
            oi = status.pop("_oi_series", {})
        cached["microstructure"] = {
            "candles": candles, "trades": {str(k): v for k, v in trades.items()},
            "orders": {str(k): v for k, v in orders.items()},
            "oi": {str(k): v for k, v in oi.items()},
            "status": status, "raw_trades": raw_trades, "raw_orders": raw_orders,
        }
        save_checkpoint(path, cached)
        _emit_progress(event, "microstructure", "complete" if not status.get("partitions_failed") else "incomplete", records=len(candles) + len(raw_trades) + len(raw_orders))
    else:
        _emit_progress(event, "microstructure", "reused_checkpoint", records=len(cached["microstructure"].get("candles", [])) + len(cached["microstructure"].get("raw_trades", [])) + len(cached["microstructure"].get("raw_orders", [])))

    if cached.get("btc_ohlcv") is None or not all(x.get("complete") for x in cached["btc_ohlcv"].get("coverage", {}).values()):
        rows, coverage = micro.fetch_btc_context(btc_symbol, [event]) if btc_symbol else ([], {})
        cached["btc_ohlcv"] = {"rows": rows, "coverage": coverage}
        save_checkpoint(path, cached)
        _emit_progress(event, "btc_ohlcv", "complete" if all(x.get("complete") for x in coverage.values()) else "incomplete", records=len(rows))
    else:
        _emit_progress(event, "btc_ohlcv", "reused_checkpoint", records=len(cached["btc_ohlcv"].get("rows", [])))

    coin_ok = all(
        cached["analytics_status"].get(k, {}).get("error") is None
        and not cached["analytics_status"].get(k, {}).get("truncated")
        and bool(cached["analytics"].get(k))
        for k in analytics.ANALYTICS_TYPES
    )
    btc_ok = (not btc_symbol) or all(
        cached["btc_analytics_status"].get(k, {}).get("error") is None
        and not cached["btc_analytics_status"].get(k, {}).get("truncated")
        and bool(cached["btc_analytics"].get(k))
        for k in analytics.ANALYTICS_TYPES
    )
    micro_status = cached["microstructure"]["status"]
    micro_ok = (
        not micro_status.get("partitions_failed")
        and not micro_status.get("execution_truncated")
        and not micro_status.get("order_truncated")
        and not micro_status.get("open_interest_error")
        and not micro_status.get("open_interest_more")
        and micro_status.get("candle_gaps_over_5m", 0) == 0
    )
    btc_candle_ok = (not btc_symbol) or all(
        x.get("complete") for x in cached["btc_ohlcv"]["coverage"].values()
    )
    cached["complete"] = bool(coin_ok and btc_ok and micro_ok and btc_candle_ok)
    cached["coverage"] = {
        "coin_analytics_complete": coin_ok, "btc_analytics_complete": btc_ok,
        "microstructure_complete": micro_ok, "btc_ohlcv_complete": btc_candle_ok,
    }
    save_checkpoint(path, cached)
    _emit_progress(event, "event", "complete" if cached["complete"] else "incomplete", complete=cached["complete"])
    print(f"event checkpoint {event_id}: complete={cached['complete']}", flush=True)
    return cached



def validate_event_collection(events, results, errors, btc_symbol):
    """Audit completeness, checkpoint durability, event identity and timestamp bounds."""
    event_ids = [event["event_id"] for event in events]
    duplicate_ids = sorted({value for value in event_ids if event_ids.count(value) > 1})
    audit = {
        "validation_version": 1,
        "event_count_expected": len(events),
        "event_count_returned": len(results),
        "duplicate_event_ids": duplicate_ids,
        "events": {},
        "passed": True,
    }
    for event in events:
        event_id = event["event_id"]
        payload = results.get(event_id)
        issues = []
        checks = {}
        if payload is None:
            issues.append("missing_result")
        else:
            checks["collector_complete_flag"] = payload.get("complete") is True
            if not checks["collector_complete_flag"]:
                issues.append("collector_incomplete")
            coverage = payload.get("coverage", {})
            for key in ("coin_analytics_complete", "btc_analytics_complete",
                        "microstructure_complete", "btc_ohlcv_complete"):
                required = bool(btc_symbol) or key not in ("btc_analytics_complete", "btc_ohlcv_complete")
                if required:
                    checks[key] = coverage.get(key) is True
                    if not checks[key]:
                        issues.append("coverage_failed:" + key)
            signature = _event_signature(event, btc_symbol)
            checkpoint = load_checkpoint(event_checkpoint_path(event_id), signature)
            checks["checkpoint_signature_valid"] = checkpoint is not None
            if checkpoint is None:
                issues.append("checkpoint_missing_or_signature_mismatch")
            start, end = int(event["fetch_start_ms"]), int(event["fetch_end_ms"])
            for role in ("analytics", "btc_analytics"):
                if role == "btc_analytics" and not btc_symbol:
                    continue
                series = payload.get(role, {})
                for metric, points in series.items():
                    try:
                        timestamps = [int(ts) for ts in points]
                    except (TypeError, ValueError):
                        issues.append("invalid_timestamp:" + role + ":" + metric)
                        continue
                    if any(ts < start or ts > end for ts in timestamps):
                        issues.append("timestamp_out_of_event_window:" + role + ":" + metric)
            micro_data = payload.get("microstructure") or {}
            for field in ("raw_trades", "raw_orders"):
                rows = micro_data.get(field, [])
                if any(int(row[0]) < start or int(row[0]) > end for row in rows):
                    issues.append("timestamp_out_of_event_window:" + field)
            btc_data = payload.get("btc_ohlcv") or {}
            if any(int(row.get("timestamp_ms", row.get("time", 0))) < start
                   or int(row.get("timestamp_ms", row.get("time", 0))) > end
                   for row in btc_data.get("rows", [])):
                issues.append("timestamp_out_of_event_window:btc_ohlcv")
        if event_id in errors:
            issues.append("collector_error:" + str(errors[event_id]))
        audit["events"][event_id] = {
            "symbol": event.get("symbol"),
            "complete": not issues,
            "checks": checks,
            "issues": issues,
        }
        if issues:
            audit["passed"] = False
    if duplicate_ids:
        audit["passed"] = False
    audit["events_validated"] = len(audit["events"])
    audit["events_passed"] = sum(x["complete"] for x in audit["events"].values())
    audit["events_failed"] = audit["events_validated"] - audit["events_passed"]
    return audit


def _event_rows(event, payload, btc_symbol):
    event_id, symbol = event["event_id"], event["symbol"]
    start, move, end = int(event["fetch_start_ms"]), int(event["move_start_ms"]), int(event["window_end_ms"])
    direction = event.get("event_direction", event.get("matched_case_direction"))
    day = event.get("tehran_date", event.get("matched_tehran_date"))
    data = payload["analytics"]
    times = {int(ts) for values in data.values() for ts in values if start <= int(ts) <= end}
    grid_start = (start // analytics.BAR_MS) * analytics.BAR_MS
    times.update(range(grid_start, end + 1, analytics.BAR_MS))
    timeline, raw, btc_raw = [], [], []
    for ts in sorted(times):
        phase = ("baseline_48h" if ts < int(event["window_start_ms"])
                 else "pre_move_context_1h" if ts < move
                 else "early_move_0p5_to_5pct")
        row = {"event_id": event_id, "sample_type": event.get("sample_type", "case"),
               "symbol": symbol, "tehran_date": day, "direction": direction,
               "timestamp_ms": ts, "timestamp_tehran": analytics.tehran_iso(ts),
               "phase": phase, "move_start_ms": move,
               "first_2pct_ms": event.get("first_2pct_ms"),
               "first_5pct_ms": event.get("first_5pct_ms")}
        for group, kinds in analytics.GROUPS.items():
            group_data = {}
            for kind in kinds:
                value = data.get(kind, {}).get(str(ts))
                group_data[kind] = value
                if value is not None:
                    raw.append({"event_id": event_id, "sample_type": event.get("sample_type", "case"),
                                "symbol": symbol, "direction": direction, "timestamp_ms": ts,
                                "timestamp_tehran": analytics.tehran_iso(ts), "phase": phase,
                                "group": group, "analytics_type": kind,
                                "raw_value_json": json.dumps(value, separators=(",", ":"), allow_nan=False)})
            row[group + "_json"] = json.dumps(group_data, separators=(",", ":"), allow_nan=False)
        timeline.append(row)
    if btc_symbol:
        for kind, values in payload["btc_analytics"].items():
            group = next(name for name, kinds in analytics.GROUPS.items() if kind in kinds)
            for stamp, value in values.items():
                ts = int(stamp)
                if start <= ts <= end and value is not None:
                    btc_raw.append({"event_id": event_id, "event_symbol": symbol,
                                    "sample_type": event.get("sample_type", "case"),
                                    "direction": direction, "btc_symbol": btc_symbol,
                                    "timestamp_ms": ts, "timestamp_tehran": analytics.tehran_iso(ts),
                                    "phase": ("baseline_48h" if ts < int(event["window_start_ms"])
                                              else "pre_move_context_1h" if ts < move
                                              else "early_move_0p5_to_5pct"),
                                    "group": group, "analytics_type": kind,
                                    "raw_value_json": json.dumps(value, separators=(",", ":"), allow_nan=False)})
    m = payload["microstructure"]
    common = {"event_id": event_id, "sample_type": event.get("sample_type", "case"),
              "symbol": symbol, "direction": direction, "tehran_date": day,
              "move_start_ms": move, "first_2pct_ms": event.get("first_2pct_ms"),
              "first_5pct_ms": event.get("first_5pct_ms"),
              "window_start_ms": event["window_start_ms"], "window_end_ms": event["window_end_ms"],
              "fetch_start_ms": start, "fetch_end_ms": event["fetch_end_ms"]}
    candle_rows = [{**common, "timestamp_ms": int(x["time"]), **{k: x[k] for k in ("open","high","low","close","volume")}}
                   for x in m["candles"] if start <= int(x["time"]) <= int(event["fetch_end_ms"])]
    trade_rows = []
    for stamp, bucket in m["trades"].items():
        ts = int(stamp)
        if start <= ts <= end:
            notionals = [float(x[3]) for x in bucket.get("records", [])]
            trade_rows.append({**common, "timestamp_ms": ts, "buy_notional": bucket.get("buy", 0),
                               "sell_notional": bucket.get("sell", 0), "trade_count": bucket.get("count", 0),
                               "largest_trade_notional": max(notionals) if notionals else None})
    order_rows = [{**common, "timestamp_ms": int(ts), **bucket}
                  for ts, bucket in m["orders"].items() if start <= int(ts) <= end]
    raw_trade_rows = [{**common, "timestamp_ms": int(x[0]), "side": x[1], "quantity": x[2],
                       "price": x[3], "notional": float(x[2]) * float(x[3])}
                      for x in m["raw_trades"] if start <= int(x[0]) <= end]
    raw_order_rows = [{**common, "timestamp_ms": int(x[0]), "event_type": x[1], "side": x[2],
                       "quantity": x[3], "price": x[4], "notional": float(x[3]) * float(x[4])}
                      for x in m["raw_orders"] if start <= int(x[0]) <= end]
    oi_rows = [{**common, "timestamp_ms": int(ts),
                "open_interest_raw_json": json.dumps(value, separators=(",", ":"), allow_nan=False)}
               for ts, value in m["oi"].items() if start <= int(ts) <= end]
    btc_candle_rows = payload["btc_ohlcv"]["rows"] if btc_symbol else []
    return timeline, raw, btc_raw, candle_rows, trade_rows, order_rows, raw_trade_rows, raw_order_rows, oi_rows, btc_candle_rows



def _shared_btc_checkpoint_path():
    return OUT / "checkpoints" / "shared_btc" / "bundle.json.gz"


def _save_json_gzip_atomic(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_name(path.name + ".tmp")
    with gzip.open(temp, "wt", encoding="utf-8") as handle:
        json.dump(payload, handle, separators=(",", ":"), allow_nan=False)
    temp.replace(path)


def prepare_shared_btc_checkpoints(events, btc_symbol):
    """Fetch BTC analytics/candles once for merged event windows, then fan out.

    Event checkpoints remain the public unit of work. Shared source data is
    cached separately so a restart does not repeat completed BTC requests.
    """
    if not btc_symbol or not events:
        return {"enabled": False, "shared_windows": 0, "api_metric_requests": 0}

    windows = analytics.merge_windows([
        (int(event["fetch_start_ms"]), int(event["window_end_ms"]))
        for event in events
    ])
    signature_data = {
        "version": 1, "symbol": btc_symbol,
        "windows": windows, "analytics_types": list(analytics.ANALYTICS_TYPES),
        "candle_windows": analytics.merge_windows([
            (int(event["fetch_start_ms"]), int(event["fetch_end_ms"]))
            for event in events
        ]),
    }
    signature = hashlib.sha256(json.dumps(
        signature_data, sort_keys=True, separators=(",", ":")
    ).encode()).hexdigest()
    shared_path = _shared_btc_checkpoint_path()
    shared = None
    if shared_path.exists():
        try:
            with gzip.open(shared_path, "rt", encoding="utf-8") as handle:
                candidate = json.load(handle)
            if candidate.get("signature") == signature:
                shared = candidate
        except (OSError, ValueError, TypeError):
            shared = None
    if shared is None:
        shared = {
            "signature": signature, "symbol": btc_symbol,
            "analytics": {}, "analytics_status": {},
            "btc_ohlcv": None,
        }

    metric_requests = 0
    with httpx.Client(timeout=30, headers=analytics.HEADERS) as client:
        for kind in analytics.ANALYTICS_TYPES:
            current = shared["analytics"].get(kind, {})
            state = shared["analytics_status"].get(kind, {})
            if current and not state.get("error") and not state.get("truncated"):
                continue
            values = {}
            pages = 0
            errors = []
            truncated = False
            source = "charts-analytics"
            for left, right in windows:
                try:
                    points, status = analytics.fetch_analytics_series(
                        client, btc_symbol, kind, left, right
                    )
                    metric_requests += int(status.get("pages", 0))
                    pages += int(status.get("pages", 0))
                    values.update(points)
                    truncated = truncated or bool(status.get("truncated"))
                    if kind == "funding" and not points:
                        raise RuntimeError("funding endpoint returned no points")
                except Exception as exc:
                    if kind == "funding":
                        try:
                            payload = analytics.request_json(
                                client,
                                "https://futures.kraken.com/derivatives/api/v3/historical-funding-rates",
                                {"symbol": btc_symbol},
                            )
                            fallback = analytics.unpack_funding_history(payload, left, right)
                            if fallback:
                                values.update(fallback)
                                pages += 1
                                source = "historical-funding-rates-fallback"
                                continue
                        except Exception as fallback_exc:
                            exc = RuntimeError(f"{exc}; funding fallback: {fallback_exc}")
                    errors.append(f"{type(exc).__name__}: {exc}")
            shared["analytics"][kind] = {str(ts): value for ts, value in values.items()}
            shared["analytics_status"][kind] = {
                "pages": pages, "points": len(values), "truncated": truncated,
                "error": "; ".join(errors) if errors else None, "source": source,
            }
            _save_json_gzip_atomic(shared_path, shared)
            print("SHARED_BTC_METRIC " + json.dumps({
                "symbol": btc_symbol, "metric": kind, "points": len(values),
                "pages": pages, "error": shared["analytics_status"][kind]["error"],
            }, separators=(",", ":")), flush=True)

    candle_complete = (
        shared.get("btc_ohlcv") is not None
        and len(shared["btc_ohlcv"].get("coverage", {})) == len(events)
        and all(x.get("complete") for x in shared["btc_ohlcv"]["coverage"].values())
    )
    if not candle_complete:
        try:
            rows, coverage = micro.fetch_btc_context(btc_symbol, events)
            shared["btc_ohlcv"] = {"rows": rows, "coverage": coverage}
        except Exception as exc:
            shared["btc_ohlcv"] = {
                "rows": [], "coverage": {
                    event["event_id"]: {
                        "candles": 0, "gaps_over_5m": None, "complete": False,
                        "error": f"{type(exc).__name__}: {exc}",
                    } for event in events
                },
            }
        _save_json_gzip_atomic(shared_path, shared)

    # Fan shared BTC observations into the existing per-event durable format.
    for event in events:
        event_id = event["event_id"]
        path = event_checkpoint_path(event_id)
        cached = load_checkpoint(path, _event_signature(event, btc_symbol)) or {
            "signature": _event_signature(event, btc_symbol), "event_id": event_id,
            "symbol": event["symbol"], "analytics": {}, "analytics_status": {},
            "btc_analytics": {}, "btc_analytics_status": {},
            "microstructure": None, "btc_ohlcv": None,
        }
        left, right = int(event["fetch_start_ms"]), int(event["window_end_ms"])
        for kind in analytics.ANALYTICS_TYPES:
            existing = cached.get("btc_analytics", {}).get(kind, {})
            state = cached.get("btc_analytics_status", {}).get(kind, {})
            if existing and not state.get("error") and not state.get("truncated"):
                continue
            source_values = shared.get("analytics", {}).get(kind, {})
            selected = {
                str(ts): value for ts, value in source_values.items()
                if left <= int(ts) <= right
            }
            source_state = shared.get("analytics_status", {}).get(kind, {})
            cached.setdefault("btc_analytics", {})[kind] = selected
            cached.setdefault("btc_analytics_status", {})[kind] = {
                **source_state, "points": len(selected),
            }
        if cached.get("btc_ohlcv") is None or not all(
            x.get("complete") for x in cached["btc_ohlcv"].get("coverage", {}).values()
        ):
            btc_rows = shared.get("btc_ohlcv", {}).get("rows", [])
            cached["btc_ohlcv"] = {
                "rows": [row for row in btc_rows if row.get("event_id") == event_id],
                "coverage": {
                    event_id: shared.get("btc_ohlcv", {}).get("coverage", {}).get(
                        event_id, {"complete": False, "candles": 0, "gaps_over_5m": None}
                    )
                },
            }
        save_checkpoint(path, cached)

    return {
        "enabled": True, "shared_windows": len(windows),
        "api_metric_requests": metric_requests,
        "btc_candle_events": len(shared.get("btc_ohlcv", {}).get("coverage", {})),
        "metrics_complete": sum(
            bool(shared.get("analytics_status", {}).get(k, {}).get("error") is None)
            and not shared.get("analytics_status", {}).get(k, {}).get("truncated")
            for k in analytics.ANALYTICS_TYPES
        ),
    }


def _shared_metric_path(symbol, kind, left, right):
    safe = _safe_id(symbol)
    return OUT / "checkpoints" / "shared_coin" / safe / kind / f"{left}_{right}.json.gz"


def _load_shared_metric(path, signature):
    return load_checkpoint(path, signature)


def _save_shared_metric(path, signature, symbol, kind, left, right, values, status):
    save_checkpoint(path, {
        "signature": signature, "symbol": symbol, "metric": kind,
        "start_ms": left, "end_ms": right,
        "values": {str(ts): value for ts, value in values.items()},
        "status": status,
    })


def prepare_shared_coin_and_micro_checkpoints(events, btc_symbol, max_workers=4):
    """Collect coin analytics and microstructure once per symbol over merged windows.

    Source observations are checkpointed at shared symbol/range level, then
    fanned into the existing event-isolated checkpoints with exact event bounds.
    """
    by_symbol = {}
    for event in events:
        by_symbol.setdefault(event["symbol"], []).append(event)

    summary = {
        "symbols": len(by_symbol), "analytics_ranges_fetched": 0,
        "analytics_ranges_reused": 0, "analytics_pages": 0,
        "microstructure_symbols_collected": 0, "microstructure_partition_hits": 0,
        "microstructure_partitions": 0, "errors": [],
    }

    def process_symbol(symbol, symbol_events):
        local = {
            "symbol": symbol, "analytics_ranges_fetched": 0,
            "analytics_ranges_reused": 0, "analytics_pages": 0,
            "microstructure_symbols_collected": 0,
            "microstructure_partition_hits": 0, "microstructure_partitions": 0,
            "errors": [],
        }
        prepared = {}
        for event in symbol_events:
            sig = _event_signature(event, btc_symbol)
            cached = load_checkpoint(event_checkpoint_path(event["event_id"]), sig) or {
                "signature": sig, "event_id": event["event_id"], "symbol": symbol,
                "analytics": {}, "analytics_status": {}, "btc_analytics": {},
                "btc_analytics_status": {}, "microstructure": None, "btc_ohlcv": None,
            }
            prepared[event["event_id"]] = cached

        # A given symbol/metric/range is fetched once, regardless of how many
        # event windows overlap it. Existing event checkpoints are never overwritten.
        with httpx.Client(timeout=30, headers=analytics.HEADERS) as client:
            for kind in analytics.ANALYTICS_TYPES:
                missing = [
                    event for event in symbol_events
                    if not (
                        prepared[event["event_id"]].get("analytics", {}).get(kind)
                        and prepared[event["event_id"]].get("analytics_status", {}).get(kind, {}).get("error") is None
                        and not prepared[event["event_id"]].get("analytics_status", {}).get(kind, {}).get("truncated")
                    )
                ]
                ranges = analytics.merge_windows([
                    (int(event["fetch_start_ms"]), int(event["window_end_ms"]))
                    for event in missing
                ])
                range_values = {}
                for left, right in ranges:
                    signature = hashlib.sha256(json.dumps({
                        "version": 1, "symbol": symbol, "metric": kind,
                        "start_ms": left, "end_ms": right,
                    }, sort_keys=True, separators=(",", ":")).encode()).hexdigest()
                    path = _shared_metric_path(symbol, kind, left, right)
                    checkpoint = _load_shared_metric(path, signature)
                    if checkpoint and checkpoint.get("status", {}).get("error") is None and not checkpoint.get("status", {}).get("truncated"):
                        values = {int(ts): value for ts, value in checkpoint.get("values", {}).items()}
                        status = checkpoint["status"]
                        local["analytics_ranges_reused"] += 1
                    else:
                        try:
                            values, status = analytics.fetch_analytics_series(
                                client, symbol, kind, left, right
                            )
                            if kind == "funding" and not values:
                                raise RuntimeError("funding endpoint returned no points")
                            status = {**status, "error": None, "source": "charts-analytics"}
                        except Exception as exc:
                            if kind == "funding":
                                try:
                                    payload = analytics.request_json(
                                        client,
                                        "https://futures.kraken.com/derivatives/api/v3/historical-funding-rates",
                                        {"symbol": symbol},
                                    )
                                    values = analytics.unpack_funding_history(payload, left, right)
                                    if values:
                                        status = {"pages": 1, "points": len(values),
                                                  "truncated": False, "error": None,
                                                  "source": "historical-funding-rates-fallback"}
                                    else:
                                        raise RuntimeError("funding fallback returned no points")
                                except Exception as fallback_exc:
                                    exc = RuntimeError(f"{exc}; funding fallback: {fallback_exc}")
                                    values = {}
                                    status = {"pages": 0, "points": 0, "truncated": False,
                                              "error": f"{type(exc).__name__}: {exc}",
                                              "source": "charts-analytics"}
                            else:
                                values = {}
                                status = {"pages": 0, "points": 0, "truncated": False,
                                          "error": f"{type(exc).__name__}: {exc}",
                                          "source": "charts-analytics"}
                        _save_shared_metric(path, signature, symbol, kind, left, right, values, status)
                        local["analytics_ranges_fetched"] += 1
                    local["analytics_pages"] += int(status.get("pages", 0))
                    range_values.update({int(ts): value for ts, value in values.items()})
                for event in missing:
                    left, right = int(event["fetch_start_ms"]), int(event["window_end_ms"])
                    selected = {str(ts): value for ts, value in range_values.items() if left <= ts <= right}
                    # If the shared fetch had an error, retain it on each dependent event.
                    event_errors = []
                    for a, b in ranges:
                        if max(a, left) < min(b, right):
                            p = _shared_metric_path(symbol, kind, a, b)
                            cached_range = None
                            try:
                                with gzip.open(p, "rt", encoding="utf-8") as handle:
                                    cached_range = json.load(handle)
                            except (OSError, ValueError, TypeError):
                                pass
                            if cached_range and cached_range.get("status", {}).get("error"):
                                event_errors.append(cached_range["status"]["error"])
                    status = {
                        "pages": sum(1 for _ in selected), "points": len(selected),
                        "truncated": False, "error": "; ".join(event_errors) if event_errors else None,
                        "source": "shared-symbol-range",
                    }
                    item = prepared[event["event_id"]]
                    item.setdefault("analytics", {})[kind] = selected
                    item.setdefault("analytics_status", {})[kind] = status
                    save_checkpoint(event_checkpoint_path(event["event_id"]), item)

        # One grouped microstructure collection per coin; its internal 24h
        # partition checkpoints support restart and retry without full recollection.
        needing_micro = [
            event for event in symbol_events
            if prepared[event["event_id"]].get("microstructure") is None
            or prepared[event["event_id"]]["microstructure"].get("status", {}).get("partitions_failed", 0) > 0
        ]
        if needing_micro:
            candle_windows = analytics.merge_windows([
                (int(e["fetch_start_ms"]), int(e["fetch_end_ms"])) for e in needing_micro
            ])
            trade_windows = analytics.merge_windows([
                (int(e["window_start_ms"]), int(e["window_end_ms"])) for e in needing_micro
            ])
            oi_windows = analytics.merge_windows([
                (int(e["fetch_start_ms"]), int(e["window_end_ms"])) for e in needing_micro
            ])
            shared_root = OUT / "checkpoints" / "shared_micro"
            try:
                result = micro._fetch_symbol_with_checkpoint(
                    symbol, candle_windows, trade_windows, oi_windows,
                    checkpoint_root=shared_root,
                )
                _, candles, trades, orders, shared_status, raw_trades, raw_orders = result
                oi = shared_status.get("_oi_series", {})
                local["microstructure_symbols_collected"] += 1
                local["microstructure_partition_hits"] += int(shared_status.get("checkpoint_hits", 0))
                local["microstructure_partitions"] += int(shared_status.get("partitions_total", 0))
                for event in needing_micro:
                    eid = event["event_id"]
                    left, right = int(event["fetch_start_ms"]), int(event["fetch_end_ms"])
                    trade_left, trade_right = int(event["window_start_ms"]), int(event["window_end_ms"])
                    event_candles = [row for row in candles if left <= int(row["time"]) <= right]
                    event_trades = {str(ts): value for ts, value in trades.items()
                                    if trade_left <= int(ts) <= trade_right}
                    event_orders = {str(ts): value for ts, value in orders.items()
                                    if trade_left <= int(ts) <= trade_right}
                    event_oi = {str(ts): value for ts, value in oi.items()
                                if left <= int(ts) <= trade_right}
                    event_raw_trades = [row for row in raw_trades
                                        if trade_left <= int(row[0]) <= trade_right]
                    event_raw_orders = [row for row in raw_orders
                                        if trade_left <= int(row[0]) <= trade_right]
                    gaps = sum(1 for a, b in zip(event_candles, event_candles[1:])
                               if int(b["time"]) - int(a["time"]) > micro.BAR_MS)
                    event_status = {
                        **{k: v for k, v in shared_status.items() if k != "_oi_series"},
                        "candle_gaps_over_5m": gaps,
                        "partitions_failed": int(shared_status.get("partitions_failed", 0)),
                        "open_interest_error": shared_status.get("open_interest_error"),
                        "open_interest_more": shared_status.get("open_interest_more", False),
                        "execution_truncated": shared_status.get("execution_truncated", False),
                        "order_truncated": shared_status.get("order_truncated", False),
                    }
                    item = prepared[eid]
                    item["microstructure"] = {
                        "candles": event_candles, "trades": event_trades,
                        "orders": event_orders, "oi": event_oi,
                        "status": event_status, "raw_trades": event_raw_trades,
                        "raw_orders": event_raw_orders,
                    }
                    save_checkpoint(event_checkpoint_path(eid), item)
            except Exception as exc:
                local["errors"].append(f"microstructure: {type(exc).__name__}: {exc}")
                for event in needing_micro:
                    item = prepared[event["event_id"]]
                    item["microstructure"] = {
                        "candles": [], "trades": {}, "orders": {}, "oi": {},
                        "raw_trades": [], "raw_orders": [],
                        "status": {"partitions_failed": 1, "error": f"{type(exc).__name__}: {exc}"},
                    }
                    save_checkpoint(event_checkpoint_path(event["event_id"]), item)

        print("SHARED_SYMBOL_SUMMARY " + json.dumps(local, separators=(",", ":")), flush=True)
        return local

    with ThreadPoolExecutor(max_workers=max(1, min(max_workers, 4))) as pool:
        futures = [pool.submit(process_symbol, symbol, items) for symbol, items in by_symbol.items()]
        for future in as_completed(futures):
            try:
                item = future.result()
                for key in ("analytics_ranges_fetched", "analytics_ranges_reused",
                            "analytics_pages", "microstructure_symbols_collected",
                            "microstructure_partition_hits", "microstructure_partitions"):
                    summary[key] += item[key]
                summary["errors"].extend(item["errors"])
            except Exception as exc:
                summary["errors"].append(f"{type(exc).__name__}: {exc}")
    summary["analytics_requests_avoided"] = max(
        0, len(events) * len(analytics.ANALYTICS_TYPES) - summary["analytics_ranges_fetched"]
    )
    print("SHARED_COLLECTION_SUMMARY " + json.dumps(summary, separators=(",", ":")), flush=True)
    return summary


def collect_events_two_pass(events, btc_symbol, max_workers=4, collector_fn=None):
    """Finish a first attempt for every event before retrying incomplete events.

    Each event has its own durable-in-job checkpoint. Successful event data is
    retained; only deferred event IDs are submitted in the final pass.
    """
    worker = collector_fn or collect_event
    results, errors = {}, {}
    deferred = []

    def run_pass(batch, pass_name):
        pass_finished = 0
        pass_complete = 0
        with ThreadPoolExecutor(max_workers=max_workers) as pool:
            futures = {pool.submit(worker, event, btc_symbol): event for event in batch}
            for future in as_completed(futures):
                event = futures[future]
                event_id = event["event_id"]
                try:
                    payload = future.result()
                    results[event_id] = payload
                    errors.pop(event_id, None)
                    pass_finished += 1
                    pass_complete += int(bool(payload.get("complete")))
                    if not payload.get("complete", False):
                        deferred.append(event)
                    print(json.dumps({
                        "LIVE_EVENT_RESULT": pass_name, "event_id": event_id,
                        "symbol": event.get("symbol"), "complete": bool(payload.get("complete")),
                        "events_finished_this_pass": pass_finished,
                        "events_complete_this_pass": pass_complete,
                        "events_in_pass": len(batch),
                    }, separators=(",", ":")), flush=True)
                except Exception as exc:
                    errors[event_id] = f"{type(exc).__name__}: {exc}"
                    pass_finished += 1
                    deferred.append(event)
                    print("LIVE_EVENT_RESULT " + json.dumps({
                        "pass": pass_name, "event_id": event_id,
                        "symbol": event.get("symbol"), "complete": False,
                        "events_finished_this_pass": pass_finished,
                        "events_complete_this_pass": pass_complete,
                        "events_in_pass": len(batch), "error": errors[event_id],
                    }, separators=(",", ":")), flush=True)

    # Pass 1 is exhausted across the full event list before any retry begins.
    run_pass(events, "first-pass")

    # Pass 2 visits only incomplete/failed events. Event and partition
    # checkpoints cause successful metrics/partitions to be reused.
    retry_events = list({event["event_id"]: event for event in deferred}.values())
    deferred_ids = [event["event_id"] for event in retry_events]
    if retry_events:
        print("deferred events for final retry: " + json.dumps(deferred_ids), flush=True)
        run_pass(retry_events, "final-retry")
    return results, errors, deferred_ids


def main():
    OUT.mkdir(parents=True, exist_ok=True)
    report = json.loads((SOURCE / "walk_forward_report.json").read_text(encoding="utf-8"))
    events = report.get("event_windows") or []
    if not events:
        raise RuntimeError("Discovery manifest has no event windows")
    btc_symbol = report.get("btc_contract")
    for event in events:
        required = ("event_id","symbol","fetch_start_ms","window_start_ms","move_start_ms",
                    "window_end_ms","fetch_end_ms")
        missing = [k for k in required if event.get(k) in (None, "")]
        if missing:
            raise RuntimeError(f"Event {event.get('event_id')} missing fields: {missing}")

    shared_symbol_summary = prepare_shared_coin_and_micro_checkpoints(events, btc_symbol)
    print("SHARED_SYMBOL_COLLECTION " + json.dumps(shared_symbol_summary, separators=(",", ":")), flush=True)
    shared_btc_summary = prepare_shared_btc_checkpoints(events, btc_symbol)
    print("SHARED_BTC_SUMMARY " + json.dumps(shared_btc_summary, separators=(",", ":")), flush=True)
    results, errors, deferred = collect_events_two_pass(events, btc_symbol)
    execution_validation = validate_event_collection(events, results, errors, btc_symbol)
    (OUT / "execution_validation.json").write_text(json.dumps(execution_validation, indent=2), encoding="utf-8")
    print("EXECUTION_VALIDATION " + json.dumps({k: execution_validation[k] for k in ("passed", "events_validated", "events_passed", "events_failed", "duplicate_event_ids")}, separators=(",", ":")), flush=True)
    print(
        "final retry summary: "
        + json.dumps({
            "first_pass_events": len(events),
            "deferred_events": len(deferred),
            "final_retry_complete": sum(
                bool(results.get(event_id, {}).get("complete")) for event_id in deferred
            ),
        }),
        flush=True,
    )

    all_rows = [[] for _ in range(10)]
    event_coverage = {}
    for event in events:
        payload = results.get(event["event_id"])
        if payload is None:
            event_coverage[event["event_id"]] = {"complete": False, "error": errors.get(event["event_id"])}
            continue
        event_id = event["event_id"]
        event_coverage[event_id] = {
            "complete": payload["complete"], **payload["coverage"],
            "deferred_to_final_retry": event_id in deferred,
            "final_retry_attempted": event_id in deferred,
            "final_retry_complete": bool(payload["complete"]) if event_id in deferred else None,
            "final_retry_error": errors.get(event_id),
        }
        rows = _event_rows(event, payload, btc_symbol)
        for target, part in zip(all_rows, rows):
            target.extend(part)

    (FOUR).mkdir(parents=True, exist_ok=True)
    (RAW).mkdir(parents=True, exist_ok=True)
    names = ["four_group_timestamped_timeline.csv","four_group_raw_analytics_long.csv",
             "btc_context_raw_analytics_long.csv","ohlcv_5m.csv","trades_5m_distributions.csv",
             "order_events_5m.csv","raw_executions.csv.gz","raw_order_events.csv.gz","open_interest_hourly.csv",
             "btc_context_5m.csv"]
    for name, rows in zip(names, all_rows):
        path = (FOUR / name) if name.startswith("four_group") or name == "btc_context_raw_analytics_long.csv" else (RAW / name)
        if name.endswith(".gz"):
            fields = (["event_id","sample_type","symbol","direction","tehran_date","move_start_ms","first_2pct_ms",
                       "first_5pct_ms","window_start_ms","window_end_ms","fetch_start_ms","fetch_end_ms",
                       "timestamp_ms","side","quantity","price","notional"] if "executions" in name else
                      ["event_id","sample_type","symbol","direction","tehran_date","move_start_ms","first_2pct_ms",
                       "first_5pct_ms","window_start_ms","window_end_ms","fetch_start_ms","fetch_end_ms",
                       "timestamp_ms","event_type","side","quantity","price","notional"])
            with gzip.open(path, "wt", newline="", encoding="utf-8") as handle:
                writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
                writer.writeheader(); writer.writerows(rows)
        else:
            write_csv(path, rows)

    analytics_complete = all(
        event_coverage.get(e["event_id"], {}).get("coin_analytics_complete")
        and event_coverage.get(e["event_id"], {}).get("btc_analytics_complete")
        for e in events
    )
    micro_complete = all(
        event_coverage.get(e["event_id"], {}).get("microstructure_complete")
        and event_coverage.get(e["event_id"], {}).get("btc_ohlcv_complete")
        for e in events
    )
    write_csv(FOUR / "event_windows.csv", events)
    (FOUR / "four_group_coverage.json").write_text(json.dumps({
        "collection_status": "complete" if analytics_complete else "incomplete",
        "event_count": len(events), "case_count": sum(e.get("sample_type") == "case" for e in events),
        "control_count": sum(e.get("sample_type") == "control" for e in events),
        "event_coverage": event_coverage, "errors": errors,
        "events_with_missing_core_metrics": {},
        "btc_context_missing_core_metrics": {},
        "analysis_performed": False, "weights_or_scores_applied": False,
    }, indent=2), encoding="utf-8")
    (RAW / "collection_coverage.json").write_text(json.dumps({
        "status": "complete" if micro_complete else "incomplete",
        "symbols_requested": len({e["symbol"] for e in events}),
        "symbols_returned": len(results), "event_windows": len(events),
        "rows": {"ohlcv_5m": len(all_rows[3]), "trades_5m_distributions": len(all_rows[4]),
                 "order_events_5m": len(all_rows[5]), "raw_executions": len(all_rows[6]),
                 "raw_order_events": len(all_rows[7]), "open_interest_hourly": len(all_rows[8])},
        "event_coverage": event_coverage, "errors": errors,
        "btc_context_coverage": {k: v.get("btc_ohlcv_complete", False) for k,v in event_coverage.items()},
        "btc_5m_context_collected_for_every_event_window": all(
            event_coverage.get(e["event_id"], {}).get("btc_ohlcv_complete") for e in events
        ),
        "analysis_performed": False, "weights_or_scores_applied": False,
    }, indent=2), encoding="utf-8")
    print(json.dumps({"events": len(events), "completed": sum(x.get("complete", False) for x in event_coverage.values()),
                      "errors": errors, "analytics_complete": analytics_complete,
                      "microstructure_complete": micro_complete}, indent=2), flush=True)
    if not analytics_complete or not micro_complete or not execution_validation["passed"]:
        raise RuntimeError("Event-isolated raw collection failed execution/data validation; inspect execution_validation.json and per-event checkpoints")


if __name__ == "__main__":
    main()
