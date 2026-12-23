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

This is an initial testable scaffold, not a production-ready predictive scanner. See docs/ARCHITECTURE.md.