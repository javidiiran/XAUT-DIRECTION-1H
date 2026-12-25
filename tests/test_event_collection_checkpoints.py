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
