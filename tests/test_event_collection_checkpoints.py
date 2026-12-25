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
