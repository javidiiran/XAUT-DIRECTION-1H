"""Walk-forward evaluation of the 1H lifecycle engine on closed Kraken Futures candles."""
from __future__ import annotations
import argparse
import json
import math
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from statistics import mean
from typing import Any

from nexus.market_data import KrakenPublicClient
from nexus.btc_regime import _atr_series, _classify_timeframe
from nexus.multitimeframe import fuse_lower_timeframes, normalize_seven_state, _tf_evidence

INTERVAL_MS = {"1h": 3_600_000, "30m": 1_800_000, "15m": 900_000}


def closed_rows(raw: list[dict[str, Any]], interval_ms: int, now_ms: int) -> list[dict[str, Any]]:
    rows = []
    for candle in raw:
        try:
            stamp = int(float(candle["time"]))
            if stamp < 10_000_000_000:
                stamp *= 1000
            if stamp + interval_ms > now_ms:
                continue
            row = {"time": stamp, **{key: float(candle[key]) for key in ("open", "high", "low", "close")},
                   "volume": float(candle.get("volume") or 0.0)}
            rows.append(row)
        except (KeyError, TypeError, ValueError):
            continue
    unique = {row["time"]: row for row in rows}
    return [unique[key] for key in sorted(unique)]


def _rank_liquid_symbols(tickers: list[dict[str, Any]], limit: int) -> list[dict[str, Any]]:
    ranked = []
    for row in tickers:
        symbol = str(row.get("symbol") or "").upper()
        try:
            volume = float(row.get("volume24hQuote") or row.get("vol24hQuote") or 0.0)
            if volume <= 0:
                base_volume = float(row.get("vol24h") or row.get("volume24h") or row.get("volume") or 0.0)
                last = float(row.get("last") or row.get("markPrice") or 0.0)
                volume = base_volume * last
        except (TypeError, ValueError):
            continue
        if symbol.startswith("PF_") and volume > 0 and math.isfinite(volume):
            ranked.append({"symbol": symbol, "volume_24h_notional_estimate": round(volume, 2)})
    ranked.sort(key=lambda item: item["volume_24h_notional_estimate"], reverse=True)
    return ranked[:max(1, limit)]


def _resolve_universe(client: KrakenPublicClient, requested: str) -> tuple[list[str], dict[str, Any]]:
    # Research is intentionally restricted to BTC perpetual, 1H lifecycle.
    if requested.upper() != "PF_XBTUSD":
        raise ValueError("This research run is BTC-only: use PF_XBTUSD.")
    if not requested.upper().startswith("AUTO_TOP_"):
        symbols = [item.strip().upper() for item in requested.split(",") if item.strip()]
        return symbols, {"mode": "explicit", "symbols": symbols}
    try:
        limit = int(requested.upper().split("_")[-1])
    except ValueError as exc:
        raise ValueError(f"Invalid automatic universe selector: {requested}") from exc
    ranked = _rank_liquid_symbols(client.get_perpetual_tickers(), limit)
    if len(ranked) < 4:
        raise RuntimeError("Kraken returned fewer than four volume-ranked active crypto perpetuals.")
    return [item["symbol"] for item in ranked], {"mode": "top_24h_notional_estimate",
        "requested_limit": limit, "ranked_symbols": ranked}


def _confusion_metrics(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    labels = ("bullish", "bearish", "neutral")
    matrix = {actual: {predicted: 0 for predicted in labels} for actual in labels}
    valid = [row for row in rows if row.get("actual") in labels and row.get(key) in labels]
    for row in valid:
        matrix[row["actual"]][row[key]] += 1
    correct = sum(matrix[label][label] for label in labels)
    directional = [row for row in valid if row[key] in ("bullish", "bearish")]
    directional_correct = sum(row[key] == row["actual"] for row in directional)
    per_class = {}
    for label in labels:
        predicted_count = sum(matrix[actual][label] for actual in labels)
        actual_count = sum(matrix[label].values())
        precision = matrix[label][label] / predicted_count if predicted_count else None
        recall = matrix[label][label] / actual_count if actual_count else None
        per_class[label] = {
            "precision": round(precision, 4) if precision is not None else None,
            "recall": round(recall, 4) if recall is not None else None,
            "f1": round(2 * precision * recall / (precision + recall), 4)
                  if precision is not None and recall is not None and precision + recall else None,
            "support": actual_count,
        }
    recalls = [per_class[label]["recall"] for label in labels if per_class[label]["recall"] is not None]
    f1_values = [per_class[label]["f1"] for label in labels if per_class[label]["f1"] is not None]
    return {
        "samples": len(valid),
        "accuracy": round(correct / len(valid), 4) if valid else None,
        "balanced_accuracy": round(sum(recalls) / len(recalls), 4) if len(recalls) == len(labels) else None,
        "macro_f1": round(sum(f1_values) / len(f1_values), 4) if len(f1_values) == len(labels) else None,
        "directional_precision": round(directional_correct / len(directional), 4) if directional else None,
        "directional_coverage": round(len(directional) / len(valid), 4) if valid else None,
        "classes": per_class, "confusion_matrix_actual_rows": matrix,
    }


def _stage_metrics(rows: list[dict[str, Any]], key: str) -> dict[str, Any]:
    output = {}
    for stage in ("early", "middle", "late", "range"):
        selected = [r for r in rows if r.get(key + "_stage") == stage]
        if stage in ("early", "middle"):
            threshold = 0.50 if stage == "early" else 0.25
            successes = [r for r in selected if r["forward_atr"] * (1 if r[key] == "bullish" else -1) >= threshold]
            output[stage] = {"signals": len(selected),
                "forward_followthrough_rate": round(len(successes) / len(selected), 4) if selected else None}
        elif stage == "late":
            exhausted = [r for r in selected if r["forward_atr"] * (1 if r[key] == "bullish" else -1) <= -0.25]
            output[stage] = {"signals": len(selected),
                "opposite_move_rate_6h": round(len(exhausted) / len(selected), 4) if selected else None,
                "note": "Proxy only: opposite 6h return of at least 0.25 ATR; not proof of reversal."}
        else:
            output[stage] = {"signals": len(selected)}
    return output


def _selective_metrics(rows: list[dict[str, Any]], confidence_floor: float,
                       score_floor: float, require_lower_alignment: bool = False,
                       adx_floor: float = 0.0, stage_filter: str | None = None,
                       efficiency_floor: float = 0.0) -> dict[str, Any]:
    eligible = [row for row in rows
                if row.get("candidate") in ("bullish", "bearish")
                and float(row.get("candidate_confidence", 0.0)) >= confidence_floor
                and abs(float(row.get("candidate_score", 0.0))) >= score_floor
                and (not require_lower_alignment or row.get("candidate_lower_aligned"))
                and float(row.get("candidate_adx", 0.0)) >= adx_floor
                and (stage_filter is None or row.get("candidate_stage") == stage_filter)
                and float(row.get("candidate_efficiency", 0.0)) >= efficiency_floor]
    correct = sum(row["candidate"] == row["actual"] for row in eligible)
    by_direction = {}
    for direction in ("bullish", "bearish"):
        selected = [row for row in eligible if row["candidate"] == direction]
        direction_correct = sum(row["candidate"] == row["actual"] for row in selected)
        by_direction[direction] = {
            "signals": len(selected),
            "correct": direction_correct,
            "precision": round(direction_correct / len(selected), 4) if selected else None,
        }
    return {
        "signals": len(eligible),
        "precision": round(correct / len(eligible), 4) if eligible else None,
        "coverage": round(len(eligible) / len(rows), 4) if rows else 0.0,
        "by_direction": by_direction,
        "confidence_floor": confidence_floor,
        "absolute_score_floor": score_floor,
        "require_lower_alignment": require_lower_alignment,
        "adx_floor": adx_floor,
        "stage_filter": stage_filter,
        "efficiency_floor": efficiency_floor,
    }


def _nested_selective_walk_forward(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Choose confidence/score gates on past folds only, then test on the next fold."""
    folds = sorted({row["fold"] for row in rows})
    confidence_grid = (55, 70, 85)
    score_grid = (20, 45, 65)
    alignment_grid = (False, True)
    adx_grid = (0, 25)
    stage_grid = (None, "middle")
    efficiency_grid = (0.0, 0.20)
    reports = []
    for index in range(2, len(folds)):
        train_folds, test_fold = folds[:index], folds[index]
        test = [row for row in rows if row["fold"] == test_fold]
        test_start = min((row["timestamp"] for row in test), default=0)
        # Purge training labels whose forward horizon overlaps the unseen test fold.
        train = [row for row in rows if row["fold"] in train_folds
                 and row.get("label_end_timestamp", row["timestamp"]) < test_start]
        candidates = []
        for confidence_floor in confidence_grid:
            for score_floor in score_grid:
                for require_alignment in alignment_grid:
                    for adx_floor in adx_grid:
                        for stage_filter in stage_grid:
                            for efficiency_floor in efficiency_grid:
                                metric = _selective_metrics(train, confidence_floor, score_floor,
                                    require_alignment, adx_floor, stage_filter, efficiency_floor)
                                if metric["signals"] >= max(30, int(len(train) * 0.15)) and metric["coverage"] >= 0.15:
                                    candidates.append(metric)
        if not candidates:
            reports.append({"test_fold": test_fold, "status": "insufficient_training_signals",
                             "train_samples": len(train), "test_samples": len(test)})
            continue
        # Maximize historical precision, then coverage; the selected gates never see test labels.
        chosen = max(candidates, key=lambda item: (item["precision"], item["coverage"], item["signals"]))
        tested = _selective_metrics(test, chosen["confidence_floor"], chosen["absolute_score_floor"],
            chosen["require_lower_alignment"], chosen["adx_floor"], chosen["stage_filter"],
            chosen["efficiency_floor"])
        reports.append({
            "test_fold": test_fold, "status": "tested",
            "train_samples": len(train), "test_samples": len(test),
            "selected_gates": {key: chosen[key] for key in ("confidence_floor", "absolute_score_floor",
                "require_lower_alignment", "adx_floor", "stage_filter", "efficiency_floor")},
            "training_precision": chosen["precision"], "training_coverage": chosen["coverage"],
            "out_of_sample": tested,
        })
    tested = [item["out_of_sample"] for item in reports if item.get("status") == "tested"]
    total_signals = sum(item["signals"] for item in tested)
    weighted_correct = sum(round(item["precision"] * item["signals"]) for item in tested
                           if item.get("precision") is not None)
    total_test_samples = sum(item["test_samples"] for item in reports if item.get("status") == "tested")
    by_direction = {}
    for direction in ("bullish", "bearish"):
        selected = [item["out_of_sample"]["by_direction"][direction]
                    for item in reports if item.get("status") == "tested"]
        signals = sum(item["signals"] for item in selected)
        correct = sum(item["correct"] for item in selected)
        by_direction[direction] = {
            "signals": signals, "correct": correct,
            "precision": round(correct / signals, 4) if signals else None,
        }
    overall_precision = round(weighted_correct / total_signals, 4) if total_signals else None
    total_coverage = total_signals / total_test_samples if total_test_samples else 0.0
    balanced_target = all(
        by_direction[direction]["signals"] >= 30
        and by_direction[direction]["precision"] is not None
        and by_direction[direction]["precision"] >= 0.80
        for direction in ("bullish", "bearish")
    )
    return {
        "target_precision": 0.80,
        "minimum_coverage_for_selection": 0.15,
        "method": "expanding walk-forward; gates selected on earlier weekly folds and evaluated only on the next unseen fold",
        "out_of_sample": {
            "test_samples": total_test_samples, "signals": total_signals,
            "precision": overall_precision,
            "coverage": round(total_coverage, 4),
            "by_direction": by_direction,
            "target_reached": bool(total_signals >= 100 and total_coverage >= 0.15
                and overall_precision is not None and overall_precision >= 0.80 and balanced_target),
        },
        "folds": reports,
    }



def _ema_last(values: list[float], period: int) -> float:
    if not values:
        return 0.0
    if len(values) < period:
        return sum(values) / len(values)
    current=sum(values[:period])/period
    alpha=2.0/(period+1.0)
    for value in values[period:]:
        current=alpha*value+(1.0-alpha)*current
    return current


FEATURE_KEYS = (
    "hourly_score", "confidence", "adx", "di_spread", "ema_slope", "rsi_centered",
    "macd_atr", "supertrend", "structure", "breakout", "extension", "efficiency",
    "obv_slope", "lower_score", "score_15m", "score_30m", "pressure_15m",
    "pressure_30m", "relvol_15m", "relvol_30m", "ret_1_atr", "ret_3_atr",
    "ret_6_atr", "ret_12_atr", "range_atr", "body_atr", "close_location",
    "hourly_relvol_20", "hourly_volume_z20", "atr_percentile_100",
    "realized_vol_ratio_12_48", "ret_24_atr", "ret_48_atr",
    "ema50_distance_atr", "ema200_distance_atr", "ema50_slope_atr_12",
)


def _fit_logistic(train: list[dict[str, Any]], feature_key: str = "features") -> dict[str, Any] | None:
    """Small regularized binary logistic model; scaling is fitted on past rows only."""
    labeled = [r for r in train if r["actual"] in ("bullish", "bearish")]
    if len(labeled) < 80 or len({r["actual"] for r in labeled}) < 2:
        return None
    width = len(FEATURE_KEYS)
    matrix = [[float(v) for v in r[feature_key]] for r in labeled]
    means = [sum(row[j] for row in matrix) / len(matrix) for j in range(width)]
    scales = []
    for j in range(width):
        variance = sum((row[j] - means[j]) ** 2 for row in matrix) / len(matrix)
        scales.append(max(math.sqrt(variance), 1e-6))
    x = [[max(-6.0, min(6.0, (row[j] - means[j]) / scales[j]))
          for j in range(width)] for row in matrix]
    y = [1.0 if r["actual"] == "bullish" else 0.0 for r in labeled]
    positives, negatives = sum(y), len(y) - sum(y)
    weights = [(len(y) / (2 * positives) if target else len(y) / (2 * negatives)) for target in y]
    beta = [0.0] * (width + 1)
    beta[0] = math.log((positives + 1) / (negatives + 1))
    for _ in range(500):
        grad = [0.0] * (width + 1)
        for row, target, weight in zip(x, y, weights):
            z = max(-30.0, min(30.0, beta[0] + sum(a*b for a, b in zip(beta[1:], row))))
            probability = 1.0 / (1.0 + math.exp(-z))
            error = (probability - target) * weight
            grad[0] += error
            for j, value in enumerate(row, 1):
                grad[j] += error * value
        rate = 0.035 / len(y)
        beta[0] -= rate * grad[0]
        for j in range(1, width + 1):
            beta[j] -= rate * (grad[j] + 0.08 * beta[j])
    return {"means": means, "scales": scales, "beta": beta, "train_samples": len(y)}


def _logistic_probability(model: dict[str, Any], features: list[float]) -> float:
    scaled = [max(-6.0, min(6.0, (float(v)-model["means"][j])/model["scales"][j]))
              for j, v in enumerate(features)]
    z = max(-30.0, min(30.0, model["beta"][0] +
        sum(a*b for a, b in zip(model["beta"][1:], scaled))))
    return 1.0 / (1.0 + math.exp(-z))


def _binary_metrics(rows: list[dict[str, Any]], threshold: float) -> dict[str, Any]:
    selected = []
    for row in rows:
        probability = row.get("ml_probability")
        if probability is None:
            continue
        confidence = max(probability, 1.0-probability)
        if confidence >= threshold:
            prediction = "bullish" if probability >= 0.5 else "bearish"
            selected.append((prediction, row["actual"]))
    correct = sum(pred == actual for pred, actual in selected)
    by_direction = {}
    for direction in ("bullish", "bearish"):
        items = [(p, a) for p, a in selected if p == direction]
        hits = sum(p == a for p, a in items)
        by_direction[direction] = {"signals": len(items), "correct": hits,
            "precision": round(hits/len(items), 4) if items else None}
    return {"signals": len(selected),
        "precision": round(correct/len(selected), 4) if selected else None,
        "coverage": round(len(selected)/len(rows), 4) if rows else 0.0,
        "by_direction": by_direction}


def _nested_logistic_walk_forward(rows: list[dict[str, Any]]) -> dict[str, Any]:
    """Expanding weekly OOS; threshold selected on a purged, later validation slice."""
    folds = sorted({r["fold"] for r in rows})
    reports = []
    all_test_rows = []
    for index in range(3, len(folds)):
        test_fold = folds[index]
        test = [r.copy() for r in rows if r["fold"] == test_fold]
        test_start = min(r["timestamp"] for r in test)
        history = [r for r in rows if r["fold"] in folds[:index]
                   and r.get("label_end_timestamp", r["timestamp"]) < test_start]
        if len(history) < 180:
            reports.append({"test_fold": test_fold, "status": "insufficient_history"})
            continue
        split = max(100, int(len(history)*0.80))
        validation_start = history[split]["timestamp"] if split < len(history) else test_start
        fit_rows = [r for r in history[:split]
                    if r.get("label_end_timestamp", r["timestamp"]) < validation_start]
        validation = history[split:]
        model_for_threshold = _fit_logistic(fit_rows)
        if model_for_threshold is None or len(validation) < 20:
            reports.append({"test_fold": test_fold, "status": "insufficient_validation"})
            continue
        val_rows = []
        for row in validation:
            copy = row.copy()
            copy["ml_probability"] = _logistic_probability(model_for_threshold, row["features"])
            val_rows.append(copy)
        threshold_candidates = []
        for threshold in (0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90):
            metric = _binary_metrics(val_rows, threshold)
            if (metric["signals"] >= max(12, int(len(validation)*0.15))
                and metric["coverage"] >= 0.15
                and all(metric["by_direction"][d]["signals"] >= 4
                        for d in ("bullish", "bearish"))):
                threshold_candidates.append((metric["precision"], metric["coverage"], threshold, metric))
        if not threshold_candidates:
            reports.append({"test_fold": test_fold, "status": "no_valid_threshold",
                            "train_samples": len(fit_rows), "validation_samples": len(validation),
                            "test_samples": len(test)})
            continue
        _, _, threshold, validation_metric = max(threshold_candidates, key=lambda x:(x[0],x[1]))
        final_model = _fit_logistic(history)
        if final_model is None:
            reports.append({"test_fold": test_fold, "status": "insufficient_history"})
            continue
        for row in test:
            row["ml_probability"] = _logistic_probability(final_model, row["features"])
        all_test_rows.extend(test)
        tested = _binary_metrics(test, threshold)
        fold_sweep = {str(t): _binary_metrics(test, t) for t in
                      (0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95)}
        reports.append({"test_fold": test_fold, "status": "tested",
            "fit_samples": final_model["train_samples"], "validation_samples": len(validation),
            "test_samples": len(test), "selected_threshold": threshold,
            "validation": validation_metric, "out_of_sample": tested,
            "fixed_threshold_sweep": fold_sweep})
    valid = [r for r in reports if r.get("status") == "tested"]
    signals = sum(r["out_of_sample"]["signals"] for r in valid)
    correct = sum(round(r["out_of_sample"]["precision"]*r["out_of_sample"]["signals"])
                  for r in valid if r["out_of_sample"]["precision"] is not None)
    test_samples = sum(r["test_samples"] for r in valid)
    by_direction = {}
    for direction in ("bullish", "bearish"):
        count = sum(r["out_of_sample"]["by_direction"][direction]["signals"] for r in valid)
        hits = sum(r["out_of_sample"]["by_direction"][direction]["correct"] for r in valid)
        by_direction[direction] = {"signals":count, "correct":hits,
            "precision":round(hits/count,4) if count else None}
    precision = round(correct/signals,4) if signals else None
    coverage = signals/test_samples if test_samples else 0.0
    target = (signals >= 100 and coverage >= 0.15 and precision is not None and precision >= 0.80
        and all(by_direction[d]["signals"] >= 30 and by_direction[d]["precision"] is not None
                and by_direction[d]["precision"] >= 0.80 for d in ("bullish","bearish")))
    fixed_sweep = {str(t): _binary_metrics(all_test_rows, t) for t in
                   (0.55, 0.60, 0.65, 0.70, 0.75, 0.80, 0.85, 0.90, 0.95)}
    return {"method":"regularized logistic regression; expanding weekly walk-forward; threshold selected on purged later validation slice",
        "target_precision":0.80, "out_of_sample":{"test_samples":test_samples,"signals":signals,
        "precision":precision,"coverage":round(coverage,4),"by_direction":by_direction,
        "target_reached":bool(target)}, "fixed_threshold_sweep":fixed_sweep, "folds":reports}


def _fit_sklearn_model(train: list[dict[str, Any]], kind: str):
    """Fit a fold-local tree architecture; sklearn is a research-only dependency."""
    try:
        from sklearn.ensemble import RandomForestClassifier, HistGradientBoostingClassifier
        from sklearn.pipeline import make_pipeline
        from sklearn.preprocessing import StandardScaler
        from sklearn.linear_model import LogisticRegression
        from sklearn.svm import SVC
        from sklearn.neural_network import MLPClassifier
    except ImportError as exc:
        raise RuntimeError("scikit-learn is required for tree architecture research") from exc
    labeled=[r for r in train if r["actual"] in ("bullish","bearish")]
    if len(labeled)<100 or len({r["actual"] for r in labeled})<2:
        return None
    x=[[float(v) for v in r["features"]] for r in labeled]
    y=[1 if r["actual"]=="bullish" else 0 for r in labeled]
    if kind=="random_forest":
        model=RandomForestClassifier(n_estimators=100,max_depth=5,min_samples_leaf=12,
            max_features="sqrt",class_weight="balanced_subsample",random_state=41,n_jobs=1)
    elif kind=="gradient_boosting":
        model=HistGradientBoostingClassifier(max_iter=120,max_leaf_nodes=7,
            learning_rate=0.045,l2_regularization=1.5,min_samples_leaf=18,
            random_state=41)
    else:
        raise ValueError(f"unknown research model: {kind}")
    model.fit(x,y)
    return model


def _model_probability(model, row: dict[str, Any]) -> float:
    return float(model.predict_proba([[float(v) for v in row["features"]]])[0][1])


def _nested_tree_walk_forward(rows: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    folds=sorted({r["fold"] for r in rows})
    reports=[]; all_test=[]; importance_by_fold=[]
    for index in range(3,len(folds)):
        fold=folds[index]
        test=[r.copy() for r in rows if r["fold"]==fold]
        if not test: continue
        test_start=min(r["timestamp"] for r in test)
        history=[r for r in rows if r["fold"] in folds[:index]
                 and r.get("label_end_timestamp",r["timestamp"])<test_start]
        if len(history)<220: 
            reports.append({"test_fold":fold,"status":"insufficient_history"}); continue
        split=max(120,int(len(history)*0.8))
        validation_start=history[split]["timestamp"] if split<len(history) else test_start
        fit_rows=[r for r in history[:split]
                  if r.get("label_end_timestamp",r["timestamp"])<validation_start]
        validation=history[split:]
        model=_fit_sklearn_model(fit_rows,kind)
        if model is None or len(validation)<20:
            reports.append({"test_fold":fold,"status":"insufficient_validation"}); continue
        val=[dict(r,ml_probability=_model_probability(model,r)) for r in validation]
        try:
            from sklearn.inspection import permutation_importance
            val_x=[[float(v) for v in r["features"]] for r in validation]
            val_y=[1 if r["actual"]=="bullish" else 0 for r in validation if r["actual"] in ("bullish","bearish")]
            val_labeled=[r for r in validation if r["actual"] in ("bullish","bearish")]
            if len(val_labeled)>=20 and len({r["actual"] for r in val_labeled})==2:
                perm=permutation_importance(model,[[float(v) for v in r["features"]] for r in val_labeled],
                    [1 if r["actual"]=="bullish" else 0 for r in val_labeled],n_repeats=3,
                    random_state=41,scoring="accuracy",n_jobs=1)
                importance_by_fold.append([max(0.0,float(v)) for v in perm.importances_mean])
        except Exception:
            pass
        candidates=[]
        for threshold in (0.55,0.60,0.65,0.70,0.75,0.80,0.85,0.90):
            m=_binary_metrics(val,threshold)
            if (m["signals"]>=max(12,int(len(validation)*0.15)) and m["coverage"]>=0.15
                and all(m["by_direction"][d]["signals"]>=4 for d in ("bullish","bearish"))):
                candidates.append((m["precision"],m["coverage"],threshold,m))
        if not candidates:
            reports.append({"test_fold":fold,"status":"no_valid_threshold"}); continue
        _,_,threshold,val_metric=max(candidates,key=lambda x:(x[0],x[1]))
        final=_fit_sklearn_model(history,kind)
        if final is None: continue
        for row in test: row["ml_probability"]=_model_probability(final,row)
        all_test.extend(test)
        reports.append({"test_fold":fold,"status":"tested","threshold":threshold,
            "validation":val_metric,"out_of_sample":_binary_metrics(test,threshold),
            "test_samples":len(test)})
    aggregate={}
    for threshold in (0.55,0.60,0.65,0.70,0.75,0.80,0.85,0.90,0.95):
        aggregate[str(threshold)]=_binary_metrics(all_test,threshold)
    eligible=[r for r in reports if r.get("status")=="tested"]
    # Aggregate per-fold selected thresholds by retaining each fold's own threshold.
    selected=[]
    for report in eligible:
        fold_rows=[r for r in all_test if r["fold"]==report["test_fold"]]
        selected.extend((r["ml_probability"],r["actual"],report["threshold"]) for r in fold_rows)
    chosen=[(p,a) for p,a,t in selected if max(p,1-p)>=t]
    correct=sum((p>=0.5 and a=="bullish") or (p<0.5 and a=="bearish") for p,a in chosen)
    by={}
    for direction in ("bullish","bearish"):
        items=[(p,a) for p,a in chosen if (p>=0.5 and direction=="bullish") or (p<0.5 and direction=="bearish")]
        hits=sum((p>=0.5 and a=="bullish") or (p<0.5 and a=="bearish") for p,a in items)
        by[direction]={"signals":len(items),"correct":hits,"precision":round(hits/len(items),4) if items else None}
    signals=len(chosen); samples=sum(r.get("test_samples",0) for r in eligible)
    precision=round(correct/signals,4) if signals else None
    coverage=signals/samples if samples else 0.0
    target=(signals>=100 and coverage>=0.15 and precision is not None and precision>=0.80
        and all(by[d]["signals"]>=30 and by[d]["precision"] is not None and by[d]["precision"]>=0.80 for d in by))
    avg_importance=[]
    if importance_by_fold:
        avg_importance=[sum(row[j] for row in importance_by_fold)/len(importance_by_fold)
                        for j in range(len(FEATURE_KEYS))]
    ranked=sorted(zip(FEATURE_KEYS,avg_importance),key=lambda x:x[1],reverse=True)[:15]
    return {"architecture":kind,"out_of_sample":{"test_samples":samples,"signals":signals,
        "precision":precision,"coverage":round(coverage,4),"by_direction":by,"target_reached":bool(target)},
        "validation_permutation_importance_top15":[{"feature":k,"importance":round(v,6)} for k,v in ranked],
        "fixed_threshold_sweep":aggregate,"folds":reports}


def _rule_probability(row: dict[str, Any], architecture: str, scale: float) -> float:
    x=[float(v) for v in row["features"]]
    if architecture=="variable_ma":
        score=0.55*x[4]+0.30*x[3]/20.0+0.15*x[0]
    elif architecture=="range_breakout":
        score=0.60*x[9]+0.25*x[22]/3.0+0.15*(x[26]-0.5)*2.0
    elif architecture=="volume_volatility_momentum":
        regime=max(0.0,min(2.0,(max(0.0,x[24])+max(0.0,x[19])+max(0.0,x[18]))/3.0))
        score=(0.45*x[22]/3.0+0.25*x[21]+0.15*x[20]+0.15*x[4])*regime
    elif architecture=="momentum_reversal_switch":
        # Strong volume/volatility favors continuation; quiet conditions permit short-term mean reversion.
        activity=max(0.0,min(1.0,(max(0.0,x[24])+max(0.0,x[19]))/2.0))
        continuation=0.55*x[22]/3.0+0.25*x[21]+0.20*x[4]
        reversal=-0.65*x[20]-0.35*x[21]
        score=activity*continuation+(1.0-activity)*reversal
    else:
        raise ValueError(f"unknown rule architecture: {architecture}")
    z=max(-20.0,min(20.0,score/max(scale,1e-4)))
    return 1.0/(1.0+math.exp(-z))


def _nested_rule_walk_forward(rows: list[dict[str, Any]], architecture: str) -> dict[str, Any]:
    folds=sorted({r["fold"] for r in rows})
    reports=[]; selected=[]
    for index in range(3,len(folds)):
        fold=folds[index]
        test=[r.copy() for r in rows if r["fold"]==fold]
        if not test: continue
        test_start=min(r["timestamp"] for r in test)
        history=[r for r in rows if r["fold"] in folds[:index]
                 and r.get("label_end_timestamp",r["timestamp"])<test_start]
        if len(history)<220:
            reports.append({"test_fold":fold,"status":"insufficient_history"}); continue
        split=max(120,int(len(history)*0.8))
        validation_start=history[split]["timestamp"] if split<len(history) else test_start
        validation=[r for r in history[split:]]
        fit=[r for r in history[:split] if r.get("label_end_timestamp",r["timestamp"])<validation_start]
        if len(fit)<100 or len(validation)<20:
            reports.append({"test_fold":fold,"status":"insufficient_validation"}); continue
        scales=(0.20,0.35,0.50,0.75,1.0,1.5)
        candidates=[]
        for scale in scales:
            val=[dict(r,ml_probability=_rule_probability(r,architecture,scale)) for r in validation]
            for threshold in (0.55,0.60,0.65,0.70,0.75,0.80):
                metric=_binary_metrics(val,threshold)
                if (metric["signals"]>=max(12,int(len(validation)*0.15)) and metric["coverage"]>=0.15
                    and all(metric["by_direction"][d]["signals"]>=4 for d in ("bullish","bearish"))):
                    candidates.append((metric["precision"],metric["coverage"],scale,threshold,metric))
        if not candidates:
            reports.append({"test_fold":fold,"status":"no_valid_threshold"}); continue
        _,_,scale,threshold,val_metric=max(candidates,key=lambda x:(x[0],x[1]))
        for row in test:
            p=_rule_probability(row,architecture,scale)
            confidence=max(p,1-p)
            if confidence>=threshold:
                prediction="bullish" if p>=0.5 else "bearish"
                selected.append((fold,p,row["actual"],threshold))
        test_probs=[dict(r,ml_probability=_rule_probability(r,architecture,scale)) for r in test]
        reports.append({"test_fold":fold,"status":"tested","scale":scale,"threshold":threshold,
            "validation":val_metric,"out_of_sample":_binary_metrics(test_probs,threshold),
            "test_samples":len(test)})
    samples=sum(r.get("test_samples",0) for r in reports if r.get("status")=="tested")
    by={}
    for direction in ("bullish","bearish"):
        items=[(p,a) for _,p,a,_ in selected if ("bullish" if p>=0.5 else "bearish")==direction]
        hits=sum((p>=0.5 and a=="bullish") or (p<0.5 and a=="bearish") for p,a in items)
        by[direction]={"signals":len(items),"correct":hits,"precision":round(hits/len(items),4) if items else None}
    signals=len(selected); correct=sum(v["correct"] for v in by.values())
    precision=round(correct/signals,4) if signals else None
    coverage=signals/samples if samples else 0.0
    target=(signals>=100 and coverage>=0.15 and precision is not None and precision>=0.80
        and all(by[d]["signals"]>=30 and by[d]["precision"] is not None and by[d]["precision"]>=0.80 for d in by))
    return {"architecture":architecture,"out_of_sample":{"test_samples":samples,"signals":signals,
        "precision":precision,"coverage":round(coverage,4),"by_direction":by,"target_reached":bool(target)},
        "folds":reports}


def _multiclass_metrics(rows: list[dict[str, Any]], threshold: float = 0.0) -> dict[str, Any]:
    labels=("bullish","bearish","neutral")
    selected=[r for r in rows if max(r["class_probabilities"].values())>=threshold]
    matrix={actual:{pred:0 for pred in labels} for actual in labels}
    for row in selected:
        pred=max(row["class_probabilities"],key=row["class_probabilities"].get)
        if row["actual"] in matrix:
            matrix[row["actual"]][pred]+=1
    total=len(selected)
    correct=sum(matrix[k][k] for k in labels)
    by={}
    for label in labels:
        predicted=sum(matrix[a][label] for a in labels)
        actual=sum(matrix[label].values())
        precision=matrix[label][label]/predicted if predicted else None
        recall=matrix[label][label]/actual if actual else None
        by[label]={"support":actual,"predicted":predicted,
            "precision":round(precision,4) if precision is not None else None,
            "recall":round(recall,4) if recall is not None else None,
            "f1":round(2*precision*recall/(precision+recall),4)
                if precision is not None and recall is not None and precision+recall else None}
    recalls=[by[label]["recall"] for label in labels if by[label]["recall"] is not None]
    f1_values=[by[label]["f1"] for label in labels if by[label]["f1"] is not None]
    return {"samples":len(rows),"signals":total,"coverage":round(total/len(rows),4) if rows else 0.0,
        "accuracy":round(correct/total,4) if total else None,
        "balanced_accuracy":round(sum(recalls)/len(recalls),4) if len(recalls)==len(labels) else None,
        "macro_f1":round(sum(f1_values)/len(f1_values),4) if len(f1_values)==len(labels) else None,
        "by_class":by,"confusion_matrix":matrix}


def _fit_multiclass_tree(train: list[dict[str, Any]], kind: str):
    from sklearn.ensemble import RandomForestClassifier, HistGradientBoostingClassifier
    from sklearn.pipeline import make_pipeline
    from sklearn.preprocessing import StandardScaler
    from sklearn.linear_model import LogisticRegression
    from sklearn.svm import SVC
    from sklearn.neural_network import MLPClassifier
    labeled=[r for r in train if r["actual"] in ("bullish","bearish","neutral")]
    if len(labeled)<180 or len({r["actual"] for r in labeled})<3:
        return None
    x=[[float(v) for v in r["features"]] for r in labeled]
    y=[{"bearish":0,"neutral":1,"bullish":2}[r["actual"]] for r in labeled]
    if kind=="random_forest":
        model=RandomForestClassifier(n_estimators=100,max_depth=6,min_samples_leaf=14,
            max_features="sqrt",class_weight="balanced_subsample",random_state=47,n_jobs=1)
        model.fit(x,y)
    elif kind=="gradient_boosting":
        model=HistGradientBoostingClassifier(max_iter=100,max_leaf_nodes=7,
            learning_rate=0.04,l2_regularization=2.0,min_samples_leaf=20,random_state=47)
        counts={label:y.count(label) for label in set(y)}
        weights=[len(y)/(3.0*counts[label]) for label in y]
        model.fit(x,y,sample_weight=weights)
    elif kind=="multinomial_logistic":
        model=make_pipeline(StandardScaler(),LogisticRegression(C=0.15,max_iter=700,
            class_weight="balanced",solver="lbfgs",random_state=47))
        model.fit(x,y)
    elif kind=="svm_rbf":
        model=make_pipeline(StandardScaler(),SVC(C=1.0,kernel="rbf",gamma="scale",
            class_weight="balanced",probability=False,decision_function_shape="ovr",
            random_state=47))
        model.fit(x,y)
    elif kind=="mlp":
        import numpy as np
        labels=np.asarray(y)
        rng=np.random.default_rng(47)
        class_indices=[np.flatnonzero(labels==label) for label in sorted(set(y))]
        target_count=max(len(indices) for indices in class_indices)
        balanced_indices=np.concatenate([
            rng.choice(indices,size=target_count,replace=True) for indices in class_indices
        ])
        model=make_pipeline(StandardScaler(),MLPClassifier(hidden_layer_sizes=(32,),
            activation="relu",alpha=0.03,learning_rate_init=0.0007,
            max_iter=120,early_stopping=True,n_iter_no_change=12,
            random_state=47))
        model.fit([x[int(i)] for i in balanced_indices],labels[balanced_indices])
    else:
        model.fit(x,y)
    return model


def _multiclass_predict(model, row: dict[str, Any]) -> dict[str, float]:
    features=[[float(v) for v in row["features"]]]
    classes=model.classes_
    if hasattr(model,"predict_proba"):
        probs=model.predict_proba(features)[0]
    else:
        import numpy as np
        scores=np.asarray(model.decision_function(features)).reshape(1,-1)[0]
        scores=scores-scores.max()
        probs=np.exp(scores)/np.exp(scores).sum()
    names={0:"bearish",1:"neutral",2:"bullish"}
    return {names[int(cls)]:float(prob) for cls,prob in zip(classes,probs)}


def _nested_multiclass_walk_forward(rows: list[dict[str, Any]], kind: str) -> dict[str, Any]:
    folds=sorted({r["fold"] for r in rows})
    reports=[]; selected=[]
    for index in range(3,len(folds)):
        fold=folds[index]
        test=[r.copy() for r in rows if r["fold"]==fold]
        if not test: continue
        test_start=min(r["timestamp"] for r in test)
        history=[r for r in rows if r["fold"] in folds[:index]
                 and r.get("label_end_timestamp",r["timestamp"])<test_start]
        if len(history)<300:
            reports.append({"test_fold":fold,"status":"insufficient_history"}); continue
        split=max(180,int(len(history)*0.8))
        validation_start=history[split]["timestamp"] if split<len(history) else test_start
        fit=[r for r in history[:split] if r.get("label_end_timestamp",r["timestamp"])<validation_start]
        validation=history[split:]
        model=_fit_multiclass_tree(fit,kind)
        if model is None or len(validation)<30:
            reports.append({"test_fold":fold,"status":"insufficient_validation"}); continue
        val=[dict(r,class_probabilities=_multiclass_predict(model,r)) for r in validation]
        candidates=[]
        for threshold in (0.0,0.40,0.45,0.50,0.55,0.60,0.65,0.70):
            metric=_multiclass_metrics(val,threshold)
            minimum_class_calls=max(5,int(metric["signals"]*0.05))
            class_coverage=all(metric["by_class"][label]["predicted"]>=minimum_class_calls
                               for label in ("bullish","bearish","neutral"))
            if (metric["signals"]>=max(15,int(len(validation)*0.15))
                and metric["coverage"]>=0.15 and class_coverage):
                candidates.append((metric["accuracy"],metric["coverage"],threshold,metric))
        if not candidates:
            reports.append({"test_fold":fold,"status":"no_valid_threshold"}); continue
        _,_,threshold,val_metric=max(candidates,key=lambda x:(x[0],x[1]))
        final=_fit_multiclass_tree(history,kind)
        if final is None: continue
        tested=[]
        for row in test:
            row["class_probabilities"]=_multiclass_predict(final,row)
            selected.append((fold,row,threshold))
            tested.append(row)
        reports.append({"test_fold":fold,"status":"tested","threshold":threshold,
            "validation":val_metric,"out_of_sample":_multiclass_metrics(tested,threshold),
            "test_samples":len(test)})
    all_test=[r for _,r,_ in selected]
    # Apply each fold's threshold only to that fold's unseen rows.
    chosen=[]
    for _,row,threshold in selected:
        if max(row["class_probabilities"].values())>=threshold:
            chosen.append(row)
    metric=_multiclass_metrics(chosen,0.0)
    # metric computed on already-selected rows; retain original OOS coverage denominator.
    tested_samples=sum(r.get("test_samples",0) for r in reports if r.get("status")=="tested")
    coverage=len(chosen)/tested_samples if tested_samples else 0.0
    per_class=metric["by_class"]
    target=(len(chosen)>=100 and coverage>=0.15 and metric["accuracy"] is not None
        and metric["accuracy"]>=0.80
        and all(per_class[d]["predicted"]>=30 and per_class[d]["precision"] is not None
                and per_class[d]["precision"]>=0.80 for d in ("bullish","bearish","neutral")))
    return {"architecture":kind,"out_of_sample":{"test_samples":tested_samples,
        "signals":len(chosen),"coverage":round(coverage,4),"accuracy":metric["accuracy"],
        "macro_recall":metric["macro_recall"],"by_class":per_class,"confusion_matrix":metric["confusion_matrix"],
        "target_reached":bool(target)},"folds":reports}


def _first_passage_direction(hourly: list[dict[str, Any]], index: int, horizon: int,
                             reference: float, atr: float, threshold: float) -> str:
    """Return the first direction whose closed 1H close crosses an ATR barrier."""
    upper=reference+threshold*atr
    lower=reference-threshold*atr
    for future in hourly[index+1:index+horizon+1]:
        close=float(future["close"])
        if close>=upper: return "bullish"
        if close<=lower: return "bearish"
    return "neutral"


def _directional_efficiency_label(hourly: list[dict[str, Any]], index: int, horizon: int,
                                  reference: float, atr: float, threshold: float,
                                  efficiency_floor: float) -> str:
    """Require both a material net move and directional path efficiency."""
    path=[float(hourly[index]["close"])] + [float(x["close"]) for x in hourly[index+1:index+horizon+1]]
    net=path[-1]-reference
    travel=sum(abs(path[i]-path[i-1]) for i in range(1,len(path)))
    efficiency=abs(net)/travel if travel else 0.0
    if net>=threshold*atr and efficiency>=efficiency_floor: return "bullish"
    if net<=-threshold*atr and efficiency>=efficiency_floor: return "bearish"
    return "neutral"


def evaluate_symbol(symbol: str, hourly: list[dict[str, Any]], candles_30m: list[dict[str, Any]],
                    candles_15m: list[dict[str, Any]], sample_step: int = 1,
                    horizon_bars: int = 6, ablation: set[str] | None = None,
                    baseline_cache: dict[int, dict[str, Any]] | None = None,
                    compute_selective: bool = True,
                    label_atr_threshold: float = 0.50,
                    compute_architectures: bool = True,
                    label_mode: str = "close_return",
                    compute_multiclass: bool = True,
                    label_efficiency_floor: float = 0.30) -> dict[str, Any]:
    rows = []
    cursor15 = cursor30 = 0
    warmup = 220
    for i in range(warmup, len(hourly) - horizon_bars, sample_step):
        current = hourly[i]
        end_ms = int(current["time"]) + INTERVAL_MS["1h"]
        while cursor15 < len(candles_15m) and candles_15m[cursor15]["time"] + INTERVAL_MS["15m"] <= end_ms:
            cursor15 += 1
        while cursor30 < len(candles_30m) and candles_30m[cursor30]["time"] + INTERVAL_MS["30m"] <= end_ms:
            cursor30 += 1
        # Match the 1H classifier's bounded 1000-candle history; avoid quadratic full-history copying.
        h1 = hourly[max(0, i - 999):i + 1]
        cached_lower = (baseline_cache or {}).get(i, {})
        lower = cached_lower.get("lower") or {
            "15m": candles_15m[max(0, cursor15 - 48):cursor15],
            "30m": candles_30m[max(0, cursor30 - 72):cursor30],
        }
        evidence_cache = cached_lower.get("evidence")
        if len(lower["15m"]) < 35 or len(lower["30m"]) < 35:
            continue
        cached = (baseline_cache or {}).get(i)
        if cached is None:
            baseline_raw = _classify_timeframe(h1)
            if baseline_raw.get("status") != "ok":
                continue
            baseline = normalize_seven_state(baseline_raw)
            atr_values = _atr_series(h1, 14)
            atr = atr_values[-1] if atr_values else None
        else:
            baseline_raw = cached["raw"]
            baseline = cached["normalized"]
            atr = cached["atr"]
        candidate = fuse_lower_timeframes(h1, baseline_raw, lower, ablation=ablation,
                                          evidence_cache=evidence_cache)
        if candidate.get("multi_timeframe", {}).get("status") != "ok":
            continue
        if not atr or not math.isfinite(float(atr)) or float(atr) <= 0:
            continue
        future_close = float(hourly[i + horizon_bars]["close"])
        forward_atr = (future_close - float(current["close"])) / float(atr)
        if label_mode == "first_passage":
            actual = _first_passage_direction(hourly, i, horizon_bars,
                float(current["close"]), float(atr), label_atr_threshold)
        elif label_mode == "directional_efficiency":
            actual = _directional_efficiency_label(hourly, i, horizon_bars,
                float(current["close"]), float(atr), label_atr_threshold, label_efficiency_floor)
        elif label_mode == "close_return":
            actual = ("bullish" if forward_atr >= label_atr_threshold else
                      "bearish" if forward_atr <= -label_atr_threshold else "neutral")
        else:
            raise ValueError(f"unknown label mode: {label_mode}")
        rows.append({
            "timestamp": int(current["time"]),
            "label_end_timestamp": int(hourly[i + horizon_bars]["time"]) + INTERVAL_MS["1h"],
            "fold": datetime.fromtimestamp(current["time"] / 1000, tz=timezone.utc).strftime("%Y-%m"),
            "actual": actual, "forward_atr": round(forward_atr, 4),
            "baseline": baseline["direction"], "baseline_stage": baseline["stage"],
            "candidate": candidate["direction"], "candidate_stage": candidate["stage"],
            "candidate_confidence": float(candidate.get("confidence") or 0.0),
            "candidate_score": float(candidate.get("trend_score") or 0.0),
            "hourly_score": float(candidate.get("hourly_trend_score", candidate.get("trend_score") or 0.0)),
            "lower_score": float(candidate.get("lower_timeframe_score") or 0.0),
            "candidate_lower_aligned": candidate.get("lower_timeframe_direction") == candidate.get("direction"),
            "candidate_adx": float(candidate.get("adx14") or 0.0),
            "candidate_efficiency": float(candidate.get("efficiency_ratio_14") or 0.0),
            "features": [
                float(candidate.get("hourly_trend_score", candidate.get("trend_score") or 0.0)),
                float(candidate.get("confidence") or 0.0),
                float(baseline_raw.get("adx14") or 0.0),
                float(baseline_raw.get("plus_di14") or 0.0)-float(baseline_raw.get("minus_di14") or 0.0),
                float(baseline_raw.get("ema20_slope_atr_6bars") or 0.0),
                float(baseline_raw.get("rsi14") or 50.0)-50.0,
                float(baseline_raw.get("macd_histogram") or 0.0)/float(atr),
                1.0 if baseline_raw.get("supertrend_direction")=="bullish" else -1.0 if baseline_raw.get("supertrend_direction")=="bearish" else 0.0,
                1.0 if baseline_raw.get("structure_direction")=="bullish" else -1.0 if baseline_raw.get("structure_direction")=="bearish" else 0.0,
                1.0 if baseline_raw.get("structure_breakout")=="bullish" else -1.0 if baseline_raw.get("structure_breakout")=="bearish" else 0.0,
                float(baseline_raw.get("extension_from_ema20_atr") or 0.0),
                float(baseline_raw.get("efficiency_ratio_14") or 0.0),
                float(baseline_raw.get("obv_slope_20") or 0.0),
                float(candidate.get("lower_timeframe_score") or 0.0),
                float(candidate.get("multi_timeframe",{}).get("timeframes",{}).get("15m",{}).get("score") or 0.0),
                float(candidate.get("multi_timeframe",{}).get("timeframes",{}).get("30m",{}).get("score") or 0.0),
                float(candidate.get("multi_timeframe",{}).get("timeframes",{}).get("15m",{}).get("volume_pressure") or 0.0),
                float(candidate.get("multi_timeframe",{}).get("timeframes",{}).get("30m",{}).get("volume_pressure") or 0.0),
                float(candidate.get("multi_timeframe",{}).get("timeframes",{}).get("15m",{}).get("relative_volume") or 0.0),
                float(candidate.get("multi_timeframe",{}).get("timeframes",{}).get("30m",{}).get("relative_volume") or 0.0),
                (float(current["close"])-float(h1[-2]["close"]))/float(atr),
                (float(current["close"])-float(h1[-4]["close"]))/float(atr),
                (float(current["close"])-float(h1[-7]["close"]))/float(atr),
                (float(current["close"])-float(h1[-13]["close"]))/float(atr),
                (float(current["high"])-float(current["low"]))/float(atr),
                (float(current["close"])-float(current["open"]))/float(atr),
                ((float(current["close"])-float(current["low"])) / max(float(current["high"])-float(current["low"]),1e-9)),
                (float(current.get("volume") or 0.0) / max(sum(float(c.get("volume") or 0.0) for c in h1[-21:-1])/max(len(h1[-21:-1]),1),1e-9)),
                ((float(current.get("volume") or 0.0) - (sum(float(c.get("volume") or 0.0) for c in h1[-21:-1])/max(len(h1[-21:-1]),1))) / max(math.sqrt(sum((float(c.get("volume") or 0.0)-(sum(float(z.get("volume") or 0.0) for z in h1[-21:-1])/max(len(h1[-21:-1]),1)))**2 for c in h1[-21:-1])/max(len(h1[-21:-1]),1)),1e-9)),
                (sum(1 for value in [sum(max(float(h1[j]["high"])-float(h1[j]["low"]),abs(float(h1[j]["high"])-float(h1[j-1]["close"])),abs(float(h1[j]["low"])-float(h1[j-1]["close"]))) for j in range(max(1,end-14),end))/max(min(14,end-1),1) for end in range(max(15,len(h1)-100),len(h1)+1)] if value<=float(atr))/max(len([1 for end in range(max(15,len(h1)-100),len(h1)+1)]),1)),
                (math.sqrt(sum((math.log(float(h1[j]["close"])/float(h1[j-1]["close"])))**2 for j in range(max(1,len(h1)-12),len(h1)))/max(min(12,len(h1)-1),1)) / max(math.sqrt(sum((math.log(float(h1[j]["close"])/float(h1[j-1]["close"])))**2 for j in range(max(1,len(h1)-48),len(h1)))/max(min(48,len(h1)-1),1)),1e-9)),
                (float(current["close"])-float(h1[-25]["close"]))/float(atr) if len(h1)>=25 else 0.0,
                (float(current["close"])-float(h1[-49]["close"]))/float(atr) if len(h1)>=49 else 0.0,
                (float(current["close"])-_ema_last([float(c["close"]) for c in h1],50))/float(atr),
                (float(current["close"])-_ema_last([float(c["close"]) for c in h1],200))/float(atr),
                (_ema_last([float(c["close"]) for c in h1],50)-_ema_last([float(c["close"]) for c in h1[:-12]],50))/float(atr) if len(h1)>62 else 0.0,
            ],
        })
    if not rows:
        raise RuntimeError(f"{symbol}: no evaluable samples; check history depth and candle availability")

    leads, false_starts = [], 0
    for index, row in enumerate(rows):
        previous = rows[index - 1] if index else None
        if row["candidate"] not in ("bullish", "bearish") or (previous and previous["candidate"] == row["candidate"]):
            continue
        match = next((j for j in range(index + 1, min(len(rows), index + 13))
                      if rows[j]["baseline"] == row["candidate"]), None)
        if match is not None:
            elapsed = (rows[match]["timestamp"] - row["timestamp"]) / INTERVAL_MS["1h"]
            if elapsed > 0:
                leads.append(round(elapsed, 2))
        if row["forward_atr"] * (1 if row["candidate"] == "bullish" else -1) < 0:
            false_starts += 1

    folds = []
    for fold in sorted({row["fold"] for row in rows}):
        fold_rows = [row for row in rows if row["fold"] == fold]
        folds.append({"fold": fold, "baseline": _confusion_metrics(fold_rows, "baseline"),
                      "candidate": _confusion_metrics(fold_rows, "candidate")})
    return {
        "symbol": symbol, "ablation": sorted(ablation or set()), "samples": len(rows),
        "period": {"from": datetime.fromtimestamp(rows[0]["timestamp"] / 1000, tz=timezone.utc).isoformat(),
                   "to": datetime.fromtimestamp(rows[-1]["timestamp"] / 1000, tz=timezone.utc).isoformat()},
        "baseline": _confusion_metrics(rows, "baseline"),
        "candidate": _confusion_metrics(rows, "candidate"),
        "stage_metrics": _stage_metrics(rows, "candidate"),
        "candidate_early_lead_time": {"matched_events": len(leads),
            "mean_hours_before_baseline": round(mean(leads), 2) if leads else None, "lead_hours": leads},
        "candidate_early_false_start_count": false_starts, "walk_forward_folds": folds,
        "selective_walk_forward": _nested_selective_walk_forward(rows) if compute_selective else None,
        "machine_learning_walk_forward": _nested_logistic_walk_forward(rows) if compute_selective else None,
        "tree_architectures": {kind: _nested_tree_walk_forward(rows, kind) for kind in ("random_forest", "gradient_boosting")} if compute_selective and compute_architectures else None,
        "rule_architectures": {kind: _nested_rule_walk_forward(rows, kind) for kind in ("variable_ma", "range_breakout", "volume_volatility_momentum", "momentum_reversal_switch")} if compute_selective and compute_architectures else None,
        "three_direction_architectures": {kind: _nested_multiclass_walk_forward(rows, kind) for kind in ("random_forest", "gradient_boosting", "multinomial_logistic", "svm_rbf", "mlp")} if compute_multiclass else None,
    }


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--symbols", default="PF_XBTUSD")
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--sample-step", type=int, default=1)
    parser.add_argument("--horizon-bars", type=int, default=1)
    parser.add_argument("--label-atr-threshold", type=float, default=0.50)
    parser.add_argument("--output", default="artifacts/trend_walk_forward.json")
    args = parser.parse_args()
    if args.days < 20:
        raise SystemExit("--days must be at least 20 for warmup and test windows")
    if not 0.25 <= args.label_atr_threshold <= 3.0:
        raise SystemExit("--label-atr-threshold must be between 0.25 and 3.0")
    client = KrakenPublicClient(timeout=25, workers=4)
    symbols, universe_selection = _resolve_universe(client, args.symbols)
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    results, ablation_results, failures = [], [], []
    variants = {
        "full": set(),
        "15m_only": {"30m"},
        "30m_only": {"15m"},
        "without_volume_pressure": {"volume"},
        "without_structure": {"structure"},
        "without_bos": {"bos"},
        "without_structure_and_bos": {"structure", "bos"},
        "without_smc_displacement": {"smc"},
        "without_fvg": {"fvg"},
        "without_smc_displacement_and_fvg": {"smc", "fvg"},
        "without_momentum": {"momentum"},
        "without_price_impulse": {"price_impulse"},
        "without_trend_alignment": {"trend_alignment"},
        "momentum_only": {"price_impulse", "trend_alignment", "volume", "structure", "bos", "smc", "fvg"},
        "price_impulse_only": {"trend_alignment", "momentum", "volume", "structure", "bos", "smc", "fvg"},
        "structure_only": {"price_impulse", "trend_alignment", "momentum", "volume", "smc", "fvg"},
    }
    for symbol in symbols:
        try:
            hours = args.days * 24 + 24
            hourly = closed_rows(client.get_candles(symbol, "1h", hours), INTERVAL_MS["1h"], now_ms)
            m30 = closed_rows(client.get_candles(symbol, "30m", hours), INTERVAL_MS["30m"], now_ms)
            m15 = closed_rows(client.get_candles(symbol, "15m", hours), INTERVAL_MS["15m"], now_ms)
            # Cache the expensive 1H classifier and ATR once; all ablations share
            # identical historical timestamps and labels.
            baseline_cache = {}
            atr_series = _atr_series(hourly, 14)
            cursor15 = cursor30 = 0
            for i in range(220, len(hourly) - min(3, args.horizon_bars), args.sample_step):
                end_ms = int(hourly[i]["time"]) + INTERVAL_MS["1h"]
                while cursor15 < len(m15) and m15[cursor15]["time"] + INTERVAL_MS["15m"] <= end_ms:
                    cursor15 += 1
                while cursor30 < len(m30) and m30[cursor30]["time"] + INTERVAL_MS["30m"] <= end_ms:
                    cursor30 += 1
                lower = {"15m": m15[max(0, cursor15 - 48):cursor15],
                         "30m": m30[max(0, cursor30 - 72):cursor30]}
                raw = _classify_timeframe(hourly[max(0, i - 999):i + 1])
                if raw.get("status") == "ok" and len(lower["15m"]) >= 35 and len(lower["30m"]) >= 35:
                    atr_value = atr_series[i] if i < len(atr_series) else None
                    baseline_cache[i] = {
                        "raw": raw, "normalized": normalize_seven_state(raw), "atr": atr_value,
                        "lower": lower,
                        "evidence": {tf: _tf_evidence(candles).get("_raw_features")
                                     for tf, candles in lower.items()},
                    }
            results.append(evaluate_symbol(symbol, hourly, m30, m15, args.sample_step,
                                           args.horizon_bars, baseline_cache=baseline_cache,
                                           label_atr_threshold=args.label_atr_threshold))
            horizon_checks = []
            horizon_architecture_results = []
            horizon_path_architecture_results = []
            for horizon in (1, 3, 6, 12, 24):
                if horizon == args.horizon_bars:
                    continue
                # Compare the same three-class architectures independently at 6h, 12h and 24h.
                run_architectures = horizon in (6, 12, 24)
                horizon_result = evaluate_symbol(symbol, hourly, m30, m15, args.sample_step,
                                                  horizon, baseline_cache=baseline_cache,
                                                  compute_selective=False,
                                                  label_atr_threshold=args.label_atr_threshold,
                                                  compute_architectures=False,
                                                  compute_multiclass=run_architectures)
                horizon_checks.append({
                    "horizon_hours": horizon,
                    "samples": horizon_result["samples"],
                    "baseline_accuracy": horizon_result["baseline"]["accuracy"],
                    "accuracy": horizon_result["candidate"]["accuracy"],
                    "directional_precision": horizon_result["candidate"]["directional_precision"],
                    "directional_coverage": horizon_result["candidate"]["directional_coverage"],
                })
                if run_architectures:
                    horizon_architecture_results.append({
                        "horizon_hours": horizon,
                        "label_definition": f"future {horizon}h close return normalized by current 1H ATR; +/- {args.label_atr_threshold:.2f} ATR barriers",
                        "samples": horizon_result["samples"],
                        "three_direction_architectures": horizon_result["three_direction_architectures"],
                    })
                    path_result = evaluate_symbol(symbol, hourly, m30, m15, args.sample_step,
                        horizon, baseline_cache=baseline_cache, compute_selective=False,
                        label_atr_threshold=args.label_atr_threshold,
                        compute_architectures=False, compute_multiclass=True,
                        label_mode="directional_efficiency", label_efficiency_floor=0.30)
                    horizon_path_architecture_results.append({
                        "horizon_hours": horizon,
                        "label_definition": f"bullish/bearish require +/- {args.label_atr_threshold:.2f} ATR net move and path efficiency >= 0.30; otherwise neutral",
                        "samples": path_result["samples"],
                        "three_direction_architectures": path_result["three_direction_architectures"],
                    })
            results[-1]["horizon_robustness"] = horizon_checks
            results[-1]["horizon_architecture_comparison"] = horizon_architecture_results
            results[-1]["horizon_path_architecture_comparison"] = horizon_path_architecture_results
            first_passage = evaluate_symbol(symbol, hourly, m30, m15, args.sample_step,
                args.horizon_bars, baseline_cache=baseline_cache, compute_architectures=False,
                label_atr_threshold=args.label_atr_threshold, label_mode="first_passage",
                compute_selective=False, compute_multiclass=False)
            results[-1]["first_passage_comparison"] = {
                "label_definition": "first future closed 1H candle crossing +/- ATR barrier within horizon; neutral if neither side is crossed",
                "samples": first_passage["samples"],
                "baseline": first_passage["baseline"],
                "candidate": first_passage["candidate"],
                "selective_walk_forward": first_passage["selective_walk_forward"],
                "machine_learning_walk_forward": first_passage["machine_learning_walk_forward"],
                "three_direction_architectures": first_passage["three_direction_architectures"],
            }
            directional_efficiency = evaluate_symbol(symbol, hourly, m30, m15, args.sample_step,
                args.horizon_bars, baseline_cache=baseline_cache, compute_selective=False,
                compute_architectures=False, compute_multiclass=False,
                label_atr_threshold=args.label_atr_threshold, label_mode="directional_efficiency",
                label_efficiency_floor=0.30)
            results[-1]["directional_efficiency_label_comparison"] = {
                "label_definition": f"bullish/bearish only when {args.horizon_bars}h net move crosses ATR barrier and path efficiency >= 0.30; all other paths neutral",
                "three_direction_architectures": directional_efficiency["three_direction_architectures"],
            }
            threshold_sweep = []
            for threshold in (0.25, 0.50, 1.00, 1.25, 1.50):
                if abs(threshold - args.label_atr_threshold) < 1e-9:
                    continue
                threshold_result = evaluate_symbol(symbol, hourly, m30, m15, args.sample_step,
                    args.horizon_bars, baseline_cache=baseline_cache, compute_selective=False,
                    compute_architectures=False, compute_multiclass=False,
                    label_atr_threshold=threshold, label_mode="close_return")
                threshold_sweep.append({
                    "atr_threshold": threshold,
                    "candidate_accuracy": threshold_result["candidate"]["accuracy"],
                    "candidate_classes": threshold_result["candidate"]["classes"],
                    "three_direction_architectures": threshold_result["three_direction_architectures"],
                })
            results[-1]["label_threshold_sweep"] = threshold_sweep
            for variant, disabled in variants.items():
                if variant == "full":
                    continue
                evaluated = evaluate_symbol(symbol, hourly, m30, m15, args.sample_step, args.horizon_bars,
                                            disabled, baseline_cache=baseline_cache,
                                            compute_selective=False, compute_architectures=False,
                                            compute_multiclass=False,
                                            label_atr_threshold=args.label_atr_threshold)
                evaluated["variant"] = variant
                ablation_results.append(evaluated)
            print(f"completed {symbol}: {len(variants)-1} ablations, {results[-1]['samples']} samples",
                  flush=True)
        except Exception as exc:
            failures.append({"symbol": symbol, "error": f"{type(exc).__name__}: {exc}"})
    if not results:
        raise SystemExit(f"No symbols could be evaluated: {failures}")
    report = {
        "generated_at_utc": datetime.now(timezone.utc).isoformat(),
        "method": "BTC-only expanding-history walk-forward; closed candles only; regime classifier uses a trailing 1000-bar 1H context window; forward return normalized by 1H ATR; nested selective gates evaluated out of sample",
        "label_definition": {"horizon_hours": args.horizon_bars,
            "atr_threshold": args.label_atr_threshold,
            "bullish": f"{args.horizon_bars}h forward close return >= +{args.label_atr_threshold:.2f} ATR",
            "bearish": f"{args.horizon_bars}h forward close return <= -{args.label_atr_threshold:.2f} ATR",
            "neutral": f"absolute {args.horizon_bars}h forward close return < {args.label_atr_threshold:.2f} ATR"},
        "research_scope": {"asset": "Bitcoin", "symbol": "PF_XBTUSD", "primary_timeframe": "1h",
            "auxiliary_evidence_timeframes": ["30m", "15m"], "excluded_timeframes": ["5m"],
            "other_assets_tested": False},
        "symbols_requested": symbols, "symbols_evaluated": len(results),
        "universe_selection": universe_selection,
        "failures": failures, "results": results, "ablation_results": ablation_results,
        "ablation_variants": list(variants),
        "inactive_features": {"ob": "Order-block proxy is currently calculated but does not affect the fused score or trigger; no-OB ablation is therefore intentionally not presented as a meaningful model comparison."},
        "variant_design": "Full model plus isolated timeframe, indicator-family, structure, SMC and single-group variants. Each variant is evaluated on the same closed-candle timestamps and forward labels. Confidence/score thresholds are selected only on prior folds and tested on the next unseen fold.",
        "machine_learning_design": "Regularized logistic regression on 27 BTC-only hourly and auxiliary 15m/30m features. Each weekly test fold is unseen; feature scaling and model fitting use prior rows only; confidence threshold is selected on a purged later validation slice before the test fold. Neutral labels are excluded from binary directional training.",
        "tree_architecture_design": "BTC-only Random Forest and Histogram Gradient Boosting, fit independently inside each expanding weekly fold. Model and threshold selection use purged earlier training/validation data only; the next fold remains unseen.",        "limitations": [
            "Research evaluation only; fees, funding, spread and slippage are not modeled.",
            "The 6h return label is a proxy, not a universal trend ground truth.",
            "Stage follow-through and exhaustion rates are heuristic outcome proxies.",
            "Candle-volume pressure is an OHLCV proxy, not aggressor-side trade flow or true VPIN.",
            "The primary 80% target is three-class out-of-sample accuracy across bullish, bearish and neutral predictions, with at least 100 unseen predictions, at least 15% coverage, and at least 80% precision for each predicted class. Binary directional precision is reported separately and is not a substitute.",
            "Confidence is an engine score, not a calibrated probability. The selective gates require further calibration and independent validation.",
            "No fees, funding, spread or slippage are modeled.",
        ],
    }
    output = Path(args.output)
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(output), "symbols_evaluated": len(results), "failures": failures,
        "summary": [{"symbol": x["symbol"], "samples": x["samples"],
            "baseline_accuracy": x["baseline"]["accuracy"], "candidate_accuracy": x["candidate"]["accuracy"],
            "baseline_directional_precision": x["baseline"]["directional_precision"],
            "candidate_directional_precision": x["candidate"]["directional_precision"],
            "candidate_directional_coverage": x["candidate"]["directional_coverage"],
            "candidate_early_lead_hours": x["candidate_early_lead_time"]["mean_hours_before_baseline"],
            "candidate_early_false_start_count": x["candidate_early_false_start_count"],
            "stage_metrics": x["stage_metrics"],
            "horizon_robustness": x.get("horizon_robustness", []),
            "weekly_folds": [{"fold": fold["fold"],
                "baseline_accuracy": fold["baseline"]["accuracy"],
                "candidate_accuracy": fold["candidate"]["accuracy"],
                "baseline_directional_precision": fold["baseline"]["directional_precision"],
                "candidate_directional_precision": fold["candidate"]["directional_precision"]}
                for fold in x["walk_forward_folds"]]}
            for x in results],
        "ablation_summary": [{"symbol": x["symbol"], "variant": x["variant"], "samples": x["samples"],
            "accuracy": x["candidate"]["accuracy"],
            "directional_precision": x["candidate"]["directional_precision"],
            "directional_coverage": x["candidate"]["directional_coverage"],
            "early_signals": x["stage_metrics"]["early"]["signals"],
            "early_followthrough": x["stage_metrics"]["early"]["forward_followthrough_rate"],
            "late_signals": x["stage_metrics"]["late"]["signals"],
            "late_opposite_move_rate": x["stage_metrics"]["late"]["opposite_move_rate_6h"],
            "weekly_folds": [{"fold": fold["fold"],
                "accuracy": fold["candidate"]["accuracy"],
                "directional_precision": fold["candidate"]["directional_precision"],
                "directional_coverage": fold["candidate"]["directional_coverage"]}
                for fold in x["walk_forward_folds"]]}
            for x in ablation_results]}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()