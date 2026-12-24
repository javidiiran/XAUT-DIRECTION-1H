from datetime import datetime
from zoneinfo import ZoneInfo

from app.memory_history import MemoryHistoryStore
from app.models import MarketSnapshot


def test_memory_history_keeps_recent_candles_and_snapshot_context():
    store = MemoryHistoryStore(candle_limits={"5m": 3})
    snapshot = MarketSnapshot(
        symbol="PF_TEST", timestamp_ms=1_000_000, price=101.0,
        open_interest=12.0, funding_rate=0.001,
        candles=[
            {"time": 300_000, "open": 99, "high": 100, "low": 98, "close": 99, "volume": 5, "resolution": "5m"},
            {"time": 600_000, "open": 99, "high": 101, "low": 99, "close": 101, "volume": 8, "resolution": "5m"},
        ],
    )
    store.save(snapshot)
    assert store.recent("PF_TEST", 1_000_001)[0]["open_interest"] == 12.0
    assert len(store.load_candles("PF_TEST", "5m", 1_000_001, 10)) == 2


def test_alert_cooldown_is_held_only_in_memory():
    store = MemoryHistoryStore()
    assert store.alert_due("PF_TEST", "up", 1_000_000, 60_000)
    store.record_alert_sent("PF_TEST", "up", 1_000_000)
    assert not store.alert_due("PF_TEST", "up", 1_030_000, 60_000)
    assert store.alert_due("PF_TEST", "up", 1_060_000, 60_000)
    # A new process/store starts clean; no disk-backed alert state exists.
    restarted = MemoryHistoryStore()
    assert restarted.alert_due("PF_TEST", "up", 1_030_000, 60_000)


def test_daily_ranking_uses_tehran_date_and_keeps_best_score_in_ram():
    store = MemoryHistoryStore()
    timestamp = int(datetime(2026, 12, 24, 8, 0, tzinfo=ZoneInfo("UTC")).timestamp() * 1000)
    local_date = store.save_ranking(timestamp, [
        {"symbol": "PF_UP", "direction": "up", "ranking_score": 70.0},
        {"symbol": "PF_DOWN", "direction": "down", "ranking_score": 80.0},
    ])
    store.save_ranking(timestamp + 60_000, [
        {"symbol": "PF_UP", "direction": "up", "ranking_score": 65.0},
        {"symbol": "PF_UP2", "direction": "up", "ranking_score": 75.0},
    ])
    assert local_date == "2026-12-24"
    daily = {x["symbol"]: x for x in store.daily_leaders(local_date)}
    assert daily["PF_UP"]["daily_best_score"] == 70.0
    assert daily["PF_UP2"]["top_ten_daily_leader"] is True
    assert store.latest_ranking(local_date)["timestamp_ms"] == timestamp + 60_000
