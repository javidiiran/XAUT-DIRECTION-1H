"""Engine 2: detect abnormal participation from completed Kraken Futures candles.

The comparison is instrument-specific and uses only prior completed bars.
This engine emits a descriptive anomaly score, never a probability or direction.
"""
from __future__ import annotations

from statistics import median

from app.models import EngineResult


class ActivityAnomalyEngine:
    def __init__(self, resolution="5m", baseline_bars=48, min_samples=20):
        self.resolution = resolution
        self.baseline_bars = max(5, int(baseline_bars))
        self.min_samples = max(5, int(min_samples))

    def _completed_bars(self, snapshot):
        interval_ms = self._interval_ms(self.resolution)
        bars = [
            candle for candle in snapshot.candles
            if candle.get("resolution") == self.resolution
            and isinstance(candle.get("time"), (int, float))
            and candle["time"] + interval_ms <= snapshot.timestamp_ms
        ]
        return sorted(bars, key=lambda candle: candle["time"])

    @staticmethod
    def _interval_ms(resolution):
        units = {"1m": 60_000, "5m": 300_000, "15m": 900_000}
        if resolution not in units:
            raise ValueError(f"Unsupported activity resolution: {resolution}")
        return units[resolution]

    def evaluate(self, snapshot):
        bars = self._completed_bars(snapshot)
        if len(bars) < self.min_samples + 1:
            return EngineResult(
                "activity", snapshot.symbol, snapshot.timestamp_ms, "warming_up",
                {"activity_score": None, "relative_volume": None,
                 "acceleration_ratio": None, "baseline_samples": max(0, len(bars) - 1),
                 "resolution": self.resolution},
                ["Not enough completed historical candles; no 24h ticker-volume proxy is used."],
            )

        current = bars[-1]
        history = bars[-(self.baseline_bars + 1):-1]
        volumes = [float(item["volume"]) for item in history if float(item["volume"]) >= 0]
        if len(volumes) < self.min_samples:
            return EngineResult(
                "activity", snapshot.symbol, snapshot.timestamp_ms, "warming_up",
                {"activity_score": None, "relative_volume": None,
                 "acceleration_ratio": None, "baseline_samples": len(volumes),
                 "resolution": self.resolution},
                ["Insufficient valid historical volume observations."],
            )

        baseline = median(volumes)
        current_volume = float(current["volume"])
        relative_volume = current_volume / baseline if baseline > 0 else None
        recent = bars[-min(3, len(bars)):]
        recent_mean = sum(float(item["volume"]) for item in recent) / len(recent)
        acceleration = recent_mean / baseline if baseline > 0 else None

        # A transparent anomaly score, not a forecast probability.
        ratio_for_score = relative_volume
        score = (min(100.0, max(0.0, 25.0 * (ratio_for_score - 1.0)))
                 if ratio_for_score is not None else None)
        status = "ready" if relative_volume is not None else "zero_baseline"
        reasons = []
        if relative_volume is not None and relative_volume >= 2.0:
            reasons.append("latest_completed_bar_volume_at_least_2x_own_baseline")
        if acceleration is not None and acceleration >= 1.5:
            reasons.append("three_bar_activity_acceleration")
        if not reasons:
            reasons.append("no_material_activity_anomaly")
        return EngineResult(
            "activity", snapshot.symbol, snapshot.timestamp_ms, status,
            {"activity_score": score, "relative_volume": relative_volume,
             "acceleration_ratio": acceleration, "current_bar_volume": current_volume,
             "baseline_median_volume": baseline, "baseline_samples": len(volumes),
             "bar_time": current["time"], "resolution": self.resolution},
            reasons,
        )
