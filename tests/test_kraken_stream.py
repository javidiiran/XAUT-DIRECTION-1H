from app.kraken_stream import KrakenMarketStream

def test_trade_is_normalized_and_aggregated():
    stream=KrakenMarketStream()
    stream._record_trade({"symbol":"PF_TESTUSD","timestamp":"2026-01-01T00:00:10Z",
        "qty":2,"price":100,"side":"buy","trade_id":1})
    bars=stream.candles("PF_TESTUSD","1m")
    assert len(bars)==1
    assert bars[0]["volume"]==2
    assert bars[0]["trades"]==1

def test_book_checksum_digits_keep_decimal_scale():
    assert KrakenMarketStream._digits("0.00100000")=="100000"
    assert KrakenMarketStream._digits("45285.2")=="452852"
