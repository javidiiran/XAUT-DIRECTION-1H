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



def test_daily_best_leaders_keep_peak_score_and_rank_directions_separately(tmp_path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    base = 1_800_000_000_000
    first = [
        {"symbol": "PF_UP1", "direction": "up", "ranking_score": 70.0},
        {"symbol": "PF_DOWN1", "direction": "down", "ranking_score": 80.0},
    ]
    store.save_ranking(base, first)
    store.save_ranking(base + 60_000, [
        {"symbol": "PF_UP1", "direction": "up", "ranking_score": 65.0},
        {"symbol": "PF_UP2", "direction": "up", "ranking_score": 75.0},
    ])
    local_date = datetime.fromtimestamp(
        base / 1000, tz=ZoneInfo("Asia/Tehran")
    ).date().isoformat()
    daily = store.daily_leaders(local_date)
    by_symbol = {x["symbol"]: x for x in daily}
    assert by_symbol["PF_UP1"]["daily_best_score"] == 70.0
    assert by_symbol["PF_UP2"]["daily_best_score"] == 75.0
    assert by_symbol["PF_DOWN1"]["top_ten_daily_leader"] is True
    assert by_symbol["PF_UP1"]["daily_directional_rank"] == 2


def test_daily_leader_output_keeps_all_candidates_and_marks_top_ten(tmp_path):
    store = HistoryStore(tmp_path / "history.sqlite3")
    timestamp = 1_800_000_000_000
    candidates = []
    for i in range(14):
        candidates.append({"symbol": f"PF_UP{i}", "direction": "up",
                           "ranking_score": float(i)})
        candidates.append({"symbol": f"PF_DOWN{i}", "direction": "down",
                           "ranking_score": float(i)})
    store.save_ranking(timestamp, candidates)
    local_date = datetime.fromtimestamp(
        timestamp / 1000, tz=ZoneInfo("Asia/Tehran")
    ).date().isoformat()
    daily = store.daily_leaders(local_date)
    assert sum(x["direction"] == "up" for x in daily) == 14
    assert sum(x["direction"] == "down" for x in daily) == 14
    assert sum(x["top_ten_daily_leader"] for x in daily if x["direction"] == "up") == 10
    assert sum(x["top_ten_daily_leader"] for x in daily if x["direction"] == "down") == 10
