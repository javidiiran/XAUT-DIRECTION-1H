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


    def test_ablation_can_remove_one_lower_timeframe_without_breaking_fusion(self):
        base = {
            "status": "ok", "direction": "bullish", "direction_fa": "صعودی",
            "trend_score": 40.0, "stage": "middle", "stage_fa": "ادامه روند صعودی",
            "confidence": 70.0,
        }
        result = fuse_lower_timeframes(self.hourly, base, self.lower_up, ablation={"15m"})
        self.assertEqual(result["multi_timeframe"]["status"], "ok")
        self.assertEqual(result["multi_timeframe"]["timeframes"]["15m"]["direction"], "disabled")
        self.assertEqual(result["direction"], "bullish")

    def test_volume_ablation_is_explicit_and_does_not_change_default_engine(self):
        from nexus.multitimeframe import _tf_evidence

        full = _tf_evidence(self.lower_up["30m"])
        without_volume = _tf_evidence(self.lower_up["30m"], {"volume"})
        self.assertIn("signed_volume_pressure", full["evidence_groups"])
        self.assertNotIn("signed_volume_pressure", without_volume["evidence_groups"])
        self.assertEqual(full["available"], without_volume["available"])

    def test_bos_ablation_removes_only_bos_when_no_swing_direction_exists(self):
        from nexus.multitimeframe import _tf_evidence

        full = _tf_evidence(self.lower_up["30m"])
        without_bos = _tf_evidence(self.lower_up["30m"], {"bos"})
        self.assertEqual(full["available"], without_bos["available"])
        self.assertEqual(without_bos["evidence_groups"].keys(), full["evidence_groups"].keys())

    def test_momentum_impulse_and_trend_alignment_can_be_ablated_independently(self):
        from nexus.multitimeframe import _tf_evidence

        full = _tf_evidence(self.lower_up["30m"])
        no_momentum = _tf_evidence(self.lower_up["30m"], {"momentum"})
        no_impulse = _tf_evidence(self.lower_up["30m"], {"price_impulse"})
        no_trend = _tf_evidence(self.lower_up["30m"], {"trend_alignment"})
        self.assertIn("momentum", full["evidence_groups"])
        self.assertNotIn("momentum", no_momentum["evidence_groups"])
        self.assertNotIn("price_impulse", no_impulse["evidence_groups"])
        self.assertNotIn("trend_alignment", no_trend["evidence_groups"])
        self.assertTrue(no_momentum["available"] and no_impulse["available"] and no_trend["available"])

    def test_cached_lower_evidence_matches_direct_ablation_calculation(self):
        from nexus.multitimeframe import _tf_evidence

        cache = {
            tf: _tf_evidence(rows)["_raw_features"]
            for tf, rows in self.lower_up.items()
        }
        direct = fuse_lower_timeframes(
            self.hourly,
            {"status": "ok", "direction": "bullish", "trend_score": 35.0,
             "stage": "middle", "confidence": 70.0},
            self.lower_up,
            ablation={"volume"},
        )
        cached = fuse_lower_timeframes(
            self.hourly,
            {"status": "ok", "direction": "bullish", "trend_score": 35.0,
             "stage": "middle", "confidence": 70.0},
            self.lower_up,
            ablation={"volume"},
            evidence_cache=cache,
        )
        self.assertEqual(cached["lower_timeframe_score"], direct["lower_timeframe_score"])
        self.assertEqual(cached["direction"], direct["direction"])
        self.assertEqual(cached["stage"], direct["stage"])

    def test_recent_fvg_box_is_detected_without_requiring_last_three_only(self):
        from nexus.multitimeframe import _smc_boxes

        rows = []
        for i in range(12):
            rows.append({
                "open": 100.0, "high": 101.0, "low": 99.0,
                "close": 100.0, "volume": 1000.0,
            })
        # A bullish three-candle imbalance formed several bars before the end.
        rows[6] = {"open": 100.2, "high": 101.0, "low": 100.0, "close": 100.5, "volume": 1000.0}
        rows[7] = {"open": 100.5, "high": 101.2, "low": 100.4, "close": 101.0, "volume": 1000.0}
        rows[8] = {"open": 102.2, "high": 103.0, "low": 102.0, "close": 102.8, "volume": 1800.0}
        rows[-1] = {"open": 102.4, "high": 103.2, "low": 102.1, "close": 102.9, "volume": 1200.0}
        result = _smc_boxes(rows, 1.0)
        self.assertTrue(result["bullish_fvg"])
        self.assertIsNotNone(result["bullish_fvg_box"])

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
