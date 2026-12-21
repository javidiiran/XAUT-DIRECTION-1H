"""NEXUS Engine 1 direction/start logic copied verbatim for independent DIRECTION use.

Only closed candles are supplied by the caller. Report rendering remains DIRECTION-owned.
"""
from __future__ import annotations

from statistics import pstdev
from typing import Any

from .btc_regime import _classify_timeframe

def _ema(v: list[float], n: int) -> float | None:
    if len(v) < n:
        return None
    a = 2 / (n + 1)
    out = sum(v[:n]) / n
    for x in v[n:]:
        out = a * x + (1 - a) * out
    return out

def _rsi(v: list[float], n: int = 14) -> float | None:
    if len(v) <= n:
        return None
    changes = [v[i] - v[i - 1] for i in range(1, len(v))]
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    avg_g, avg_l = sum(gains[:n]) / n, sum(losses[:n]) / n
    for i in range(n, len(gains)):
        avg_g = (avg_g * (n - 1) + gains[i]) / n
        avg_l = (avg_l * (n - 1) + losses[i]) / n
    if avg_l == 0:
        return 100.0 if avg_g > 0 else 50.0
    return 100 - 100 / (1 + avg_g / avg_l)

def _macd(v: list[float]) -> dict[str, float | None]:
    if len(v) < 35:
        return {"line": None, "signal": None, "histogram": None, "histogram_previous": None}
    # Calculate EMA streams so signal is derived from the full MACD series.
    def ema_series(values: list[float], n: int) -> list[float]:
        if len(values) < n:
            return []
        a = 2 / (n + 1)
        seed = sum(values[:n]) / n
        result = [seed]
        for x in values[n:]:
            result.append(a * x + (1 - a) * result[-1])
        return result
    fast, slow = ema_series(v, 12), ema_series(v, 26)
    offset = len(v) - len(slow)
    fast_aligned = fast[-len(slow):]
    line_series = [a - b for a, b in zip(fast_aligned, slow)]
    sig_series = ema_series(line_series, 9)
    if not sig_series:
        return {"line": None, "signal": None, "histogram": None, "histogram_previous": None}
    line = line_series[-1]
    sig = sig_series[-1]
    hist = line - sig
    prev_hist = line_series[-2] - sig_series[-2] if len(line_series) >= 2 and len(sig_series) >= 2 else None
    return {"line": line, "signal": sig, "histogram": hist, "histogram_previous": prev_hist}

def _true_ranges(c: list[dict]) -> list[float]:
    out = []
    for i in range(1, len(c)):
        cur, prev = c[i], c[i - 1]
        out.append(max(cur["high"] - cur["low"], abs(cur["high"] - prev["close"]),
                       abs(cur["low"] - prev["close"])))
    return out

def _atr(c: list[dict], n: int = 14) -> float | None:
    tr = _true_ranges(c)
    return sum(tr[-n:]) / n if len(tr) >= n else None

def _dmi_adx(c: list[dict], n: int = 14) -> dict[str, float | None]:
    if len(c) < n * 2 + 1:
        return {"plus_di": None, "minus_di": None, "adx": None}
    plus, minus, tr = [], [], []
    for i in range(1, len(c)):
        up = c[i]["high"] - c[i - 1]["high"]
        down = c[i - 1]["low"] - c[i]["low"]
        plus.append(up if up > down and up > 0 else 0.0)
        minus.append(down if down > up and down > 0 else 0.0)
        tr.append(max(c[i]["high"] - c[i]["low"], abs(c[i]["high"] - c[i-1]["close"]),
                      abs(c[i]["low"] - c[i-1]["close"])))
    dx = []
    p_s, m_s, t_s = sum(plus[:n]), sum(minus[:n]), sum(tr[:n])
    for i in range(n, len(tr)):
        p_s = p_s - p_s / n + plus[i]
        m_s = m_s - m_s / n + minus[i]
        t_s = t_s - t_s / n + tr[i]
        pdi = 100 * p_s / t_s if t_s else 0
        mdi = 100 * m_s / t_s if t_s else 0
        dx.append(100 * abs(pdi - mdi) / (pdi + mdi) if pdi + mdi else 0)
    if len(dx) < n:
        return {"plus_di": None, "minus_di": None, "adx": None}
    adx = sum(dx[:n]) / n
    for x in dx[n:]:
        adx = (adx * (n - 1) + x) / n
    last_p = 100 * p_s / t_s if t_s else 0
    last_m = 100 * m_s / t_s if t_s else 0
    return {"plus_di": last_p, "minus_di": last_m, "adx": adx}

def _volume_stats(c: list[dict], n: int = 20) -> dict[str, float | None]:
    volumes = [x.get("volume") for x in c if x.get("volume") is not None]
    if len(volumes) < n + 1:
        return {"last_volume": volumes[-1] if volumes else None, "volume_sma20": None, "volume_ratio": None,
                "obv_slope_20": None}
    avg = sum(volumes[-n-1:-1]) / n
    obv = [0.0]
    for i in range(1, len(c)):
        vol = c[i].get("volume") or 0
        obv.append(obv[-1] + (vol if c[i]["close"] > c[i-1]["close"] else
                              -vol if c[i]["close"] < c[i-1]["close"] else 0))
    return {"last_volume": volumes[-1], "volume_sma20": avg,
            "volume_ratio": volumes[-1] / avg if avg else None,
            "obv_slope_20": (obv[-1] - obv[-min(21, len(obv))]) / max(sum(volumes[-20:]), 1e-12)}

def _structure(c: list[dict], n: int = 20) -> dict[str, Any]:
    """Describe recent range and confirmed, chronological 1H swing structure."""
    s = c[-n:]
    if len(s) < n:
        return {"state": "insufficient_data", "range_high": None, "range_low": None,
                "breakout": "unknown", "swing": {"status": "insufficient_data"}}
    mid = len(s) // 2
    h1, h2 = max(x["high"] for x in s[:mid]), max(x["high"] for x in s[mid:])
    l1, l2 = min(x["low"] for x in s[:mid]), min(x["low"] for x in s[mid:])
    state = "higher_highs_higher_lows" if h2 > h1 and l2 > l1 else (
        "lower_highs_lower_lows" if h2 < h1 and l2 < l1 else "mixed_or_range")
    prior = s[:-1]
    close = s[-1]["close"]
    breakout = "up" if close > max(x["high"] for x in prior) else (
        "down" if close < min(x["low"] for x in prior) else "none")

    window = c[-min(len(c), 120):]
    raw_pivots = []
    for i in range(2, len(window) - 2):
        bar = window[i]
        if bar["high"] > max(window[j]["high"] for j in (i-2, i-1, i+1, i+2)):
            raw_pivots.append({"type": "high", "price": bar["high"], "index": i})
        if bar["low"] < min(window[j]["low"] for j in (i-2, i-1, i+1, i+2)):
            raw_pivots.append({"type": "low", "price": bar["low"], "index": i})
    raw_pivots.sort(key=lambda p: (p["index"], 0 if p["type"] == "low" else 1))
    pivots = []
    for pivot in raw_pivots:
        if pivots and pivots[-1]["type"] == pivot["type"]:
            more_extreme = (pivot["price"] > pivots[-1]["price"] if pivot["type"] == "high"
                            else pivot["price"] < pivots[-1]["price"])
            if more_extreme:
                pivots[-1] = pivot
        else:
            pivots.append(pivot)
    highs = [p for p in pivots if p["type"] == "high"]
    lows = [p for p in pivots if p["type"] == "low"]
    latest_high, latest_low = (highs[-1] if highs else None), (lows[-1] if lows else None)
    high_age = len(window) - 1 - latest_high["index"] if latest_high else None
    low_age = len(window) - 1 - latest_low["index"] if latest_low else None
    last_price = c[-1]["close"]
    atr = _atr(c, 14)
    high_distance_atr = abs(last_price - latest_high["price"]) / atr if atr and latest_high else None
    low_distance_atr = abs(last_price - latest_low["price"]) / atr if atr and latest_low else None
    recent = pivots[-4:]
    alternating = len(recent) == 4 and all(recent[i]["type"] != recent[i-1]["type"] for i in range(1, 4))
    bull_sequence = alternating and [p["type"] for p in recent] == ["low", "high", "low", "high"]
    bear_sequence = alternating and [p["type"] for p in recent] == ["high", "low", "high", "low"]
    higher_lows = len(lows) >= 2 and lows[-1]["price"] > lows[-2]["price"]
    higher_highs = len(highs) >= 2 and highs[-1]["price"] > highs[-2]["price"]
    lower_lows = len(lows) >= 2 and lows[-1]["price"] < lows[-2]["price"]
    lower_highs = len(highs) >= 2 and highs[-1]["price"] < highs[-2]["price"]
    swing_state = ("higher_highs_higher_lows" if bull_sequence and higher_highs and higher_lows else
                   "lower_highs_lower_lows" if bear_sequence and lower_highs and lower_lows else
                   "mixed_or_range")
    buy_swing = bool(atr and swing_state == "higher_highs_higher_lows" and latest_low
                     and low_age is not None and 2 <= low_age <= 12
                     and 0 <= (last_price-latest_low["price"]) / atr <= 1.1)
    sell_swing = bool(atr and swing_state == "lower_highs_lower_lows" and latest_high
                      and high_age is not None and 2 <= high_age <= 12
                      and 0 <= (latest_high["price"]-last_price) / atr <= 1.1)
    return {
        "state": state, "range_high": max(x["high"] for x in s),
        "range_low": min(x["low"] for x in s), "breakout": breakout,
        "swing": {
            "status": "ok" if highs and lows else "insufficient_pivots",
            "trend_state": swing_state,
            "latest_swing_high": latest_high["price"] if latest_high else None,
            "latest_swing_low": latest_low["price"] if latest_low else None,
            "swing_high_age_bars": high_age, "swing_low_age_bars": low_age,
            "distance_to_swing_high_atr": round(high_distance_atr, 4) if high_distance_atr is not None else None,
            "distance_to_swing_low_atr": round(low_distance_atr, 4) if low_distance_atr is not None else None,
            "buy_swing_valid": buy_swing, "sell_swing_valid": sell_swing,
            "pivot_confirmation_bars": 2, "lookback_bars": len(window),
            "confirmed_pivot_count": len(pivots),
            "recent_pivot_sequence": [{"type": p["type"], "price": p["price"],
                                       "age_bars": len(window)-1-p["index"]} for p in pivots[-6:]],
            "structure_sequence_valid": bool(bull_sequence or bear_sequence),
        },
    }

def _linear_regression_last(values: list[float], n: int) -> float | None:
    if len(values) < n:
        return None
    y = values[-n:]
    x_mean = (n - 1) / 2.0
    y_mean = sum(y) / n
    denominator = sum((i - x_mean) ** 2 for i in range(n))
    if denominator <= 0:
        return y[-1]
    slope = sum((i - x_mean) * (y[i] - y_mean) for i in range(n)) / denominator
    return y_mean + slope * (n - 1 - x_mean)

def _sqzmom(c: list[dict], n: int = 20) -> dict[str, Any]:
    """LazyBear-style squeeze momentum: BB/KC squeeze plus regression momentum."""
    if len(c) < 2 * n:
        return {"histogram": None, "histogram_previous": None, "squeeze_on": None}
    closes = [x["close"] for x in c]
    source = []
    for end in range(n - 1, len(c)):
        window = c[end - n + 1:end + 1]
        highest = max(x["high"] for x in window)
        lowest = min(x["low"] for x in window)
        mean_close = sum(x["close"] for x in window) / n
        source.append(closes[end] - ((highest + lowest) / 2.0 + mean_close) / 2.0)
    histogram = _linear_regression_last(source, n)
    previous = _linear_regression_last(source[:-1], n)
    close_window = closes[-n:]
    middle = sum(close_window) / n
    deviation = pstdev(close_window)
    true_ranges = _true_ranges(c)
    range_mean = sum(true_ranges[-n:]) / n if len(true_ranges) >= n else None
    squeeze_on = None
    if range_mean is not None:
        bb_upper, bb_lower = middle + 2.0 * deviation, middle - 2.0 * deviation
        kc_upper, kc_lower = middle + 1.5 * range_mean, middle - 1.5 * range_mean
        squeeze_on = bb_lower > kc_lower and bb_upper < kc_upper
    return {"histogram": histogram, "histogram_previous": previous,
            "slope": histogram - previous if histogram is not None and previous is not None else None,
            "squeeze_on": squeeze_on}

def _aggregate_15m_to_30m(candles: list[dict]) -> list[dict]:
    """Aggregate only complete pairs of closed 15m candles into 30m candles."""
    buckets: dict[int, list[dict]] = {}
    for candle in candles:
        stamp = candle.get("time")
        if not isinstance(stamp, (int, float)):
            continue
        bucket = int(stamp // 1_800_000)
        buckets.setdefault(bucket, []).append(candle)
    aggregated = []
    for bucket, rows in sorted(buckets.items()):
        rows.sort(key=lambda item: item["time"])
        if len(rows) != 2:
            continue
        first, last = rows
        aggregated.append({
            "time": bucket * 1_800_000,
            "open": first["open"],
            "high": max(row["high"] for row in rows),
            "low": min(row["low"] for row in rows),
            "close": last["close"],
            "volume": sum(float(row.get("volume") or 0.0) for row in rows),
        })
    return aggregated

def _swing_trigger_15m(c: list[dict], direction: str, live_price: float | None = None,
                       timeframe_minutes: int = 15) -> dict[str, Any]:
    """Find a confirmed intraday counter-swing pivot and measure directional trigger evidence."""
    if len(c) < 50 or direction not in ("bullish", "bearish"):
        return {"status": "insufficient_history", "direction": direction,
                "swing_trigger": {"qualified": False, "ready": False}}
    window = c[-96:]
    raw = []
    for i in range(2, len(window) - 2):
        bar = window[i]
        if bar["high"] > max(window[j]["high"] for j in (i-2, i-1, i+1, i+2)):
            raw.append({"type": "high", "price": bar["high"], "index": i})
        if bar["low"] < min(window[j]["low"] for j in (i-2, i-1, i+1, i+2)):
            raw.append({"type": "low", "price": bar["low"], "index": i})
    raw.sort(key=lambda p: p["index"])
    pivots = []
    for pivot in raw:
        if pivots and pivots[-1]["type"] == pivot["type"]:
            more_extreme = (pivot["price"] > pivots[-1]["price"] if pivot["type"] == "high"
                            else pivot["price"] < pivots[-1]["price"])
            if more_extreme:
                pivots[-1] = pivot
        else:
            pivots.append(pivot)
    expected_type = "low" if direction == "bullish" else "high"
    # Select the newest confirmed pivot of the required type. A later
    # opposite-side pivot must not hide a valid resistance high / support low.
    relevant = [p for p in pivots if p["type"] == expected_type]
    latest = relevant[-1] if relevant else None
    prior_relevant = relevant[-2] if len(relevant) >= 2 else None
    age = len(window) - 1 - latest["index"] if latest else None
    atr = _atr(c, 14)
    price = live_price if isinstance(live_price, (int, float)) and live_price > 0 else c[-1]["close"]
    distance = None
    if latest and atr and atr > 0:
        distance = ((price - latest["price"]) / atr if direction == "bullish"
                    else (latest["price"] - price) / atr)
    pivot_shape = (
        "higher_low" if direction == "bullish" and prior_relevant and latest
        and latest["price"] > prior_relevant["price"] else
        "lower_high" if direction == "bearish" and prior_relevant and latest
        and latest["price"] < prior_relevant["price"] else "first_or_unconfirmed_sequence"
    )
    # ATR normalizes the distance across assets; a two-ATR envelope and
    # six-hour maximum age are deliberately permissive discovery bounds.
    max_distance_atr = 2.0
    max_pivot_age_minutes = 360
    pivot_qualified = bool(
        latest and age is not None and 2 <= age <= max(2, max_pivot_age_minutes // timeframe_minutes)
        and distance is not None and 0.0 <= distance <= max_distance_atr
    )
    closes = [x["close"] for x in c]
    macd = _macd(closes)
    macd_hist, macd_prev = macd.get("histogram"), macd.get("histogram_previous")
    sign = 1.0 if direction == "bullish" else -1.0
    macd_turning = bool(
        isinstance(macd_hist, (int, float)) and isinstance(macd_prev, (int, float))
        and (macd_hist - macd_prev) * sign > 0
    )
    sqz = _sqzmom(c)
    sqz_hist, sqz_prev = sqz.get("histogram"), sqz.get("histogram_previous")
    sqz_turning = bool(
        isinstance(sqz_hist, (int, float)) and isinstance(sqz_prev, (int, float))
        and (sqz_hist - sqz_prev) * sign > 0
    )
    volume = _volume_stats(c)
    volume_ratio, obv_slope = volume.get("volume_ratio"), volume.get("obv_slope_20")
    volume_confirmed = bool(
        isinstance(volume_ratio, (int, float)) and volume_ratio >= 1.10
        and isinstance(obv_slope, (int, float)) and obv_slope * sign > 0
    )
    # SMC continuation confirmation: a CLOSED 15m candle must break the
    # last confirmed opposing pivot after the current counter-swing pivot.
    # This contributes to trigger ranking/readiness but never hard-blocks the universe.
    offset = len(c) - len(window)
    prior_structure = next(
        (p for p in reversed(pivots)
         if latest and p["index"] < latest["index"]
         and p["type"] == ("high" if direction == "bullish" else "low")),
        None,
    ) if latest else None
    break_level = prior_structure.get("price") if prior_structure else None
    pivot_abs_index = offset + latest["index"] if latest else -1
    smc_break = {
        "confirmed": False, "side": direction, "break_level": break_level,
        "break_time": None, "age_bars": None, "displacement_atr": None,
        "volume_ratio": None, "order_block": None,
    }
    if break_level is not None and atr and atr > 0:
        first_break_index = max(pivot_abs_index + 2, len(c) - 4, 1)
        for break_index in range(len(c) - 1, first_break_index - 1, -1):
            current_bar, previous_bar = c[break_index], c[break_index - 1]
            crossed = (
                previous_bar["close"] <= break_level < current_bar["close"]
                if direction == "bullish"
                else previous_bar["close"] >= break_level > current_bar["close"]
            )
            if not crossed:
                continue
            displacement_atr = abs(current_bar["close"] - current_bar["open"]) / atr
            prior_volumes = [
                float(x.get("volume") or 0.0)
                for x in c[max(0, break_index - 20):break_index]
                if isinstance(x.get("volume"), (int, float))
            ]
            current_volume = current_bar.get("volume")
            volume_ratio_break = (
                float(current_volume) / (sum(prior_volumes) / len(prior_volumes))
                if prior_volumes and isinstance(current_volume, (int, float))
                and sum(prior_volumes) > 0 else None
            )
            order_block = None
            for source_index in range(break_index - 1, max(-1, break_index - 6), -1):
                source = c[source_index]
                if direction == "bullish" and source["close"] < source["open"]:
                    order_block = {
                        "time": source.get("time"), "side": "bullish",
                        "low": source["low"], "high": source["open"],
                    }
                    break
                if direction == "bearish" and source["close"] > source["open"]:
                    order_block = {
                        "time": source.get("time"), "side": "bearish",
                        "low": source["open"], "high": source["high"],
                    }
                    break
            smc_break = {
                "confirmed": displacement_atr >= 0.25,
                "side": direction, "break_level": float(break_level),
                "break_time": current_bar.get("time"),
                "age_bars": len(c) - 1 - break_index,
                "displacement_atr": round(displacement_atr, 4),
                "volume_ratio": round(volume_ratio_break, 4) if volume_ratio_break is not None else None,
                "order_block": order_block,
            }
            break

    confirmations = {
        "macd_histogram_turning_toward_trend": macd_turning,
        "sqzmom_turning_toward_trend": sqz_turning,
        "volume_and_obv_confirming": volume_confirmed,
        "smc_structure_break": smc_break["confirmed"],
    }
    momentum_confirmation_count = sum(
        1 for key, value in confirmations.items()
        if key != "smc_structure_break" and value
    )
    confirmation_count = sum(1 for value in confirmations.values() if value)
    recent = c[-32:]
    recent_low = min(x["low"] for x in recent)
    recent_high = max(x["high"] for x in recent)
    price_position = ((price - recent_low) / (recent_high - recent_low)
                      if recent_high > recent_low else None)
    ready = bool(pivot_qualified and confirmation_count >= 2)
    return {
        "status": "ok", "direction": direction,
        "last_closed_candle_time": c[-1].get("time"),
        "atr14": atr, "macd_12_26_9": macd, "sqzmom_20": sqz, "volume": volume,
        "swing_trigger": {
            "qualified": pivot_qualified, "ready": ready,
            "pivot_type": latest["type"] if latest else None,
            "pivot_price": latest["price"] if latest else None,
            "pivot_age_bars": age, "pivot_age_minutes": age * timeframe_minutes if age is not None else None,
            "pivot_timeframe": f"{timeframe_minutes}m",
            "pivot_confirmation_bars": 2, "pivot_shape": pivot_shape,
            "distance_to_pivot_atr": round(distance, 4) if distance is not None else None,
            "max_distance_atr": max_distance_atr, "max_pivot_age_minutes": max_pivot_age_minutes,
            "price_position_32bars": price_position,
            "momentum_confirmations": confirmations,
            "momentum_confirmation_count": momentum_confirmation_count,
            "trigger_confirmation_count": confirmation_count,
            "required_momentum_confirmations": 2,
            "required_trigger_confirmations": 2,
            "smc_break": smc_break,
            "trigger_policy": f"{timeframe_minutes}m confirmed counter-swing pivot plus any two of MACD histogram slope, SQZMOM slope, directional volume/OBV, and a closed-candle SMC break of the prior opposing pivot; SMC is a soft confirmation, not a separate hard universe gate",
            "recent_pivot_sequence": [
                {"type": p["type"], "price": p["price"],
                 "age_bars": len(window) - 1 - p["index"]} for p in pivots[-6:]
            ],
        },
    }

def classify_asset_timeframe(candles: list[dict]) -> dict[str, Any]:
    """Exact NEXUS Engine 1 per-asset 1H/4H timeframe classifier."""
    if len(candles) < 55:
        return {"status": "insufficient_history", "direction": "unknown", "trend_score": 0,
                "trend_stage": "weak_or_range", "momentum_pct": {"1bar": None, "6bar": None, "24bar": None}}
    values = [float(x["close"]) for x in candles]
    last = values[-1]
    e20, e50, e200 = _ema(values, 20), _ema(values, 50), _ema(values, 200)
    mom1 = (values[-1] / values[-2] - 1) * 100 if values[-2] else None
    mom6 = (values[-1] / values[-7] - 1) * 100 if values[-7] else None
    mom24 = (values[-1] / values[-25] - 1) * 100 if len(values) >= 25 and values[-25] else None
    atr = _atr(candles)
    rsi = _rsi(values)
    macd = _macd(values)
    dmi = _dmi_adx(candles)
    structure = _structure(candles)
    direction = "bullish" if e20 and e50 and e20 > e50 and (mom6 or 0) > 0 else (
        "bearish" if e20 and e50 and e20 < e50 and (mom6 or 0) < 0 else "neutral")
    trend_score = 0
    trend_score += 25 if direction == "bullish" else -25 if direction == "bearish" else 0
    trend_score += 15 if dmi["adx"] is not None and dmi["adx"] >= 25 and dmi["plus_di"] > dmi["minus_di"] else (
        -15 if dmi["adx"] is not None and dmi["adx"] >= 25 and dmi["minus_di"] > dmi["plus_di"] else 0)
    trend_score += 10 if macd["histogram"] is not None and macd["histogram"] > 0 else (
        -10 if macd["histogram"] is not None and macd["histogram"] < 0 else 0)
    trend_score += 10 if structure["state"] == "higher_highs_higher_lows" else (
        -10 if structure["state"] == "lower_highs_lower_lows" else 0)
    trend_score += 10 if e200 and last > e200 and e20 > e50 else (
        -10 if e200 and last < e200 and e20 < e50 else 0)
    trend_score += 5 if rsi is not None and rsi >= 55 else (
        -5 if rsi is not None and rsi <= 45 else 0)
    trend_score = max(-100, min(100, trend_score))
    lifecycle = _classify_timeframe(candles)
    lifecycle_direction = lifecycle.get("direction")
    trend_stage = lifecycle.get("stage", "range")
    if direction not in ("bullish", "bearish") or lifecycle_direction != direction:
        direction = "neutral"
        trend_stage = "range"
    return {
        "status": "ok", "direction": direction, "trend_score": trend_score,
        "trend_strength_abs": abs(trend_score),
        "momentum_pct": {"1bar": mom1, "6bar": mom6, "24bar": mom24},
        "ema": {"ema20": e20, "ema50": e50, "ema200": e200},
        "rsi14": rsi, "macd_12_26_9": macd, "dmi_adx14": dmi,
        "atr14": atr, "volume": _volume_stats(candles), "structure": structure,
        "trend_stage": trend_stage,
    }


def analyze_asset(candles_1h: list[dict], candles_4h: list[dict],
                  candles_15m: list[dict], btc_direction: str | None,
                  live_price: float | None = None) -> dict[str, Any]:
    """Apply NEXUS Engine 1 asset direction, 4H confirmation and 15m/30m start triggers."""
    one_hour = classify_asset_timeframe(candles_1h)
    four_hour = classify_asset_timeframe(candles_4h)
    h1_direction, h4_direction = one_hour.get("direction"), four_hour.get("direction")
    candidate_direction = (
        h1_direction if h1_direction in ("bullish", "bearish") and h4_direction == h1_direction
        else "unknown"
    )
    market_allowed = bool(candidate_direction != "unknown" and candidate_direction == btc_direction)
    if market_allowed:
        trigger_15m = _swing_trigger_15m(candles_15m, candidate_direction, live_price, 15)
        candles_30m = _aggregate_15m_to_30m(candles_15m)
        trigger_30m = _swing_trigger_15m(candles_30m, candidate_direction, live_price, 30)
    else:
        status = "not_requested" if candidate_direction != "unknown" else "not_confirmed"
        unavailable = {"status": status, "direction": candidate_direction,
                       "swing_trigger": {"qualified": False, "ready": False}}
        trigger_15m, trigger_30m = dict(unavailable), dict(unavailable)
    stage = one_hour.get("trend_stage", "weak_or_range")
    stage_fa = {
        "early": "ابتدای روند",
        "middle": "میانهٔ روند",
        "late": "انتهای روند",
        "range": "رنج",
    }.get(stage, "رنج")
    direction = one_hour.get("direction", "unknown")
    one_hour.update({
        "direction_fa": "صعودی" if direction == "bullish" else "نزولی" if direction == "bearish" else "خنثی",
        "stage": stage,
        "stage_fa": stage_fa,
        "trend_strength_fa": "زیاد" if abs(one_hour.get("trend_score", 0)) >= 65 else
                             "متوسط" if abs(one_hour.get("trend_score", 0)) >= 35 else "ضعیف",
        "adx14": (one_hour.get("dmi_adx14") or {}).get("adx"),
        "scan_direction_4h": h4_direction,
        "four_hour_confirmed": candidate_direction != "unknown",
        "btc_direction_gate": btc_direction,
        "market_direction_allowed": market_allowed,
        "timeframes": {"1h": one_hour.copy(), "4h": four_hour,
                       "15m": trigger_15m, "30m": trigger_30m},
        "start_15m_ready": bool((trigger_15m.get("swing_trigger") or {}).get("ready")),
        "start_30m_ready": bool((trigger_30m.get("swing_trigger") or {}).get("ready")),
        "last_closed_candle_time": candles_1h[-1].get("time") if candles_1h else None,
    })
    return one_hour
