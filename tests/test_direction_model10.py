import unittest

from direction_model10 import (
    eligible_training_rows,
    model10_feature_spec,
    classify_direction_model10,
)


class DirectionModel10Tests(unittest.TestCase):
    def test_model10_uses_diversified_four_family_schema(self):
        keys, weights, family_weights = model10_feature_spec()
        self.assertEqual(len(keys), 66)
        self.assertEqual(
            family_weights,
            {
                "time_series_momentum": 25,
                "trend_structure": 25,
                "volatility": 25,
                "volume_flow": 25,
            },
        )
        self.assertEqual(set(keys), set(weights))
        self.assertTrue(all(value > 0 for value in weights.values()))

    def test_training_rows_exclude_unfinished_forward_labels(self):
        rows = [
            {"actual": "bullish", "label_end_timestamp": 100},
            {"actual": "neutral", "label_end_timestamp": 200},
            {"actual": "bearish", "label_end_timestamp": 300},
        ]
        eligible = eligible_training_rows(rows, 250)
        self.assertEqual(len(eligible), 2)
        self.assertTrue(all(row["label_end_timestamp"] < 250 for row in eligible))

    def test_short_history_fails_closed(self):
        candles = [
            {
                "time": 1_700_000_000_000 + index * 3_600_000,
                "open": 100.0,
                "high": 101.0,
                "low": 99.0,
                "close": 100.0,
                "volume": 10.0,
            }
            for index in range(100)
        ]
        result = classify_direction_model10(candles)
        self.assertEqual(result["status"], "insufficient_history")


    def test_classifier_fits_on_synthetic_three_class_history(self):
        import math
        import random

        rng = random.Random(17)
        price = 100.0
        candles = []
        for index in range(900):
            phase = (index // 90) % 3
            drift = (0.0025, -0.0025, 0.0)[phase]
            change = drift + rng.gauss(0.0, 0.0015)
            open_price = price
            close_price = price * math.exp(change)
            high = max(open_price, close_price) * 1.002
            low = min(open_price, close_price) * 0.998
            candles.append({
                "time": 1_700_000_000_000 + index * 3_600_000,
                "open": open_price,
                "high": high,
                "low": low,
                "close": close_price,
                "volume": 1000.0 + 100.0 * math.sin(index / 7.0),
            })
            price = close_price

        result = classify_direction_model10(candles)
        self.assertEqual(result["status"], "ok", result)
        self.assertEqual(set(result["probabilities"]), {"bearish", "neutral", "bullish"})
        self.assertAlmostEqual(sum(result["probabilities"].values()), 100.0, places=1)
        self.assertGreaterEqual(result["training_samples"], 200)


if __name__ == "__main__":
    unittest.main()
