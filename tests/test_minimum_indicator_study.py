from research.run_minimum_indicator_study import (
    early_row, event_metric, first_per_event, load_events_strict,
)


def test_first_per_event_keeps_first_qualifying_timestamp():
    rows = [
        {"event_id": "a", "timestamp_ms": 200, "ok": True},
        {"event_id": "a", "timestamp_ms": 100, "ok": False},
        {"event_id": "a", "timestamp_ms": 150, "ok": True},
        {"event_id": "b", "timestamp_ms": 50, "ok": True},
    ]
    selected = first_per_event(rows, lambda row: row["ok"])
    assert {row["event_id"]: row["timestamp_ms"] for row in selected} == {
        "a": 150, "b": 50
    }


def test_event_metric_uses_events_not_repeated_rows():
    baseline = [
        {"event_id": "a", "hit_12h": True},
        {"event_id": "b", "hit_12h": False},
        {"event_id": "c", "hit_12h": True},
        {"event_id": "d", "hit_12h": False},
    ]
    signals = [baseline[0], baseline[1]]
    metrics = event_metric(signals, baseline)
    assert metrics["signals"] == 2
    assert metrics["hits"] == 1
    assert metrics["precision"] == 0.5
    assert metrics["recall"] == 0.5
    assert metrics["lift"] == 1.0


def test_early_stage_excludes_deep_countermoves_and_extended_moves():
    assert early_row({"initial_move_stage": "counter_move", "directional_move_3h": -0.01})
    assert not early_row({"initial_move_stage": "counter_move", "directional_move_3h": -0.03})
    assert early_row({"initial_move_stage": "2_5pct", "directional_move_3h": 0.04})
    assert not early_row({"initial_move_stage": "over_5pct", "directional_move_3h": 0.07})


def test_incomplete_discovery_artifact_is_rejected():
    try:
        load_events_strict({"matched_quiet_controls": []})
    except RuntimeError as exc:
        assert "no daily_all_up_cases" in str(exc)
    else:
        raise AssertionError("Incomplete source artifact must be rejected")


def test_complete_discovery_artifact_keeps_up_and_down_cases_separate():
    report = {
        "daily_all_up_cases": [
            {"symbol": "PF_AUSD", "event_time_ms": 1_000, "tehran_date": "2026-12-01"}
        ],
        "daily_all_down_cases": [
            {"symbol": "PF_BUSD", "event_time_ms": 2_000, "tehran_date": "2026-12-02"}
        ],
        "matched_quiet_controls": [],
    }
    events = load_events_strict(report)
    assert [(x["symbol"], x["direction"], x["sample_type"]) for x in events] == [
        ("PF_AUSD", "up", "case"), ("PF_BUSD", "down", "case")
    ]
