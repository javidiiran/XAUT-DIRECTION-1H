# Seven-engine research architecture

## Objective
Detect developing, gradual Kraken Futures price paths reaching +10% or -10% over 3h/6h/12h. A 30–60 minute lead is an empirical objective, not a promise. Reject one-bar jumps and identify squeeze/liquidation events separately.

## Research patterns translated into features
1. VPIN / order-flow toxicity: equal-notional buckets of trades classified by taker side.
2. Pump/dump detection on short sampling intervals: high-frequency trade count, relative volume, abnormal participation and price-jump contribution. Prior studies' specific sampling and lead-time results are not universal thresholds.
3. High-frequency price-jump context: spread, depth, trade intensity, aggressor imbalance, realized volatility and discontinuous price changes.
4. Small-cap pump context: lower liquidity, thinner depth, relative activity and volatility. Social/market-cap data are not inferred where Kraken Futures does not provide a reliable source.
5. Operational evidence chain (composite, not a separate research paper): activity increase → taker-flow/CVD shift → L2 and derivatives context → sustained price pressure → gradual path confirmation.

## Engines and contracts
- Engine 0 orchestrates collection, streaming, persistence, freshness, reconnect and deduplication. It does not create indicators.
- Engine 1 collects the tradeable Futures instrument/ticker universe via REST, then subscribes to trade and L2 book for all eligible contracts over Kraken Unified WebSocket v2. It timestamps and normalizes data.
- Engine 2 detects each contract's participation anomaly against its own completed 1m history: relative volume, relative trade count and 3-bar acceleration.
- Engine 3 calculates taker-side imbalance, CVD, equal-notional VPIN and L2 OFI. OFI is emitted only from checksum-valid incremental book updates.
- Engine 4 measures OI/funding changes against persisted observations and reports liquidation flow. OI growth is not interpreted as a direction by itself.
- Engine 5 describes 3h/6h/12h price paths using directional persistence, path efficiency, retracement, realized volatility and largest-bar share. It does not emit a forward probability.
- Engine 6 applies hard data-quality/liquidity gates and classifies monitoring, early anomaly, directional impulse, sustained move candidate, abrupt move and liquidation/squeeze.

## Evidence combination
Do not add correlated indicators as separate votes. Volume ratio, trade count, CVD and trade imbalance are grouped by their evidence family. A sustained candidate needs participation anomaly, directional taker flow and a sufficiently gradual price path. Derivatives and book pressure are contextual confirmation/contradiction, not mandatory standalone direction signals. A hard data-quality failure blocks an alert.

## Storage and no-lookahead
SQLite stores time-stamped snapshots, candle history and classified events. Stream bars are generated from actual Futures trades; no empty candles or missing values are fabricated. Engine 2 and Engine 5 use only completed candles. Offline forward labels are isolated in `app/backtest.py` and cannot enter live features. Future labels are +10/-10 within 3/6/12h; validation splits are chronological.

## Validation
Use chronological walk-forward folds with a purge/embargo at least equal to the maximum forward horizon to prevent overlapping label leakage. Tune thresholds only on training windows; report untouched test precision, recall, F1, balanced accuracy, false-alert rate, coverage, lead time and adverse excursion. Include different volatility/liquidity regimes and delisted/suspended contract handling. Do not publish probabilities until calibration and out-of-sample stability are demonstrated.

## Limitations
A live socket, REST market endpoints, and local SQLite must be tested together in the deployment environment. This implementation is an integrated first architecture, not a backtested or production-certified strategy. Funding/OI are sampled on scan cadence; liquidation information is present only if exposed in public trade events. Social attention and market-cap factors require an independently validated data source and are not fabricated from Futures fields.
