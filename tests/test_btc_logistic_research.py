import unittest

from scripts.backtest_trend import (FEATURE_KEYS, _fit_logistic, _logistic_probability,
    _binary_metrics, _rule_probability, _multiclass_metrics, _first_passage_direction)


class BTCLogisticResearchTests(unittest.TestCase):
    def test_logistic_fit_learns_separable_direction_features(self):
        rows = []
        for i in range(120):
            bullish = i % 2 == 0
            features = [0.0] * len(FEATURE_KEYS)
            features[0] = 2.0 if bullish else -2.0
            features[1] = 1.0
            rows.append({"actual": "bullish" if bullish else "bearish", "features": features})
        model = _fit_logistic(rows)
        self.assertIsNotNone(model)
        p_up = _logistic_probability(model, rows[0]["features"])
        p_down = _logistic_probability(model, rows[1]["features"])
        self.assertGreater(p_up, 0.75)
        self.assertLess(p_down, 0.25)

    def test_binary_metrics_reports_buy_and_sell_separately(self):
        rows = [
            {"actual": "bullish", "ml_probability": 0.9},
            {"actual": "bearish", "ml_probability": 0.1},
            {"actual": "bearish", "ml_probability": 0.8},
            {"actual": "bullish", "ml_probability": 0.55},
        ]
        metric = _binary_metrics(rows, 0.7)
        self.assertEqual(metric["signals"], 3)
        self.assertEqual(metric["by_direction"]["bullish"]["signals"], 2)
        self.assertEqual(metric["by_direction"]["bearish"]["signals"], 1)
        self.assertAlmostEqual(metric["precision"], 2 / 3, places=4)


    def test_published_rule_architectures_return_bounded_probabilities(self):
        row = {"features": [0.1, 0.6, 25.0, 8.0, 0.5, 5.0, 0.2, 1.0, 1.0,
                            1.0, 0.2, 0.4, 0.1, 0.3, 0.2, 0.4, 0.1, 0.2,
                            1.2, 1.4, 0.3, 0.6, 1.0, 1.5, 1.2, 0.5, 0.8]}
        for architecture in ("variable_ma", "range_breakout",
                             "volume_volatility_momentum", "momentum_reversal_switch"):
            probability = _rule_probability(row, architecture, 0.5)
            self.assertGreaterEqual(probability, 0.0)
            self.assertLessEqual(probability, 1.0)


    def test_three_direction_metrics_scores_bull_bear_neutral(self):
        rows = [
            {"actual": "bullish", "class_probabilities": {"bullish": .9, "bearish": .05, "neutral": .05}},
            {"actual": "bearish", "class_probabilities": {"bullish": .05, "bearish": .9, "neutral": .05}},
            {"actual": "neutral", "class_probabilities": {"bullish": .1, "bearish": .1, "neutral": .8}},
            {"actual": "bullish", "class_probabilities": {"bullish": .2, "bearish": .7, "neutral": .1}},
        ]
        metric = _multiclass_metrics(rows, 0.0)
        self.assertEqual(metric["signals"], 4)
        self.assertEqual(metric["accuracy"], 0.75)
        self.assertEqual(metric["by_class"]["neutral"]["precision"], 1.0)


    def test_first_passage_label_uses_first_closed_hourly_barrier(self):
        candles = [
            {"close": 100.0},
            {"close": 101.0},
            {"close": 99.0},
            {"close": 104.0},
        ]
        self.assertEqual(_first_passage_direction(candles, 0, 3, 100.0, 2.0, 1.0), "neutral")
        candles[1]["close"] = 103.0
        self.assertEqual(_first_passage_direction(candles, 0, 3, 100.0, 2.0, 1.0), "bullish")

    def test_feature_vector_schema_is_fixed(self):
        self.assertEqual(len(FEATURE_KEYS), 27)
        self.assertEqual(len(set(FEATURE_KEYS)), 27)


if __name__ == "__main__":
    unittest.main()
