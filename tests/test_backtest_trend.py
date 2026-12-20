import unittest
from scripts.backtest_trend import _confusion_metrics, _stage_metrics, closed_rows


class BacktestTrendTests(unittest.TestCase):
    def test_closed_rows_normalizes_epoch_seconds_and_excludes_active_candle(self):
        rows = [
            {"time": 1_800_000_000, "open": 1, "high": 2, "low": .5, "close": 1.5, "volume": 10},
            {"time": 1_800_000_060, "open": 1.5, "high": 2, "low": 1, "close": 1.7, "volume": 12},
        ]
        result = closed_rows(rows, 60_000, now_ms=1_800_000_100_000)
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["time"], 1_800_000_000_000)

    def test_confusion_metrics_reports_precision_and_coverage(self):
        rows = [{"actual": "bullish", "pred": "bullish"},
                {"actual": "bearish", "pred": "bullish"},
                {"actual": "neutral", "pred": "neutral"}]
        result = _confusion_metrics(rows, "pred")
        self.assertEqual(result["samples"], 3)
        self.assertAlmostEqual(result["directional_precision"], .5)
        self.assertAlmostEqual(result["directional_coverage"], 2 / 3, places=3)

    def test_stage_metrics_uses_forward_outcome_proxies(self):
        rows = [{"pred_stage": "early", "pred": "bullish", "forward_atr": .8},
                {"pred_stage": "early", "pred": "bearish", "forward_atr": -.7},
                {"pred_stage": "late", "pred": "bullish", "forward_atr": -.4}]
        result = _stage_metrics(rows, "pred")
        self.assertEqual(result["early"]["forward_followthrough_rate"], 1.0)
        self.assertEqual(result["late"]["opposite_move_rate_6h"], 1.0)


if __name__ == "__main__":
    unittest.main()
