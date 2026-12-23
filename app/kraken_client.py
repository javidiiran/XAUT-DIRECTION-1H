import httpx

class KrakenFuturesClient:
    """Small REST adapter; endpoint parsing stays isolated from engine logic."""
    def __init__(self, base_url='https://futures.kraken.com', timeout=12.0):
        self.base_url = base_url.rstrip('/')
        self.client = httpx.Client(timeout=timeout, headers={'User-Agent': 'GradualPumpDumpScanner/0.1'})

    def get(self, path, params=None):
        response = self.client.get(self.base_url + path, params=params)
        response.raise_for_status()
        payload = response.json()
        if isinstance(payload, dict) and payload.get('result') == 'error':
            raise RuntimeError(f'Kraken Futures API error: {payload.get("errors")}')
        return payload

    def instruments(self): return self.get('/derivatives/api/v3/instruments')
    def tickers(self): return self.get('/derivatives/api/v3/tickers')
    def orderbook(self, symbol): return self.get('/derivatives/api/v3/orderbook', {'symbol': symbol})
    def close(self): self.client.close()
