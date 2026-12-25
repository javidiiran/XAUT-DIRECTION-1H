from research.run_minimum_indicator_study import (
    early_row, event_metric, first_per_event, load_events_strict, write_early_move_outputs,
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
        "event_windows": [
            {
                "event_id": "2026-12-01|PF_AUSD|up|1000",
                "move_start_ms": 1000, "first_2pct_ms": 2000, "first_5pct_ms": 3000,
                "window_start_ms": -3_599_000, "window_end_ms": 3000,
                "fetch_start_ms": -176_399_000, "fetch_end_ms": 43_203_000,
            },
            {
                "event_id": "2026-12-02|PF_BUSD|down|2000",
                "move_start_ms": 2000, "first_2pct_ms": 3000, "first_5pct_ms": 4000,
                "window_start_ms": -3_598_000, "window_end_ms": 4000,
                "fetch_start_ms": -176_398_000, "fetch_end_ms": 43_204_000,
            },
        ],
    }
    events = load_events_strict(report)
    assert [(x["symbol"], x["direction"], x["sample_type"]) for x in events] == [
        ("PF_AUSD", "up", "case"), ("PF_BUSD", "down", "case")
    ]



def test_early_move_export_tracks_first_half_percent_to_five_percent(tmp_path):
    import csv

    fields = [
        "event_id", "symbol", "direction", "timestamp_ms", "sample_type",
        "tehran_date", "daily_return_pct", "daily_open", "day_start_ms",
        "daily_directional_move_pct", "daily_directional_excursion_pct",
        "rvol_ratio",
    ]
    rows = []
    for ts, move, excursion, ratio in [
        (0, 0.1, 0.2, 0.8),
        (60_000, 0.6, 0.7, 1.1),
        (120_000, 1.8, 2.0, 1.4),
        (180_000, 4.5, 5.1, 1.8),
    ]:
        rows.append({
            "event_id": "event-a", "symbol": "PF_TESTUSD", "direction": "up",
            "timestamp_ms": ts, "sample_type": "case", "tehran_date": "2026-12-01",
            "daily_return_pct": "18", "daily_open": "100", "day_start_ms": "0",
            "daily_directional_move_pct": str(move),
            "daily_directional_excursion_pct": str(excursion),
            "rvol_ratio": str(ratio),
        })
    with (tmp_path / "ten_indicator_weighted_rows.csv").open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)

    result = write_early_move_outputs(tmp_path)
    assert result["events_total"] == 1
    assert result["events_complete"] == 1
    assert result["raw_early_rows"] == 4

    with (tmp_path / "event_early_move_0_5pct.csv").open(newline="") as handle:
        exported = list(csv.DictReader(handle))
    assert [row["early_window_phase"] for row in exported] == [
        "pre_move_60m", "move_0_2pct", "move_0_2pct", "move_2_5pct"
    ]

    with (tmp_path / "event_early_move_feature_stages.csv").open(newline="") as handle:
        stages = list(csv.DictReader(handle))
    rvol = [row for row in stages if row["feature"] == "rvol"]
    assert {row["stage"] for row in rvol} == {
        "pre_move_60m", "move_0_2pct", "move_2_5pct"
    }
