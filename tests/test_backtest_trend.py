import unittest
from scripts.backtest_trend import (_confusion_metrics, _multiclass_metrics, _stage_metrics, _selective_metrics, _nested_selective_walk_forward, _directional_efficiency_label, closed_rows)


class BacktestTrendTests(unittest.TestCase):
    def test_research_universe_is_strictly_bitcoin_only(self):
        from scripts.backtest_trend import _resolve_universe
        self.assertEqual(_resolve_universe(None, "PF_XBTUSD")[0], ["PF_XBTUSD"])
        with self.assertRaises(ValueError):
            _resolve_universe(None, "PF_ETHUSD")

    def test_closed_rows_normalizes_epoch_seconds_and_excludes_active_candle(self):
        rows = [
            {"time": 1_800_000_000, "open": 1, "high": 2, "low": .5, "close": 1.5, "volume": 10},
            {"time": 1_800_000_060, "open": 1.5, "high": 2, "low": 1, "close": 1.7, "volume": 12},
        ]
        result = closed_rows(rows, 60_000, now_ms=1_800_000_100_000)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["time"], 1_800_000_000_000)

    def test_liquid_universe_ranks_active_perpetuals_by_estimated_quote_volume(self):
        from scripts.backtest_trend import _rank_liquid_symbols

        tickers = [
            {"symbol": "PF_XBTUSD", "vol24h": "10", "last": "50000"},
            {"symbol": "PF_ETHUSD", "vol24h": "100", "last": "2000"},
            {"symbol": "PF_TEST", "vol24hQuote": "100000"},
            {"symbol": "PI_FAKE", "vol24h": "1000", "last": "100"},
        ]
        result = _rank_liquid_symbols(tickers, 3)
        self.assertEqual([item["symbol"] for item in result], ["PF_XBTUSD", "PF_ETHUSD", "PF_TEST"])
        self.assertEqual(result[0]["volume_24h_notional_estimate"], 500000)

    def test_confusion_metrics_reports_precision_and_coverage(self):
        rows = [{"actual": "bullish", "pred": "bullish"},
                {"actual": "bearish", "pred": "bullish"},
                {"actual": "neutral", "pred": "neutral"}]
        result = _confusion_metrics(rows, "pred")
        self.assertEqual(result["samples"], 3)
        self.assertAlmostEqual(result["directional_precision"], .5)
        self.assertAlmostEqual(result["directional_coverage"], 2 / 3, places=3)

    def test_three_class_metrics_include_per_class_f1_and_balanced_accuracy(self):
        rows = [
            {"actual": "bullish", "pred": "bullish"},
            {"actual": "bullish", "pred": "neutral"},
            {"actual": "bearish", "pred": "bearish"},
            {"actual": "neutral", "pred": "neutral"},
        ]
        result = _confusion_metrics(rows, "pred")
        self.assertAlmostEqual(result["balanced_accuracy"], (0.5 + 1.0 + 1.0) / 3, places=4)
        self.assertAlmostEqual(result["classes"]["bullish"]["f1"], 2 / 3, places=4)
        self.assertAlmostEqual(result["classes"]["bearish"]["f1"], 1.0, places=4)
        self.assertAlmostEqual(result["classes"]["neutral"]["f1"], 2 / 3, places=4)
        self.assertIn("macro_f1", result)

    def test_multiclass_metrics_reports_f1_balanced_accuracy_and_confusion_matrix(self):
        rows = [
            {"actual": "bullish", "class_probabilities": {"bullish": .8, "bearish": .1, "neutral": .1}},
            {"actual": "bullish", "class_probabilities": {"bullish": .2, "bearish": .1, "neutral": .7}},
            {"actual": "bearish", "class_probabilities": {"bullish": .1, "bearish": .8, "neutral": .1}},
            {"actual": "neutral", "class_probabilities": {"bullish": .1, "bearish": .1, "neutral": .8}},
        ]
        result = _multiclass_metrics(rows)
        self.assertAlmostEqual(result["balanced_accuracy"], (0.5 + 1.0 + 1.0) / 3, places=4)
        self.assertAlmostEqual(result["by_class"]["bullish"]["f1"], 2 / 3, places=4)
        self.assertAlmostEqual(result["by_class"]["bearish"]["f1"], 1.0, places=4)
        self.assertAlmostEqual(result["by_class"]["neutral"]["f1"], 2 / 3, places=4)
        self.assertEqual(result["confusion_matrix"]["bullish"]["neutral"], 1)

    def test_directional_efficiency_label_requires_persistent_path(self):
        persistent = [{"close": value} for value in (100, 110, 109.9, 110.0, 109.9)]
        choppy = [{"close": value} for value in (100, 110, 109.9, 110.0, 109.9)]
        self.assertEqual(_directional_efficiency_label(persistent, 0, 4, 100, 1, 2.0, .80, .60), "neutral")
        self.assertEqual(_directional_efficiency_label(choppy, 0, 4, 100, 1, 2.0, .80, .80), "neutral")

    def test_selective_metrics_applies_confidence_and_score_abstention(self):
        rows = [
            {"candidate": "bullish", "actual": "bullish", "candidate_confidence": 90, "candidate_score": 65},
            {"candidate": "bearish", "actual": "bullish", "candidate_confidence": 55, "candidate_score": -25},
            {"candidate": "neutral", "actual": "neutral", "candidate_confidence": 99, "candidate_score": 80},
        ]
        result = _selective_metrics(rows, 80, 50)
        self.assertEqual(result["signals"], 1)
        self.assertEqual(result["precision"], 1.0)
        self.assertEqual(result["by_direction"]["bullish"]["signals"], 1)
        self.assertAlmostEqual(result["coverage"], 1 / 3, places=3)

    def test_nested_selective_validation_uses_later_folds_as_unseen_tests(self):
        rows = []
        for fold_index in range(4):
            fold = f"2026-W{fold_index:02d}"
            for i in range(30):
                stamp = fold_index * 1000 + i * 10
                rows.append({
                    "fold": fold, "timestamp": stamp, "label_end_timestamp": stamp + 1,
                    "candidate": "bullish" if i % 2 == 0 else "bearish",
                    "actual": "bullish" if i % 2 == 0 else "bearish",
                    "candidate_confidence": 90, "candidate_score": 70,
                })
        result = _nested_selective_walk_forward(rows)
        self.assertEqual(result["out_of_sample"]["signals"], 60)
        self.assertEqual(result["out_of_sample"]["precision"], 1.0)
        self.assertFalse(result["out_of_sample"]["target_reached"])
        self.assertTrue(all(item["status"] == "tested" for item in result["folds"]))

    def test_eighty_percent_target_requires_one_hundred_oos_calls_and_fifteen_percent_coverage(self):
        rows = []
        for fold_index in range(3):
            fold = f"2026-W{fold_index:02d}"
            for i in range(100):
                stamp = fold_index * 10000 + i * 10
                rows.append({
                    "fold": fold, "timestamp": stamp, "label_end_timestamp": stamp + 1,
                    "candidate": "bullish" if i % 2 == 0 else "bearish",
                    "actual": "bullish" if i % 2 == 0 else "bearish",
                    "candidate_confidence": 90, "candidate_score": 70 if i % 2 == 0 else -70,
                })
        result = _nested_selective_walk_forward(rows)
        self.assertEqual(result["out_of_sample"]["signals"], 100)
        self.assertTrue(result["out_of_sample"]["target_reached"])

    def test_nested_walk_forward_purges_training_labels_that_overlap_test_window(self):
        rows = []
        for fold_index in range(4):
            fold = f"2026-W{fold_index:02d}"
            for i in range(30):
                stamp = fold_index * 1000 + i * 10
                rows.append({
                    "fold": fold, "timestamp": stamp,
                    "label_end_timestamp": stamp + (2000 if fold_index == 1 and i == 29 else 1),
                    "candidate": "bullish", "actual": "bullish",
                    "candidate_confidence": 90, "candidate_score": 70,
                })
        result = _nested_selective_walk_forward(rows)
        first_test = next(item for item in result["folds"] if item["status"] == "tested")
        self.assertEqual(first_test["train_samples"], 59)

    def test_stage_metrics_uses_forward_outcome_proxies(self):
        rows = [{"pred_stage": "early", "pred": "bullish", "forward_atr": .8},
                {"pred_stage": "early", "pred": "bearish", "forward_atr": -.7},
                {"pred_stage": "late", "pred": "bullish", "forward_atr": -.4}]
        result = _stage_metrics(rows, "pred")
        self.assertEqual(result["early"]["forward_followthrough_rate"], 1.0)
        self.assertEqual(result["late"]["opposite_move_rate_6h"], 1.0)


if __name__ == "__main__":
    unittest.main()
