"""Causal lower-timeframe confirmation for the 1H DIRECTION regime.

The 1H classifier remains the structural anchor. Closed 5m/15m/30m candles
provide an earlier momentum/reversal read, but cannot independently overrule
strong opposing 1H structure.
"""
from __future__ import annotations

from math import isfinite
from typing import Any


def _ema(values: list[float], period: int) -> list[float]:
    if len(values) < period:
        return []
    alpha = 2.0 / (period + 1.0)
    current = sum(values[:period]) / period
    result = [None] * (period - 1) + [current]
    for value in values[period:]:
        current = alpha * value + (1.0 - alpha) * current
        result.append(current)
    return result


def _rsi(values: list[float], period: int = 14) -> float | None:
    if len(values) <= period:
        return None
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = sum(max(x, 0.0) for x in changes[:period]) / period
    losses = sum(max(-x, 0.0) for x in changes[:period]) / period
    for change in changes[period:]:
        gains = (gains * (period - 1) + max(change, 0.0)) / period
        losses = (losses * (period - 1) + max(-change, 0.0)) / period
    if losses == 0:
        return 100.0 if gains else 50.0
    return 100.0 - 100.0 / (1.0 + gains / losses)


def _atr(candles: list[dict[str, Any]], period: int = 14) -> float | None:
    if len(candles) <= period:
        return None
    true_ranges = []
    for i in range(1, len(candles)):
        cur, prev = candles[i], candles[i - 1]
        true_ranges.append(max(
            float(cur["high"]) - float(cur["low"]),
            abs(float(cur["high"]) - float(prev["close"])),
            abs(float(cur["low"]) - float(prev["close"])),
        ))
    window = true_ranges[-period:]
    value = sum(window) / len(window)
    return value if value > 0 and isfinite(value) else None


def _timeframe_score(candles: list[dict[str, Any]]) -> dict[str, Any]:
    if len(candles) < 35:
        return {"available": False, "score": 0.0, "direction": "unknown", "bars": len(candles)}
    closes = [float(row["close"]) for row in candles]
    atr = _atr(candles)
    ema9, ema21 = _ema(closes, 9), _ema(closes, 21)
    rsi = _rsi(closes)
    if not atr or not ema9 or not ema21 or rsi is None:
        return {"available": False, "score": 0.0, "direction": "unknown", "bars": len(candles)}

    # Four independent evidence groups; correlated oscillators are not counted
    # as separate votes. All terms are normalized to comparable [-1, +1] bands.
    impulse = max(-1.0, min(1.0, (closes[-1] - closes[-4]) / (2.0 * atr)))
    ema_spread = max(-1.0, min(1.0, (ema9[-1] - ema21[-1]) / (0.8 * atr)))
    rsi_component = max(-1.0, min(1.0, (rsi - 50.0) / 20.0))
    macd_fast, macd_slow = _ema(closes, 12), _ema(closes, 26)
    macd_component = 0.0
    if macd_fast and macd_slow:
        hist_now = macd_fast[-1] - macd_slow[-1]
        hist_prev = macd_fast[-4] - macd_slow[-4]
        macd_component = max(-1.0, min(1.0, ((hist_now * 0.65) + ((hist_now - hist_prev) * 0.35)) / (0.9 * atr)))
    score = 100.0 * (
        0.35 * impulse + 0.25 * ema_spread
        + 0.20 * rsi_component + 0.20 * macd_component
    )
    direction = "bullish" if score >= 18 else "bearish" if score <= -18 else "neutral"
    return {
        "available": True,
        "score": round(score, 1),
        "direction": direction,
        "rsi": round(rsi, 2),
        "ema9": round(ema9[-1], 8),
        "ema21": round(ema21[-1], 8),
        "bars": len(candles),
    }


def _level_context(hourly: list[dict[str, Any]], base_result: dict[str, Any]) -> dict[str, bool]:
    """Detect proximity to recent 1H extremes using ATR-scaled distances."""
    if len(hourly) < 30:
        return {"near_support": False, "near_resistance": False}
    atr = base_result.get("atr14")
    if atr is None:
        # Derive a robust local range proxy if the base classifier does not expose ATR.
        recent = hourly[-30:]
        ranges = [float(row["high"]) - float(row["low"]) for row in recent]
        atr = sum(ranges[-14:]) / min(14, len(ranges))
    if not atr or atr <= 0:
        return {"near_support": False, "near_resistance": False}
    recent = hourly[-48:]
    close = float(hourly[-1]["close"])
    support = min(float(row["low"]) for row in recent)
    resistance = max(float(row["high"]) for row in recent)
    return {
        "near_support": (close - support) <= 1.0 * float(atr),
        "near_resistance": (resistance - close) <= 1.0 * float(atr),
    }


def fuse_lower_timeframes(
    hourly: list[dict[str, Any]],
    base_result: dict[str, Any],
    lower_candles: dict[str, list[dict[str, Any]]],
) -> dict[str, Any]:
    """Fuse closed 5m/15m/30m evidence into the developing 1H trend assessment."""
    result = dict(base_result)
    scores = {tf: _timeframe_score(lower_candles.get(tf, [])) for tf in ("5m", "15m", "30m")}
    weights = {"5m": 0.20, "15m": 0.40, "30m": 0.40}
    usable = [(tf, item) for tf, item in scores.items() if item["available"]]
    if not usable:
        result["multi_timeframe"] = {"status": "unavailable", "timeframes": scores}
        return normalize_seven_state(result)

    weight_sum = sum(weights[tf] for tf, _ in usable)
    lower_score = sum(weights[tf] * item["score"] for tf, item in usable) / weight_sum
    lower_direction = "bullish" if lower_score >= 22 else "bearish" if lower_score <= -22 else "neutral"
    score15, score30 = scores["15m"], scores["30m"]
    confirmed_up = (
        score15["available"] and score30["available"]
        and score15["score"] >= 20 and score30["score"] >= 20
    )
    confirmed_down = (
        score15["available"] and score30["available"]
        and score15["score"] <= -20 and score30["score"] <= -20
    )
    levels = _level_context(hourly, result)
    base_direction = result.get("direction", "neutral")
    base_score = float(result.get("trend_score") or 0.0)

    # Early reversal requires 15m+30m agreement and either a nearby 1H
    # turning level or a 1H score that is no longer strongly opposed.
    early_up = lower_score >= 32 and confirmed_up and (
        levels["near_support"] or base_score >= -12
    ) and base_score >= -58
    early_down = lower_score <= -32 and confirmed_down and (
        levels["near_resistance"] or base_score <= 12
    ) and base_score <= 58

    if early_up and base_direction != "bullish":
        result["direction"] = "bullish"
        result["direction_fa"] = "صعودی"
        result["stage"] = "early"
        result["stage_fa"] = "شروع روند صعودی"
        result["early_reversal_context"] = "support_or_1h_momentum"
    elif early_down and base_direction != "bearish":
        result["direction"] = "bearish"
        result["direction_fa"] = "نزولی"
        result["stage"] = "early"
        result["stage_fa"] = "شروع روند نزولی"
        result["early_reversal_context"] = "resistance_or_1h_momentum"
    elif base_direction in ("bullish", "bearish"):
        aligned = lower_direction == base_direction
        if result.get("stage") in ("transition", "range"):
            if aligned and abs(lower_score) >= 25:
                result["stage"] = "middle"
                result["stage_fa"] = "ادامه روند صعودی" if base_direction == "bullish" else "ادامه روند نزولی"
            else:
                result["stage"] = "early"
                result["stage_fa"] = "شروع روند صعودی" if base_direction == "bullish" else "شروع روند نزولی"
        elif result.get("stage") == "early":
            result["stage_fa"] = "شروع روند صعودی" if base_direction == "bullish" else "شروع روند نزولی"
        elif result.get("stage") == "middle":
            result["stage_fa"] = "ادامه روند صعودی" if base_direction == "bullish" else "ادامه روند نزولی"
        elif result.get("stage") == "late":
            result["stage_fa"] = "خستگی روند صعودی" if base_direction == "bullish" else "خستگی روند نزولی"
    else:
        result["direction"] = "neutral"
        result["direction_fa"] = "خنثی"
        result["stage"] = "range"
        result["stage_fa"] = "خنثی / رنج"

    if result.get("stage") == "range":
        result["stage_fa"] = "خنثی / رنج"
    fused_score = round(0.78 * base_score + 0.22 * lower_score, 1)
    if result.get("early_reversal_context") == "support_or_1h_momentum" and result.get("direction") == "bullish":
        fused_score = max(25.0, fused_score)
    elif result.get("early_reversal_context") == "resistance_or_1h_momentum" and result.get("direction") == "bearish":
        fused_score = min(-25.0, fused_score)
    result["hourly_trend_score"] = round(base_score, 1)
    result["trend_score"] = fused_score
    result["lower_timeframe_score"] = round(lower_score, 1)
    result["lower_timeframe_direction"] = lower_direction
    result["lower_timeframe_confirmation"] = "bullish" if confirmed_up else "bearish" if confirmed_down else "mixed"
    result["lower_timeframe_conflict"] = (
        result.get("direction") in ("bullish", "bearish")
        and lower_direction in ("bullish", "bearish")
        and result.get("direction") != lower_direction
    )
    result["early_reversal_context"] = result.get("early_reversal_context") or (
        "near_support" if early_up else "near_resistance" if early_down else None
    )
    result["multi_timeframe"] = {"status": "ok", "timeframes": scores, "levels": levels}
    if result.get("direction") in ("bullish", "bearish"):
        confidence_delta = 7.0 if result.get("early_reversal_context") in ("support_or_1h_momentum", "resistance_or_1h_momentum") else (
            6.0 if lower_direction == result["direction"] else -5.0 if result["lower_timeframe_conflict"] else 0.0
        )
        result["confidence"] = round(min(99.0, max(0.0, float(result.get("confidence") or 0.0) + confidence_delta)), 1)
    return result



def normalize_seven_state(result: dict[str, Any]) -> dict[str, Any]:
    """Normalize any requested timeframe to BUY/SELL x 3 stages plus NEUTRAL."""
    normalized = dict(result)
    direction = normalized.get("direction")
    if direction not in ("bullish", "bearish"):
        normalized["direction"] = "neutral"
        normalized["direction_fa"] = "خنثی"
        normalized["stage"] = "range"
        normalized["stage_fa"] = "خنثی / رنج"
        return normalized

    stage = normalized.get("stage")
    if stage in ("transition", "range"):
        if abs(float(normalized.get("trend_score") or 0.0)) >= 25 and float(normalized.get("confidence") or 0.0) >= 50:
            stage = "early"
        else:
            normalized["direction"] = "neutral"
            normalized["direction_fa"] = "خنثی"
            normalized["stage"] = "range"
            normalized["stage_fa"] = "خنثی / رنج"
            return normalized
    if stage not in ("early", "middle", "late"):
        stage = "early"
    normalized["stage"] = stage
    labels = {
        "bullish": {
            "early": "شروع روند صعودی",
            "middle": "ادامه روند صعودی",
            "late": "خستگی روند صعودی",
        },
        "bearish": {
            "early": "شروع روند نزولی",
            "middle": "ادامه روند نزولی",
            "late": "خستگی روند نزولی",
        },
    }
    normalized["stage_fa"] = labels[direction][stage]
    return normalized
