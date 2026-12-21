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


if __name__ == "__main__":
    unittest.main()
