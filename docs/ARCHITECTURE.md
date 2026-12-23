# Architecture — research-led seven-engine scanner

## Objective
Identify developing, gradual Kraken Futures paths reaching +10% or -10% over 3–12 hours, with an actionable warning ideally 30–60 minutes before target completion. This lead time is a research objective, not a guarantee. Exclude abrupt one-shot moves and validate all thresholds chronologically out of sample.

## Research-derived feature priorities
The research reviewed for this project motivates monitoring changes in market behavior before price expansion:
- Participation: instrument-relative volume, trade-count acceleration, and persistence of activity.
- Aggressor flow: buy/sell volume imbalance, CVD level and slope, and sustained directional flow.
- Toxicity / informed-flow proxy: VPIN computed from equal-volume trade buckets using aggressor-side classification.
- Liquidity pressure: L2 order-flow imbalance (OFI), bid/ask depth changes, spread and replenishment/withdrawal.
- Derivatives positioning: open-interest change, funding-rate change, and liquidation flow; OI level alone does not reveal whether positions are long or short.
- Price-path quality: directional persistence, path efficiency, realized volatility, retracement/adverse excursion, and abruptness.
- Market context: BTC-relative strength and broad market direction, used as context rather than a substitute for the instrument's own signals.

These are candidate predictive features, not individually proven triggers or production thresholds. The reported early-warning results in prior studies (including up to roughly 60 minutes in a specific pump-detection setup) do not guarantee the same lead time, precision, or transferability to Kraken Futures or gradual 3–12h moves.

## Seven engines
0. Orchestrator: scheduling, lifecycle, durable state, data freshness, deduplication and health. No technical indicators.
1. Market Data: Kraken Futures instruments, tickers, trades, L2 order-book updates, candles, OI and funding; preserve exchange and ingestion timestamps and source completeness.
2. Activity Anomaly: instrument-specific relative volume, trade-count acceleration and persistence against a robust historical baseline.
3. Order Flow: aggressor buy/sell flow, CVD level/slope, equal-volume VPIN buckets and timestamped L2 OFI. Never infer unavailable flow.
4. Derivatives: changes in OI and funding, liquidation flow and squeeze/crowding context. Interpret OI jointly with price and flow; never label OI increase as bullish or bearish by itself.
5. Gradual Move: multi-horizon path persistence, efficiency, realized volatility, retracement, adverse excursion, abruptness and forward +10/-10 labels over 3h/6h/12h.
6. Risk & Classification: spread/depth/liquidity/trap risk, abrupt-move exclusion, data-quality gate and final candidate classification.

## Evidence-to-feature logic
A candidate should emerge from a developing sequence, not one isolated threshold:
1. Activity departs from that instrument's own baseline.
2. Directional trade flow and CVD begin to persist in one direction.
3. L2 liquidity/OFI and derivatives context either confirm or contradict the move.
4. Price action exhibits a gradual, efficient path rather than a single discontinuous jump.
5. Risk and data-quality checks determine whether the candidate is eligible for an alert.

The engines must not count correlated measurements as independent votes. For example, buy volume, CVD and trade imbalance are overlapping views of aggressor flow; relative volume and trade count may also be correlated. Keep feature families explicit and calibrate any combined model on historical data.

## Rules
- Kraken Futures only; no Binance or spot dependency.
- Missing/unsupported exchange fields stay null; never fabricate data or use stale values as substitutes.
- A feature at decision time t may use only records available at or before t.
- Store exchange event time and local ingestion time.
- Historical OI/funding/liquidation snapshots must be stored before backtesting changes.
- CVD/VPIN are derived from timestamped aggressor-classified trades; OFI requires timestamped L2 updates, not a single static book snapshot.
- Do not publish predictive probabilities or hand-picked production weights before chronological walk-forward calibration.
- Calibrate thresholds using training periods only; evaluate untouched future periods and report precision, recall, F1, balanced accuracy, false-alert rate, lead time and coverage.
- Use multiple market regimes and avoid random train/test splits.

## Research labels and validation
At every decision timestamp, evaluate future 3h/6h/12h paths. A positive/negative target label requires +10%/-10% to be reached while adverse excursion and single-interval jump contribution remain within thresholds learned on training data. Track whether the warning occurred 30–60 minutes before target completion, but report the full lead-time distribution rather than selecting only successful examples. Prevent overlapping labels from leaking across train/test boundaries.

## Current completeness
The REST bootstrap currently provides tradeable instruments/tickers and enriches only a configurable top-volume subset with static L2 snapshots and 1m/5m/15m candles. It does not yet provide a live trade stream, incremental L2 stream, durable feature history, historical OI/funding/liquidation series, or calibrated models. Engine 3 therefore cannot yet calculate real live CVD/VPIN/OFI; Engine 4 cannot yet calculate historical changes; Engine 5 cannot yet estimate calibrated target probabilities. Do not describe the scanner as production-ready.
