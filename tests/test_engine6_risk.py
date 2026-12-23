from app.engine6_risk import RiskClassificationEngine
from app.models import MarketSnapshot, ScanEvent


def test_missing_market_depth_blocks_data_quality_gate():
    s = MarketSnapshot("PF_TESTUSD", 1000, price=10, bid=9.9, ask=10.1)
    r = RiskClassificationEngine().evaluate(s)
    assert r.values["data_quality_gate"] == "blocked"


def _event(symbol, net, path_direction, activity_ratio=2.5, flow=None, retrace=0.02):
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
            "activity": {"values": {"relative_volume": activity_ratio}},
            "order_flow": {"values": {"notional_imbalance": flow}},
            "derivatives": {"values": {"open_interest_change_fraction": None}},
        })


def test_already_moved_six_percent_can_still_qualify_for_continuation():
    engine = RiskClassificationEngine()
    candidate = engine._continuation_candidate(_event("PF_UP", 0.06, 1))
    assert candidate is not None
    assert candidate["eligible"] is True
    assert candidate["direction"] == "up"
    assert candidate["score_type"] == "heuristic_evidence_rank_not_probability"


def test_bearish_path_is_ranked_using_direction_relative_persistence():
    engine = RiskClassificationEngine()
    candidate = engine._continuation_candidate(_event("PF_DOWN", -0.07, -1))
    assert candidate is not None
    assert candidate["direction"] == "down"


def test_no_independent_confirmation_means_no_candidate():
    engine = RiskClassificationEngine()
    event = _event("PF_NONE", 0.08, 1, activity_ratio=None)
    candidate = engine._continuation_candidate(event)
    assert candidate is None


def test_rank_all_candidates_and_flag_top_five_indicator_leaders():
    events = []
    for i in range(8):
        event = _event(f"PF_{i}", 0.04 + i * 0.005, 1, activity_ratio=1.5 + i)
        event.evidence["continuation_candidate"] = {
            "eligible": True, "ranking_score": 50 + i, "direction": "up"
        }
        events.append(event)
    ranked = RiskClassificationEngine.rank_candidates(events)
    assert len(ranked) == 8
    assert ranked[0]["symbol"] == "PF_7"
    assert [x["market_rank"] for x in ranked] == list(range(1, 9))
    assert sum(x["top_five_indicator_leader"] for x in ranked) == 5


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
