"""Public Kraken Futures REST transport. No private trading endpoints are used."""
from __future__ import annotations

import httpx


class KrakenFuturesClient:
    REST_BASE = "/derivatives/api/v3"
    CHARTS_BASE = "/api/charts/v1"

    def __init__(self, base_url="https://futures.kraken.com", timeout=12.0, client=None):
        self.base_url = base_url.rstrip("/")
        self.client = client or httpx.Client(
            timeout=timeout,
            headers={"User-Agent": "KrakenGradualMoveScanner/0.1", "Accept": "application/json"},
        )

    def _get(self, url, params=None):
        response = self.client.get(url, params=params)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict):
            raise ValueError("Kraken response must be a JSON object")
        if payload.get("result") == "error":
            raise RuntimeError(f"Kraken Futures API error: {payload.get('errors')}")
        return payload

    def get(self, path, params=None):
        return self._get(f"{self.base_url}{path}", params)

    def instruments(self):
        return self.get(f"{self.REST_BASE}/instruments")

    def tickers(self):
        return self.get(f"{self.REST_BASE}/tickers")

    def orderbook(self, symbol):
        return self.get(f"{self.REST_BASE}/orderbook", {"symbol": symbol})

    def candles(self, symbol, resolution="1m", tick_type="trade", since=None, until=None):
        allowed = {"1m", "5m", "15m", "30m", "1h", "4h", "12h", "1d", "1w"}
        if resolution not in allowed:
            raise ValueError(f"Unsupported Kraken candle resolution: {resolution}")
        params = {}
        if since is not None:
            params["from"] = int(since)
        if until is not None:
            params["to"] = int(until)
        url = f"{self.base_url}{self.CHARTS_BASE}/{tick_type}/{symbol}/{resolution}"
        return self._get(url, params or None)

    def close(self):
        self.client.close()
