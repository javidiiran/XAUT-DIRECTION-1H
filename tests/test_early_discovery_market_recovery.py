from app.engine6_risk import RiskClassificationEngine


def test_extreme_bullish_market_blocks_only_dump_direction():
    allowed, reason = RiskClassificationEngine._market_regime_allows(
        {"available": True, "btc_trend_score": 0.80, "btc_trend": "bullish"}, 1
    )
    assert allowed is True
    allowed, reason = RiskClassificationEngine._market_regime_allows(
        {"available": True, "btc_trend_score": 0.80, "btc_trend": "bullish"}, -1
    )
    assert allowed is False
    assert reason == "extremely_bullish_market_blocks_dump"


def test_extreme_bearish_market_blocks_only_pump_direction():
    allowed, _ = RiskClassificationEngine._market_regime_allows(
        {"available": True, "btc_trend_score": -0.82, "btc_trend": "bearish"}, 1
    )
    assert allowed is False
    allowed, _ = RiskClassificationEngine._market_regime_allows(
        {"available": True, "btc_trend_score": -0.82, "btc_trend": "bearish"}, -1
    )
    assert allowed is True


def test_neutral_market_allows_both_directions():
    context = {"available": True, "btc_trend_score": 0.05, "btc_trend": "neutral"}
    assert RiskClassificationEngine._market_regime_allows(context, 1)[0] is True
    assert RiskClassificationEngine._market_regime_allows(context, -1)[0] is True


def test_correction_recovery_is_prioritized_only_with_same_direction_recovery():
    metrics = {
        "3h": {
            "net_return": 0.065, "retracement_fraction": 0.12,
            "signed_persistence": 0.42, "path_efficiency": 0.38, "direction": 1,
        }
    }
    result = RiskClassificationEngine._correction_recovery_path(metrics, 1)
    assert result is not None
    assert result[1] == "3h"
    assert RiskClassificationEngine._correction_recovery_path(metrics, -1) is None


def test_shallow_pullback_does_not_get_correction_recovery_priority():
    metrics = {
        "3h": {
            "net_return": 0.065, "retracement_fraction": 0.025,
            "signed_persistence": 0.42, "path_efficiency": 0.38, "direction": 1,
        }
    }
    assert RiskClassificationEngine._correction_recovery_path(metrics, 1) is None


def test_flow_family_uses_cvd_and_directional_buy_sell_ratio():
    values = {
        "aggressive_buy_qty": 900.0, "aggressive_sell_qty": 100.0,
        "buy_notional": 90000.0, "sell_notional": 10000.0,
        "notional_imbalance": 0.80,
    }
    pump_score = RiskClassificationEngine._flow_family(values, 1)
    dump_score = RiskClassificationEngine._flow_family(values, -1)
    assert pump_score is not None and dump_score is not None
    assert pump_score > dump_score

    
def test_two_directional_flow_confirmations_do_not_require_oi_or_l2():
    values = {
        "aggressive_buy_qty": 800.0, "aggressive_sell_qty": 200.0,
        "buy_notional": 80000.0, "sell_notional": 20000.0,
    }
    count, details = RiskClassificationEngine._directional_flow_confirmations(values, 1)
    assert count == 1
    assert details == {"taker_trade_flow": True}


def test_single_directional_flow_measurement_is_not_enough():
    values = {"aggressive_buy_qty": 900.0, "aggressive_sell_qty": 100.0}
    count, details = RiskClassificationEngine._directional_flow_confirmations(values, 1)
    assert count == 1
    assert details == {"taker_trade_flow": True}


def test_flow_confirmations_are_direction_specific():
    values = {
        "aggressive_buy_qty": 800.0, "aggressive_sell_qty": 200.0,
        "buy_notional": 80000.0, "sell_notional": 20000.0,
        "notional_imbalance": 0.60,
    }
    pump_count, _ = RiskClassificationEngine._directional_flow_confirmations(values, 1)
    dump_count, _ = RiskClassificationEngine._directional_flow_confirmations(values, -1)
    assert pump_count == 1
    assert dump_count == 0



def test_checksum_valid_ofi_is_a_separate_confirmation_family():
    values = {
        "aggressive_buy_qty": 800.0, "aggressive_sell_qty": 200.0,
        "buy_notional": 80000.0, "sell_notional": 20000.0,
        "notional_imbalance": 0.60, "ofi": 0.35,
    }
    count, details = RiskClassificationEngine._directional_flow_confirmations(values, 1)
    assert count == 2
    assert details == {"taker_trade_flow": True, "checksum_valid_ofi": True}


def test_correlated_taker_metrics_cannot_outvote_a_bearish_trade_flow():
    values = {
        "aggressive_buy_qty": 400.0, "aggressive_sell_qty": 600.0,
        "buy_notional": 40000.0, "sell_notional": 60000.0,
        "notional_imbalance": -0.20,
    }
    count, details = RiskClassificationEngine._directional_flow_confirmations(values, 1)
    assert count == 0
    assert details == {"taker_trade_flow": False}
