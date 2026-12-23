# Kraken Futures Gradual Pump & Dump Scanner

Clean-room seven-engine scanner for gradual directional moves on Kraken Futures.

## Objective
- Gradual pump: +10%; gradual dump: -10%.
- Evaluation horizon: 3–12 hours.
- Detect developing pressure before target completion, not abrupt minutes-long spikes.
- Kraken Futures only; no Binance or spot dependency.

## Seven engines
0. Orchestrator: schedule, health, state, deduplication.
1. Market Data: instruments, tickers, trades, L2 order book, candles.
2. Activity Anomaly: robust relative volume, trade count, activity acceleration.
3. Order Flow: aggressor flow, CVD, OFI, VPIN volume buckets.
4. Derivatives: OI, funding, liquidation and squeeze context.
5. Gradual Move: path persistence, efficiency, abruptness and forward +10/-10 labels.
6. Risk & Classification: liquidity/trap risk and final event classification.

## Rules
- Missing/unsupported exchange fields stay null; never fabricate data.
- Historical OI/funding/liquidation snapshots must be stored before backtesting changes.
- CVD/OFI/VPIN are derived from timestamped trades/L2 updates, not assumed API fields.
- No look-ahead; features at time t use only data available at or before t.
- No claimed predictive probabilities or hand-picked production weights before chronological walk-forward calibration.
- All internal timestamps UTC.

## Run
Python 3.11+: `pip install -r requirements.txt`, then `python -m app`; tests: `pytest -q`.

Engine 1 currently fetches the complete explicitly tradeable instrument/ticker universe, normalizes price/24h quote volume/OI/funding/top-of-book and ticker timestamp age, and enriches a configurable highest-quote-volume subset with REST L2 snapshots and 1m/5m/15m OHLC candles. Engine 2 now compares the latest completed 5m candle volume with that instrument's prior-bar median and ignores a still-forming candle. Trade streaming and incremental L2 streaming are not yet connected. The Derivatives WebSocket v1 is scheduled for retirement on 1 March 2027, so the streaming implementation must target Kraken Unified WebSocket rather than build a long-lived dependency on v1. The scanner is not production-ready until that feed, durable history, and end-to-end validation are complete. See docs/ARCHITECTURE.md.