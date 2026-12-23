import time
from app.models import MarketSnapshot

class MarketDataEngine:
    def __init__(self, client): self.client = client

    @staticmethod
    def _list(payload, key):
        if isinstance(payload, list): return payload
        if isinstance(payload, dict) and isinstance(payload.get(key), list): return payload[key]
        return []

    def collect(self):
        instruments = self._list(self.client.instruments(), 'instruments')
        tickers = self._list(self.client.tickers(), 'tickers')
        ticker_map = {item.get('symbol'): item for item in tickers if item.get('symbol')}
        now_ms = time.time_ns() // 1_000_000
        snapshots = []
        for instrument in instruments:
            symbol = instrument.get('symbol')
            if not symbol or symbol not in ticker_map: continue
            tradeable = instrument.get('tradeable')
            if tradeable is False: continue
            ticker = ticker_map[symbol]
            def num(*keys):
                for key in keys:
                    try:
                        if ticker.get(key) is not None: return float(ticker[key])
                    except (TypeError, ValueError): pass
                return None
            snapshots.append(MarketSnapshot(
                symbol=symbol, timestamp_ms=now_ms,
                price=num('last', 'markPrice', 'lastPrice'),
                quote_volume=num('volumeQuote', 'quoteVolume', 'vol24h'),
                open_interest=num('openInterest', 'openInterestValue'),
                funding_rate=num('fundingRate'),
                source_status={'instruments':'ok', 'tickers':'ok', 'trades':'not_connected', 'l2':'not_connected', 'candles':'not_connected'}))
        return snapshots
