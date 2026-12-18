import math
import unittest
from unittest.mock import patch

from nexus.report_indicators import build_extended_report, _impulse_status
from nexus.technical_ratings import classify_recommendation


def candles(count=280, step=3600000):
    rows = []
    previous = 100.0
    for i in range(count):
        close = 100.0 + 0.12 * i + math.sin(i * 0.23)
        rows.append({
            "time": i * step,
            "open": previous,
            "high": max(previous, close) + 0.6,
            "low": min(previous, close) - 0.6,
            "close": close,
            "volume": 1000 + i,
        })
        previous = close
    return rows


class FakeKraken:
    def get_candles(self, symbol, resolution, lookback_hours):
        seconds = {"5m": 300, "15m": 900, "30m": 1800, "1h": 3600, "4h": 14400, "1d": 86400}[resolution]
        return candles(280, seconds * 1000)


class ReportIndicatorTests(unittest.TestCase):
    def test_tradingview_recommend_all_thresholds_match_nexus(self):
        self.assertEqual(classify_recommendation(0.11), "BULLISH")
        self.assertEqual(classify_recommendation(-0.11), "BEARISH")
        self.assertEqual(classify_recommendation(0.05), "NEUTRAL")
        self.assertIsNone(classify_recommendation(None))

    def test_impulse_macd_returns_direction_and_zero_side(self):
        dot, status = _impulse_status(candles())
        self.assertIn(dot, ("🟢", "🔴", "⚪"))
        self.assertTrue(any(word in status for word in ("صعودی", "نزولی", "خنثی")))
        self.assertTrue(any(word in status for word in ("مثبت", "منفی", "روی صفر")))

    def test_extended_report_has_three_trend_and_six_indicator_timeframes(self):
        ratings = {
            "PF_XAUTUSD": {
                "status": "ok",
                "ratings": {
                    "5m": "BULLISH", "15m": "BEARISH", "30m": "NEUTRAL",
                    "1h": "BULLISH", "4h": "BEARISH", "1d": "NEUTRAL",
                },
            }
        }
        with patch("nexus.report_indicators.fetch_technical_ratings", return_value=ratings):
            report = build_extended_report(FakeKraken(), "PF_XAUTUSD")
        for timeframe in ("1H:", "4H:", "1D:", "5m:", "15m:", "30m:"):
            self.assertIn(timeframe, report)
        self.assertIn("Technical Rating", report)
        self.assertIn("Impulse MACD", report)
        self.assertIn("TradingView Recommend.All", report)


if __name__ == "__main__":
    unittest.main()
