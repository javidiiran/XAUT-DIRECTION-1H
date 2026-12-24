from app.history import HistoryStore


def test_alert_cooldown_survives_history_store_reopen(tmp_path):
    path = tmp_path / "history.sqlite3"
    store = HistoryStore(path)
    assert store.alert_due("PF_TEST", "up", 1_000_000, 60_000)
    store.record_alert_sent("PF_TEST", "up", 1_000_000)

    reopened = HistoryStore(path)
    assert not reopened.alert_due("PF_TEST", "up", 1_030_000, 60_000)
    assert reopened.alert_due("PF_TEST", "up", 1_060_000, 60_000)
    assert reopened.alert_due("PF_TEST", "down", 1_030_000, 60_000)
