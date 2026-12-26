from app.engine6_risk import RiskClassificationEngine
from app.models import MarketSnapshot, ScanEvent


def test_missing_market_depth_is_degraded_not_hard_blocked():
    s = MarketSnapshot("PF_TESTUSD", 1000, price=10, bid=9.99, ask=10.01,
        source_status={"trades": "ok", "orderbook": "stream_ok_checksum_valid", "stream_status": "connected"})
    r = RiskClassificationEngine().evaluate(s)
    assert r.values["data_quality_gate"] == "degraded"


def _event(symbol, net, path_direction, activity_ratio=2.5, flow=None, retrace=0.02, oi=0.04):
    return ScanEvent(
        symbol=symbol, timestamp_ms=1000, direction="undetermined",
        event_class="monitoring", activity_score=None, flow_score=None,
        derivatives_context={}, persistence_score=None, risk_score=0,
        evidence={
            "risk": {"values": {"data_quality_gate": "usable"}},
            "gradual_move": {"values": {"path_metrics": {
                "3h": {"net_return": net, "signed_persistence": 0.8 if path_direction > 0 else -0.8,
                       "path_efficiency": 0.7, "retracement_fraction": retrace,
                       "direction": path_direction}
            }}},
            "activity": {"values": {"relative_volume": activity_ratio,
                "relative_trade_count": activity_ratio,
                "relative_volume_30s": activity_ratio,
                "volume_robust_z_30s": 4.0}},
            "order_flow": {"values": {"notional_imbalance": flow,
                "ofi": (1 if path_direction > 0 else -1) if flow is not None else None}},
            "derivatives": {"values": {"open_interest_change_fraction": oi}},
        })


def test_six_percent_initial_move_can_still_be_an_eligible_developing_candidate():
    engine = RiskClassificationEngine()
    candidate = engine._continuation_candidate(_event("PF_UP", 0.06, 1, flow=0.65))
    assert candidate is not None
    assert candidate["initial_move_pct"] == 6.0


def test_bearish_path_is_ranked_using_direction_relative_persistence():
    engine = RiskClassificationEngine()
    candidate = engine._continuation_candidate(_event("PF_DOWN", -0.007, -1, flow=-0.65))
    assert candidate is not None
    assert candidate["direction"] == "down"


def test_no_independent_confirmation_means_no_candidate():
    engine = RiskClassificationEngine()
    event = _event("PF_NONE", 0.08, 1, activity_ratio=None)
    candidate = engine._continuation_candidate(event)
    assert candidate is None


def test_rank_keeps_all_qualified_candidates_and_marks_top_ten():
    events = []
    for i in range(14):
        event = _event(f"PF_{i}", 0.01, 1, activity_ratio=3.0)
        event.evidence["continuation_candidate"] = {
            "eligible": True, "ranking_score": 50 + i, "direction": "up"
        }
        events.append(event)
    ranked = RiskClassificationEngine.rank_candidates(events)
    assert len(ranked) == 14
    assert ranked[0]["symbol"] == "PF_13"
    assert [x["directional_market_rank"] for x in ranked] == list(range(1, 15))
    assert sum(x["top_ten_daily_leader"] for x in ranked) == 10
    down = _event("PF_SHORT", -0.001, -1, flow=-0.65)
    down.evidence["continuation_candidate"] = {
        "eligible": True, "ranking_score": 80, "direction": "down"
    }
    mixed = RiskClassificationEngine.rank_candidates(events + [down])
    assert sum(x["direction"] == "up" for x in mixed) == 14
    assert sum(x["direction"] == "down" for x in mixed) == 1


def test_pre_move_candidate_uses_activity_and_directional_orderflow_without_large_price_move():
    engine = RiskClassificationEngine()
    event = _event("PF_PREMOVE", 0.003, 1, activity_ratio=3.0, flow=0.65, retrace=0.0)
    candidate = engine._continuation_candidate(event)
    assert candidate is not None
    assert candidate["candidate_stage"] == "pre_move_pressure"
    assert candidate["direction"] == "up"


def test_no_candidate_without_directional_flow_before_price_expansion():
    engine = RiskClassificationEngine()
    event = _event("PF_NO_DIRECTION", 0.001, 1, activity_ratio=3.0, flow=None, retrace=0.0)
    assert engine._continuation_candidate(event) is None


def test_btc_regime_adjusts_directional_score_without_hard_veto():
    engine = RiskClassificationEngine()
    bearish_btc = {
        "available": True, "btc_trend": "bearish", "btc_trend_score": -0.8,
        "btc_return_15m": -0.004, "btc_return_1h": -0.02,
        "btc_return_4h": -0.04, "btc_return_12h": -0.05,
        "btc_beta_12h": 1.2, "btc_correlation_12h": 0.8,
        "relative_strength_residual_1h": 0.01,
    }
    up_score, up_details = engine._btc_family(bearish_btc, 1)
    down_score, down_details = engine._btc_family(bearish_btc, -1)
    assert up_score < down_score
    assert up_details["hard_veto"] is False
    assert down_details["btc_trend"] == "bearish"


def test_btc_context_missing_does_not_create_fake_confirmation():
    score, details = RiskClassificationEngine._btc_family({"available": False}, 1)
    assert score is None
    assert details["status"] == "unavailable"


def test_btc_wide_activity_is_discounted_in_coin_specific_participation_score():
    values = {"relative_volume": 3.0, "relative_trade_count": 3.0}
    standalone = RiskClassificationEngine._activity_family(values)
    btc_wide = RiskClassificationEngine._activity_family(
        values, {"btc_relative_volume_1m": 3.0}
    )
    assert btc_wide < standalone


def test_btc_taker_flow_changes_market_context_directional_score():
    context = {
        "available": True, "btc_trend": "neutral", "btc_trend_score": 0.0,
        "btc_return_1h": 0.0, "btc_beta_12h": 1.0, "btc_correlation_12h": 0.7,
        "btc_taker_notional_imbalance": -0.8,
    }
    long_score, _ = RiskClassificationEngine._btc_family(context, 1)
    short_score, _ = RiskClassificationEngine._btc_family(context, -1)
    assert short_score > long_score



def test_material_liquidation_flow_adds_directional_confirmation():
    base = {
        "notional_imbalance": 0.0,
        "buy_notional": 1000.0,
        "sell_notional": 1000.0,
        "liquidation_buy_notional": 180.0,
        "liquidation_sell_notional": 0.0,
    }
    long_score = RiskClassificationEngine._flow_family(base, 1)
    short_score = RiskClassificationEngine._flow_family(base, -1)
    assert long_score > short_score


def test_allows_directional_initial_move_up_to_five_percent():
    engine = RiskClassificationEngine()
    event = _event("PF_EARLY", 0.045, 1, activity_ratio=3.0, flow=0.65, retrace=0.0)
    candidate = engine._continuation_candidate(event)
    assert candidate is not None
    assert candidate["initial_move_pct"] == 4.5
    assert candidate["candidate_stage"] == "developing_move"


def test_allows_directional_initial_move_above_five_percent_without_excessive_counter_move():
    engine = RiskClassificationEngine()
    event = _event("PF_LATE", 0.061, 1, activity_ratio=3.0, flow=0.65, retrace=0.0)
    candidate = engine._continuation_candidate(event)
    assert candidate is not None
    assert candidate["initial_move_pct"] == 6.1
    assert candidate["entry_window_max_initial_move_pct"] is None


def test_rejects_counter_move_worse_than_two_percent():
    engine = RiskClassificationEngine()
    event = _event("PF_COUNTER", -0.021, 1, activity_ratio=3.0, flow=0.65, retrace=0.0)
    assert engine._continuation_candidate(event) is None


def test_activity_and_taker_flow_are_core_families_when_oi_and_ofi_are_unavailable():
    engine = RiskClassificationEngine()
    event = _event("PF_TWO_FAMILIES", 0.003, 1, activity_ratio=3.0, flow=0.65, retrace=0.0, oi=None)
    event.evidence["order_flow"]["values"]["ofi"] = None
    candidate = engine._continuation_candidate(event)
    assert candidate is not None
    assert candidate["independent_confirmation_families"] == 2
    assert candidate["directional_confirmation_policy"] == (
        "activity_plus_directional_taker_trade_flow; "
        "checksum_valid_OFI_is_optional_independent_corroboration"
    )


def test_counter_move_is_not_a_started_early_candidate():
    engine = RiskClassificationEngine()
    event = _event("PF_COUNTER_ONLY", -0.003, 1, activity_ratio=3.0, flow=0.65, retrace=0.0)
    assert engine._continuation_candidate(event) is None


def test_zero_price_expansion_can_qualify_as_pre_move_pressure():
    engine = RiskClassificationEngine()
    event = _event("PF_ZERO_MOVE", 0.0, 1, activity_ratio=3.0, flow=0.65, retrace=0.0)
    candidate = engine._continuation_candidate(event)
    assert candidate is not None
    assert candidate["candidate_stage"] == "pre_move_pressure"
    assert candidate["move_already_started"] is False
    assert candidate["pre_main_move_only"] is True


def test_missing_price_path_history_is_not_treated_as_zero_move():
    engine = RiskClassificationEngine()
    event = _event("PF_NO_PATH", 0.0, 1, activity_ratio=3.0, flow=0.65, retrace=0.0)
    event.evidence["gradual_move"]["values"]["path_metrics"] = {}
    assert engine._continuation_candidate(event) is None
    assert any(item["reason"] == "price_path_history_unavailable"
               for item in event.evidence["candidate_rejection_diagnostics"])
