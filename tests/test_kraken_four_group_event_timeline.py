from research.kraken_four_group_event_timeline import (
    GROUPS, find_event_windows, tehran_iso, unpack_analytics, unpack_funding_history,
)


def test_unpack_analytics_preserves_timestamped_columnar_values():
    payload = {
        "result": {
            "timestamp": [1_000, 1_300],
            "more": False,
            "data": {"openInterest": [10, 12], "nested": {"bid": [3, 4]}},
        }
    }
    rows, more = unpack_analytics(payload)
    assert not more
    assert rows == [
        {"timestamp_ms": 1_000_000, "data": {"openInterest": 10, "nested": {"bid": 3}}},
        {"timestamp_ms": 1_300_000, "data": {"openInterest": 12, "nested": {"bid": 4}}},
    ]


def test_find_event_windows_uses_first_half_percent_to_first_five_percent():
    cases = [{
        "symbol": "PF_TESTUSD", "tehran_date": "2026-12-01",
        "event_direction": "up", "daily_open": "100",
        "day_start_ms": "0", "day_end_ms": "1200000",
        "daily_return_pct": "18",
    }]
    timeline = [
        {"symbol": "PF_TESTUSD", "tehran_date": "2026-12-01", "time": "0",
         "open": "100", "high": "100.6", "low": "99.9", "close": "100.4", "volume": "10"},
        {"symbol": "PF_TESTUSD", "tehran_date": "2026-12-01", "time": "300000",
         "open": "100.4", "high": "102", "low": "100.3", "close": "101.8", "volume": "12"},
        {"symbol": "PF_TESTUSD", "tehran_date": "2026-12-01", "time": "600000",
         "open": "101.8", "high": "105.2", "low": "101.7", "close": "104.9", "volume": "20"},
        {"symbol": "PF_TESTUSD", "tehran_date": "2026-12-01", "time": "900000",
         "open": "104.9", "high": "118", "low": "104", "close": "117", "volume": "30"},
    ]
    events = find_event_windows(cases, timeline)
    assert len(events) == 1
    assert events[0]["move_start_ms"] == 0
    assert events[0]["first_5pct_ms"] == 600_000
    assert events[0]["direction"] == "up"


def test_four_groups_cover_all_required_analytics_categories():
    assert set(GROUPS) == {"activity", "order_flow", "liquidity", "derivatives"}
    assert "trade-volume" in GROUPS["activity"]
    assert "cvd" in GROUPS["order_flow"]
    assert "orderbook" in GROUPS["liquidity"]
    assert "open-interest" in GROUPS["derivatives"]
    assert "funding" in GROUPS["derivatives"]

def test_find_event_windows_handles_dump_direction_separately():
    cases = [{
        "symbol": "PF_TESTUSD", "tehran_date": "2026-12-02",
        "event_direction": "down", "daily_open": "100",
        "day_start_ms": "0", "day_end_ms": "900000",
        "daily_return_pct": "-19",
    }]
    timeline = [
        {"symbol": "PF_TESTUSD", "tehran_date": "2026-12-02", "time": "0",
         "open": "100", "high": "100.1", "low": "99.4", "close": "99.6", "volume": "10"},
        {"symbol": "PF_TESTUSD", "tehran_date": "2026-12-02", "time": "300000",
         "open": "99.6", "high": "99.7", "low": "98", "close": "98.2", "volume": "12"},
        {"symbol": "PF_TESTUSD", "tehran_date": "2026-12-02", "time": "600000",
         "open": "98.2", "high": "98.3", "low": "94.8", "close": "95.1", "volume": "20"},
    ]
    events = find_event_windows(cases, timeline)
    assert len(events) == 1
    assert events[0]["direction"] == "down"
    assert events[0]["move_start_ms"] == 0
    assert events[0]["first_5pct_ms"] == 600_000
    assert events[0]["intrabar_order_ambiguous"] is False


def test_timestamp_outputs_use_tehran_timezone():
    # 2026-12-01 00:00:00 UTC is 03:30 in Tehran.
    assert tehran_iso(1796083200000).endswith("+03:30")


def test_historical_funding_fallback_keeps_timestamped_rates():
    payload = {
        "rates": [{
            "timestamp": "2026-12-01T00:00:00.000Z",
            "fundingRate": 0.000001,
            "relativeFundingRate": 0.0002,
        }]
    }
    start_ms = 1796083200000 - 1
    end_ms = 1796083200000 + 1
    rates = unpack_funding_history(payload, start_ms, end_ms)
    assert len(rates) == 1
    item = next(iter(rates.values()))
    assert item["fundingRate"] == 0.000001
    assert item["relativeFundingRate"] == 0.0002
