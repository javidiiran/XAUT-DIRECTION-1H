from research import collect_microstructure_raw as raw


def test_microstructure_checkpoint_is_reused_without_refetch(monkeypatch, tmp_path):
    monkeypatch.setattr(raw, "OUT", tmp_path)
    raw.collector.OI_BY_SYMBOL.clear()
    calls = []

    def fake_fetch(symbol, candle_windows, trade_windows, oi_windows=None, include_raw_records=False):
        calls.append(symbol)
        raw.collector.OI_BY_SYMBOL[symbol] = {300000: 12.5}
        return (
            symbol,
            [{"time": 300000, "open": 1, "high": 1, "low": 1, "close": 1, "volume": 2}],
            {300000: {"buy": 3.0, "sell": 1.0, "count": 2, "records": [[1, "buy", 1, 1]]}},
            {300000: {"cancel_count": 1}},
            {"failed_chunks": [], "execution_truncated": False,
             "order_truncated": False, "open_interest_error": None,
             "open_interest_more": False, "candle_gaps_over_5m": 0},
            [[300000, "buy", 1.0, 1.0]],
            [[300000, "cancel", "buy", 1.0, 1.0]],
        )

    monkeypatch.setattr(raw.collector, "fetch_symbol_data_complete", fake_fetch)
    windows = [(0, 600000)]
    trade_windows = [(0, 300000)]
    oi_windows = [(-172800000, 300000)]

    first = raw._fetch_symbol_with_checkpoint("PF_TESTUSD", windows, trade_windows, oi_windows)
    first_fetch_count = len(calls)
    second = raw._fetch_symbol_with_checkpoint("PF_TESTUSD", windows, trade_windows, oi_windows)

    assert first_fetch_count == len(raw._split_windows(windows + trade_windows + oi_windows))
    assert len(calls) == first_fetch_count
    assert first[0] == second[0] == "PF_TESTUSD"
    assert second[4]["resumed_from_checkpoint"] is True
    assert second[4]["checkpoint_hits"] == first_fetch_count
    assert raw.collector.OI_BY_SYMBOL["PF_TESTUSD"] == {300000: 12.5}
    assert second[5] == [[300000, "buy", 1.0, 1.0]]


def test_microstructure_partitions_use_one_day_chunks():
    chunks = raw._split_windows([(0, 50 * 3_600_000)])
    assert chunks == [
        (0, 24 * 3_600_000),
        (24 * 3_600_000, 48 * 3_600_000),
        (48 * 3_600_000, 50 * 3_600_000),
    ]
