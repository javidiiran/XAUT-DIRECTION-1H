import gzip


from research.discover_daily_movers import (
    HOUR_MS,
    discover_daily_cohorts,
    find_early_window,
    write_gzip_csv,
    tehran_day_bounds,
)


def test_find_early_window_records_first_half_two_and_five_percent_touches():
    day = "2026-12-01"
    start, end = tehran_day_bounds(day)
    case = {
        "event_direction": "up",
        "daily_open": 100.0,
        "day_start_ms": start,
        "day_end_ms": end,
    }
    candles = [
        {"time": start, "open": 100, "high": 100.2, "low": 99.8, "close": 100, "volume": 1},
        {"time": start + 300_000, "open": 100, "high": 100.6, "low": 99.9, "close": 100.4, "volume": 1},
        {"time": start + 600_000, "open": 100.4, "high": 102.1, "low": 100, "close": 102, "volume": 1},
        {"time": start + 900_000, "open": 102, "high": 105.2, "low": 101.8, "close": 105, "volume": 1},
    ]

    result = find_early_window(case, candles)

    assert result["move_start_ms"] == start + 300_000
    assert result["first_2pct_ms"] == start + 600_000
    assert result["first_5pct_ms"] == start + 900_000
    assert result["fetch_start_ms"] == result["move_start_ms"] - 49 * HOUR_MS
    assert result["fetch_end_ms"] == result["first_5pct_ms"] + 12 * HOUR_MS


def test_hourly_discovery_separates_pumps_dumps_and_matches_quiet_controls():
    day = "2026-12-01"
    start, _ = tehran_day_bounds(day)

    def series(symbol, kind):
        rows = []
        for i in range(24):
            row = {
                "time": start + i * HOUR_MS,
                "open": 100.0, "high": 101.0, "low": 99.0,
                "close": 100.0, "volume": 100.0,
            }
            if kind == "up" and i == 18:
                row.update(high=116.0, close=115.0)
            elif kind == "down" and i == 18:
                row.update(low=84.0, close=85.0)
            rows.append(row)
        return symbol, rows

    data = dict([
        series("PF_XBTUSD", "flat"),
        series("PF_PUMPUSD", "up"),
        series("PF_DUMPUSD", "down"),
        series("PF_QUIETUSD", "flat"),
    ])

    ups, downs, controls = discover_daily_cohorts(
        data, "PF_XBTUSD", start
    )

    assert [x["symbol"] for x in ups] == ["PF_PUMPUSD"]
    assert [x["symbol"] for x in downs] == ["PF_DUMPUSD"]
    assert len(controls) == 1
    assert controls[0]["symbol"] == "PF_QUIETUSD"
    assert controls[0]["matched_case_direction"] in {"up", "down"}



def test_universe_hourly_archive_is_compressed_and_reusable(tmp_path):
    path = tmp_path / "universe_1h_ohlcv.csv.gz"
    write_gzip_csv(path, [
        {"symbol": "PF_TESTUSD", "time": 1, "open": 10, "high": 11,
         "low": 9, "close": 10.5, "volume": 100},
    ])

    with gzip.open(path, "rt", encoding="utf-8") as handle:
        content = handle.read()

    assert content.startswith("symbol,time,open,high,low,close,volume")
    assert "PF_TESTUSD" in content
    assert "100" in content
