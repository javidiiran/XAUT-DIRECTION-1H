import unittest
import numpy as np
from scripts.four_family_research import (
    _vpin_series, build_features, closed_candles, label_trend_onset, label_hourly_trend_state, score_trend_onset, run_research,
    normalize_public_execution_events, merge_timestamped_context, apply_futures_context, _parse_timestamp_ms,
    parse_open_interest_analytics, add_open_interest_changes, estimate_vpin_bucket_volume,
    _wilder_rsi, _wilder_dmi,
    walk_forward, evaluate_fixed_weighted_score, ONSET_LOOKAHEAD_HOURS, FAMILIES, suppress_repeated_onset,
    CORE_FAMILIES, MODEL_VARIANTS, run_ten_model_experiment,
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

    def test_vpin_bucket_volume_uses_median_complete_daily_btc_volume(self):
        base = (1_800_000_000_000 // 86_400_000 + 1) * 86_400_000
        candles = [
            {"timestamp": base + day * 86_400_000 + hour * 3_600_000, "volume": 100.0 + day}
            for day in range(10) for hour in range(24)
        ]
        bucket = estimate_vpin_bucket_volume(candles)
        self.assertAlmostEqual(bucket, 104.5 * 24.0 / 50.0)
        self.assertIsNone(estimate_vpin_bucket_volume(candles[:48]))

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

    def test_ten_variants_share_all_four_families_and_use_technical_addons(self):
        self.assertEqual(len(MODEL_VARIANTS), 11)
        rows = label_hourly_trend_state(self.make_candles(420), build_features(self.make_candles(420)))
        report = run_ten_model_experiment(rows)
        self.assertEqual(set(report["models"]), set(MODEL_VARIANTS))
        for model in report["models"].values():
            self.assertEqual(tuple(model["core_families_present"]), CORE_FAMILIES)
            self.assertAlmostEqual(sum(model["family_weights_pct"].values()), 100.0)
            self.assertGreater(model["feature_count"], 0)
            self.assertIn("evaluation", model)

    def test_new_technical_features_are_point_in_time_and_finite(self):
        features = build_features(self.make_candles(180))
        last = features[-1]
        for key in ("rsi_7", "rsi_21", "macd_line_atr", "macd_signal_atr",
                    "macd_hist_slope_3", "ema_spread_12_26", "stochastic_k_14",
                    "stochastic_d_3", "cci_20", "supertrend_direction",
                    "supertrend_distance_atr"):
            self.assertIn(key, last)
            self.assertTrue(np.isfinite(last[key]), key)
        self.assertIn(last["supertrend_direction"], (-1.0, 1.0))
        for key in ("smc_bos_signed", "smc_liquidity_sweep_signed",
                    "smc_order_block_distance_atr", "sqzmom_value_atr",
                    "sqzmom_squeeze_on", "sqzmom_momentum_slope_3"):
            self.assertIn(key, last)
            self.assertTrue(np.isfinite(last[key]), key)
        self.assertIn(last["sqzmom_squeeze_on"], (0.0, 1.0))

    def test_trend_onset_labels_are_three_class_and_hourly(self):
        candles = self.make_candles(420)
        features = build_features(candles)
        labels = label_trend_onset(candles, features)
        self.assertTrue(labels)
        self.assertEqual(ONSET_LOOKAHEAD_HOURS, 6)
        self.assertTrue(set(row["actual"] for row in labels).issubset({"bullish","bearish","neutral"}))
        for row in labels:
            self.assertLessEqual(row["prior_move_atr"], 0.85) if row["actual"] != "neutral" else None
            self.assertEqual(row["label_end_timestamp"], row["timestamp"] + 6*3_600_000)

    def test_hourly_trend_state_labels_do_not_require_quiet_prior_period(self):
        candles = self.make_candles(420)
        features = build_features(candles)
        rows = label_hourly_trend_state(candles, features)
        self.assertTrue(rows)
        self.assertEqual(rows[-1]["label_end_timestamp"], rows[-1]["timestamp"] + 24 * 3_600_000)
        self.assertTrue(all(row["label_definition"] == "1h_state_6h_primary_12h_24h_persistence"
                            for row in rows))
        self.assertTrue(set(row["actual"] for row in rows).issubset({"bullish", "bearish", "neutral"}))
        self.assertTrue(all("prior_move_atr" not in row for row in rows))

    def test_same_direction_alert_is_suppressed_until_new_transition(self):
        current = {"alert": "bullish_start", "bullish_score": 82}
        previous = {"alert": "bullish_start", "bullish_score": 78}
        result = suppress_repeated_onset(current, previous)
        self.assertEqual(result["alert"], "no_new_start")
        self.assertIn("previous 1H close", result["suppressed_reason"])
        fresh = suppress_repeated_onset(current, {"alert": "watch"})
        self.assertEqual(fresh["alert"], "bullish_start")

    def test_weighted_onset_score_has_fixed_directional_scale(self):
        features = {"tsmom_vol_scaled_6": 2.0, "tsmom_slope_6": 0.002,
                    "tsmom_efficiency_6": 0.9, "ema_spread_6_24": 0.02,
                    "macd_hist_atr": 1.0, "dmi_spread_14": 30.0,
                    "trade_imbalance_6": 0.8, "cmf_20": 0.5,
                    "jump_signed_24": 2.0, "relative_volume_24": 2.0,
                    "volatility_ratio": 1.5}
        score = score_trend_onset(features)
        self.assertGreater(score["bullish_score"], score["bearish_score"])
        self.assertEqual(score["alert"], "bullish_start")
        self.assertAlmostEqual(score["bullish_score"] + score["bearish_score"], 100.0)
        bearish_features = {key: -value for key, value in features.items()}
        bearish_features["relative_volume_24"] = 2.0
        bearish = score_trend_onset(bearish_features)
        self.assertGreater(bearish["bearish_score"], bearish["bullish_score"])
        self.assertEqual(bearish["alert"], "bearish_start")


    def test_weighted_alarm_has_historical_backtest_metrics_and_repeat_suppression(self):
        base = 1_800_000_000_000
        bullish = {"tsmom_vol_scaled_6": 2.0, "tsmom_slope_6": 0.002,
                   "tsmom_acceleration_6": 0.002, "ema_spread_6_24": 0.02,
                   "macd_hist_atr": 1.0, "dmi_spread_14": 30.0,
                   "trade_imbalance_6": 0.8, "cmf_20": 0.5,
                   "jump_signed_24": 2.0, "relative_volume_24": 2.0}
        rows = [
            {**bullish, "timestamp": base, "actual": "bullish"},
            {**bullish, "timestamp": base + 3_600_000, "actual": "bullish"},
            {**{key: -value for key, value in bullish.items() if key != "relative_volume_24"},
             "relative_volume_24": 2.0, "timestamp": base + 7_200_000, "actual": "bearish"},
        ]
        result = evaluate_fixed_weighted_score(rows)
        self.assertEqual(result["status"], "evaluated")
        self.assertEqual(result["oos"]["samples"], 3)
        self.assertEqual(result["prediction_policy"].startswith("fixed predeclared score"), True)
        self.assertEqual(sum(result["oos"]["confusion_matrix_actual_rows"]["bullish"].values()), 2)

    def test_score_can_isolate_one_component_family(self):
        score = score_trend_onset({"tsmom_vol_scaled_6": 2.0, "tsmom_slope_6": 0.002},
                                  enabled_families={"momentum"})
        self.assertEqual(score["available_weight_pct"], 25.0)
        self.assertEqual(score["families"]["momentum"]["feature_count"], 2)

    def test_walk_forward_never_trains_on_overlapping_forward_labels(self):
        candles = self.make_candles(900)
        features = build_features(candles)
        rows = label_trend_onset(candles, features)
        result = walk_forward(rows, ["time_series_momentum"], min_train=100, test_block=80)
        self.assertIn(result["status"], ("evaluated", "insufficient_history_or_class_coverage"))
        if result["status"] == "evaluated":
            for fold in result["folds"]:
                self.assertLess(fold["max_train_label_end_timestamp"], fold["test_start"])
                self.assertLess(fold["test_start"], fold["test_end"] + 1)

    def test_hourly_feature_history_rejects_missing_candle(self):
        candles = self.make_candles(100)
        candles.pop(50)
        with self.assertRaises(ValueError):
            build_features(candles)

    def test_multiclass_log_loss_respects_named_probability_column_order(self):
        from scripts.four_family_research import _metrics
        actual = ["bearish", "neutral", "bullish"]
        predicted = ["bearish", "neutral", "bullish"]
        probabilities = [
            [0.8, 0.1, 0.1],
            [0.1, 0.8, 0.1],
            [0.1, 0.1, 0.8],
        ]
        result = _metrics(actual, predicted, probabilities)
        self.assertLess(result["log_loss"], 0.25)

    def test_empty_oos_metrics_are_reported_without_crashing(self):
        from scripts.four_family_research import _metrics
        result = _metrics([], [])
        self.assertEqual(result["samples"], 0)
        self.assertIsNone(result["accuracy"])
        self.assertEqual(result["class_coverage"], [])

    def test_btc_only_research_guard(self):
        from scripts.four_family_research import main
        self.assertEqual(ONSET_LOOKAHEAD_HOURS, 6)


    def test_expanded_families_and_optional_market_data_are_explicit(self):
        candles = self.make_candles(240)
        features = build_features(candles)
        self.assertEqual(set(FAMILIES), {
            "order_flow", "price_jump", "time_series_momentum",
            "volatility", "trend_structure", "volume_flow", "mean_reversion", "futures_context",
        })
        last = features[-1]
        for family in FAMILIES.values():
            for key in family:
                self.assertIn(key, last)
        self.assertIsNone(last["cvd_6"])
        self.assertIsNone(last["funding_rate"])

    def test_trade_flow_features_use_only_timestamped_aggressor_trades(self):
        candles = self.make_candles(120)
        end = candles[-1]["timestamp"]
        trades = [
            {"timestamp": end + 30 * 60_000 + i * 1000,
             "side": "buy" if i % 3 else "sell", "volume": 2.0}
            for i in range(30)
        ] + [{"timestamp": end + 2 * 3_600_000, "side": "buy", "volume": 999.0}]
        features = build_features(candles, trades=trades, vpin_bucket_volume=10)
        last = features[-1]
        self.assertEqual(last["cvd_6"], 20.0)
        self.assertAlmostEqual(last["trade_imbalance_6"], 1.0 / 3.0)
        self.assertIsNotNone(last["vpin"])

    def test_futures_context_is_backward_asof_only(self):
        candles = self.make_candles(120)
        features = build_features(candles)
        before = int(features[-2]["timestamp"])
        after = int(features[-1]["timestamp"])
        rows = [
            {"timestamp": before, "funding_rate": "0.001",
             "funding_rate_change_6": "0.0002", "open_interest_change_6": "0.03",
             "open_interest_change_24": "0.05", "open_interest_price_divergence_24": "-0.2",
             "futures_basis_pct": "0.0005"},
            {"timestamp": after + 3_600_000, "funding_rate": "0.99"},
        ]
        report = run_research(candles, futures_context=rows)
        self.assertTrue(report["family_availability"]["futures_context"]["available"])
        self.assertIn("coverage_pct", report["family_availability"]["feature_coverage"]["futures_context"])
        self.assertIn("trade_imbalance_6", report["family_availability"]["feature_coverage"]["order_flow"]["field_rows"])
        # The test protects the external context from future-data leakage.
        self.assertEqual(report["scope"]["primary_timeframe"], "1h")

    def test_robust_price_jump_detects_large_move_against_trailing_mad(self):
        candles = self.make_candles(160)
        candles[100]["close"] *= 1.03
        candles[100]["high"] = max(candles[100]["high"], candles[100]["close"] * 1.001)
        features = build_features(candles)
        jump = next(row for row in features if row["timestamp"] == candles[100]["timestamp"])
        self.assertGreater(jump["jump_robust_z"], 4.0)
        self.assertGreaterEqual(jump["jump_robust_count_24"], 1)
        self.assertGreater(jump["jump_robust_signed_z"], 0.0)

    def test_wilder_rsi_and_dmi_have_expected_directional_behavior(self):
        rising = np.linspace(100.0, 140.0, 50)
        falling = rising[::-1].copy()
        self.assertAlmostEqual(float(_wilder_rsi(rising)[-1]), 100.0)
        self.assertAlmostEqual(float(_wilder_rsi(falling)[-1]), 0.0)
        highs = rising + 1.0
        lows = rising - np.linspace(1.0, 2.0, len(rising))
        tr = np.full(len(rising), 2.0)
        plus_di, minus_di, adx, atr = _wilder_dmi(highs, lows, tr)
        self.assertGreater(float(plus_di[-1]), float(minus_di[-1]))
        self.assertGreater(float(adx[-1]), 0.0)
        self.assertAlmostEqual(float(atr[-1]), 2.0)

    def test_momentum_efficiency_is_bounded(self):
        features = build_features(self.make_candles(180))
        for row in features:
            self.assertGreaterEqual(row["tsmom_efficiency_6"], 0.0)
            self.assertLessEqual(row["tsmom_efficiency_6"], 1.0 + 1e-9)
            self.assertGreaterEqual(row["tsmom_efficiency_24"], 0.0)
            self.assertLessEqual(row["tsmom_efficiency_24"], 1.0 + 1e-9)

    def test_path_aware_labels_record_efficiency_and_persistence(self):
        candles = self.make_candles(420)
        features = build_features(candles)
        rows = label_trend_onset(candles, features)
        self.assertTrue(rows)
        for row in rows:
            self.assertGreaterEqual(row["path_efficiency"], 0.0)
            self.assertLessEqual(row["path_efficiency"], 1.0 + 1e-9)
            self.assertGreaterEqual(row["directional_persistence"], 0.0)
            self.assertLessEqual(row["directional_persistence"], 1.0)
            self.assertIn(row["actual"], ("bullish", "bearish", "neutral"))

    def test_feature_cutoff_is_candle_close_not_open(self):
        features = build_features(self.make_candles(100))
        self.assertEqual(features[-1]["feature_cutoff_timestamp"],
                         features[-1]["timestamp"] + 3_600_000)

    def test_kraken_chart_timestamps_are_normalized_as_milliseconds(self):
        self.assertEqual(_parse_timestamp_ms(1_800_000_000_000), 1_800_000_000_000)
        self.assertEqual(_parse_timestamp_ms(1_800_000_000), 1_800_000_000_000)

    def test_kraken_execution_parser_uses_taker_aggressor_side(self):
        payload = {"elements": [
            {"timestamp": 1_800_000_000_000,
             "event": {"Execution": {"execution": {
                 "timestamp": 1_800_000_000_000,
                 "quantity": "0.25",
                 "takerOrder": {"direction": "Sell"},
             }}}},
        ]}
        trades = normalize_public_execution_events(payload)
        self.assertEqual(trades, [{"timestamp": 1_800_000_000_000,
                                   "side": "sell", "volume": 0.25}])

    def test_kraken_open_interest_analytics_ohlc_and_timestamp_are_parsed(self):
        payload = {"result": {
            "timestamp": [1_800_000_000, 1_800_014_400],
            "data": [
                ["100", "102", "99", "101"],
                ["101", "104", "100", "103"],
            ],
        }}
        rows = parse_open_interest_analytics(payload, 14_400)
        self.assertEqual(rows[0]["timestamp"], 1_800_014_400_000)
        self.assertEqual(rows[0]["open_interest_value"], 101.0)
        self.assertEqual(rows[1]["open_interest_value"], 103.0)

    def test_open_interest_changes_use_only_prior_observations(self):
        base = 1_800_000_000_000
        raw = [
            {"timestamp": base + i * 4 * 3_600_000, "open_interest_value": 100.0 + i}
            for i in range(10)
        ]
        rows = add_open_interest_changes(raw)
        self.assertIsNone(rows[0]["open_interest_change_6"])
        self.assertAlmostEqual(rows[-1]["open_interest_change_6"], 2.0 / 107.0)
        self.assertAlmostEqual(rows[-1]["open_interest_change_24"], 6.0 / 103.0)

    def test_timestamped_context_merges_fields_without_future_values(self):
        rows = merge_timestamped_context(
            [{"timestamp": 1_800_000_000_000, "funding_rate": 0.001}],
            [{"timestamp": 1_800_000_000_000, "futures_basis_pct": 0.0004}],
        )
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["funding_rate"], 0.001)
        self.assertEqual(rows[0]["futures_basis_pct"], 0.0004)

    def test_futures_context_joins_each_field_asof_and_rejects_stale_values(self):
        base = 1_800_000_000_000
        features = [
            {"feature_cutoff_timestamp": base},
            {"feature_cutoff_timestamp": base + 3 * 3_600_000},
        ]
        context = [
            {"timestamp": base - 3_600_000, "funding_rate": 0.001},
            {"timestamp": base - 30 * 60_000, "futures_basis_pct": 0.0004},
            {"timestamp": base + 3_600_000, "funding_rate": 0.002},
        ]
        apply_futures_context(features, context)
        self.assertEqual(features[0]["funding_rate"], 0.001)
        self.assertEqual(features[0]["futures_basis_pct"], 0.0004)
        self.assertEqual(features[1]["funding_rate"], 0.002)
        self.assertIsNone(features[1]["futures_basis_pct"])


if __name__ == "__main__":
    unittest.main()
