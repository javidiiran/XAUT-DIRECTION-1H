"""Live inference adapter for DIRECTION Motor 2, Model 10 (diversified four-family)."""
from __future__ import annotations

import math
from typing import Any

import numpy as np
from sklearn.impute import SimpleImputer
from sklearn.linear_model import LogisticRegression
from sklearn.preprocessing import StandardScaler

from scripts.four_family_research import (
    CLASSES,
    CORE_FAMILIES,
    FAMILIES,
    MODEL_VARIANTS,
    TECHNICAL_ADDONS,
    _finite,
    build_features,
    label_hourly_trend_state,
)


def model10_feature_spec() -> tuple[list[str], dict[str, float], dict[str, int]]:
    """Return the exact 66-feature Model 10 schema and normalized family weights."""
    config = MODEL_VARIANTS["10_diversified"]
    selected = {family: list(FAMILIES[family]) for family in CORE_FAMILIES}
    for key in config["addons"]:
        family = TECHNICAL_ADDONS[key]
        if key not in selected[family]:
            selected[family].append(key)

    keys = [key for family in CORE_FAMILIES for key in selected[family]]
    raw_weights = config["family_weights"]
    per_feature: dict[str, float] = {}
    family_weights = {
        family: int(raw_weights[index])
        for index, family in enumerate(CORE_FAMILIES)
    }
    for family_index, family in enumerate(CORE_FAMILIES):
        share = float(raw_weights[family_index]) / max(len(selected[family]), 1)
        for key in selected[family]:
            per_feature[key] = share
    mean_weight = float(np.mean(list(per_feature.values()))) if per_feature else 1.0
    normalized = {
        key: value / max(mean_weight, 1e-12)
        for key, value in per_feature.items()
    }
    return keys, normalized, family_weights


def _normalize_candles(candles: list[dict[str, Any]]) -> list[dict[str, float]]:
    rows: list[dict[str, float]] = []
    for candle in candles:
        try:
            stamp = int(float(candle.get("time", candle.get("timestamp"))))
            if stamp < 10_000_000_000:
                stamp *= 1000
            row = {"timestamp": stamp}
            for key in ("open", "high", "low", "close", "volume"):
                row[key] = float(candle.get(key) or 0.0)
            if row["close"] > 0 and row["high"] >= row["low"] > 0:
                rows.append(row)
        except (TypeError, ValueError):
            continue
    rows.sort(key=lambda item: item["timestamp"])
    deduped = {row["timestamp"]: row for row in rows}
    return [deduped[key] for key in sorted(deduped)]


def eligible_training_rows(
    labeled_rows: list[dict[str, Any]], live_timestamp: int
) -> list[dict[str, Any]]:
    """Only train on labels whose complete 24-hour outcome ended before live input."""
    return [
        row for row in labeled_rows
        if int(row.get("label_end_timestamp", 0)) < int(live_timestamp)
    ]


def classify_direction_model10(candles: list[dict[str, Any]]) -> dict[str, Any]:
    """Fit Model 10 on completed historical labels and infer the latest closed 1H candle.

    The original Motor 2 validation was BTC-only. DIRECTION applies the same
    architecture per selected asset; this cross-asset adaptation is not covered
    by the original BTC OOS report.
    """
    rows = _normalize_candles(candles)
    if len(rows) < 320:
        return {
            "status": "insufficient_history",
            "reason": f"need_at_least_320_closed_1h_candles_got_{len(rows)}",
        }
    if any(
        int(right["timestamp"]) - int(left["timestamp"]) != 3_600_000
        for left, right in zip(rows, rows[1:])
    ):
        return {"status": "invalid_history", "reason": "hourly_candle_gap"}

    feature_rows = build_features(rows)
    if not feature_rows:
        return {"status": "insufficient_features", "reason": "no_feature_rows"}

    labeled = label_hourly_trend_state(rows, feature_rows)
    live_timestamp = int(feature_rows[-1]["timestamp"])
    train = eligible_training_rows(labeled, live_timestamp)
    if len(train) < 200:
        return {
            "status": "insufficient_history",
            "reason": f"need_200_completed_training_rows_got_{len(train)}",
            "training_samples": len(train),
        }

    keys, feature_weights, family_weights = model10_feature_spec()
    y_train = [str(row["actual"]) for row in train]
    if set(y_train) != set(CLASSES):
        return {
            "status": "insufficient_class_coverage",
            "reason": "training_window_does_not_contain_all_three_classes",
            "training_samples": len(train),
            "class_counts": {label: y_train.count(label) for label in CLASSES},
        }

    live_row = feature_rows[-1]
    x_train = [
        [
            _finite(row.get(key)) if _finite(row.get(key)) is not None else np.nan
            for key in keys
        ]
        for row in train
    ]
    x_live = [[
        _finite(live_row.get(key)) if _finite(live_row.get(key)) is not None else np.nan
        for key in keys
    ]]

    imputer = SimpleImputer(strategy="median", add_indicator=True)
    scaler = StandardScaler()
    x_train_scaled = scaler.fit_transform(imputer.fit_transform(x_train))
    x_live_scaled = scaler.transform(imputer.transform(x_live))

    indicator_features = (
        imputer.indicator_.features_
        if getattr(imputer, "indicator_", None) is not None
        else []
    )
    kept_base_weights = [
        math.sqrt(max(float(feature_weights.get(key, 1.0)), 0.01))
        for index, key in enumerate(keys)
        if index < len(imputer.statistics_)
        and _finite(imputer.statistics_[index]) is not None
    ]
    weights = np.asarray(
        kept_base_weights + [1.0] * len(indicator_features), dtype=float
    )
    if weights.size != x_train_scaled.shape[1]:
        return {
            "status": "feature_weight_mismatch",
            "reason": "imputed_feature_dimension_mismatch",
            "training_samples": len(train),
        }

    x_train_scaled *= weights
    x_live_scaled *= weights
    model = LogisticRegression(
        max_iter=1500,
        class_weight="balanced",
        C=0.5,
        random_state=17,
    )
    model.fit(x_train_scaled, y_train)
    raw_probabilities = model.predict_proba(x_live_scaled)[0]
    probabilities = {label: 0.0 for label in CLASSES}
    for label, probability in zip(model.classes_, raw_probabilities):
        probabilities[str(label)] = float(probability)

    direction = max(CLASSES, key=lambda label: probabilities[label])
    confidence = round(100.0 * probabilities[direction], 1)
    trend_score = round(
        100.0 * (probabilities["bullish"] - probabilities["bearish"]), 1
    )
    return {
        "status": "ok",
        "model_id": "motor_02_model_10_diversified",
        "model_variant": "10_diversified",
        "direction": direction,
        "probabilities": {
            label: round(100.0 * probabilities[label], 2)
            for label in CLASSES
        },
        "confidence": confidence,
        "trend_score": trend_score,
        "training_samples": len(train),
        "feature_count": len(keys),
        "family_weights_pct": family_weights,
        "last_feature_timestamp": live_timestamp,
    }
