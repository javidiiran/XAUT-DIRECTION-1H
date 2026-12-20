import unittest

from nexus.multitimeframe import fuse_lower_timeframes, normalize_seven_state


def candles(count=100, direction=1, step=0.12, base=100.0):
    rows = []
    previous = base
    for i in range(count):
        close = base + direction * step * i
        open_price = previous
        rows.append({
            "time": i * 900000,
            "open": open_price,
            "high": max(open_price, close) + 0.12,
            "low": min(open_price, close) - 0.12,
            "close": close,
            "volume": 1000 + i * 3,
        })
        previous = close
    return rows


class MultiTimeframeTests(unittest.TestCase):
    def setUp(self):
        self.hourly = candles(100, direction=0, step=0.0, base=100.0)
        self.lower_up = {
            "15m": candles(80, direction=1, step=0.10),
            "30m": candles(80, direction=1, step=0.18),
        }
        self.lower_down = {
            "15m": candles(80, direction=-1, step=0.10),
            "30m": candles(80, direction=-1, step=0.18),
        }

    def test_lower_timeframes_detect_early_reversal_at_hourly_support(self):
        base = {
            "status": "ok", "direction": "bearish", "direction_fa": "نزولی",
            "trend_score": -40.0, "stage": "transition", "stage_fa": "گذار",
            "confidence": 60.0,
        }
        result = fuse_lower_timeframes(self.hourly, base, self.lower_up)
        self.assertEqual(result["direction"], "bullish")
        self.assertEqual(result["stage"], "early")
        self.assertGreaterEqual(result["trend_score"], 22)
        self.assertEqual(result["lower_timeframe_confirmation"], "bullish")

    def test_lower_timeframes_do_not_overrule_strong_opposing_hourly_structure(self):
        base = {
            "status": "ok", "direction": "bearish", "direction_fa": "نزولی",
            "trend_score": -75.0, "stage": "middle", "stage_fa": "ادامه نزول",
            "confidence": 80.0,
        }
        result = fuse_lower_timeframes(self.hourly, base, self.lower_up)
        self.assertEqual(result["direction"], "bearish")
        self.assertTrue(result["lower_timeframe_conflict"])

    def test_aligned_lower_timeframes_confirm_continuation_stage(self):
        base = {
            "status": "ok", "direction": "bullish", "direction_fa": "صعودی",
            "trend_score": 45.0, "stage": "transition", "stage_fa": "گذار",
            "confidence": 70.0,
        }
        result = fuse_lower_timeframes(self.hourly, base, self.lower_up)
        self.assertEqual(result["direction"], "bullish")
        self.assertEqual(result["stage"], "middle")
        self.assertEqual(result["stage_fa"], "ادامه روند صعودی")

    def test_neutral_hourly_without_confirmed_lower_turn_stays_range(self):
        base = {
            "status": "ok", "direction": "neutral", "direction_fa": "خنثی",
            "trend_score": 0.0, "stage": "range", "stage_fa": "رنج",
            "confidence": 40.0,
        }
        result = fuse_lower_timeframes(self.hourly, base, {})
        self.assertEqual(result["direction"], "neutral")
        self.assertEqual(result["stage"], "range")

    def test_five_minute_data_is_ignored(self):
        base = {
            "status": "ok", "direction": "neutral", "direction_fa": "خنثی",
            "trend_score": 0.0, "stage": "range", "stage_fa": "رنج",
            "confidence": 40.0,
        }
        result = fuse_lower_timeframes(
            self.hourly, base, {"5m": candles(100, direction=1)}
        )
        self.assertEqual(result["direction"], "neutral")
        self.assertEqual(result["multi_timeframe"]["status"], "unavailable")

    def test_normalizer_exposes_only_the_seven_agreed_states(self):
        cases = (
            ("bullish", "early", "شروع روند صعودی"),
            ("bullish", "middle", "ادامه روند صعودی"),
            ("bullish", "late", "خستگی روند صعودی"),
            ("bearish", "early", "شروع روند نزولی"),
            ("bearish", "middle", "ادامه روند نزولی"),
            ("bearish", "late", "خستگی روند نزولی"),
            ("neutral", "transition", "خنثی / رنج"),
        )
        for direction, stage, expected in cases:
            result = normalize_seven_state({
                "direction": direction, "stage": stage,
                "trend_score": 40, "confidence": 80,
            })
            self.assertEqual(result["stage_fa"], expected)
            self.assertNotEqual(result["stage"], "transition")


if __name__ == "__main__":
    unittest.main()
