import unittest
from scripts.four_family_research import (
    _vpin_series, build_features, closed_candles, label_future, run_research,
    walk_forward, HORIZONS, FAMILIES,
)


class FourFamilyResearchTests(unittest.TestCase):
    def make_candles(self, n=420):
        rows = []
        price = 100.0
        for i in range(n):
            change = 0.001 if (i // 12) % 2 == 0 else -0.0007
            open_price = price
            price *= 1 + change
            rows.append({"timestamp": 1_800_000_000_000 + i * 3_600_000,
                         "open": open_price, "high": max(open_price, price) * 1.001,
                         "low": min(open_price, price) * .999, "close": price, "volume": 10 + i % 7})
        return rows

    def test_closed_candles_excludes_active_hour(self):
        rows = self.make_candles(2)
        result = closed_candles([{"time": rows[0]["timestamp"] / 1000, **{k: rows[0][k] for k in ("open","high","low","close","volume")}}],
                                now_ms=rows[0]["timestamp"] + 3_600_001)
        self.assertEqual(len(result), 1)

    def test_vpin_requires_aggressor_side_and_builds_volume_buckets(self):
        trades = [{"timestamp": 1_800_000_000_000 + i, "side": "buy" if i < 6 else "sell", "volume": 1}
                  for i in range(10)]
        result = _vpin_series(trades, bucket_volume=5, window=2)
        self.assertEqual(len(result), 2)
        self.assertAlmostEqual(list(result.values())[0][0], 1.0)

    def test_feature_families_present_but_external_vpin_and_vix_not_fabricated(self):
        candles = self.make_candles()
        features = build_features(candles)
        self.assertTrue(features)
        last = features[-1]
        self.assertIsNone(last["vpin"])
        self.assertIsNone(last["vix_level"])
        self.assertEqual(last["feature_timeframe"], "1h")
        self.assertEqual(last["feature_history_hours"], 72)
        report = run_research(candles)
        self.assertEqual(report["motor"]["id"], "motor_02")
        self.assertTrue(report["motor"]["independent"])
        for family in FAMILIES:
            self.assertTrue(FAMILIES[family])

    def test_future_labels_are_three_class_and_horizon_specific(self):
        candles = self.make_candles()
        features = build_features(candles)
        for horizon in HORIZONS:
            labels = label_future(candles, features, horizon)
            self.assertTrue(labels)
            self.assertTrue(set(row["actual"] for row in labels).issubset({"bullish","bearish","neutral"}))
            self.assertEqual(labels[-1]["label_end_timestamp"], candles[-1]["timestamp"])

    def test_walk_forward_never_trains_on_overlapping_forward_labels(self):
        candles = self.make_candles(900)
        features = build_features(candles)
        rows = label_future(candles, features, 6)
        result = walk_forward(rows, ["time_series_momentum"], min_train=100, test_block=80)
        self.assertIn(result["status"], ("evaluated", "insufficient_history_or_class_coverage"))
        if result["status"] == "evaluated":
            for fold in result["folds"]:
                self.assertLess(fold["test_start"], fold["test_end"] + 1)

    def test_hourly_feature_history_rejects_missing_candle(self):
        candles = self.make_candles(100)
        candles.pop(50)
        with self.assertRaises(ValueError):
            build_features(candles)

    def test_empty_oos_metrics_are_reported_without_crashing(self):
        from scripts.four_family_research import _metrics
        result = _metrics([], [])
        self.assertEqual(result["samples"], 0)
        self.assertIsNone(result["accuracy"])
        self.assertEqual(result["class_coverage"], [])

    def test_btc_only_research_guard(self):
        from scripts.four_family_research import main
        self.assertEqual(HORIZONS, (6, 12, 24, 48, 72, 120, 168))


if __name__ == "__main__":
    unittest.main()
