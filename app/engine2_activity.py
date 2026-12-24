"""Engine 2: research-derived short-chunk participation anomalies.

30-second bars are compared with the instrument's own rolling history. One-minute
features provide a faster decision layer; seven-hour context reduces sensitivity
to isolated bursts. These are features, not standalone pump predictions.
"""
from statistics import median
from math import log2, tanh
from app.models import EngineResult


class ActivityAnomalyEngine:
    def __init__(self, resolution="1m", baseline_bars=60, min_samples=20,
                 micro_baseline_bars=120, micro_min_samples=40,
                 long_micro_baseline_bars=840):
        self.resolution = resolution
        self.baseline_bars = max(5, int(baseline_bars))
        self.min_samples = max(5, int(min_samples))
        self.micro_baseline_bars = max(10, int(micro_baseline_bars))
        self.micro_min_samples = max(10, int(micro_min_samples))
        self.long_micro_baseline_bars = max(self.micro_baseline_bars, int(long_micro_baseline_bars))

    @staticmethod
    def _interval_ms(resolution):
        return {"30s": 30000, "1m": 60000, "5m": 300000, "15m": 900000}.get(resolution)

    @staticmethod
    def _robust_z(value, history):
        if not history:
            return None
        center = median(history)
        mad = median([abs(x - center) for x in history])
        scale = 1.4826 * mad
        if scale <= 1e-12:
            return 0.0 if abs(value - center) <= 1e-12 else None
        return (value - center) / scale

    def _measure(self, snapshot, resolution, baseline_bars, min_samples):
        interval = self._interval_ms(resolution)
        bars = sorted([
            c for c in snapshot.candles
            if c.get("resolution") == resolution
            and isinstance(c.get("time"), (int, float))
            and c["time"] + interval <= snapshot.timestamp_ms
        ], key=lambda c: c["time"])
        if len(bars) < min_samples + 1:
            return None
        current = bars[-1]
        hist = bars[-(baseline_bars + 1):-1]
        vols = [float(x.get("volume", 0)) for x in hist if float(x.get("volume", 0)) >= 0]
        counts = [float(x.get("trades", 0)) for x in hist if float(x.get("trades", 0)) >= 0]
        base = median(vols) if vols else 0.0
        count_base = median(counts) if counts else 0.0
        volume = float(current.get("volume", 0))
        trades = float(current.get("trades", 0))
        rv = volume / base if base > 0 else None
        rt = trades / count_base if count_base > 0 else None
        recent = bars[-min(3, len(bars)):]
        recent_mean = sum(float(x.get("volume", 0)) for x in recent) / len(recent)
        recent_trade_mean = sum(float(x.get("trades", 0)) for x in recent) / len(recent)
        accel = recent_mean / base if base > 0 else None
        count_accel = recent_trade_mean / count_base if count_base > 0 else None
        return {
            "relative_volume": rv, "relative_trade_count": rt,
            "acceleration_ratio": accel, "trade_count_acceleration_ratio": count_accel,
            "volume_robust_z": self._robust_z(volume, vols),
            "trade_count_robust_z": self._robust_z(trades, counts),
            # Log compression avoids the old 5x-to-100 saturation, preserving
            # ranking information for exceptional early participation bursts.
            "activity_score": None if rv is None else 100.0 * tanh(log2(max(1.0, rv)) / 3.0),
            "current_volume": volume, "current_trades": trades,
            "baseline_median_volume": base, "baseline_median_trades": count_base,
            "baseline_samples": len(hist), "bar_time": current["time"],
            "rising_volume_steps_last3": sum(
                1 for a, b in zip(recent, recent[1:])
                if float(b.get("volume", 0)) > float(a.get("volume", 0))
            ),
        }

    @staticmethod
    def _trade_microstructure(snapshot):
        """Short-window trade-rate/rush-size descriptors from the live trade buffer."""
        trades = sorted(
            [t for t in (snapshot.trades or []) if isinstance(t.get("timestamp_ms"), (int, float))],
            key=lambda t: t["timestamp_ms"]
        )
        if len(trades) < 20:
            return {"trade_rate_1m": None, "rush_trade_count_1m": None,
                    "rush_trade_share_1m": None, "rush_trade_notional_share_1m": None,
                    "median_trade_notional": None, "median_recent_trade_notional": None,
                    "intertrade_seconds_median": None}
        notionals = []
        for trade in trades:
            try:
                qty, price = float(trade["qty"]), float(trade["price"])
                if qty > 0 and price > 0:
                    notionals.append((int(trade["timestamp_ms"]), qty * price))
            except (KeyError, TypeError, ValueError):
                continue
        if len(notionals) < 20:
            return {"trade_rate_1m": None, "rush_trade_count_1m": None,
                    "rush_trade_share_1m": None, "rush_trade_notional_share_1m": None,
                    "median_trade_notional": None, "median_recent_trade_notional": None,
                    "intertrade_seconds_median": None}
        cutoff = snapshot.timestamp_ms - 60000
        recent = [x for x in notionals if cutoff <= x[0] <= snapshot.timestamp_ms]
        # Compare current-minute large prints with the prior buffer only;
        # including current trades in their own percentile masks the anomaly.
        prior_sizes = [x[1] for x in notionals if x[0] < cutoff]
        threshold = None
        if len(prior_sizes) >= 20:
            threshold = sorted(prior_sizes)[min(len(prior_sizes) - 1,
                int(0.95 * (len(prior_sizes) - 1)))]
        rush = [x for x in recent if threshold is not None and x[1] > threshold]
        recent_notional = sum(x[1] for x in recent)
        rush_notional = sum(x[1] for x in rush)
        timestamps = [x[0] for x in notionals]
        gaps = [(b - a) / 1000.0 for a, b in zip(timestamps, timestamps[1:]) if b >= a]
        return {
            "trade_rate_1m": len(recent),
            "rush_trade_count_1m": len(rush),
            "rush_trade_share_1m": (len(rush) / len(recent)
                if threshold is not None and recent else None),
            "rush_trade_notional_share_1m": (rush_notional / recent_notional
                if threshold is not None and recent_notional > 0 else None),
            "rush_baseline_samples": len(prior_sizes),
            "rush_baseline_source": "prior_trades_only" if threshold is not None else "insufficient_prior_trades",
            "median_trade_notional": median(prior_sizes) if prior_sizes else median([x[1] for x in notionals]),
            "median_recent_trade_notional": median([x[1] for x in recent]) if recent else None,
            "intertrade_seconds_median": median(gaps) if gaps else None,
            "rush_notional_threshold_p95": threshold,
            "trade_buffer_samples": len(notionals),
        }

    def evaluate(self, snapshot):
        main = self._measure(snapshot, self.resolution, self.baseline_bars, self.min_samples)
        micro = self._measure(snapshot, "30s", self.micro_baseline_bars, self.micro_min_samples)
        long_micro = self._measure(snapshot, "30s", self.long_micro_baseline_bars, self.micro_min_samples)
        trade_features = self._trade_microstructure(snapshot)
        if main is None:
            values = {
                "activity_score": None, "relative_volume": None, "relative_trade_count": None,
                "acceleration_ratio": None, "baseline_samples": 0, "resolution": self.resolution
            }
            reasons = ["Insufficient completed instrument-specific 1m history."]
            status = "warming_up"
        else:
            values = {**main, "current_bar_volume": main["current_volume"],
                      "current_bar_trades": main["current_trades"], "resolution": self.resolution}
            reasons = []
            status = "ready" if main["relative_volume"] is not None else "zero_volume_baseline"
            if main["relative_volume"] is not None and main["relative_volume"] >= 2:
                reasons.append("latest_completed_bar_volume_at_least_2x_own_baseline")
            if main["relative_trade_count"] is not None and main["relative_trade_count"] >= 2:
                reasons.append("latest_completed_bar_trade_count_at_least_2x_own_baseline")
            if main["acceleration_ratio"] is not None and main["acceleration_ratio"] >= 1.5:
                reasons.append("three_bar_volume_acceleration")
        for suffix, measured in (("30s", micro), ("30s_7h", long_micro)):
            if measured is None:
                for key in ("relative_volume", "relative_trade_count", "acceleration_ratio",
                            "trade_count_acceleration_ratio", "volume_robust_z", "trade_count_robust_z"):
                    values[f"{key}_{suffix}"] = None
                continue
            for key, value in measured.items():
                values[f"{key}_{suffix}"] = value
            if suffix == "30s" and measured["relative_volume"] is not None and measured["relative_volume"] >= 2:
                reasons.append("30s_volume_anomaly")
            if suffix == "30s" and measured["relative_trade_count"] is not None and measured["relative_trade_count"] >= 2:
                reasons.append("30s_trade_count_anomaly")
        values.update(trade_features)
        if trade_features["trade_rate_1m"] is not None and trade_features["rush_trade_count_1m"]:
            reasons.append("large_trade_activity_in_latest_minute")
        if not reasons:
            reasons = ["no_material_participation_anomaly"]
        values["baseline_design"] = "per_contract_median_and_MAD; 1m plus 30s/1h and 30s/7h context"
        return EngineResult("activity", snapshot.symbol, snapshot.timestamp_ms, status, values, reasons)
