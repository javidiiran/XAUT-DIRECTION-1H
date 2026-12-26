from research.run_compact_event_indicator_timeline import (
    NAMES, merge_windows, pct_change, summarize_direction, snapshot_window,
)
from research.discover_daily_movers import find_early_window


def test_snapshot_collection_windows_merge_without_extra_sampling_points():
    assert merge_windows([(0, 10), (8, 20), (30, 40)]) == [(0, 20), (30, 40)]


def test_percent_change_uses_10h_snapshot_as_baseline():
    assert abs(pct_change(10, 12) - 20) < 1e-9
    assert pct_change(0, 12) is None
    assert pct_change(None, 12) is None


def test_pump_and_dump_indicator_analysis_are_separate_and_event_based():
    events = [
        {"direction": "up", "cvd_absolute_change_vs_10h": 4,
         "cvd_percent_change_vs_10h": 40},
        {"direction": "up", "cvd_absolute_change_vs_10h": 2,
         "cvd_percent_change_vs_10h": 20},
        {"direction": "down", "cvd_absolute_change_vs_10h": -3,
         "cvd_percent_change_vs_10h": -30},
    ]
    pump = summarize_direction(events, "up")
    dump = summarize_direction(events, "down")
    pump_cvd = next(x for x in pump if x["indicator"] == "cvd")
    dump_cvd = next(x for x in dump if x["indicator"] == "cvd")
    assert pump_cvd["events_total"] == 2
    assert pump_cvd["median_absolute_change"] == 3
    assert dump_cvd["events_total"] == 1
    assert dump_cvd["median_absolute_change"] == -3


def test_each_discovered_event_stops_at_3_percent_from_its_move_anchor():
    case = {
        "event_direction": "up", "daily_open": 100,
        "day_start_ms": 0, "day_end_ms": 100_000_000,
    }
    candles = [
        {"time": 0, "open": 100, "high": 100.2, "low": 99.9, "close": 100, "volume": 1},
        {"time": 300_000, "open": 100.2, "high": 100.8, "low": 100.1, "close": 100.7, "volume": 1},
        {"time": 600_000, "open": 100.7, "high": 102.0, "low": 100.6, "close": 101.8, "volume": 1},
        {"time": 900_000, "open": 101.8, "high": 103.3, "low": 101.7, "close": 103.1, "volume": 1},
    ]
    window = find_early_window(case, candles)
    assert window["move_start_ms"] == 300_000
    assert window["move_anchor_price"] == 100.2
    assert window["first_3pct_ms"] == 900_000
    assert "first_5pct_ms" not in window


def test_indicator_snapshot_timestamp_is_at_completed_five_minute_bar_close():
    from research.run_compact_event_indicator_timeline import BAR, features

    candles = []
    for i in range(121):
        close = 100.0 + i * 0.01
        candles.append({
            "time": i * BAR, "open": close - 0.01,
            "high": close + 0.02, "low": close - 0.02,
            "close": close, "volume": 10.0,
        })
    rows = features(candles, [], [], 1)
    assert len(rows) == 1
    assert rows[0]["timestamp_ms"] == candles[-1]["time"] + BAR



def test_each_event_fetches_only_two_independent_ten_hour_snapshot_windows():
    from research.run_compact_event_indicator_timeline import BAR

    before = 50 * BAR + 12345
    left, right = snapshot_window(before)
    latest_completed_open = (before // BAR) * BAR - BAR
    assert right == latest_completed_open + BAR
    assert right - left == 121 * BAR
    assert left == latest_completed_open - 120 * BAR


def test_study_has_exactly_the_ten_requested_indicators():
    assert len(NAMES) == 10
    assert set(NAMES) == {
        "large_trade_volume", "cvd", "order_book_imbalance",
        "liquidity_pulling", "buy_sell_volume_ratio", "trade_count_delta",
        "rvol", "open_interest_delta", "vpin", "atr_expansion",
    }


def test_spot_hourly_snapshot_uses_only_completed_bars_and_marks_missing_microstructure():
    from research.run_spot_two_snapshot_comparison import snapshot, BAR, NAMES

    candles = []
    start = 1_700_000_000_000
    for i in range(12):
        candles.append({
            "time": start + i * BAR, "open": 100+i, "high": 102+i,
            "low": 99+i, "close": 101+i, "volume": 10+i, "count": 20+i,
        })
    target = start + 11 * BAR + 30_000
    result = snapshot(candles, target)
    assert result is not None
    assert result["actual_timestamp_ms"] == start + 11 * BAR
    assert result["trade_count_delta"] is not None
    assert result["rvol"] is not None
    assert result["atr_expansion"] is not None
    assert all(result[name] is None for name in NAMES if name not in
               ("trade_count_delta", "rvol", "atr_expansion"))



def test_one_indicator_calculation_failure_does_not_discard_other_indicators():
    import json
    from research.run_compact_event_indicator_timeline import BAR, features

    candles = []
    for i in range(121):
        close = 100.0 + i * 0.01
        candles.append({
            "time": i * BAR, "open": close - 0.01,
            "high": close + 0.02, "low": close - 0.02,
            "close": close, "volume": 10.0,
        })
    candles[-1]["volume"] = "bad-volume"
    rows = features(candles, [], [], 1)
    assert len(rows) == 1
    assert rows[0]["rvol"] is None
    assert rows[0]["atr_expansion"] is not None
    errors = json.loads(rows[0]["indicator_errors"])
    assert "rvol" in errors
    assert "atr_expansion" not in errors


def test_event_delta_is_derived_in_memory_from_only_two_values_per_indicator():
    from research.run_compact_event_indicator_timeline import event_delta_from_rows

    before = {"event_id": "e1", "symbol": "PF_XBTUSD", "direction": "up",
              **{name: 2.0 for name in NAMES}}
    after = {"event_id": "e1", "symbol": "PF_XBTUSD", "direction": "up",
             **{name: 4.0 for name in NAMES}}
    delta = event_delta_from_rows([before, after])
    assert len([key for key in before if key in NAMES]) == 10
    percent_names = {
        "large_trade_volume", "buy_sell_volume_ratio", "rvol", "vpin", "atr_expansion",
    }
    for name in NAMES:
        assert delta[name + "_absolute_change_vs_10h"] == 2.0
        expected = 100.0 if name in percent_names else None
        assert delta[name + "_percent_change_vs_10h"] == expected
    assert not any(key.endswith(("_absolute_change_vs_10h", "_percent_change_vs_10h"))
                   for key in before)



def test_motor3_merge_rejects_stale_or_incomplete_event_checkpoints():
    from research.run_motor3_shards import valid_checkpoint_rows

    rows = []
    for snapshot in ("10h_before_main_move", "when_move_reaches_3pct"):
        rows.append({
            "study_version": "4", "event_id": "current-event",
            "direction": "up", "snapshot": snapshot,
            **{name: None for name in NAMES},
        })
    assert valid_checkpoint_rows(rows, "current-event", "up")
    assert not valid_checkpoint_rows(rows, "stale-event", "up")
    assert not valid_checkpoint_rows(rows, "current-event", "down")
    assert not valid_checkpoint_rows(rows[:1], "current-event", "up")
    old_version = [dict(row, study_version="3") for row in rows]
    assert not valid_checkpoint_rows(old_version, "current-event", "up")



def test_truncated_kraken_feeds_are_excluded_and_get_specific_missing_reasons():
    import json
    from research.run_compact_event_indicator_timeline import apply_feed_quality

    snapshot = {name: 1.0 for name in NAMES}
    snapshot["indicator_errors"] = "{}"
    state = {
        "trade_status": "ok", "trade_truncated": False,
        "order_status": "ok", "order_truncated": True,
        "open_interest_status": "empty_response",
    }
    result = apply_feed_quality(snapshot, state)
    assert result["cvd"] == 1.0
    assert result["rvol"] == 1.0
    assert result["order_book_imbalance"] is None
    assert result["liquidity_pulling"] is None
    assert result["open_interest_delta"] is None
    errors = json.loads(result["indicator_errors"])
    assert "truncated" in errors["order_book_imbalance"]
    assert "empty_response" in errors["open_interest_delta"]



def test_motor3_merge_reads_direction_specific_completed_event_counts():
    from research.run_motor3_shards import completed_event_count

    report = {
        "pump_events_with_two_snapshots": 154,
        "dump_events_with_two_snapshots": 195,
        "events_with_two_snapshots_completed": 349,
    }
    assert completed_event_count(report, "up") == 154
    assert completed_event_count(report, "down") == 195
    assert completed_event_count({"events_with_two_snapshots_completed": 7}, "up") == 7



def test_motor3_merge_removes_stale_merged_csvs_but_preserves_other_files(tmp_path):
    from research.run_motor3_shards import reset_merged_directory

    output = tmp_path / "pump"
    output.mkdir()
    stale = output / "stale-event.csv"
    manifest = output / "keep.json"
    stale.write_text("old", encoding="utf-8")
    manifest.write_text("checkpoint", encoding="utf-8")

    reset_merged_directory(output)

    assert not stale.exists()
    assert manifest.read_text(encoding="utf-8") == "checkpoint"



def test_percent_change_is_not_calculated_for_signed_indicators():
    from research.run_compact_event_indicator_timeline import event_delta_from_rows
    from research.run_motor3_shards import indicator_percent_change

    before = {"event_id": "e1", "symbol": "PF_XBTUSD", "direction": "up",
              **{name: 2.0 for name in NAMES}}
    after = {"event_id": "e1", "symbol": "PF_XBTUSD", "direction": "up",
             **{name: 4.0 for name in NAMES}}
    before.update({"cvd": -10.0, "trade_count_delta": -4.0,
                   "order_book_imbalance": -0.5, "liquidity_pulling": -0.2})
    after.update({"cvd": -5.0, "trade_count_delta": -2.0,
                  "order_book_imbalance": 0.5, "liquidity_pulling": 0.2})
    delta = event_delta_from_rows([before, after])

    assert delta["cvd_percent_change_vs_10h"] is None
    assert delta["trade_count_delta_percent_change_vs_10h"] is None
    assert delta["order_book_imbalance_percent_change_vs_10h"] is None
    assert delta["liquidity_pulling_percent_change_vs_10h"] is None
    assert delta["buy_sell_volume_ratio_percent_change_vs_10h"] == 100.0
    assert indicator_percent_change("cvd", -10.0, -5.0) is None
    assert indicator_percent_change("rvol", 2.0, 3.0) == 50.0



def test_motor3_accepts_explicit_discovery_exclusions_but_rejects_collection_gaps():
    from research.run_motor3_shards import shard_collection_execution_complete

    partial_but_accounted = {
        "status": "partial",
        "qualifying_events_total": 350,
        "events_with_valid_two_snapshot_windows": 349,
        "events_with_two_snapshots_completed": 349,
        "records_completed": 698,
        "motor3_shard_failures": [],
        "coverage": {str(i): {} for i in range(350)},
    }
    assert shard_collection_execution_complete(partial_but_accounted)

    collection_gap = dict(partial_but_accounted)
    collection_gap["events_with_two_snapshots_completed"] = 348
    collection_gap["records_completed"] = 696
    assert not shard_collection_execution_complete(collection_gap)

    missing_event_manifest = dict(partial_but_accounted)
    missing_event_manifest["coverage"] = {str(i): {} for i in range(349)}
    assert not shard_collection_execution_complete(missing_event_manifest)
