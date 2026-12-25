from research import collect_event_bundle as events
from research import collect_microstructure_raw as micro


def test_event_checkpoints_are_isolated_by_event_and_signature(monkeypatch, tmp_path):
    monkeypatch.setattr(events, "OUT", tmp_path)
    a = events.event_checkpoint_path("2026-12-01|PF_A|up|100")
    b = events.event_checkpoint_path("2026-12-01|PF_A|up|200")
    assert a != b

    payload = {"signature": "sig-a", "event_id": "2026-12-01|PF_A|up|100",
               "analytics": {"trade-volume": {"1000": {"v": 1}}}}
    events.save_checkpoint(a, payload)
    assert events.load_checkpoint(a, "sig-a") == payload
    assert events.load_checkpoint(a, "sig-b") is None
    assert events.load_checkpoint(b, "sig-a") is None


def test_microstructure_partition_checkpoint_root_is_event_scoped(monkeypatch, tmp_path):
    monkeypatch.setattr(micro, "OUT", tmp_path)
    one = micro._checkpoint_path("PF_A", "00001_0_300000", tmp_path / "event-one")
    two = micro._checkpoint_path("PF_A", "00001_0_300000", tmp_path / "event-two")
    assert one != two
    assert "event-one" in str(one)
    assert "event-two" in str(two)


def test_event_signature_changes_when_window_changes():
    base = {
        "event_id": "day|PF_A|up|100", "symbol": "PF_A",
        "event_direction": "up", "fetch_start_ms": 1,
        "window_start_ms": 2, "move_start_ms": 3,
        "window_end_ms": 4, "fetch_end_ms": 5,
    }
    first = events._event_signature(base, "PF_XBTUSD")
    changed = {**base, "fetch_end_ms": 6}
    assert first != events._event_signature(changed, "PF_XBTUSD")


def test_all_events_get_first_pass_before_any_final_retry(capsys):
    events_list = [
        {"event_id": "event-good"},
        {"event_id": "event-needs-retry"},
        {"event_id": "event-transient-error"},
    ]
    calls = []
    attempts = {}

    def fake_collect(event, btc_symbol):
        event_id = event["event_id"]
        calls.append(event_id)
        attempts[event_id] = attempts.get(event_id, 0) + 1
        if event_id == "event-transient-error" and attempts[event_id] == 1:
            raise RuntimeError("temporary API failure")
        complete = event_id == "event-good" or attempts[event_id] > 1
        return {"event_id": event_id, "complete": complete, "coverage": {}}

    results, errors, deferred = events.collect_events_two_pass(
        events_list, "PF_XBTUSD", max_workers=1, collector_fn=fake_collect
    )

    assert calls == [
        "event-good", "event-needs-retry", "event-transient-error",
        "event-needs-retry", "event-transient-error",
    ]
    assert deferred == ["event-needs-retry", "event-transient-error"]
    assert results["event-good"]["complete"] is True
    assert results["event-needs-retry"]["complete"] is True
    assert results["event-transient-error"]["complete"] is True
    assert errors == {}
    import json
    progress_lines = [line for line in capsys.readouterr().out.splitlines() if "LIVE_EVENT_RESULT" in line]
    parsed = [json.loads(line[len("LIVE_EVENT_RESULT "):] if line.startswith("LIVE_EVENT_RESULT ") else line) for line in progress_lines]
    parsed = [{**x, "LIVE_EVENT_RESULT": x.get("LIVE_EVENT_RESULT", x.get("pass"))} for x in parsed]
    first_pass = [x for x in parsed if x.get("LIVE_EVENT_RESULT") == "first-pass"]
    retry_pass = [x for x in parsed if x.get("LIVE_EVENT_RESULT") == "final-retry"]
    assert [x["events_finished_this_pass"] for x in first_pass] == [1, 2, 3]
    assert all(x["events_in_pass"] == 3 for x in first_pass)
    assert [x["events_finished_this_pass"] for x in retry_pass] == [1, 2]
    assert all(x["events_in_pass"] == 2 for x in retry_pass)

def test_live_progress_snapshot_is_written_and_logged(monkeypatch, tmp_path, capsys):
    monkeypatch.setattr(events, "OUT", tmp_path)
    event = {"event_id": "progress-event", "symbol": "PF_A"}
    snapshot = events._emit_progress(event, "coin_analytics", "complete",
                                     metric="trade-volume", records=12)
    path = events.OUT / "checkpoints" / events._safe_id("progress-event") / "progress.json"
    import json
    stored = json.loads(path.read_text(encoding="utf-8"))
    output = capsys.readouterr().out
    assert stored["event_id"] == "progress-event"
    assert stored["stage"] == "coin_analytics"
    assert stored["metric"] == "trade-volume"
    assert stored["records"] == 12
    assert stored["updated_at_utc"]
    assert "LIVE_PROGRESS" in output
    assert snapshot == stored


def test_execution_validator_checks_checkpoint_coverage_and_event_timestamps(monkeypatch, tmp_path):
    import json

    monkeypatch.setattr(events, "OUT", tmp_path)
    event = {
        "event_id": "audit-event", "symbol": "PF_A", "fetch_start_ms": 100,
        "window_start_ms": 110, "move_start_ms": 120,
        "window_end_ms": 190, "fetch_end_ms": 200,
    }
    signature = events._event_signature(event, None)
    payload = {
        "signature": signature,
        "complete": True,
        "coverage": {
            "coin_analytics_complete": True,
            "btc_analytics_complete": True,
            "microstructure_complete": True,
            "btc_ohlcv_complete": True,
        },
        "analytics": {kind: {"150": {"value": 1}} for kind in events.analytics.ANALYTICS_TYPES},
        "btc_analytics": {},
        "microstructure": {"raw_trades": [[150]], "raw_orders": [[160]]},
        "btc_ohlcv": {"rows": []},
    }
    events.save_checkpoint(events.event_checkpoint_path(event["event_id"]), payload)

    valid = events.validate_event_collection([event], {event["event_id"]: payload}, {}, None)
    assert valid["passed"] is True
    assert valid["events_passed"] == 1

    payload["analytics"][events.analytics.ANALYTICS_TYPES[0]] = {"250": {"value": 1}}
    invalid = events.validate_event_collection([event], {event["event_id"]: payload}, {}, None)
    assert invalid["passed"] is False
    assert any("timestamp_out_of_event_window" in issue
               for issue in invalid["events"][event["event_id"]]["issues"])


def test_microstructure_bar_interval_is_explicit_and_shared_with_collector():
    from research import run_minimum_indicator_study as collector

    assert micro.BAR_MS == 300_000
    assert collector.BAR_MS == 300_000


def test_collector_gap_validation_uses_defined_five_minute_interval(monkeypatch):
    from research import run_minimum_indicator_study as collector

    class DummyClient:
        def __init__(self, *args, **kwargs):
            pass
        def __enter__(self):
            return self
        def __exit__(self, *args):
            return False

    monkeypatch.setattr(collector.httpx, "Client", DummyClient)
    monkeypatch.setattr(collector.base, "merge_windows", lambda windows: list(windows))
    monkeypatch.setattr(
        collector.base.core, "fetch_candles",
        lambda client, symbol, left, right: [
            {"time": 0}, {"time": 300_000}, {"time": 600_000}
        ],
    )
    monkeypatch.setattr(
        collector, "_collect_with_split",
        lambda fetch, left, right, symbol, label: ([], {"pages": 0, "split_retries": 0}, []),
    )
    monkeypatch.setattr(collector, "fetch_open_interest_series", lambda client, symbol, windows: ({}, {"more": False}))
    monkeypatch.setattr(collector.base, "aggregate_trades", lambda rows: {})
    monkeypatch.setattr(collector.base, "aggregate_orders", lambda rows: {})

    result = collector.fetch_symbol_data_complete(
        "PF_TEST", [(0, 600_000)], trade_windows=[], oi_windows=[],
        include_raw_records=True,
    )
    assert result[4]["candle_gaps_over_5m"] == 0


def test_shared_btc_collection_merges_overlapping_windows_and_fans_out(monkeypatch, tmp_path):
    import json
    from research import collect_event_bundle as events

    monkeypatch.setattr(events, "OUT", tmp_path)
    event_list = [
        {"event_id": "e1", "symbol": "PF_A", "fetch_start_ms": 100,
         "window_start_ms": 150, "move_start_ms": 160, "window_end_ms": 300,
         "fetch_end_ms": 350},
        {"event_id": "e2", "symbol": "PF_B", "fetch_start_ms": 200,
         "window_start_ms": 250, "move_start_ms": 260, "window_end_ms": 400,
         "fetch_end_ms": 450},
    ]
    calls = []

    class DummyClient:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False

    monkeypatch.setattr(events.httpx, "Client", DummyClient)

    def fake_fetch(client, symbol, kind, left, right):
        calls.append((symbol, kind, left, right))
        return ({left: {"metric": kind}}, {
            "pages": 1, "points": 1, "truncated": False, "error": None,
        })

    monkeypatch.setattr(events.analytics, "fetch_analytics_series", fake_fetch)
    monkeypatch.setattr(
        events.micro, "fetch_btc_context",
        lambda symbol, items: (
            [{"event_id": item["event_id"], "timestamp_ms": item["fetch_start_ms"]}
             for item in items],
            {item["event_id"]: {"complete": True, "candles": 1, "gaps_over_5m": 0}
             for item in items},
        ),
    )

    first = events.prepare_shared_btc_checkpoints(event_list, "PF_XBTUSD")
    assert first["shared_windows"] == 1
    assert len(calls) == len(events.analytics.ANALYTICS_TYPES)
    assert all(call[2:] == (100, 400) for call in calls)

    for item in event_list:
        cached = events.load_checkpoint(
            events.event_checkpoint_path(item["event_id"]),
            events._event_signature(item, "PF_XBTUSD"),
        )
        assert cached is not None
        assert set(cached["btc_analytics"]) == set(events.analytics.ANALYTICS_TYPES)
        assert cached["btc_ohlcv"]["coverage"][item["event_id"]]["complete"] is True
        assert [row["event_id"] for row in cached["btc_ohlcv"]["rows"]] == [item["event_id"]]

    second = events.prepare_shared_btc_checkpoints(event_list, "PF_XBTUSD")
    assert len(calls) == len(events.analytics.ANALYTICS_TYPES)
    assert second["metrics_complete"] == len(events.analytics.ANALYTICS_TYPES)


def test_shared_coin_analytics_and_microstructure_are_collected_once_per_symbol(monkeypatch, tmp_path):
    from research import collect_event_bundle as events

    monkeypatch.setattr(events, "OUT", tmp_path)
    event_list = [
        {"event_id": "coin-e1", "symbol": "PF_A", "fetch_start_ms": 100,
         "window_start_ms": 150, "move_start_ms": 160, "window_end_ms": 300,
         "fetch_end_ms": 350},
        {"event_id": "coin-e2", "symbol": "PF_A", "fetch_start_ms": 200,
         "window_start_ms": 250, "move_start_ms": 260, "window_end_ms": 400,
         "fetch_end_ms": 450},
    ]
    analytics_calls = []
    micro_calls = []

    class DummyClient:
        def __init__(self, *args, **kwargs): pass
        def __enter__(self): return self
        def __exit__(self, *args): return False

    monkeypatch.setattr(events.httpx, "Client", DummyClient)

    def fake_analytics(client, symbol, kind, left, right):
        analytics_calls.append((symbol, kind, left, right))
        return ({100: {"v": 1}, 200: {"v": 2}, 300: {"v": 3}, 400: {"v": 4}},
                {"pages": 1, "points": 4, "truncated": False, "error": None})

    monkeypatch.setattr(events.analytics, "fetch_analytics_series", fake_analytics)

    def fake_micro(symbol, candle_windows, trade_windows, oi_windows, checkpoint_root=None):
        micro_calls.append((symbol, candle_windows, trade_windows, oi_windows, checkpoint_root))
        return (
            symbol,
            [{"time": ts, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 1}
             for ts in (100, 200, 300, 400, 450)],
            {ts: {"count": 1} for ts in (150, 250, 300, 400)},
            {ts: {"count": 1} for ts in (150, 250, 300, 400)},
            {"partitions_failed": 0, "execution_truncated": False,
             "order_truncated": False, "open_interest_error": None,
             "open_interest_more": False, "candle_gaps_over_5m": 0,
             "partitions_total": 1, "checkpoint_hits": 0,
             "_oi_series": {ts: {"oi": 1} for ts in (100, 200, 300, 400)}},
            [[150, "buy", 1, 10], [250, "sell", 1, 11], [400, "buy", 1, 12]],
            [[150, "add", "buy", 1, 10], [250, "cancel", "sell", 1, 11],
             [400, "add", "buy", 1, 12]],
        )

    monkeypatch.setattr(events.micro, "_fetch_symbol_with_checkpoint", fake_micro)
    summary = events.prepare_shared_coin_and_micro_checkpoints(event_list, "PF_XBTUSD")

    assert len(analytics_calls) == len(events.analytics.ANALYTICS_TYPES)
    assert all(call[2:] == (100, 400) for call in analytics_calls)
    assert len(micro_calls) == 1
    assert summary["microstructure_symbols_collected"] == 1

    first = events.load_checkpoint(
        events.event_checkpoint_path("coin-e1"),
        events._event_signature(event_list[0], "PF_XBTUSD"),
    )
    second = events.load_checkpoint(
        events.event_checkpoint_path("coin-e2"),
        events._event_signature(event_list[1], "PF_XBTUSD"),
    )
    assert set(first["analytics"]["trade-volume"]) == {"100", "200", "300"}
    assert set(second["analytics"]["trade-volume"]) == {"200", "300", "400"}
    assert [row["time"] for row in first["microstructure"]["candles"]] == [100, 200, 300]
    assert [row["time"] for row in second["microstructure"]["candles"]] == [200, 300, 400]
    assert set(first["microstructure"]["trades"]) == {"150", "250", "300"}
    assert set(second["microstructure"]["trades"]) == {"250", "300", "400"}
    assert [row[0] for row in first["microstructure"]["raw_trades"]] == [150, 250]
    assert [row[0] for row in second["microstructure"]["raw_trades"]] == [250, 400]

    # Re-running reuses shared metric range checkpoints and event-level data.
    events.prepare_shared_coin_and_micro_checkpoints(event_list, "PF_XBTUSD")
    assert len(analytics_calls) == len(events.analytics.ANALYTICS_TYPES)
    assert len(micro_calls) == 1
