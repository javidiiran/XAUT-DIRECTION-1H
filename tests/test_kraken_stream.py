from decimal import Decimal
from app.kraken_stream import KrakenMarketStream

def test_trade_is_normalized_and_aggregated_once():
    stream=KrakenMarketStream()
    trade={"symbol":"PF_TESTUSD","timestamp":"2026-01-01T00:00:10Z","qty":2,"price":100,"side":"buy","trade_id":1}
    stream._record_trade(trade);stream._record_trade(trade)
    bars=stream.candles("PF_TESTUSD","1m")
    assert len(bars)==1 and bars[0]["volume"]==2 and bars[0]["trades"]==1

def test_trade_stream_builds_30s_bars_for_high_frequency_activity():
    stream=KrakenMarketStream()
    stream._record_trade({"symbol":"PF_TESTUSD","timestamp":"2026-01-01T00:00:10Z","qty":1,"price":100,"side":"buy","trade_id":1})
    stream._record_trade({"symbol":"PF_TESTUSD","timestamp":"2026-01-01T00:00:40Z","qty":2,"price":101,"side":"sell","trade_id":2})
    bars=stream.candles("PF_TESTUSD","30s")
    assert len(bars)==2 and bars[0]["volume"]==1 and bars[1]["volume"]==2

def test_out_of_order_trade_snapshot_updates_correct_minute_bars():
    stream=KrakenMarketStream()
    stream._record_trade({"symbol":"PF_TESTUSD","timestamp":"2026-01-01T00:02:10Z","qty":1,"price":102,"side":"buy","trade_id":2})
    stream._record_trade({"symbol":"PF_TESTUSD","timestamp":"2026-01-01T00:01:10Z","qty":1,"price":101,"side":"sell","trade_id":1})
    bars=stream.candles("PF_TESTUSD","1m")
    assert [x["time"] for x in bars]==[1767225660000,1767225720000]

def test_book_checksum_digits_keep_decimal_scale():
    assert KrakenMarketStream._digits("0.00100000")=="100000"
    assert KrakenMarketStream._digits("45285.2")=="452852"

def test_book_update_computes_top_of_book_ofi_after_checksum():
    stream=KrakenMarketStream()
    book={"bids":{Decimal("99"):Decimal("10")},"asks":{Decimal("101"):Decimal("10")}}
    snap={"symbol":"PF_TESTUSD","bids":[{"price":Decimal("99"),"qty":Decimal("10")}],
        "asks":[{"price":Decimal("101"),"qty":Decimal("10")}],"checksum":stream._checksum(book)}
    stream._apply_book(snap,"snapshot")
    book2={"bids":{Decimal("99"):Decimal("12")},"asks":{Decimal("101"):Decimal("10")}}
    update={"symbol":"PF_TESTUSD","bids":[{"price":Decimal("99"),"qty":Decimal("12")}],
        "asks":[],"checksum":stream._checksum(book2)}
    stream._apply_book(update,"update")
    assert stream._book_valid["PF_TESTUSD"] is True
    assert stream._book_updates["PF_TESTUSD"][-1]["bid_delta"]==2.0
