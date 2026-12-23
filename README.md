# Kraken Futures Gradual Pump & Dump Scanner

Clean-room seven-engine scanner for gradual directional moves on Kraken Futures.

## Objective
- Gradual pump: +10%; gradual dump: -10%.
- Evaluation horizon: 3–12 hours.
- Seek developing-pressure warnings before target completion; 30–60 minutes is a research objective, not a guarantee.
- Exclude abrupt one-shot moves.
- Kraken Futures only; no Binance or spot dependency.

## Research-led feature families
- Participation: instrument-relative volume, trade-count acceleration and persistence.
- Aggressor flow: buy/sell volume imbalance and CVD level/slope.
- Flow toxicity: VPIN from equal-volume buckets of aggressor-classified trades.
- Liquidity: timestamped L2 OFI, bid/ask depth changes and spread.
- Derivatives: OI/funding changes and liquidation flow; OI level alone is not directional.
- Price path: persistence, path efficiency, realized volatility, retracement and abruptness.
- Context: BTC-relative strength, without replacing each contract's own evidence.

These are candidate features, not standalone triggers. Correlated features must not be double-counted. Research findings from other venues or pump definitions do not guarantee equivalent performance on Kraken Futures or for gradual 3–12h moves.

## Seven engines
0. Orchestrator: schedule, health, state, freshness, deduplication.
1. Market Data: Kraken Futures instruments, tickers, trades, L2 order-book updates, candles, OI and funding.
2. Activity Anomaly: robust instrument-relative volume, trade-count acceleration and persistence.
3. Order Flow: aggressor flow, CVD, equal-volume VPIN buckets and timestamped L2 OFI.
4. Derivatives: OI/funding changes, liquidation and squeeze context.
5. Gradual Move: path persistence, efficiency, retracement, abruptness and forward +10/-10 labels.
6. Risk & Classification: liquidity/trap risk, abrupt-move exclusion, data-quality gate and final classification.

## Rules
- Missing/unsupported exchange fields stay null; never fabricate data.
- CVD/VPIN require timestamped aggressor-classified trades; OFI requires timestamped L2 updates.
- Historical OI/funding/liquidation snapshots must be stored before change/squeeze backtesting.
- No look-ahead: features at time t use only data available at or before t.
- No predictive probabilities or production weights before chronological walk-forward calibration.
- Evaluate 3h/6h/12h outcomes, adverse excursion, abruptness, warning lead time, precision, recall, F1, balanced accuracy and false-alert rate.
- All internal timestamps UTC.

## Run
Python 3.11+: `pip install -r requirements.txt`, then `python -m app`; tests: `pytest -q`.

## Current implementation status
Engine 1 currently fetches the complete explicitly tradeable instrument/ticker universe, normalizes price/24h quote volume/OI/funding/top-of-book and ticker timestamp age, and enriches a configurable highest-quote-volume subset with REST L2 snapshots and 1m/5m/15m OHLC candles. Engine 2 compares the latest completed 5m candle volume with that instrument's prior-bar median and ignores a still-forming candle. Trade streaming and incremental L2 streaming are not yet connected. The Derivatives WebSocket v1 is scheduled for retirement on 1 March 2027, so streaming must target Kraken Unified WebSocket rather than build a long-lived dependency on v1. The scanner is not production-ready until live streams, durable history, and end-to-end validation are complete. See `docs/ARCHITECTURE.md`.
