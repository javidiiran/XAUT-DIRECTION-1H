from datetime import datetime
from zoneinfo import ZoneInfo
from app.history import HistoryStore


def test_daily_ranking_is_persisted_by_tehran_date(tmp_path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    timestamp = int(datetime(2026, 12, 24, 8, 0, tzinfo=ZoneInfo("UTC")).timestamp() * 1000)
    candidates = [
        {"symbol": "PF_TESTUSD", "direction": "up", "market_rank": 1,
         "top_five_indicator_leader": True, "ranking_score": 77.5}
    ]
    local_date = store.save_ranking(timestamp, candidates, timezone_name="Asia/Tehran")
    assert local_date == "2026-12-24"
    saved = store.latest_ranking(local_date)
    assert saved["timestamp_ms"] == timestamp
    assert saved["candidates"] == candidates


def test_daily_ranking_keeps_full_qualified_list(tmp_path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    timestamp = 1_800_000_000_000
    candidates = [{"symbol": f"PF_{i}", "market_rank": i + 1,
                   "top_five_indicator_leader": i < 5} for i in range(8)]
    store.save_ranking(timestamp, candidates)
    local_date = store.save_ranking(timestamp + 60_000, candidates)
    saved = store.latest_ranking(local_date)
    assert len(saved["candidates"]) == 8
    assert sum(x["top_five_indicator_leader"] for x in saved["candidates"]) == 5
