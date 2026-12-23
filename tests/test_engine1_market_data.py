from app.engine1_market_data import MarketDataEngine

class FakeKraken:
    def __init__(self):self.calls=[]
    def instruments(self):
        return {"instruments":[{"symbol":"PF_BTCUSD","tradeable":True,"type":"flexible_futures"},
            {"symbol":"PF_DEADUSD","tradeable":False}]}
    def tickers(self):
        return {"tickers":[{"symbol":"PF_BTCUSD","last":"50000","bid":"49999","ask":"50001",
            "volumeQuote":"123456","openInterest":"10","fundingRate":"0.0001",
            "lastTime":"2026-12-23T12:00:00.000Z"},{"symbol":"PF_DEADUSD","last":"1","volumeQuote":"999999"}]}
    def orderbook(self,symbol):
        self.calls.append(("book",symbol))
        return {"orderBook":{"bids":[{"price":"49999","qty":"2"}],"asks":[{"price":"50001","qty":"3"}]}}
    def candles(self,symbol,resolution="1m",tick_type="trade",since=None,until=None):
        self.calls.append(("candle",symbol,resolution))
        return {"candles":[{"time":1000,"open":"10","high":"12","low":"9","close":"11","volume":"50"},
            {"time":2000,"open":"11","high":"13","low":"10","close":"12","volume":"60"}]}

def test_engine1_collects_tradeable_contract_and_normalizes_ticker():
    item=MarketDataEngine(FakeKraken(),enrichment_limit=0).collect(enrich=False)[0]
    assert item.symbol=="PF_BTCUSD" and item.price==50000 and item.quote_volume==123456
    assert item.open_interest==10 and item.funding_rate==0.0001
    assert item.bid==49999 and item.ask==50001 and item.source_status["trades"]=="not_streamed"

def test_engine1_enriches_orderbook_and_normalizes_chart_timestamps_to_ms():
    client=FakeKraken();item=MarketDataEngine(client,enrichment_limit=1,candle_resolutions=("1m","5m"),candle_count=1).collect()[0]
    assert item.bid_depth==99998 and item.ask_depth==150003
    assert len(item.candles)==2 and item.candles[0]["resolution"]=="1m"
    assert item.candles[0]["time"]==2000000
    assert item.source_status["rest_orderbook"]=="ok" and ("book","PF_BTCUSD") in client.calls

def test_engine1_rejects_empty_exchange_payloads():
    class Empty:
        def instruments(self):return {"instruments":[]}
        def tickers(self):return {"tickers":[]}
    try:MarketDataEngine(Empty(),enrichment_limit=0).collect()
    except RuntimeError as exc:assert "no instrument" in str(exc)
    else:raise AssertionError("empty API payload must not silently look healthy")
