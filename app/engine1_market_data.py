"""Engine 1: normalize Kraken Futures instruments, tickers, L2 and OHLC candles.

The full instrument/ticker universe is fetched in two REST calls. To avoid a
request storm, order-book and candle enrichment is limited to the most active
contracts and is configurable. Streaming trades and incremental L2 are a
separate next milestone; this module never fabricates them.
"""
from __future__ import annotations

import time
from datetime import datetime
from datetime import datetime, timezone

from app.models import MarketSnapshot


class MarketDataEngine:
    def __init__(self, client, enrichment_limit=40, candle_resolutions=("1m", "5m", "15m"),
                 candle_count=120, min_quote_volume_usd=0.0):
        self.client = client
        self.enrichment_limit = max(0, int(enrichment_limit))
        self.candle_resolutions = tuple(candle_resolutions)
        self.candle_count = max(1, int(candle_count))
        self.min_quote_volume_usd = float(min_quote_volume_usd)

    @staticmethod
    def _items(payload, key):
        if isinstance(payload, list):
            return payload
        if isinstance(payload, dict):
            value = payload.get(key)
            return value if isinstance(value, list) else []
        return []

    @staticmethod
    def _number(source, *keys):
        if not isinstance(source, dict):
            return None
        for key in keys:
            value = source.get(key)
            if value is None:
                continue
            try:
                parsed = float(value)
                if parsed == parsed and abs(parsed) != float("inf"):
                    return parsed
            except (TypeError, ValueError):
                continue
        return None

    @staticmethod
    def _levels(payload):
        if not isinstance(payload, dict):
            return [], []
        book = payload.get("orderBook") or payload.get("orderbook") or payload.get("book") or payload
        if not isinstance(book, dict):
            return [], []
        bids = book.get("bids") or book.get("buy") or []
        asks = book.get("asks") or book.get("sell") or []
        return bids if isinstance(bids, list) else [], asks if isinstance(asks, list) else []

    @staticmethod
    def _level_values(level):
        if isinstance(level, dict):
            price = MarketDataEngine._number(level, "price", "priceLevel")
            qty = MarketDataEngine._number(level, "qty", "size", "quantity", "volume")
            return price, qty
        if isinstance(level, (list, tuple)) and len(level) >= 2:
            try:
                return float(level[0]), float(level[1])
            except (TypeError, ValueError):
                return None, None
        return None, None

    @classmethod
    def _depth_quote(cls, levels):
        total = 0.0
        valid = False
        for level in levels:
            price, qty = cls._level_values(level)
            if price is not None and qty is not None and price > 0 and qty >= 0:
                total += price * qty
                valid = True
        return total if valid else None

    @staticmethod
    def _candles(payload):
        rows = payload.get("candles", []) if isinstance(payload, dict) else []
        if not isinstance(rows, list):
            return []
        normalized = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            try:
                candle = {
                    "time": int(row["time"]),
                    "open": float(row["open"]),
                    "high": float(row["high"]),
                    "low": float(row["low"]),
                    "close": float(row["close"]),
                    "volume": float(row["volume"]),
                }
            except (KeyError, TypeError, ValueError):
                continue
            if candle["open"] <= 0 or candle["low"] <= 0 or candle["high"] < candle["low"]:
                continue
            normalized.append(candle)
        normalized.sort(key=lambda item: item["time"])
        return normalized

    @staticmethod
    def _is_tradeable(instrument, ticker=None):
        if instrument.get("tradeable") is False:
            return False
        if instrument.get("isExpired") is True or instrument.get("expired") is True:
            return False
        status = str(instrument.get("status", "")).lower()
        if status in {"inactive", "delisted", "expired", "suspended"}:
            return False
        if isinstance(ticker, dict) and ticker.get("suspended") is True:
            return False
        return True

    def _enrich(self, snapshot):
        errors = []
        try:
            book_payload = self.client.orderbook(snapshot.symbol)
            bids, asks = self._levels(book_payload)
            snapshot.bid_depth = self._depth_quote(bids)
            snapshot.ask_depth = self._depth_quote(asks)
            if bids:
                bid_prices = [self._level_values(level)[0] for level in bids]
                valid_bids = [value for value in bid_prices if value is not None]
                if valid_bids:
                    snapshot.bid = max(valid_bids)
            if asks:
                ask_prices = [self._level_values(level)[0] for level in asks]
                valid_asks = [value for value in ask_prices if value is not None]
                if valid_asks:
                    snapshot.ask = min(valid_asks)
            snapshot.source_status["orderbook"] = "ok" if bids and asks else "empty_or_unrecognized"
        except Exception as exc:
            snapshot.source_status["orderbook"] = "error"
            errors.append(f"orderbook:{type(exc).__name__}:{exc}")

        for resolution in self.candle_resolutions:
            try:
                payload = self.client.candles(snapshot.symbol, resolution=resolution)
                rows = self._candles(payload)
                snapshot.candles.extend([{**row, "resolution": resolution} for row in rows[-self.candle_count:]])
                snapshot.source_status[f"candles_{resolution}"] = "ok" if rows else "empty"
            except Exception as exc:
                snapshot.source_status[f"candles_{resolution}"] = "error"
                errors.append(f"candles_{resolution}:{type(exc).__name__}:{exc}")

        snapshot.source_status["enrichment_errors"] = errors
        return snapshot

    def collect(self, enrich=True):
        """Return all tradeable instruments with ticker data; enrich top-volume set."""
        instruments_payload = self.client.instruments()
        tickers_payload = self.client.tickers()
        instruments = self._items(instruments_payload, "instruments")
        tickers = self._items(tickers_payload, "tickers")
        if not instruments:
            raise RuntimeError("Kraken returned no instrument records; refusing an empty silent scan")
        if not tickers:
            raise RuntimeError("Kraken returned no ticker records; refusing an empty silent scan")

        instrument_map = {
            str(item.get("symbol", "")).upper(): item
            for item in instruments if isinstance(item, dict) and item.get("symbol")
        }
        ticker_map = {
            str(item.get("symbol", "")).upper(): item
            for item in tickers if isinstance(item, dict) and item.get("symbol")
        }
        now_ms = time.time_ns() // 1_000_000
        snapshots = []
        for symbol, instrument in instrument_map.items():
            ticker = ticker_map.get(symbol)
            if ticker is None or not self._is_tradeable(instrument, ticker):
                continue
            quote_volume = self._number(ticker, "volumeQuote", "quoteVolume")
            if quote_volume is not None and quote_volume < self.min_quote_volume_usd:
                continue
            bid = self._number(ticker, "bid")
            ask = self._number(ticker, "ask")
            last_time = ticker.get("lastTime")
            ticker_age = None
            if isinstance(last_time, str):
                try:
                    parsed_time = datetime.fromisoformat(last_time.replace("Z", "+00:00"))
                    ticker_age = max(0.0, now_ms / 1000 - parsed_time.timestamp())
                except ValueError:
                    pass
            snapshots.append(MarketSnapshot(
                symbol=symbol,
                timestamp_ms=now_ms,
                price=self._number(ticker, "last", "markPrice", "lastPrice"),
                quote_volume=quote_volume,
                trade_count=self._number(ticker, "trades", "tradeCount"),
                open_interest=self._number(ticker, "openInterest"),
                funding_rate=self._number(ticker, "fundingRate"),
                bid=bid,
                ask=ask,
                source_status={
                    "instruments": "ok",
                    "tickers": "ok",
                    "ticker_exchange_time": last_time,
                    "ticker_age_seconds": ticker_age,
                    "trades": "not_streamed",
                    "orderbook": "not_requested",
                    "candles": "not_requested",
                    "contract_type": instrument.get("type"),
                    "is_tradeable": instrument.get("tradeable"),
                },
            ))

        snapshots.sort(key=lambda item: item.quote_volume or 0.0, reverse=True)
        if enrich and self.enrichment_limit:
            for snapshot in snapshots[:self.enrichment_limit]:
                self._enrich(snapshot)
        return snapshots
