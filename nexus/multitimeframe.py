"""Research-informed 1H trend lifecycle fusion using closed 1H/30m/15m candles.

The 1H structure is the anchor. 30m contributes structural/volume confirmation;
15m contributes early reversal evidence. 5m is intentionally excluded.
Candle-derived pressure is a proxy, not true aggressor-side order-flow data.
"""
from __future__ import annotations

from math import isfinite
from typing import Any


def _ema(values: list[float], period: int) -> list[float | None]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    current = sum(values[:period]) / period
    result: list[float | None] = [None] * (period - 1) + [current]
    for value in values[period:]:
        current = alpha * value + (1.0 - alpha) * current
        result.append(current)
    return result


def _atr(candles: list[dict[str, Any]], period: int = 14) -> float | None:
    if len(candles) <= period:
        return None
    tr = []
    for i in range(1, len(candles)):
        cur, prev = candles[i], candles[i - 1]
        tr.append(max(
            float(cur["high"]) - float(cur["low"]),
            abs(float(cur["high"]) - float(prev["close"])),
            abs(float(cur["low"]) - float(prev["close"])),
        ))
    value = sum(tr[-period:]) / period
    return value if value > 0 and isfinite(value) else None


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gain = sum(max(x, 0.0) for x in changes[:period]) / period
    loss = sum(max(-x, 0.0) for x in changes[:period]) / period
    for change in changes[period:]:
        gain = (gain * (period - 1) + max(change, 0.0)) / period
        loss = (loss * (period - 1) + max(-change, 0.0)) / period
    if loss == 0:
        return 100.0 if gain else 50.0
    return 100.0 - 100.0 / (1.0 + gain / loss)


def _signed(value: float, scale: float) -> float:
    return max(-1.0, min(1.0, value / scale)) if scale > 0 else 0.0


def _volume_pressure(candles: list[dict[str, Any]], window: int = 20) -> dict[str, float | None]:
    """Estimate signed candle-volume pressure; not a substitute for trade-side OFI."""
    recent = candles[-window:]
    if len(recent) < min(10, window) or not all(row.get("volume") is not None for row in recent):
        return {"pressure": None, "relative_volume": None}
    signed, total = 0.0, 0.0
    volumes = []
    for row in recent:
        volume = max(0.0, float(row.get("volume") or 0.0))
        spread = max(float(row["high"]) - float(row["low"]), 1e-12)
        close_location = max(-1.0, min(1.0, (2.0 * float(row["close"]) - float(row["high"]) - float(row["low"])) / spread))
        body_bias = max(-1.0, min(1.0, (float(row["close"]) - float(row["open"])) / spread))
        signed += volume * (0.65 * close_location + 0.35 * body_bias)
        total += volume
        volumes.append(volume)
    baseline = sum(volumes[:-1]) / max(1, len(volumes) - 1)
    relative = volumes[-1] / baseline if baseline > 0 else 0.0
    return {"pressure": signed / total if total else 0.0, "relative_volume": relative}


def _structure(candles: list[dict[str, Any]], wing: int = 2) -> dict[str, Any]:
    """Confirmed swing structure and close-confirmed BOS; no future candle leakage."""
    highs: list[tuple[int, float]] = []
    lows: list[tuple[int, float]] = []
    for i in range(wing, len(candles) - wing):
        high, low = float(candles[i]["high"]), float(candles[i]["low"])
        if all(high > float(candles[j]["high"]) for j in range(i-wing, i)) and all(
            high >= float(candles[j]["high"]) for j in range(i+1, i+wing+1)
        ):
            highs.append((i, high))
        if all(low < float(candles[j]["low"]) for j in range(i-wing, i)) and all(
            low <= float(candles[j]["low"]) for j in range(i+1, i+wing+1)
        ):
            lows.append((i, low))
    direction = 0
    if len(highs) >= 2 and len(lows) >= 2:
        hh, hl = highs[-1][1] > highs[-2][1], lows[-1][1] > lows[-2][1]
        lh, ll = highs[-1][1] < highs[-2][1], lows[-1][1] < lows[-2][1]
        direction = 1 if hh and hl else -1 if lh and ll else 0
    close = float(candles[-1]["close"]) if candles else 0.0
    bos = 1 if highs and close > highs[-1][1] else -1 if lows and close < lows[-1][1] else 0
    return {
        "direction": direction, "bos": bos,
        "last_swing_high": highs[-1][1] if highs else None,
        "last_swing_low": lows[-1][1] if lows else None,
        "highs": highs, "lows": lows,
    }


def _smc_boxes(candles: list[dict[str, Any]], atr: float | None) -> dict[str, Any]:
    """Find recent unmitigated FVG/OB proxies and displacement on closed candles."""
    if len(candles) < 3 or not atr:
        return {"bullish_fvg": False, "bearish_fvg": False, "bullish_ob": False,
                "bearish_ob": False, "displacement": 0.0, "displacement_direction": 0}
    close = float(candles[-1]["close"])
    bullish_gap = bearish_gap = False
    bullish_box = bearish_box = None
    # Search a short recent window rather than requiring the gap to form on
    # the immediately preceding three candles.
    for i in range(len(candles) - 1, max(1, len(candles) - 13), -1):
        left, right = candles[i - 2], candles[i]
        if float(right["low"]) > float(left["high"]):
            box = (float(left["high"]), float(right["low"]))
            if close >= box[0]:
                bullish_gap, bullish_box = True, box
                break
        if float(right["high"]) < float(left["low"]):
            box = (float(right["high"]), float(left["low"]))
            if close <= box[1]:
                bearish_gap, bearish_box = True, box
                break
    displacement_candle = candles[-1]
    body = abs(float(displacement_candle["close"]) - float(displacement_candle["open"]))
    displacement = body / atr
    displacement_direction = (
        1 if float(displacement_candle["close"]) > float(displacement_candle["open"])
        else -1 if float(displacement_candle["close"]) < float(displacement_candle["open"]) else 0
    )
    # A lightweight order-block proxy: last opposing candle before a strong
    # displacement candle. It is not labelled a validated institutional order block.
    bullish_ob = bearish_ob = False
    bullish_ob_box = bearish_ob_box = None
    if displacement >= 0.75 and displacement_direction:
        for row in reversed(candles[-8:-1]):
            row_up = float(row["close"]) > float(row["open"])
            row_down = float(row["close"]) < float(row["open"])
            if displacement_direction > 0 and row_down:
                bullish_ob = True
                bullish_ob_box = (float(row["low"]), float(row["open"]))
                break
            if displacement_direction < 0 and row_up:
                bearish_ob = True
                bearish_ob_box = (float(row["open"]), float(row["high"]))
                break
    return {
        "bullish_fvg": bullish_gap, "bearish_fvg": bearish_gap,
        "bullish_fvg_box": bullish_box, "bearish_fvg_box": bearish_box,
        "bullish_ob": bullish_ob, "bearish_ob": bearish_ob,
        "bullish_ob_box": bullish_ob_box, "bearish_ob_box": bearish_ob_box,
        "displacement": round(displacement, 3),
        "displacement_direction": displacement_direction,
    }

def _tf_evidence(candles: list[dict[str, Any]], disabled_features: set[str] | None = None,
                 precomputed: dict[str, Any] | None = None) -> dict[str, Any]:
    if len(candles) < 35:
        return {"available": False, "score": 0.0, "direction": "unknown", "bars": len(candles)}
    disabled = disabled_features or set()
    if precomputed is None:
        closes = [float(row["close"]) for row in candles]
        atr = _atr(candles)
        e9, e21 = _ema(closes, 9), _ema(closes, 21)
        rsi = _rsi(closes)
        if atr is None or not e9 or not e21 or rsi is None:
            return {"available": False, "score": 0.0, "direction": "unknown", "bars": len(candles)}
        impulse = _signed(closes[-1] - closes[-4], 2.0 * atr)
        ema_spread = _signed(float(e9[-1]) - float(e21[-1]), 0.8 * atr)
        rsi_momentum = _signed(rsi - 50.0, 20.0)
        macd_fast, macd_slow = _ema(closes, 12), _ema(closes, 26)
        macd = 0.0
        if macd_fast and macd_slow and macd_fast[-4] is not None and macd_slow[-4] is not None:
            now = float(macd_fast[-1]) - float(macd_slow[-1])
            prior = float(macd_fast[-4]) - float(macd_slow[-4])
            macd = _signed(0.65 * now + 0.35 * (now-prior), 0.9 * atr)
        pressure = _volume_pressure(candles)
        flow = _signed(float(pressure["pressure"] or 0.0), 0.35)
        relative_volume = float(pressure["relative_volume"] or 0.0)
        structure = _structure(candles)
        smc = _smc_boxes(candles, atr)
    else:
        atr = precomputed["atr"]
        rsi = precomputed["rsi"]
        impulse = precomputed["impulse"]
        ema_spread = precomputed["ema_spread"]
        rsi_momentum = precomputed["rsi_momentum"]
        macd = precomputed["macd"]
        pressure = dict(precomputed["pressure"])
        flow = precomputed["flow"]
        relative_volume = precomputed["relative_volume"]
        structure = dict(precomputed["structure"])
        smc = dict(precomputed["smc"])
    if "fvg" in disabled:
        smc["bullish_fvg"] = smc["bearish_fvg"] = False
    if "ob" in disabled:
        smc["bullish_ob"] = smc["bearish_ob"] = False
    if "structure" in disabled:
        structure_component = 0.0
    elif structure["direction"]:
        structure_component = float(structure["direction"])
    else:
        structure_component = 0.0 if "bos" in disabled else float(structure["bos"])
    smc_component = (
        float(smc["displacement_direction"])
        if "smc" not in disabled and smc["displacement"] >= 0.75 else 0.0
    )
    active_groups = {
        "price_impulse": (0.30, impulse),
        "trend_alignment": (0.20, ema_spread),
        "momentum": (0.15, 0.55 * rsi_momentum + 0.45 * macd),
        "signed_volume_pressure": (0.20, flow),
        "structure_and_smc": (0.15, max(-1.0, min(1.0, 0.7 * structure_component + 0.3 * smc_component))),
    }
    for feature in ("price_impulse", "trend_alignment", "momentum", "volume"):
        if feature in disabled:
            active_groups.pop({
                "price_impulse": "price_impulse",
                "trend_alignment": "trend_alignment",
                "momentum": "momentum",
                "volume": "signed_volume_pressure",
            }[feature], None)
    if "structure" in disabled and "smc" in disabled:
        active_groups.pop("structure_and_smc", None)
    weight_total = sum(weight for weight, _ in active_groups.values())
    groups = {name: round(weight / weight_total * value, 4)
              for name, (weight, value) in active_groups.items()} if weight_total else {}
    score = 100.0 * sum(groups.values())
    direction = "bullish" if score >= 18 else "bearish" if score <= -18 else "neutral"
    return {
        "available": True, "score": round(score, 1), "direction": direction,
        "rsi": round(rsi, 2), "atr": atr, "relative_volume": round(relative_volume, 3),
        "volume_pressure": round(float(pressure["pressure"] or 0.0), 4),
        "structure_direction": structure["direction"], "bos": structure["bos"],
        "smc": smc, "evidence_groups": {k: round(v, 4) for k, v in groups.items()},
        "_raw_features": {
            "atr": atr, "rsi": rsi, "impulse": impulse, "ema_spread": ema_spread,
            "rsi_momentum": rsi_momentum, "macd": macd, "pressure": dict(pressure),
            "flow": flow, "relative_volume": relative_volume,
            "structure": dict(structure), "smc": dict(precomputed["smc"] if precomputed else smc),
        },
        "bars": len(candles),
    }


def _hourly_levels(hourly: list[dict[str, Any]], base_result: dict[str, Any]) -> dict[str, Any]:
    if len(hourly) < 30:
        return {"near_support": False, "near_resistance": False, "support": None, "resistance": None}
    atr = base_result.get("atr14") or _atr(hourly)
    if not atr:
        return {"near_support": False, "near_resistance": False, "support": None, "resistance": None}
    swing = _structure(hourly[-100:])
    close = float(hourly[-1]["close"])
    supports = [price for _, price in swing["lows"] if price <= close]
    resistances = [price for _, price in swing["highs"] if price >= close]
    support = max(supports) if supports else min(float(x["low"]) for x in hourly[-24:])
    resistance = min(resistances) if resistances else max(float(x["high"]) for x in hourly[-24:])
    support_distance = max(0.0, (close - support) / float(atr))
    resistance_distance = max(0.0, (resistance - close) / float(atr))
    return {
        "near_support": support_distance <= 0.85,
        "near_resistance": resistance_distance <= 0.85,
        "support": support, "resistance": resistance,
        "support_distance_atr": round(support_distance, 3),
        "resistance_distance_atr": round(resistance_distance, 3),
    }


def fuse_lower_timeframes(
    hourly: list[dict[str, Any]],
    base_result: dict[str, Any],
    lower_candles: dict[str, list[dict[str, Any]]],
    ablation: set[str] | None = None,
    evidence_cache: dict[str, dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Fuse only closed 15m/30m evidence into the 1H lifecycle classification."""
    result = dict(base_result)
    disabled = ablation or set()
    scores = {
        tf: _tf_evidence(lower_candles.get(tf, []), disabled,
                         (evidence_cache or {}).get(tf))
        if tf not in disabled else {"available": False, "score": 0.0, "direction": "disabled", "bars": 0}
        for tf in ("15m", "30m")
    }
    usable = [(tf, item) for tf, item in scores.items() if item["available"]]
    if not usable:
        result["multi_timeframe"] = {"status": "unavailable", "timeframes": scores, "ablation": sorted(disabled)}
        return normalize_seven_state(result)

    score15, score30 = scores["15m"], scores["30m"]
    weights = {"15m": 0.40, "30m": 0.60}
    weight_total = sum(weights[tf] for tf, _ in usable)
    lower_score = sum(weights[tf] * float(item["score"]) for tf, item in usable) / weight_total
    both_available = score15["available"] and score30["available"]
    lower_direction = "bullish" if lower_score >= 20 else "bearish" if lower_score <= -20 else "neutral"
    confirmed_up = both_available and score15["score"] >= 18 and score30["score"] >= 18
    confirmed_down = both_available and score15["score"] <= -18 and score30["score"] <= -18
    levels = _hourly_levels(hourly, result)
    base_direction = result.get("direction", "neutral")
    base_score = float(result.get("trend_score") or 0.0)
    sign = 1 if base_direction == "bullish" else -1 if base_direction == "bearish" else 0

    # Early reversal: both 15m and 30m agree, with independent price/flow evidence
    # and a meaningful 1H turning area or a 1H score already losing opposition.
    up_flow = "volume" not in disabled and both_available and min(float(score15.get("volume_pressure") or 0), float(score30.get("volume_pressure") or 0)) > 0.04
    down_flow = "volume" not in disabled and both_available and max(float(score15.get("volume_pressure") or 0), float(score30.get("volume_pressure") or 0)) < -0.04
    up_smc = "fvg" not in disabled and score30.get("smc", {}).get("bullish_fvg", False)
    down_smc = "fvg" not in disabled and score30.get("smc", {}).get("bearish_fvg", False)
    up_smc = up_smc or ("bos" not in disabled and score30.get("bos") == 1 and score30.get("smc", {}).get("displacement", 0) >= 0.75)
    down_smc = down_smc or ("bos" not in disabled and score30.get("bos") == -1 and score30.get("smc", {}).get("displacement", 0) >= 0.75)
    up_trigger = up_flow or up_smc
    down_trigger = down_flow or down_smc
    early_up = confirmed_up and lower_score >= 24 and up_trigger and (
        levels["near_support"] or base_score >= -18
    ) and base_score >= -68
    early_down = confirmed_down and lower_score <= -24 and down_trigger and (
        levels["near_resistance"] or base_score <= 18
    ) and base_score <= 68

    if early_up and base_direction != "bullish":
        result.update(direction="bullish", direction_fa="صعودی", stage="early", stage_fa="شروع روند صعودی")
        result["early_reversal_context"] = "15m_30m_flow_or_smc_at_1h_support"
    elif early_down and base_direction != "bearish":
        result.update(direction="bearish", direction_fa="نزولی", stage="early", stage_fa="شروع روند نزولی")
        result["early_reversal_context"] = "15m_30m_flow_or_smc_at_1h_resistance"
    elif base_direction in ("bullish", "bearish"):
        aligned = lower_direction == base_direction
        if result.get("exhaustion_confirmed"):
            result["stage"] = "late"
        elif aligned and abs(lower_score) >= 24:
            if result.get("stage") in ("transition", "range", "early"):
                result["stage"] = "middle" if base_score * (1 if base_direction == "bullish" else -1) >= 30 else "early"
        elif result.get("stage") == "middle" and abs(lower_score) < 10:
            result["stage"] = "early"
    else:
        result.update(direction="neutral", direction_fa="خنثی", stage="range", stage_fa="خنثی / رنج")

    fused_score = round(0.82 * base_score + 0.18 * lower_score, 1)
    if result.get("early_reversal_context") and result["direction"] == "bullish":
        fused_score = max(22.0, fused_score)
    elif result.get("early_reversal_context") and result["direction"] == "bearish":
        fused_score = min(-22.0, fused_score)
    result["hourly_trend_score"] = round(base_score, 1)
    result["lower_timeframe_score"] = round(lower_score, 1)
    result["trend_score"] = fused_score
    result["lower_timeframe_direction"] = lower_direction
    result["lower_timeframe_confirmation"] = "bullish" if confirmed_up else "bearish" if confirmed_down else "mixed"
    result["lower_timeframe_conflict"] = (
        result.get("direction") in ("bullish", "bearish")
        and lower_direction in ("bullish", "bearish")
        and result.get("direction") != lower_direction
    )
    result["multi_timeframe"] = {
        "status": "ok", "timeframes": scores, "levels": levels,
        "early_trigger": "flow_or_smc" if (up_trigger or down_trigger) else None,
        "ablation": sorted(disabled),
    }
    if result.get("direction") in ("bullish", "bearish"):
        delta = 6.0 if lower_direction == result["direction"] else -5.0 if result["lower_timeframe_conflict"] else 0.0
        result["confidence"] = round(min(99.0, max(0.0, float(result.get("confidence") or 0.0) + delta)), 1)
    return normalize_seven_state(result)


def normalize_seven_state(result: dict[str, Any]) -> dict[str, Any]:
    """Expose exactly six directional lifecycle stages plus one neutral/range state."""
    normalized = dict(result)
    direction = normalized.get("direction")
    if direction not in ("bullish", "bearish"):
        normalized.update(direction="neutral", direction_fa="خنثی", stage="range", stage_fa="خنثی / رنج")
        return normalized
    stage = normalized.get("stage")
    if stage in ("transition", "range"):
        if abs(float(normalized.get("trend_score") or 0.0)) >= 25 and float(normalized.get("confidence") or 0.0) >= 50:
            stage = "early"
        else:
            normalized.update(direction="neutral", direction_fa="خنثی", stage="range", stage_fa="خنثی / رنج")
            return normalized
    if stage not in ("early", "middle", "late"):
        stage = "early"
    labels = {
        "bullish": {"early": "شروع روند صعودی", "middle": "ادامه روند صعودی", "late": "خستگی روند صعودی"},
        "bearish": {"early": "شروع روند نزولی", "middle": "ادامه روند نزولی", "late": "خستگی روند نزولی"},
    }
    normalized["stage"] = stage
    normalized["stage_fa"] = labels[direction][stage]
    return normalized
