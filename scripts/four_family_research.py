"""DIRECTION Motor 2: independent four-family BTC 1H research engine."""
from __future__ import annotations

import argparse
import csv
from bisect import bisect_right
import json
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import accuracy_score, balanced_accuracy_score, confusion_matrix, f1_score, precision_recall_fscore_support, matthews_corrcoef, log_loss
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from nexus.market_data import CHARTS_BASE, REST_BASE, KrakenPublicClient

ONSET_LOOKAHEAD_HOURS = 6
ONSET_MIN_RETURN_ATR = 1.0
ONSET_MIN_PATH_EFFICIENCY = 0.35
ONSET_MIN_DIRECTIONAL_PERSISTENCE = 0.58
CLASSES = ("bearish", "neutral", "bullish")
FAMILIES = {
    "order_flow": ("vpin", "vpin_imbalance", "vpin_trend", "cvd_6", "cvd_24",
                   "trade_imbalance_6", "trade_imbalance_24", "buy_sell_volume_ratio_6"),
    "price_jump": ("jump_z", "jump_count_24", "jump_count_72", "jump_signed_24",
                   "jump_cluster", "jump_intensity_72", "jump_size_mean_24", "jump_bipower_ratio", "jump_signed_z",
                   "jump_robust_z", "jump_robust_signed_z", "jump_robust_count_24",
                   "jump_robust_signed_24", "jump_robust_cluster_6"),
    "time_series_momentum": ("tsmom_1", "tsmom_3", "tsmom_6", "tsmom_12", "tsmom_24", "tsmom_48",
                             "tsmom_vol_scaled_6", "tsmom_vol_scaled_24", "tsmom_consistency",
                             "tsmom_slope_6", "tsmom_slope_24", "tsmom_acceleration_6", "tsmom_efficiency_6",
                             "tsmom_efficiency_24", "tsmom_positive_fraction_24"),
    "volatility": ("btc_realized_vol_6", "btc_realized_vol_24", "btc_realized_vol_72",
                   "volatility_ratio", "btc_range_pct", "downside_vol_24", "upside_vol_24",
                   "bipower_variation_24", "vix_level", "vix_change_6",
                   "btc_implied_vol", "btc_iv_change_6"),
    "trend_structure": ("ema_spread_6_24", "ema_spread_24_72", "rsi_14", "macd_hist_atr",
                        "dmi_spread_14", "plus_di_14", "minus_di_14", "adx_14", "adx_slope_6",
                        "atr_pct_14", "close_location_24", "donchian_position_24", "donchian_position_centered"),
    "volume_flow": ("relative_volume_24", "volume_z_24", "obv_slope_24",
                    "cmf_20", "mfi_14", "vwap_deviation_24"),
    "mean_reversion": ("bollinger_z_20", "bollinger_width_20",
                       "stochastic_k_14", "stochastic_d_3"),
    "futures_context": ("funding_rate", "funding_rate_change_6", "open_interest_change_6",
                        "open_interest_change_24", "open_interest_price_divergence_24",
                        "futures_basis_pct"),
}

CORE_FAMILIES = ("time_series_momentum", "trend_structure", "volatility", "volume_flow")
TECHNICAL_ADDONS = {
    "rsi_7": "trend_structure", "rsi_21": "trend_structure",
    "macd_line_atr": "trend_structure", "macd_signal_atr": "trend_structure",
    "macd_hist_slope_3": "trend_structure", "ema_spread_12_26": "trend_structure",
    "stochastic_k_14": "trend_structure", "stochastic_d_3": "trend_structure",
    "cci_20": "trend_structure", "supertrend_distance_atr": "trend_structure",
    "supertrend_direction": "trend_structure",
    "bollinger_z_20": "trend_structure", "bollinger_width_20": "volatility",
    "atr_pct_14": "volatility",
    "smc_bos_signed": "trend_structure", "smc_liquidity_sweep_signed": "trend_structure",
    "smc_order_block_distance_atr": "trend_structure",
    "sqzmom_value_atr": "trend_structure", "sqzmom_squeeze_on": "volatility",
    "sqzmom_momentum_slope_3": "trend_structure",
}
MODEL_VARIANTS = {
    "01_macd_rsi": {"addons": ("macd_line_atr", "macd_signal_atr", "macd_hist_slope_3", "rsi_7", "rsi_21"), "family_weights": (25, 25, 20, 30)},
    "02_rsi_stochastic": {"addons": ("rsi_7", "rsi_21", "stochastic_k_14", "stochastic_d_3"), "family_weights": (25, 25, 20, 30)},
    "03_macd_ema": {"addons": ("macd_line_atr", "macd_signal_atr", "ema_spread_12_26", "macd_hist_slope_3"), "family_weights": (30, 30, 20, 20)},
    "04_rsi_adx_dmi": {"addons": ("rsi_7", "rsi_21", "supertrend_direction", "supertrend_distance_atr"), "family_weights": (20, 35, 20, 25)},
    "05_macd_rsi_bollinger": {"addons": ("macd_line_atr", "macd_hist_slope_3", "rsi_7", "bollinger_z_20", "bollinger_width_20"), "family_weights": (25, 25, 25, 25)},
    "06_cci_stochastic": {"addons": ("cci_20", "stochastic_k_14", "stochastic_d_3", "rsi_7"), "family_weights": (25, 30, 20, 25)},
    "07_flow_confirmation": {"addons": ("rsi_7",), "family_weights": (20, 25, 20, 35)},
    "08_macd_rsi_volume": {"addons": ("macd_line_atr", "macd_hist_slope_3", "rsi_7"), "family_weights": (25, 25, 15, 35)},
    "09_supertrend_atr": {"addons": ("supertrend_direction", "supertrend_distance_atr", "rsi_7", "macd_line_atr", "atr_pct_14"), "family_weights": (20, 30, 30, 20)},
    "10_diversified": {"addons": tuple(TECHNICAL_ADDONS), "family_weights": (25, 25, 25, 25)},
    "11_smc_sqzmom": {"addons": ("smc_bos_signed", "smc_liquidity_sweep_signed",
        "smc_order_block_distance_atr", "sqzmom_value_atr", "sqzmom_squeeze_on",
        "sqzmom_momentum_slope_3"), "family_weights": (25, 30, 20, 25)},
}


def _finite(value: Any) -> float | None:
    try:
        number = float(value)
        return number if math.isfinite(number) else None
    except (TypeError, ValueError):
        return None


def closed_candles(raw: list[dict[str, Any]], now_ms: int | None = None) -> list[dict[str, float]]:
    now_ms = now_ms or int(datetime.now(timezone.utc).timestamp() * 1000)
    rows = []
    for candle in raw:
        try:
            stamp = int(float(candle["time"]))
            if stamp < 10_000_000_000:
                stamp *= 1000
            if stamp + 3_600_000 > now_ms:
                continue
            row = {"timestamp": stamp}
            for key in ("open", "high", "low", "close", "volume"):
                row[key] = float(candle.get(key) or 0.0)
            if row["close"] > 0 and row["high"] >= row["low"] > 0:
                rows.append(row)
        except (KeyError, TypeError, ValueError):
            continue
    deduped = {row["timestamp"]: row for row in rows}
    ordered = [deduped[key] for key in sorted(deduped)]
    for previous, current in zip(ordered, ordered[1:]):
        if int(current["timestamp"]) - int(previous["timestamp"]) != 3_600_000:
            raise ValueError("1H candle history contains a gap; refusing to treat missing bars as elapsed hours.")
    return ordered


def load_time_series_csv(path: str | None, value_column: str) -> list[tuple[int, float]]:
    if not path:
        return []
    output = []
    with open(path, newline="", encoding="utf-8-sig") as handle:
        for row in csv.DictReader(handle):
            stamp = int(float(row["timestamp"]))
            if stamp < 10_000_000_000:
                stamp *= 1000
            value = _finite(row.get(value_column))
            if value is not None:
                output.append((stamp, value))
    return sorted(output)


def _parse_timestamp_ms(value: Any) -> int:
    if isinstance(value, (int, float)) or str(value).replace(".", "", 1).isdigit():
        stamp = int(float(value))
        return stamp * 1000 if stamp < 10_000_000_000 else stamp
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return int(parsed.timestamp() * 1000)


def normalize_public_execution_events(payload: dict[str, Any]) -> list[dict[str, Any]]:
    """Extract taker-side aggressor direction from Kraken public execution events."""
    normalized = []
    for element in payload.get("elements", []):
        execution = (((element.get("event") or {}).get("Execution") or {}).get("execution") or {})
        taker = execution.get("takerOrder") or {}
        side = str(taker.get("direction", "")).lower()
        volume = _finite(execution.get("quantity"))
        timestamp = execution.get("timestamp") or element.get("timestamp")
        if side in ("buy", "sell") and volume is not None and volume > 0 and timestamp is not None:
            normalized.append({"timestamp": _parse_timestamp_ms(timestamp), "side": side, "volume": volume})
    return normalized


def fetch_public_execution_trades(client: KrakenPublicClient, symbol: str,
                                  since_ms: int, before_ms: int,
                                  max_pages: int = 5000) -> list[dict[str, Any]]:
    """Fetch public historical executions using Kraken continuation tokens."""
    url = f"https://futures.kraken.com/api/history/v3/market/{symbol}/executions"
    token, seen_tokens, output = None, set(), []
    for _ in range(max_pages):
        params = {"since": int(since_ms), "before": int(before_ms), "sort": "asc", "count": 1000}
        if token:
            params["continuation_token"] = token
        payload = client._get(url, params)
        output.extend(normalize_public_execution_events(payload))
        next_token = payload.get("continuationToken") or payload.get("nextContinuationToken")
        if not payload.get("elements") or not next_token:
            break
        if next_token in seen_tokens:
            raise RuntimeError("Kraken execution history repeated a continuation token; refusing a possibly truncated trade sample.")
        seen_tokens.add(next_token)
        token = next_token
        time.sleep(0.12)
    else:
        raise RuntimeError(f"Execution history exceeded the {max_pages}-page safety limit; refusing a silently truncated trade sample.")
    return sorted(output, key=lambda row: row["timestamp"])


def fetch_historical_funding_context(client: KrakenPublicClient, symbol: str) -> list[dict[str, Any]]:
    payload = client._get(f"{REST_BASE}/historical-funding-rates", {"symbol": symbol})
    rates = payload.get("rates") or []
    normalized = []
    for row in rates:
        try:
            stamp = _parse_timestamp_ms(row["timestamp"])
            rate = _finite(row.get("relativeFundingRate"))
            if rate is None:
                rate = _finite(row.get("fundingRate"))
            if rate is not None:
                normalized.append((stamp, rate))
        except (KeyError, TypeError, ValueError):
            continue
    normalized.sort()
    result = []
    for index, (stamp, rate) in enumerate(normalized):
        previous = [value for ts, value in normalized[:index] if ts <= stamp - 6 * 3_600_000]
        result.append({"timestamp": stamp, "funding_rate": rate,
                       "funding_rate_change_6": rate - previous[-1] if previous else None})
    return result


def fetch_historical_basis_context(client: KrakenPublicClient, symbol: str,
                                   lookback_hours: int) -> list[dict[str, Any]]:
    """Derive historical futures basis from paired mark and spot candles, never current ticker snapshots."""
    now = int(datetime.now(timezone.utc).timestamp())
    start = now - int(lookback_hours) * 3600
    series = {}
    for tick_type in ("mark", "spot"):
        candles = []
        cursor = start
        while cursor < now:
            end = min(now, cursor + 4_000 * 3600)
            payload = client._get(f"{CHARTS_BASE}/{tick_type}/{symbol}/1h", {"from": cursor, "to": end})
            candles.extend(payload.get("candles") or [])
            cursor = end + 1
        series[tick_type] = {_parse_timestamp_ms(row["time"]): _finite(row.get("close"))
                             for row in candles if row.get("time") is not None}
    result = []
    for stamp in sorted(set(series["mark"]) & set(series["spot"])):
        mark, spot = series["mark"][stamp], series["spot"][stamp]
        if mark is not None and spot is not None and spot > 0:
            result.append({"timestamp": stamp + 3_600_000,
                           "futures_basis_pct": mark / spot - 1.0})
    return result


def parse_open_interest_analytics(payload: dict[str, Any], interval_seconds: int) -> list[dict[str, Any]]:
    """Parse Kraken's parallel timestamp/data OHLC analytics response; use only interval close."""
    result = payload.get("result") or {}
    timestamps = result.get("timestamp") or []
    values = result.get("data") or []
    rows = []
    for stamp, ohlc in zip(timestamps, values):
        try:
            close = _finite(ohlc[3]) if isinstance(ohlc, (list, tuple)) and len(ohlc) >= 4 else None
            if close is None or close <= 0:
                continue
            available_at = _parse_timestamp_ms(stamp) + int(interval_seconds) * 1000
            rows.append({"timestamp": available_at, "open_interest_value": close})
        except (TypeError, ValueError, IndexError):
            continue
    return rows


def add_open_interest_changes(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Derive 6h/24h percentage changes from timestamped OI closes, allowing 4h sampling."""
    ordered = sorted(rows, key=lambda row: int(row["timestamp"]))
    result = []
    timestamps = [int(row["timestamp"]) for row in ordered]
    for index, row in enumerate(ordered):
        stamp = int(row["timestamp"])
        current = _finite(row.get("open_interest_value"))
        item = dict(row)
        for hours in (6, 24):
            target = stamp - hours * 3_600_000
            prior_index = bisect_right(timestamps, target, 0, index) - 1
            prior = ordered[prior_index] if prior_index >= 0 else None
            prior_value = _finite(prior.get("open_interest_value")) if prior else None
            prior_stamp = int(prior["timestamp"]) if prior else 0
            if (current is not None and prior_value is not None and prior_value > 0
                    and stamp - prior_stamp <= (hours + 4) * 3_600_000):
                item[f"open_interest_change_{hours}"] = current / prior_value - 1.0
            else:
                item[f"open_interest_change_{hours}"] = None
        result.append(item)
    return result


def fetch_historical_open_interest_context(client: KrakenPublicClient, symbol: str) -> list[dict[str, Any]]:
    """Fetch Kraken's 4h history plus denser recent 1h OI analytics."""
    collected, errors = [], []
    for interval in (14_400, 3_600):
        try:
            payload = client._get(
                f"{CHARTS_BASE}/analytics/{symbol}/open-interest",
                {"interval": interval, "count": 2000},
            )
            collected.extend(parse_open_interest_analytics(payload, interval))
            time.sleep(0.12)
        except Exception as exc:
            errors.append(f"{interval}s: {type(exc).__name__}: {exc}")
    if not collected and errors:
        raise RuntimeError("; ".join(errors))
    deduped = {}
    for row in sorted(collected, key=lambda item: int(item["timestamp"])):
        deduped[int(row["timestamp"])] = row
    return add_open_interest_changes(list(deduped.values()))


def merge_timestamped_context(*sources: list[dict[str, Any]]) -> list[dict[str, Any]]:
    merged: dict[int, dict[str, Any]] = {}
    for source in sources:
        for row in source:
            stamp = int(row["timestamp"])
            merged.setdefault(stamp, {"timestamp": stamp}).update(row)
    return [merged[key] for key in sorted(merged)]


def _latest_external(series: list[tuple[int, float]], stamp: int, max_age_ms: int = 6 * 3_600_000) -> float | None:
    candidate = None
    for ts, value in series:
        if ts > stamp:
            break
        candidate = (ts, value)
    if candidate is None or stamp - candidate[0] > max_age_ms:
        return None
    return candidate[1]


def estimate_vpin_bucket_volume(candles: list[dict[str, Any]],
                               daily_buckets: int = 30,
                               buckets_per_day: int = 50) -> float | None:
    """Estimate equal-volume bucket size from recent BTC-base daily futures volume."""
    daily: dict[int, float] = {}
    counts: dict[int, int] = {}
    for candle in candles:
        stamp = int(candle["timestamp"])
        day = stamp // 86_400_000
        volume = _finite(candle.get("volume"))
        if volume is not None and volume > 0:
            daily[day] = daily.get(day, 0.0) + volume
            counts[day] = counts.get(day, 0) + 1
    complete_days = [daily[day] for day in sorted(daily) if counts.get(day, 0) >= 20]
    recent = complete_days[-daily_buckets:]
    if len(recent) < 7 or buckets_per_day <= 0:
        return None
    bucket = float(np.median(recent)) / buckets_per_day
    return bucket if math.isfinite(bucket) and bucket > 0 else None


def _vpin_series(trades: list[dict[str, Any]], bucket_volume: float, window: int = 50) -> dict[int, tuple[float, float]]:
    """True volume-bucket VPIN from aggressor-side trades; never infer sides from candles."""
    if bucket_volume <= 0:
        raise ValueError("VPIN bucket_volume must be positive.")
    normalized = []
    for trade in trades:
        stamp = int(float(trade["timestamp"]))
        if stamp < 10_000_000_000:
            stamp *= 1000
        side = str(trade.get("side", "")).lower()
        volume = _finite(trade.get("volume"))
        if side not in ("buy", "sell") or volume is None or volume <= 0:
            continue
        normalized.append((stamp, side, volume))
    normalized.sort()
    buckets = []
    buy = sell = total = 0.0
    bucket_end = None
    for stamp, side, volume in normalized:
        remaining = volume
        while remaining > 1e-12:
            take = min(remaining, bucket_volume - total)
            if side == "buy":
                buy += take
            else:
                sell += take
            total += take
            remaining -= take
            bucket_end = stamp
            if total >= bucket_volume - 1e-12:
                buckets.append((bucket_end, abs(buy - sell) / bucket_volume, (buy - sell) / bucket_volume))
                buy = sell = total = 0.0
    result = {}
    for index, (stamp, imbalance, signed) in enumerate(buckets):
        start = max(0, index - window + 1)
        sample = buckets[start:index + 1]
        result[stamp] = (sum(item[1] for item in sample) / len(sample),
                         sum(item[2] for item in sample) / len(sample))
    return result


def _latest_vpin(series: dict[int, tuple[float, float]], stamp: int, max_age_ms: int = 3_600_000):
    eligible = [ts for ts in series if ts <= stamp]
    if not eligible:
        return None, None
    latest = max(eligible)
    if stamp - latest > max_age_ms:
        return None, None
    return series[latest]


def _ema(values: np.ndarray, span: int) -> np.ndarray:
    values = np.asarray(values, dtype=float)
    output = np.empty(len(values), dtype=float)
    if not len(values):
        return output
    alpha = 2.0 / (span + 1.0)
    output[0] = values[0]
    for index in range(1, len(values)):
        output[index] = alpha * values[index] + (1.0 - alpha) * output[index - 1]
    return output


def _wilder_rsi(closes: np.ndarray, period: int = 14) -> np.ndarray:
    closes = np.asarray(closes, dtype=float)
    result = np.full(len(closes), np.nan, dtype=float)
    if len(closes) <= period:
        return result
    changes = np.diff(closes)
    gains = np.maximum(changes, 0.0)
    losses = np.maximum(-changes, 0.0)
    avg_gain = float(np.mean(gains[:period]))
    avg_loss = float(np.mean(losses[:period]))
    result[period] = 100.0 if avg_loss <= 1e-12 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    for index in range(period + 1, len(closes)):
        avg_gain = ((period - 1) * avg_gain + float(gains[index - 1])) / period
        avg_loss = ((period - 1) * avg_loss + float(losses[index - 1])) / period
        result[index] = 100.0 if avg_loss <= 1e-12 else 100.0 - 100.0 / (1.0 + avg_gain / avg_loss)
    return result


def _wilder_dmi(highs: np.ndarray, lows: np.ndarray, true_range: np.ndarray,
                period: int = 14) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    size = len(highs)
    plus_di = np.full(size, np.nan, dtype=float)
    minus_di = np.full(size, np.nan, dtype=float)
    adx = np.full(size, np.nan, dtype=float)
    atr = np.full(size, np.nan, dtype=float)
    plus_dm = np.zeros(size, dtype=float)
    minus_dm = np.zeros(size, dtype=float)
    for index in range(1, size):
        up = float(highs[index] - highs[index - 1])
        down = float(lows[index - 1] - lows[index])
        plus_dm[index] = up if up > down and up > 0 else 0.0
        minus_dm[index] = down if down > up and down > 0 else 0.0
    if size <= 2 * period:
        return plus_di, minus_di, adx, atr
    tr_smooth = float(np.sum(true_range[1:period + 1]))
    plus_smooth = float(np.sum(plus_dm[1:period + 1]))
    minus_smooth = float(np.sum(minus_dm[1:period + 1]))
    dx = np.full(size, np.nan, dtype=float)
    for index in range(period, size):
        if index > period:
            tr_smooth = tr_smooth - tr_smooth / period + float(true_range[index])
            plus_smooth = plus_smooth - plus_smooth / period + plus_dm[index]
            minus_smooth = minus_smooth - minus_smooth / period + minus_dm[index]
        atr[index] = tr_smooth / period
        plus_di[index] = 100.0 * plus_smooth / max(tr_smooth, 1e-12)
        minus_di[index] = 100.0 * minus_smooth / max(tr_smooth, 1e-12)
        dx[index] = 100.0 * abs(plus_di[index] - minus_di[index]) / max(plus_di[index] + minus_di[index], 1e-12)
    first_adx = 2 * period - 1
    adx[first_adx] = float(np.nanmean(dx[period:first_adx + 1]))
    for index in range(first_adx + 1, size):
        adx[index] = ((period - 1) * adx[index - 1] + dx[index]) / period
    return plus_di, minus_di, adx, atr


def build_features(candles: list[dict[str, float]], trades: list[dict[str, Any]] | None = None,
                   vix: list[tuple[int, float]] | None = None,
                   btc_iv: list[tuple[int, float]] | None = None,
                   vpin_bucket_volume: float | None = None) -> list[dict[str, Any]]:
    """Create point-in-time features. External series are backward-asof joined only."""
    if len(candles) < 80:
        raise ValueError("At least 80 closed 1H candles are required.")
    if any(int(b["timestamp"]) - int(a["timestamp"]) != 3_600_000
           for a, b in zip(candles, candles[1:])):
        raise ValueError("Feature input must be a continuous sequence of closed 1H candles.")
    closes = np.asarray([float(x["close"]) for x in candles], dtype=float)
    highs = np.asarray([float(x["high"]) for x in candles], dtype=float)
    lows = np.asarray([float(x["low"]) for x in candles], dtype=float)
    opens = np.asarray([float(x["open"]) for x in candles], dtype=float)
    volumes = np.asarray([float(x.get("volume", 0)) for x in candles], dtype=float)
    log_returns = np.diff(np.log(closes), prepend=np.log(closes[0]))
    tr = np.maximum(highs - lows, np.maximum(np.abs(highs - np.roll(closes, 1)),
                                             np.abs(lows - np.roll(closes, 1))))
    tr[0] = highs[0] - lows[0]
    ema6, ema12, ema24, ema26, ema72 = _ema(closes, 6), _ema(closes, 12), _ema(closes, 24), _ema(closes, 26), _ema(closes, 72)
    macd_line = _ema(closes, 12) - _ema(closes, 26)
    macd_signal = _ema(macd_line, 9)
    macd_hist = macd_line - macd_signal
    rsi14 = _wilder_rsi(closes, 14)
    rsi7 = _wilder_rsi(closes, 7)
    rsi21 = _wilder_rsi(closes, 21)
    plus_di_series, minus_di_series, adx_series, atr_series = _wilder_dmi(highs, lows, tr, 14)
    rv = {}
    for window in (6, 24, 72):
        rv[window] = np.full(len(candles), np.nan)
        for i in range(window, len(candles)):
            rv[window][i] = float(np.std(log_returns[i-window+1:i+1], ddof=1) * math.sqrt(24*365))
    vpin = _vpin_series(trades or [], float(vpin_bucket_volume or 0)) if trades and vpin_bucket_volume else {}
    normalized_trades = []
    for trade in trades or []:
        try:
            ts = int(float(trade["timestamp"]))
            if ts < 10_000_000_000:
                ts *= 1000
            side = str(trade.get("side", "")).lower()
            size = _finite(trade.get("volume"))
            if side in ("buy", "sell") and size is not None and size > 0:
                normalized_trades.append((ts, side, size))
        except (KeyError, TypeError, ValueError):
            continue
    normalized_trades.sort()
    output = []
    supertrend_direction_state = 1.0
    supertrend_upper_state = None
    supertrend_lower_state = None
    for i, candle in enumerate(candles):
        if i < 72:
            continue
        stamp = int(candle["timestamp"])
        feature_cutoff = stamp + 3_600_000  # candle close; all inputs must be observable by this instant
        features: dict[str, Any] = {
            "timestamp": stamp,
            "feature_cutoff_timestamp": feature_cutoff,
            "feature_timeframe": "1h",
            "feature_history_hours": 72,
        }
        for window in (1, 3, 6, 12, 24, 48):
            ret = closes[i] / closes[i-window] - 1.0
            features[f"tsmom_{window}"] = ret
        features["tsmom_acceleration_6"] = features["tsmom_6"] - (closes[i-6] / closes[i-12] - 1.0)
        for window in (6, 24):
            scale = float(np.std(log_returns[i-window+1:i+1], ddof=1))
            features[f"tsmom_vol_scaled_{window}"] = features[f"tsmom_{window}"] / max(scale * math.sqrt(window), 1e-8)
        signs = np.sign(log_returns[i-23:i+1])
        features["tsmom_consistency"] = abs(float(np.mean(signs)))
        for window in (6, 24):
            segment = np.log(closes[i-window+1:i+1])
            x = np.arange(window, dtype=float)
            features[f"tsmom_slope_{window}"] = float(np.polyfit(x, segment, 1)[0])
            path = float(np.sum(np.abs(np.diff(segment))))
            features[f"tsmom_efficiency_{window}"] = abs(float(segment[-1] - segment[0])) / max(path, 1e-12)
        features["tsmom_positive_fraction_24"] = float(np.mean(log_returns[i-23:i+1] > 0))
        # Jump threshold is estimated from trailing realized variation only.
        trailing = log_returns[i-72:i]
        sigma = float(np.std(trailing, ddof=1)) if len(trailing) > 2 else 0.0
        trailing_median = float(np.median(trailing)) if len(trailing) else 0.0
        mad_sigma = 1.4826 * float(np.median(np.abs(trailing - trailing_median))) if len(trailing) else 0.0
        robust_sigma = max(mad_sigma if mad_sigma > 1e-8 else sigma, 1e-8)
        jump_z = abs(float(log_returns[i])) / max(sigma, 1e-8)
        robust_signed_return = float(log_returns[i]) - trailing_median
        features["jump_robust_z"] = abs(robust_signed_return) / robust_sigma
        features["jump_robust_signed_z"] = robust_signed_return / robust_sigma
        robust_flags = np.abs(log_returns[i-71:i+1] - trailing_median) > (4.0 * robust_sigma)
        robust_jumps = (log_returns[i-23:i+1] - trailing_median)[
            np.abs(log_returns[i-23:i+1] - trailing_median) > (4.0 * robust_sigma)]
        features["jump_robust_count_24"] = int(np.sum(robust_flags[-24:]))
        features["jump_robust_signed_24"] = float(np.sum(np.sign(robust_jumps))) if len(robust_jumps) else 0.0
        features["jump_robust_cluster_6"] = int(np.sum(robust_flags[-6:]))
        features["jump_z"] = jump_z
        features["jump_signed_z"] = math.copysign(jump_z, float(log_returns[i])) if log_returns[i] != 0 else 0.0
        jump_flags = np.abs(log_returns[i-71:i+1]) > (4.0 * max(sigma, 1e-8))
        features["jump_count_24"] = int(np.sum(jump_flags[-24:]))
        features["jump_count_72"] = int(np.sum(jump_flags))
        signed_jumps = log_returns[i-23:i+1][np.abs(log_returns[i-23:i+1]) > 4.0 * max(sigma, 1e-8)]
        features["jump_signed_24"] = float(np.sum(np.sign(signed_jumps))) if len(signed_jumps) else 0.0
        features["jump_cluster"] = float(np.sum(jump_flags[-6:]))
        features["jump_intensity_72"] = float(np.mean(jump_flags))
        jump_sizes = np.abs(log_returns[i-23:i+1][np.abs(log_returns[i-23:i+1]) > 4.0 * max(sigma, 1e-8)])
        features["jump_size_mean_24"] = float(np.mean(jump_sizes)) if len(jump_sizes) else 0.0
        local_r = log_returns[i-23:i+1]
        bipower = (math.pi / 2.0) * float(np.sum(np.abs(local_r[1:]) * np.abs(local_r[:-1])))
        realized_var = float(np.sum(local_r ** 2))
        features["jump_bipower_ratio"] = max(0.0, (realized_var - bipower) / max(realized_var, 1e-12))
        features["bipower_variation_24"] = bipower
        downside = local_r[local_r < 0]
        upside = local_r[local_r > 0]
        features["downside_vol_24"] = float(np.sqrt(np.mean(downside ** 2))) if len(downside) else 0.0
        features["upside_vol_24"] = float(np.sqrt(np.mean(upside ** 2))) if len(upside) else 0.0
        features["btc_realized_vol_6"] = float(rv[6][i])
        features["btc_realized_vol_24"] = float(rv[24][i])
        features["btc_realized_vol_72"] = float(rv[72][i])
        features["volatility_ratio"] = float(rv[6][i] / max(rv[72][i], 1e-10))
        features["btc_range_pct"] = float(np.mean((highs[i-5:i+1] - lows[i-5:i+1]) / closes[i-5:i+1]))
        # Standard EMA/MACD and Wilder-smoothed RSI/DMI/ADX/ATR.
        features["ema_spread_6_24"] = ema6[i] / max(ema24[i], 1e-12) - 1.0
        features["ema_spread_24_72"] = ema24[i] / max(ema72[i], 1e-12) - 1.0
        features["rsi_14"] = float(rsi14[i])
        features["rsi_7"] = float(rsi7[i])
        features["rsi_21"] = float(rsi21[i])
        features["macd_line_atr"] = float(macd_line[i]) / max(float(atr_series[i]), 1e-12)
        features["macd_signal_atr"] = float(macd_signal[i]) / max(float(atr_series[i]), 1e-12)
        features["macd_hist_atr"] = float(macd_hist[i]) / max(float(atr_series[i]), 1e-12)
        features["macd_hist_slope_3"] = float(np.polyfit(np.arange(3, dtype=float), macd_hist[i-2:i+1], 1)[0]) / max(float(atr_series[i]), 1e-12)
        features["ema_spread_12_26"] = float(ema12[i] / max(ema26[i], 1e-12) - 1.0)
        stoch_high = float(np.max(highs[i-13:i+1]))
        stoch_low = float(np.min(lows[i-13:i+1]))
        features["stochastic_k_14"] = 100.0 * (closes[i] - stoch_low) / max(stoch_high - stoch_low, 1e-12)
        stoch_values = [
            100.0 * (closes[j] - float(np.min(lows[j-13:j+1]))) /
            max(float(np.max(highs[j-13:j+1])) - float(np.min(lows[j-13:j+1])), 1e-12)
            for j in range(i-2, i+1)
        ]
        features["stochastic_d_3"] = float(np.mean(stoch_values))
        typical_now = (highs[i] + lows[i] + closes[i]) / 3.0
        typical_window = (highs[i-19:i+1] + lows[i-19:i+1] + closes[i-19:i+1]) / 3.0
        typical_mean = float(np.mean(typical_window))
        typical_mad = float(np.mean(np.abs(typical_window - typical_mean)))
        features["cci_20"] = (typical_now - typical_mean) / max(0.015 * typical_mad, 1e-12)
        # SMC-inspired, strictly point-in-time structure/liquidity features.
        prior_swing_high = float(np.max(highs[i-20:i]))
        prior_swing_low = float(np.min(lows[i-20:i]))
        bos_up = closes[i] > prior_swing_high
        bos_down = closes[i] < prior_swing_low
        features["smc_bos_signed"] = 1.0 if bos_up else (-1.0 if bos_down else 0.0)
        sweep_high = highs[i] > prior_swing_high and closes[i] < prior_swing_high
        sweep_low = lows[i] < prior_swing_low and closes[i] > prior_swing_low
        features["smc_liquidity_sweep_signed"] = 1.0 if sweep_low else (-1.0 if sweep_high else 0.0)
        # Last opposite candle before a confirmed 20-bar structure break as a proxy OB zone.
        ob_distance = (closes[i] - (opens[i-1] + closes[i-1]) / 2.0) / max(float(atr_series[i]), 1e-12)
        features["smc_order_block_distance_atr"] = float(np.clip(ob_distance, -10.0, 10.0))
        # LazyBear-style squeeze momentum: Bollinger bands inside/outside Keltner channel.
        sq_close = closes[i-19:i+1]
        sq_high = highs[i-19:i+1]
        sq_low = lows[i-19:i+1]
        sq_mid = float(np.mean(sq_close))
        sq_std = float(np.std(sq_close, ddof=0))
        sq_atr = float(np.mean(tr[i-19:i+1]))
        bb_upper, bb_lower = sq_mid + 2.0 * sq_std, sq_mid - 2.0 * sq_std
        kc_mid = float(_ema(closes[:i+1], 20)[-1])
        kc_upper, kc_lower = kc_mid + 1.5 * sq_atr, kc_mid - 1.5 * sq_atr
        features["sqzmom_squeeze_on"] = 1.0 if bb_upper < kc_upper and bb_lower > kc_lower else 0.0
        sq_range_mid = (float(np.max(sq_high)) + float(np.min(sq_low))) / 2.0
        sq_baseline = (sq_range_mid + sq_mid) / 2.0
        sq_momentum_series = sq_close - sq_baseline
        sq_x = np.arange(20, dtype=float)
        sq_fit = np.polyfit(sq_x, sq_momentum_series, 1)
        sq_momentum = float(np.polyval(sq_fit, sq_x[-1]))
        features["sqzmom_value_atr"] = sq_momentum / max(float(atr_series[i]), 1e-12)
        prev_sq = closes[i-1-19:i-1+1]
        prev_mid = float(np.mean(prev_sq))
        prev_range_mid = (float(np.max(highs[i-1-19:i-1+1])) + float(np.min(lows[i-1-19:i-1+1]))) / 2.0
        prev_baseline = (prev_range_mid + prev_mid) / 2.0
        prev_sq_mom = prev_sq - prev_baseline
        prev_fit = np.polyfit(sq_x, prev_sq_mom, 1)
        prev_momentum = float(np.polyval(prev_fit, sq_x[-1]))
        features["sqzmom_momentum_slope_3"] = (sq_momentum - prev_momentum) / max(float(atr_series[i]), 1e-12)
        st_mult = 3.0
        midpoint = (highs[i] + lows[i]) / 2.0
        basic_upper = midpoint + st_mult * float(atr_series[i])
        basic_lower = midpoint - st_mult * float(atr_series[i])
        if supertrend_upper_state is None:
            supertrend_upper_state, supertrend_lower_state = basic_upper, basic_lower
        else:
            previous_close = closes[i-1]
            final_upper = basic_upper if basic_upper < supertrend_upper_state or previous_close > supertrend_upper_state else supertrend_upper_state
            final_lower = basic_lower if basic_lower > supertrend_lower_state or previous_close < supertrend_lower_state else supertrend_lower_state
            if supertrend_direction_state < 0 and closes[i] > final_upper:
                supertrend_direction_state = 1.0
            elif supertrend_direction_state > 0 and closes[i] < final_lower:
                supertrend_direction_state = -1.0
            supertrend_upper_state, supertrend_lower_state = final_upper, final_lower
        features["supertrend_direction"] = supertrend_direction_state
        active_band = supertrend_lower_state if supertrend_direction_state > 0 else supertrend_upper_state
        features["supertrend_distance_atr"] = (closes[i] - active_band) / max(float(atr_series[i]), 1e-12)
        plus_di, minus_di = float(plus_di_series[i]), float(minus_di_series[i])
        features["plus_di_14"] = plus_di
        features["minus_di_14"] = minus_di
        features["dmi_spread_14"] = plus_di - minus_di
        features["adx_14"] = float(adx_series[i])
        features["adx_slope_6"] = float(np.polyfit(np.arange(6, dtype=float), adx_series[i-5:i+1], 1)[0])
        atr14 = max(float(atr_series[i]), 1e-12)
        features["atr_pct_14"] = atr14 / max(closes[i], 1e-12)
        hi24, lo24 = float(np.max(highs[i-23:i+1])), float(np.min(lows[i-23:i+1]))
        features["close_location_24"] = (closes[i] - lo24) / max(hi24 - lo24, 1e-12)
        features["donchian_position_24"] = features["close_location_24"]
        features["donchian_position_centered"] = features["close_location_24"] - 0.5
        # Volume/flow proxies from candle data; these are not substitutes for aggressor-side trade flow.
        vol_window = volumes[i-23:i+1]
        features["relative_volume_24"] = float(volumes[i] / max(float(np.median(vol_window)), 1e-12))
        features["volume_z_24"] = float((volumes[i] - np.mean(vol_window)) / max(float(np.std(vol_window, ddof=1)), 1e-12))
        signed_volume = np.sign(log_returns[i-23:i+1]) * vol_window
        features["obv_slope_24"] = float(np.polyfit(np.arange(24, dtype=float), np.cumsum(signed_volume), 1)[0] / max(float(np.mean(vol_window)), 1e-12))
        typical = (highs + lows + closes) / 3.0
        mf_multiplier = ((closes[i-19:i+1] - lows[i-19:i+1]) - (highs[i-19:i+1] - closes[i-19:i+1])) / np.maximum(highs[i-19:i+1] - lows[i-19:i+1], 1e-12)
        mf_volume = mf_multiplier * volumes[i-19:i+1]
        features["cmf_20"] = float(np.sum(mf_volume) / max(float(np.sum(volumes[i-19:i+1])), 1e-12))
        typical_flow = typical[i-13:i+1] * volumes[i-13:i+1]
        flow_delta = np.diff(typical[i-13:i+1])
        positive_flow = float(np.sum(typical_flow[1:][flow_delta > 0]))
        negative_flow = float(np.sum(typical_flow[1:][flow_delta < 0]))
        features["mfi_14"] = 100.0 - 100.0 / (1.0 + positive_flow / max(negative_flow, 1e-12))
        rolling_vwap = float(np.sum(typical[i-23:i+1] * vol_window) / max(float(np.sum(vol_window)), 1e-12))
        features["vwap_deviation_24"] = closes[i] / max(rolling_vwap, 1e-12) - 1.0
        bb_window = closes[i-19:i+1]
        bb_mean, bb_std = float(np.mean(bb_window)), float(np.std(bb_window, ddof=1))
        features["bollinger_z_20"] = (closes[i] - bb_mean) / max(bb_std, 1e-12)
        features["bollinger_width_20"] = 4.0 * bb_std / max(bb_mean, 1e-12)
        stoch_values = []
        for end in range(i-2, i+1):
            hh, ll = float(np.max(highs[end-13:end+1])), float(np.min(lows[end-13:end+1]))
            stoch_values.append(100.0 * (closes[end] - ll) / max(hh - ll, 1e-12))
        features["stochastic_k_14"] = stoch_values[-1]
        features["stochastic_d_3"] = float(np.mean(stoch_values))
        features["vpin"], features["vpin_imbalance"] = _latest_vpin(vpin, feature_cutoff)
        flow = [t for t in normalized_trades if feature_cutoff - 24*3_600_000 < t[0] <= feature_cutoff]
        for window in (6, 24):
            selected = [t for t in flow if t[0] > feature_cutoff-window*3_600_000]
            buy_vol = sum(t[2] for t in selected if t[1] == "buy")
            sell_vol = sum(t[2] for t in selected if t[1] == "sell")
            total_vol = buy_vol + sell_vol
            features[f"cvd_{window}"] = (buy_vol-sell_vol) if selected else None
            features[f"trade_imbalance_{window}"] = (buy_vol-sell_vol)/total_vol if total_vol else None
            if window == 6:
                features["buy_sell_volume_ratio_6"] = buy_vol/max(sell_vol, 1e-12) if total_vol else None
        features["funding_rate"] = None
        features["funding_rate_change_6"] = None
        features["open_interest_change_6"] = None
        features["open_interest_change_24"] = None
        features["open_interest_price_divergence_24"] = None
        features["futures_basis_pct"] = None
        prior_vpin = [ts for ts in vpin if ts <= feature_cutoff - 6 * 3_600_000]
        if features["vpin_imbalance"] is not None and prior_vpin:
            features["vpin_trend"] = features["vpin_imbalance"] - vpin[max(prior_vpin)][1]
        else:
            features["vpin_trend"] = None
        features["vix_level"] = _latest_external(vix or [], feature_cutoff)
        vix_old = _latest_external(vix or [], feature_cutoff - 6 * 3_600_000)
        features["vix_change_6"] = (features["vix_level"] - vix_old) if features["vix_level"] is not None and vix_old is not None else None
        features["btc_implied_vol"] = _latest_external(btc_iv or [], feature_cutoff)
        iv_old = _latest_external(btc_iv or [], feature_cutoff - 6 * 3_600_000)
        features["btc_iv_change_6"] = (features["btc_implied_vol"] - iv_old) if features["btc_implied_vol"] is not None and iv_old is not None else None
        output.append(features)
    return output


def label_hourly_trend_state(candles: list[dict[str, float]], feature_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Classify the 1H market regime from 6h direction, checked against 12h/24h persistence.

    The label is a forward outcome used only as the supervised target; features remain
    point-in-time. It does not require a quiet period and is not an onset detector.
    """
    index_by_ts = {int(row["timestamp"]): i for i, row in enumerate(candles)}
    result = []
    for features in feature_rows:
        i = index_by_ts.get(int(features["timestamp"]))
        if i is None or i < 14 or i + 24 >= len(candles):
            continue
        current = float(candles[i]["close"])
        future = {h: float(candles[i + h]["close"]) for h in (6, 12, 24)}
        returns = {h: future[h] / current - 1.0 for h in future}
        tr_window = []
        for j in range(max(1, i - 13), i + 1):
            previous = float(candles[j - 1]["close"])
            tr_window.append(max(float(candles[j]["high"]) - float(candles[j]["low"]),
                                 abs(float(candles[j]["high"]) - previous),
                                 abs(float(candles[j]["low"]) - previous)))
        atr_pct = (sum(tr_window) / max(len(tr_window), 1)) / max(current, 1e-12)
        barriers = {h: max(0.0008, 0.65 * atr_pct * math.sqrt(h)) for h in (6, 12, 24)}
        path = np.asarray([float(candles[j]["close"]) for j in range(i, i + 7)])
        path_returns = np.diff(np.log(path))
        net_log = float(np.log(future[6] / current))
        efficiency = abs(net_log) / max(float(np.sum(np.abs(path_returns))), 1e-12)
        persistence = (float(np.mean(path_returns > 0)) if net_log > 0 else
                       float(np.mean(path_returns < 0)) if net_log < 0 else 0.0)
        bull_confirm = (returns[12] >= -0.5 * barriers[12] and
                        returns[24] >= -0.5 * barriers[24])
        bear_confirm = (returns[12] <= 0.5 * barriers[12] and
                        returns[24] <= 0.5 * barriers[24])
        quality = efficiency >= 0.28 and persistence >= 0.55
        if returns[6] >= barriers[6] and bull_confirm and quality:
            label = "bullish"
        elif returns[6] <= -barriers[6] and bear_confirm and quality:
            label = "bearish"
        else:
            label = "neutral"
        result.append({**features, "actual": label, "forward_return_6h": returns[6],
                       "forward_return_12h": returns[12], "forward_return_24h": returns[24],
                       "path_efficiency_6h": efficiency, "directional_persistence_6h": persistence,
                       "label_barrier_6h": barriers[6], "label_end_timestamp": int(candles[i + 24]["timestamp"]),
                       "label_definition": "1h_state_6h_primary_12h_24h_persistence"})
    return result


def label_trend_onset(candles: list[dict[str, float]], feature_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Label the start of a new persistent trend after a quiet preceding 6h."""
    index_by_ts = {int(row["timestamp"]): i for i, row in enumerate(candles)}
    result = []
    for features in feature_rows:
        i = index_by_ts.get(int(features["timestamp"]))
        if i is None or i < 6 or i + ONSET_LOOKAHEAD_HOURS >= len(candles):
            continue
        target_i = i + ONSET_LOOKAHEAD_HOURS
        current, future = float(candles[i]["close"]), float(candles[target_i]["close"])
        tr_window = []
        for j in range(max(1, i-13), i+1):
            previous = float(candles[j-1]["close"])
            tr_window.append(max(float(candles[j]["high"])-float(candles[j]["low"]),
                                 abs(float(candles[j]["high"])-previous),
                                 abs(float(candles[j]["low"])-previous)))
        atr = sum(tr_window) / max(len(tr_window), 1)
        prior_move_atr = abs(current-float(candles[i-6]["close"])) / max(atr*math.sqrt(6), 1e-12)
        forward_return = future/current-1.0
        barrier = max(0.001, ONSET_MIN_RETURN_ATR*(atr/current)*math.sqrt(ONSET_LOOKAHEAD_HOURS))
        path = np.asarray([float(candles[j]["close"]) for j in range(i,target_i+1)])
        path_returns = np.diff(np.log(path))
        efficiency = abs(float(np.log(future/current))) / max(float(np.sum(np.abs(path_returns))),1e-12)
        persistence = (float(np.mean(path_returns>0)) if forward_return>0 else
                       float(np.mean(path_returns<0)) if forward_return<0 else 0.0)
        if prior_move_atr <= 0.85 and forward_return >= barrier and efficiency >= ONSET_MIN_PATH_EFFICIENCY and persistence >= ONSET_MIN_DIRECTIONAL_PERSISTENCE:
            label = "bullish"
        elif prior_move_atr <= 0.85 and forward_return <= -barrier and efficiency >= ONSET_MIN_PATH_EFFICIENCY and persistence >= ONSET_MIN_DIRECTIONAL_PERSISTENCE:
            label = "bearish"
        else:
            label = "neutral"
        result.append({**features,"actual":label,"forward_return":forward_return,
                       "prior_move_atr":prior_move_atr,"path_efficiency":efficiency,
                       "directional_persistence":persistence,"label_barrier":barrier,
                       "label_end_timestamp":int(candles[target_i]["timestamp"])})
    return result


def score_trend_onset(features: dict[str, Any], enabled_families: set[str] | None = None) -> dict[str, Any]:
    """Transparent 0-100 weighted score for the beginning of a 1H BTC trend."""
    components = {
        "momentum": (25, [("tsmom_vol_scaled_6",1,2),("tsmom_slope_6",1,0.0005),("tsmom_acceleration_6",1,0.002)]),
        "structure": (25, [("ema_spread_6_24",1,0.01),("macd_hist_atr",1,1),
                          ("dmi_spread_14",1,50),("cmf_20",1,1)]),
        "order_flow": (20, [("trade_imbalance_6",1,1),("vpin_imbalance",1,1)]),
        "volatility_jump": (15, [("jump_robust_signed_24",1,3),("jump_robust_signed_z",1,4)]),
        "futures": (10, [("funding_rate_change_6",-1,0.001),("futures_basis_pct",-1,0.002)]),
        "range_breakout": (5, [("donchian_position_centered",1,0.5)]),
    }
    weighted, available, detail = 0.0, 0.0, {}
    for family,(weight,items) in components.items():
        if enabled_families is not None and family not in enabled_families:
            continue
        vals=[]
        for key,direction,scale in items:
            value=_finite(features.get(key))
            if value is not None:
                vals.append(max(-1.0,min(1.0,direction*value/max(scale,1e-12))))
        if vals:
            score=float(np.mean(vals))
            weighted += weight*score
            available += weight
            detail[family]={"weight":weight,"directional_score":round(score,4),"feature_count":len(vals)}
    if not available:
        return {"bullish_score":0.0,"bearish_score":0.0,"alert":"no_data","families":detail}
    signed=weighted/available
    bullish,bearish=50+50*signed,50-50*signed
    slope=_finite(features.get("tsmom_slope_6")) or 0.0
    flow=_finite(features.get("trade_imbalance_6"))
    participation=(_finite(features.get("relative_volume_24")) or 0.0)>=1.15
    aligned_flow=flow is None or (flow>0 if signed>0 else flow<0)
    alert=("bullish_start" if bullish>=70 and bullish-bearish>=20 and slope>0 and participation and aligned_flow
           else "bearish_start" if bearish>=70 and bearish-bullish>=20 and slope<0 and participation and aligned_flow
           else "watch")
    return {"bullish_score":round(bullish,2),"bearish_score":round(bearish,2),
            "available_weight_pct":round(available,2),"alert":alert,"families":detail}


def _metrics(actual: list[str], predicted: list[str], probabilities: list[list[float]] | None = None) -> dict[str, Any]:
    if not actual:
        return {
            "samples": 0, "accuracy": None, "balanced_accuracy": None, "macro_f1": None,
            "matthews_correlation": None, "log_loss": None, "multiclass_brier_score": None,
            "class_coverage": [],
            "classes": {label: {"precision": None, "recall": None, "f1": None, "support": 0, "predicted": 0} for label in CLASSES},
            "confusion_matrix_actual_rows": {a: {p: 0 for p in CLASSES} for a in CLASSES},
        }
    matrix = confusion_matrix(actual, predicted, labels=list(CLASSES))
    precision, recall, f1, support = precision_recall_fscore_support(
        actual, predicted, labels=list(CLASSES), zero_division=0)
    accuracy = float(accuracy_score(actual, predicted))
    balanced = float(balanced_accuracy_score(actual, predicted)) if len(set(actual)) == 3 else None
    class_recall = [float(recall[i]) for i in range(len(CLASSES))]
    log_loss_value = None
    if probabilities:
        log_labels = sorted(CLASSES)
        log_probabilities = [[row[CLASSES.index(label)] for label in log_labels] for row in probabilities]
        log_loss_value = float(log_loss(actual, log_probabilities, labels=log_labels))
    support_ok = all(int(support[i]) >= 30 for i in range(len(CLASSES)))
    target_met = (len(actual) >= 300 and len(set(actual)) == 3 and support_ok
                  and accuracy >= 0.80 and balanced is not None and balanced >= 0.80
                  and all(value >= 0.80 for value in class_recall))
    return {
        "samples": len(actual),
        "target_80_percent": {"status": "met" if target_met else ("not_met" if len(actual) >= 300 and len(set(actual)) == 3 and support_ok else "insufficient_oos"),
                              "requirements": {"oos_samples_min": 300, "each_class_support_min": 30,
                                               "accuracy_min": 0.80, "balanced_accuracy_min": 0.80,
                                               "each_class_recall_min": 0.80}},
        "accuracy": accuracy,
        "balanced_accuracy": balanced,
        "macro_f1": float(f1_score(actual, predicted, labels=list(CLASSES), average="macro", zero_division=0)),
        "matthews_correlation": float(matthews_corrcoef(actual, predicted)),
        "log_loss": log_loss_value,
        "multiclass_brier_score": float(np.mean(np.sum((np.asarray(probabilities) - np.asarray([[1.0 if label == cls else 0.0 for cls in CLASSES] for label in actual])) ** 2, axis=1))) if probabilities else None,
        "class_coverage": [label for label in CLASSES if support[CLASSES.index(label)] > 0],
        "classes": {label: {"precision": float(precision[i]), "recall": float(recall[i]),
                            "f1": float(f1[i]), "support": int(support[i]),
                            "predicted": int(np.sum(np.asarray(predicted) == label))}
                    for i, label in enumerate(CLASSES)},
        "confusion_matrix_actual_rows": {a: {p: int(matrix[i, j]) for j, p in enumerate(CLASSES)}
                                         for i, a in enumerate(CLASSES)},
    }


def suppress_repeated_onset(current: dict[str, Any], previous: dict[str, Any] | None) -> dict[str, Any]:
    """Emit a start alert only on the transition into a qualifying direction."""
    result = dict(current)
    if previous and current.get("alert") in ("bullish_start", "bearish_start") and previous.get("alert") == current.get("alert"):
        result["alert"] = "no_new_start"
        result["suppressed_reason"] = "same-direction start condition was already active at the previous 1H close"
    return result


def evaluate_fixed_weighted_score(rows: list[dict[str, Any]],
                                enabled_families: set[str] | None = None) -> dict[str, Any]:
    """Evaluate the fixed, predeclared score chronologically without fitting on future labels."""
    ordered = sorted(rows, key=lambda row: int(row["timestamp"]))
    actual, predicted, probabilities = [], [], []
    previous_score = None
    for row in ordered:
        current = score_trend_onset(row, enabled_families)
        emitted = suppress_repeated_onset(current, previous_score)
        previous_score = current
        alert = emitted.get("alert")
        prediction = ("bullish" if alert == "bullish_start" else
                      "bearish" if alert == "bearish_start" else "neutral")
        bullish = float(current.get("bullish_score", 0.0)) / 100.0
        bearish = float(current.get("bearish_score", 0.0)) / 100.0
        directional_strength = abs(bullish - bearish)
        probabilities.append([
            directional_strength * bearish,
            1.0 - directional_strength,
            directional_strength * bullish,
        ])
        actual.append(row["actual"])
        predicted.append(prediction)
    return {
        "status": "evaluated" if actual else "insufficient_labeled_rows",
        "families": sorted(enabled_families) if enabled_families is not None else ["momentum", "structure", "order_flow", "volatility_jump", "futures", "range_breakout"],
        "oos": _metrics(actual, predicted, probabilities),
        "prediction_policy": "fixed predeclared score; no fitting or threshold selection on evaluated labels; same-direction repeat alerts suppressed",
    }


def _feature_keys(families: list[str]) -> list[str]:
    return [key for family in families for key in FAMILIES[family]]


def walk_forward(rows: list[dict[str, Any]], families: list[str], min_train: int = 500,
                 test_block: int = 336, class_weight: Any = "balanced",
                 feature_keys: list[str] | None = None,
                 feature_weights: dict[str, float] | None = None) -> dict[str, Any]:
    """Expanding chronological OOS; purge any training label overlapping each test block."""
    keys = list(feature_keys) if feature_keys is not None else _feature_keys(families)
    usable = [r for r in rows if any(_finite(r.get(k)) is not None for k in keys)]
    usable.sort(key=lambda r: int(r["timestamp"]))
    predictions, probability_predictions, folds = [], [], []
    baseline_predictions, baseline_probabilities = [], []
    cursor = min_train
    while cursor < len(usable):
        test = usable[cursor:cursor + test_block]
        test_start = int(test[0]["timestamp"])
        train = [r for r in usable[:cursor] if int(r["label_end_timestamp"]) < test_start]
        if len(train) >= min_train and test:
            X_train = [[_finite(r.get(k)) if _finite(r.get(k)) is not None else np.nan for k in keys] for r in train]
            X_test = [[_finite(r.get(k)) if _finite(r.get(k)) is not None else np.nan for k in keys] for r in test]
            y_train = [r["actual"] for r in train]
            if len(set(y_train)) == 3:
                imputer = SimpleImputer(strategy="median", add_indicator=True)
                scaler = StandardScaler()
                X_train_scaled = scaler.fit_transform(imputer.fit_transform(X_train))
                X_test_scaled = scaler.transform(imputer.transform(X_test))
                indicator_features = (imputer.indicator_.features_
                                       if getattr(imputer, "indicator_", None) is not None else [])
                # SimpleImputer drops columns that are entirely missing in the
                # training fold. Keep feature weights aligned with the columns
                # that actually survive imputation, then append indicator weights.
                kept_base_weights = [
                    math.sqrt(max(float((feature_weights or {}).get(key, 1.0)), 0.01))
                    for index, key in enumerate(keys)
                    if index < len(imputer.statistics_) and _finite(imputer.statistics_[index]) is not None
                ]
                weights = np.asarray(kept_base_weights + [1.0] * len(indicator_features), dtype=float)
                if weights.size != X_train_scaled.shape[1]:
                    raise ValueError(
                        f"feature-weight dimension mismatch: {weights.size} weights for "
                        f"{X_train_scaled.shape[1]} imputed columns"
                    )
                X_train_scaled *= weights
                X_test_scaled *= weights
                model = LogisticRegression(max_iter=1500, class_weight=class_weight, C=0.5, random_state=17)
                model.fit(X_train_scaled, y_train)
                predicted = model.predict(X_test_scaled).tolist()
                raw_probabilities = model.predict_proba(X_test_scaled)
                class_index = {label: index for index, label in enumerate(model.classes_)}
                aligned_probabilities = [[float(row[class_index[label]]) if label in class_index else 0.0 for label in CLASSES] for row in raw_probabilities]
                predictions.extend((r["actual"], p) for r, p in zip(test, predicted))
                probability_predictions.extend(aligned_probabilities)
                train_counts = {label: y_train.count(label) for label in CLASSES}
                baseline_class = max(CLASSES, key=lambda label: train_counts[label])
                prior = [train_counts[label] / max(len(y_train), 1) for label in CLASSES]
                baseline_predictions.extend((r["actual"], baseline_class) for r in test)
                baseline_probabilities.extend([prior for _ in test])
                folds.append({"train_samples": len(train), "test_samples": len(test),
                              "max_train_label_end_timestamp": max(int(r["label_end_timestamp"]) for r in train),
                              "test_start": test_start, "test_end": int(test[-1]["timestamp"])})
        cursor += test_block
    if not predictions:
        return {"status": "insufficient_history_or_class_coverage", "families": families,
                "feature_count": len(keys), "oos": _metrics([], [])}
    metrics = _metrics([x[0] for x in predictions], [x[1] for x in predictions], probability_predictions)
    baseline = _metrics([x[0] for x in baseline_predictions],
                        [x[1] for x in baseline_predictions], baseline_probabilities)
    actual_oos = [x[0] for x in predictions]
    threshold_metrics = {}
    for threshold in (0.35, 0.45, 0.55, 0.65):
        threshold_predictions = []
        for probability in probability_predictions:
            bearish_p, neutral_p, bullish_p = probability
            if bearish_p >= threshold and bearish_p > bullish_p:
                threshold_predictions.append("bearish")
            elif bullish_p >= threshold and bullish_p > bearish_p:
                threshold_predictions.append("bullish")
            else:
                threshold_predictions.append("neutral")
        threshold_metrics[str(threshold)] = _metrics(actual_oos, threshold_predictions, probability_predictions)
    lift = (metrics["balanced_accuracy"] - baseline["balanced_accuracy"]
            if metrics["balanced_accuracy"] is not None and baseline["balanced_accuracy"] is not None else None)
    return {"status": "evaluated", "families": families, "feature_count": len(keys), "feature_weights": feature_weights or {},
            "model": {"type": "logistic_regression", "class_weight": class_weight, "C": 0.5},
            "oos": metrics, "probability_threshold_sweep": threshold_metrics,
            "baseline_oos": baseline, "balanced_accuracy_lift_vs_baseline": lift, "folds": folds}


def apply_futures_context(features: list[dict[str, Any]],
                          context_rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Backward-asof join each context field independently, with staleness limits."""
    fields = {
        "funding_rate": 8 * 3_600_000,
        "funding_rate_change_6": 8 * 3_600_000,
        "open_interest_change_6": 4 * 3_600_000,
        "open_interest_change_24": 4 * 3_600_000,
        "open_interest_price_divergence_24": 4 * 3_600_000,
        "futures_basis_pct": 2 * 3_600_000,
    }
    context = sorted(context_rows, key=lambda row: int(row["timestamp"]))
    index, latest = 0, {}
    for feature in features:
        cutoff = int(feature["feature_cutoff_timestamp"])
        while index < len(context) and int(context[index]["timestamp"]) <= cutoff:
            item = context[index]
            for key in fields:
                value = _finite(item.get(key))
                if value is not None:
                    latest[key] = (int(item["timestamp"]), value)
            index += 1
        for key, max_age in fields.items():
            observation = latest.get(key)
            feature[key] = observation[1] if observation and cutoff - observation[0] <= max_age else None
        oi_change = _finite(feature.get("open_interest_change_24"))
        price_change = _finite(feature.get("tsmom_24"))
        feature["open_interest_price_divergence_24"] = (
            oi_change - price_change if oi_change is not None and price_change is not None else None
        )
    return features



def run_ten_model_experiment(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Ten predeclared variants; every model retains the same four-family backbone."""
    results = {}
    for model_name, config in MODEL_VARIANTS.items():
        selected = {family: list(FAMILIES[family]) for family in CORE_FAMILIES}
        for key in config["addons"]:
            family = TECHNICAL_ADDONS[key]
            if key not in selected[family]:
                selected[family].append(key)
        keys = [key for family in CORE_FAMILIES for key in selected[family]]
        raw_weights = config["family_weights"]
        per_feature = {}
        for family_index, family in enumerate(CORE_FAMILIES):
            share = float(raw_weights[family_index]) / max(len(selected[family]), 1)
            for key in selected[family]:
                per_feature[key] = share
        mean_weight = float(np.mean(list(per_feature.values()))) if per_feature else 1.0
        normalized_weights = {key: value / max(mean_weight, 1e-12) for key, value in per_feature.items()}
        results[model_name] = {
            "family_weights_pct": {family: raw_weights[i] for i, family in enumerate(CORE_FAMILIES)},
            "addons": list(config["addons"]), "core_families_present": list(CORE_FAMILIES),
            "feature_count": len(keys),
            "evaluation": walk_forward(rows, list(CORE_FAMILIES), min_train=200, test_block=120,
                                       class_weight="balanced", feature_keys=keys,
                                       feature_weights=normalized_weights),
        }
    ranked = sorted(results.items(), key=lambda item: (
        item[1]["evaluation"].get("oos", {}).get("balanced_accuracy") is not None,
        item[1]["evaluation"].get("oos", {}).get("balanced_accuracy") or -1.0,
        item[1]["evaluation"].get("oos", {}).get("macro_f1") or -1.0), reverse=True)
    return {"method": "ten parallel predeclared weighted four-family variants; expanding purged walk-forward",
            "shared_backbone": list(CORE_FAMILIES), "models": results,
            "ranking_by_oos_balanced_accuracy_then_macro_f1": [name for name, _ in ranked],
            "best_candidate": ranked[0][0] if ranked else None,
            "selection_note": "Exploratory ranking only; do not tune on or reuse final OOS labels."}

def run_research(candles: list[dict[str, float]], trades: list[dict[str, Any]] | None = None,
                 vix: list[tuple[int, float]] | None = None,
                 btc_iv: list[tuple[int, float]] | None = None,
                 vpin_bucket_volume: float | None = None,
                 futures_context: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    features = build_features(candles, trades, vix, btc_iv, vpin_bucket_volume)
    apply_futures_context(features, futures_context or [])
    results = {}
    context_fields = ("funding_rate", "funding_rate_change_6", "open_interest_change_6",
                      "open_interest_change_24", "open_interest_price_divergence_24", "futures_basis_pct")
    futures_field_availability = {
        key: any(_finite(row.get(key)) is not None for row in features)
        for key in context_fields
    }
    family_coverage = {}
    for family, keys in FAMILIES.items():
        field_rows = {
            key: sum(1 for row in features if _finite(row.get(key)) is not None)
            for key in keys
        }
        rows_with_any = sum(1 for row in features if any(_finite(row.get(key)) is not None for key in keys))
        family_coverage[family] = {
            "rows_with_any_feature": rows_with_any,
            "coverage_pct": round(100.0 * rows_with_any / max(len(features), 1), 2),
            "field_rows": field_rows,
        }
    availability = {
        "order_flow": {"available": family_coverage["order_flow"]["rows_with_any_feature"] > 0,
                       "note": "CVD and trade imbalance require timestamped aggressor-side fills; coverage is reported per field." if trades else "Unavailable: no trade-level fills supplied; candle volume is not a substitute."},
        "vpin": {"available": family_coverage["order_flow"]["field_rows"]["vpin"] > 0,
                 "note": "True aggressor-side volume buckets" if family_coverage["order_flow"]["field_rows"]["vpin"] > 0 else "Unavailable: no completed true-volume VPIN buckets were aligned to feature timestamps."},
        "futures_context": {"available": any(futures_field_availability.values()), "fields": futures_field_availability,
                           "note": "Only individually available timestamped fields are used; Open Interest remains missing unless a historical archive is supplied."},
        "price_jump": {"available": True, "note": "Trailing realized-volatility jump threshold; point-in-time only."},
        "time_series_momentum": {"available": True, "note": "1/3/6/12/24/48-hour returns and volatility-scaled variants."},
        "volatility": {"available": True, "note": "BTC realized volatility; VIX and BTC implied volatility are optional external series, not inferred from candles."},
        "vix_external_series": bool(vix),
        "btc_implied_vol_series": bool(btc_iv),
        "feature_coverage": family_coverage,
    }
    labeled = label_trend_onset(candles, features)
    full = walk_forward(labeled, list(FAMILIES))
    state_labeled = label_hourly_trend_state(candles, features)
    state_all = walk_forward(state_labeled, list(FAMILIES), min_train=200, test_block=120)
    state_core_families = ["time_series_momentum", "trend_structure", "volatility", "volume_flow"]
    state_core = walk_forward(state_labeled, state_core_families, min_train=200, test_block=120)
    state_core_flow = walk_forward(
        state_labeled, state_core_families + ["order_flow", "price_jump"],
        min_train=200, test_block=120
    )
    ten_model_comparison = run_ten_model_experiment(state_labeled)
    score_families = {"momentum", "structure", "order_flow", "volatility_jump", "futures", "range_breakout"}
    weighted_score = evaluate_fixed_weighted_score(labeled)
    weighted_score_ablation = {
        f"without_{omitted}": evaluate_fixed_weighted_score(labeled, score_families - {omitted})
        for omitted in sorted(score_families)
    }
    weighted_score_single = {
        family: evaluate_fixed_weighted_score(labeled, {family})
        for family in sorted(score_families)
    }
    weight_variants = {
        "unweighted": walk_forward(labeled, list(FAMILIES), class_weight=None),
        "moderate_2x": walk_forward(labeled, list(FAMILIES),
                                    class_weight={"bearish": 2.0, "neutral": 1.0, "bullish": 2.0}),
        "moderate_4x": walk_forward(labeled, list(FAMILIES),
                                    class_weight={"bearish": 4.0, "neutral": 1.0, "bullish": 4.0}),
    }
    ablations = {f"without_{omitted}": walk_forward(labeled,[name for name in FAMILIES if name!=omitted]) for omitted in FAMILIES}
    single_family = {name:walk_forward(labeled,[name]) for name in FAMILIES}
    latest_score = (suppress_repeated_onset(
        score_trend_onset(features[-1]),
        score_trend_onset(features[-2]) if len(features) > 1 else None
    ) if features else {"alert":"no_data"})
    return {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "motor": {"id":"motor_02","name":"BTC 1H Trend-Onset Detector","independent":True,"report_schema":"direction.motor.v2"},
        "scope": {"symbol":"PF_XBTUSD","primary_timeframe":"1h","objective":"classify bullish, bearish or neutral BTC market state from completed 1H candles; legacy onset analysis is reported separately","classes":list(CLASSES),"production_engine_modified":False},
        "family_availability": availability,
        "feature_timing":{"unit":"completed 1H candles","rule":"one signal decision at each completed hourly candle; no lower timeframe or other asset"},
        "onset_definition":{"training_lookahead_hours":ONSET_LOOKAHEAD_HOURS,"prior_6h_move_atr_max":0.85,"future_return_atr_min":ONSET_MIN_RETURN_ATR,"path_efficiency_min":ONSET_MIN_PATH_EFFICIENCY,"directional_persistence_min":ONSET_MIN_DIRECTIONAL_PERSISTENCE},
        "scoring_architecture":{"scale":"0-100","weights":{"momentum":25,"structure":25,"order_flow":20,"volatility_jump":15,"futures":10,"range_breakout":5},"alert_threshold":70,"minimum_directional_margin":20,"repeat_alert_policy":"one alert only on transition; suppress same-direction condition already present on previous closed 1H candle","missing_families":"renormalize available weights"},
        "validation":{"method":"expanding walk-forward, chronological blocks, purged overlapping trend-onset labels","minimum_training_rows_hourly_state":200,"test_block_hours_hourly_state":120,"purge":"all training labels ending at or after test start are excluded","metrics":["precision","recall","f1","balanced_accuracy","macro_f1","matthews_correlation","log_loss","multiclass_brier_score","class_coverage","confusion_matrix"]},
        "results":{"hourly_trend_state":{"samples":len(state_labeled),"label_definition":"6h primary direction with 12h/24h persistence confirmation; no quiet-period/onset requirement","combined_all_families":state_all,"trend_core_filter":state_core,"trend_core_plus_flow_filter":state_core_flow, "ten_model_comparison": ten_model_comparison}, "trend_onset_legacy":{"samples":len(labeled),"combined":full,"class_weight_variants":weight_variants,"single_family":single_family,"ablation":ablations},
                   "weighted_score_backtest":{"combined":weighted_score,"single_family":weighted_score_single,"ablation":weighted_score_ablation},
                   "latest_weighted_score":latest_score},
        "limitations": ["VPIN requires true aggressor-side trades; candle-volume approximation is prohibited.",
                        "VIX is an external risk proxy, not a BTC volatility index. BTC implied volatility is separately optional.",
                        "Missing external families are median-imputed with missingness indicators; their availability is explicitly reported.",
                        "Candle-derived volume indicators are contextual proxies and do not replace aggressor-side trade flow.",
                        "80% performance is not assumed; hourly trend-state acceptance requires at least 300 OOS samples, at least 30 actual samples per class, >=80% accuracy, >=80% balanced accuracy, and >=80% recall for each class.",
                        "This is research only; no order execution or production integration."],
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Research BTC 1H with VPIN, price jumps, time-series momentum and volatility families.")
    parser.add_argument("--symbol", default="PF_XBTUSD")
    parser.add_argument("--lookback-hours", type=int, default=8760)
    parser.add_argument("--trades-json", default=None, help="JSON list of historical trades with timestamp, side=buy/sell and volume.")
    parser.add_argument("--vix-csv", default=None, help="CSV columns timestamp,vix.")
    parser.add_argument("--btc-iv-csv", default=None, help="CSV columns timestamp,implied_vol.")
    parser.add_argument("--vpin-bucket-volume", type=float, default=None)
    parser.add_argument("--futures-context-csv", default=None, help="CSV columns timestamp,funding_rate,funding_rate_change_6,open_interest_change_6,open_interest_change_24,open_interest_price_divergence_24,futures_basis_pct.")
    parser.add_argument("--fetch-trades-days", type=int, default=0, help="Fetch public taker-side executions for the most recent N days (0 disables this potentially large download).")
    parser.add_argument("--no-fetch-futures-context", action="store_true", help="Disable automatic historical funding and mark/spot basis retrieval.")
    parser.add_argument("--output", default="reports/motor_02/four_family_research.json")
    args = parser.parse_args()
    if args.symbol != "PF_XBTUSD":
        raise SystemExit("BTC-only research: --symbol must be PF_XBTUSD.")
    client = KrakenPublicClient()
    candles = closed_candles(client.get_candles("PF_XBTUSD", "1h", args.lookback_hours))
    trades = json.loads(Path(args.trades_json).read_text(encoding="utf-8")) if args.trades_json else None
    trade_source_status = "provided_json" if trades is not None else "not_requested"
    vpin_bucket_volume = args.vpin_bucket_volume
    vpin_bucket_source = "user_supplied" if vpin_bucket_volume is not None else "not_available"
    if trades is None and args.fetch_trades_days > 0:
        now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
        try:
            trades = fetch_public_execution_trades(
                client, "PF_XBTUSD", now_ms - args.fetch_trades_days * 86_400_000, now_ms)
            trade_source_status = "kraken_public_execution_events" if trades else "empty_response"
        except Exception as exc:
            trades = None
            trade_source_status = f"unavailable: {type(exc).__name__}: {exc}"
    if trades and vpin_bucket_volume is None:
        vpin_bucket_volume = estimate_vpin_bucket_volume(candles)
        vpin_bucket_source = "median_recent_30d_daily_volume_divided_by_50" if vpin_bucket_volume else "insufficient_volume_history"
    vix = load_time_series_csv(args.vix_csv, "vix")
    btc_iv = load_time_series_csv(args.btc_iv_csv, "implied_vol")
    context_sources = []
    if args.futures_context_csv:
        with open(args.futures_context_csv, newline="", encoding="utf-8-sig") as handle:
            csv_context = list(csv.DictReader(handle))
            for row in csv_context:
                row["timestamp"] = _parse_timestamp_ms(row["timestamp"])
            context_sources.append(csv_context)
    funding_status, basis_status, oi_status = "disabled", "disabled", "disabled"
    if not args.no_fetch_futures_context:
        try:
            funding_rows = fetch_historical_funding_context(client, "PF_XBTUSD")
            context_sources.append(funding_rows)
            funding_status = "available" if funding_rows else "empty_response"
        except Exception as exc:
            funding_status = f"unavailable: {type(exc).__name__}: {exc}"
        try:
            basis_rows = fetch_historical_basis_context(client, "PF_XBTUSD", args.lookback_hours)
            context_sources.append(basis_rows)
            basis_status = "available" if basis_rows else "empty_response"
        except Exception as exc:
            basis_status = f"unavailable: {type(exc).__name__}: {exc}"
        try:
            oi_rows = fetch_historical_open_interest_context(client, "PF_XBTUSD")
            context_sources.append(oi_rows)
            oi_status = "available" if oi_rows else "empty_response"
        except Exception as exc:
            oi_status = f"unavailable: {type(exc).__name__}: {exc}"
    futures_context = merge_timestamped_context(*context_sources)
    report = run_research(candles, trades, vix, btc_iv, vpin_bucket_volume, futures_context)
    report["data_sources"] = {
        "trades": {"status": trade_source_status, "rows": len(trades or []),
                   "note": "Public execution events use takerOrder.direction as aggressor side; quantities and linear PF_XBTUSD candle volume are both in BTC base units."},
        "vpin_bucket": {"status": vpin_bucket_source, "volume": vpin_bucket_volume,
                        "note": "When not supplied, bucket volume is median recent complete daily BTC volume divided by 50."},
        "historical_funding": {"status": funding_status},
        "historical_mark_spot_basis": {"status": basis_status},
        "open_interest": {"status": oi_status,
                          "rows": sum(1 for row in futures_context if _finite(row.get("open_interest_value")) is not None),
                          "note": "Historical analytics OHLC close values; 4h archive plus recent 1h series. Current ticker values are never backfilled."},
        "vix_csv": {"status": "provided" if vix else "not_provided"},
        "btc_implied_vol_csv": {"status": "provided" if btc_iv else "not_provided"},
    }
    report["data"] = {"closed_1h_candles": len(candles), "first_timestamp": candles[0]["timestamp"] if candles else None,
                      "last_timestamp": candles[-1]["timestamp"] if candles else None}
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "candles": len(candles),
                      "family_availability": report["family_availability"],
                      "hourly_trend_state_oos": report["results"]["hourly_trend_state"]["combined_all_families"]["oos"],
                      "hourly_trend_state_core_oos": report["results"]["hourly_trend_state"]["trend_core_filter"]["oos"], "weighted_score_backtest": report["results"]["weighted_score_backtest"]["combined"]["oos"], "latest_weighted_score": report["results"]["latest_weighted_score"]},
                     ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
