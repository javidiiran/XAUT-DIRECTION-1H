# Seven-engine research architecture

## Objective
Rank all qualifying Kraken Futures pre-move candidates and flag the five strongest indicator-change leaders per daily selection cycle, considering both long and short directions. The primary outcome is a further absolute move greater than 10% within the next 12 hours. The move may be natural or manipulated, may be detected before it begins or after its first 5%; neither event origin nor a fixed pre-move lead time is a selection requirement. The decisive question is whether current, timestamped evidence supports meaningful continuation potential over the next 12 hours.

Do not force five picks: return fewer when evidence is weak or data quality is inadequate. A move already extended by 5% is not automatically late; penalize only measurable exhaustion, adverse flow, excessive retracement, poor remaining liquidity or an abrupt path with poor continuation evidence. Report whether a candidate is pre-move, early continuation or already extended as descriptive context, never as a hard eligibility rule. The +10% forward outcome is a research target, not a guaranteed forecast. No probability is emitted until calibrated on purged chronological out-of-sample tests.

## Research patterns translated into features
1. VPIN / order-flow toxicity: equal-volume buckets of trades classified by taker side.
2. Pump/dump detection on short sampling intervals: high-frequency trade count, relative volume, abnormal participation and price-jump contribution. Prior studies' specific sampling and lead-time results are not universal thresholds.
3. High-frequency price-jump context: spread, depth, trade intensity, aggressor imbalance, realized volatility and discontinuous price changes.
4. Small-cap pump context: lower liquidity, thinner depth, relative activity and volatility. Social/market-cap data are not inferred where Kraken Futures does not provide a reliable source.
5. Operational evidence chain (composite, not a separate research paper): activity increase → taker-flow/CVD shift → L2 and derivatives context → sustained price pressure → gradual path confirmation.

## Engines and contracts
- Engine 0 orchestrates collection, streaming, persistence, freshness, reconnect and deduplication. It does not create indicators.
- Engine 1 collects the tradeable Futures instrument/ticker universe via REST, then subscribes to trade and L2 book for all eligible contracts over Kraken Unified WebSocket v2. It timestamps and normalizes data.
- Engine 2 detects each contract's participation anomaly against its own completed 1m history: relative volume, relative trade count and 3-bar acceleration.
- Engine 3 calculates taker-side imbalance, CVD, equal-volume VPIN and L2 OFI. OFI is emitted only from checksum-valid incremental book updates.
- Engine 4 measures OI/funding changes against persisted observations and reports liquidation flow. OI growth is not interpreted as a direction by itself.
- Engine 5 describes 3h/6h/12h price paths using directional persistence, path efficiency, retracement, realized volatility and largest-bar share. It does not emit a forward probability.
- Engine 6 applies hard data-quality/liquidity gates and classifies monitoring, early anomaly, directional impulse, sustained move candidate, abrupt move and liquidation/squeeze.

## Evidence combination
Do not add correlated indicators as separate votes. Volume ratio, trade count, CVD and trade imbalance are grouped by their evidence family. A continuation candidate is ranked by independent evidence families: participation anomaly; directional taker flow/CVD/OFI; directional path persistence and efficiency; derivatives context; relative strength; and liquidity/data quality. Correlated volume/trade-count measures form one family, not multiple votes. VPIN is toxicity/context, not directional evidence. Engine 6 must expose the component evidence and reasons behind each candidate score. The final daily selection ranks long and short candidates together, then flags the five strongest overall while retaining the full qualified ranking and direction labels. Do not make "pump versus natural move" a gate. Do not impose a one-hour-before-start condition or reject solely because the first 5% has already occurred. A hard data-quality failure blocks an alert.

## Storage and no-lookahead
SQLite stores time-stamped snapshots, candle history and classified events. Stream bars are generated from actual Futures trades; no empty candles or missing values are fabricated. Engine 2 and Engine 5 use only completed candles. Offline forward labels are isolated in `app/backtest.py` and cannot enter live features. Forward labels include +10/-10 first-touch times within 3/6/12h, with 12h as the primary selection horizon; validation splits are chronological.

## Validation
Use chronological walk-forward folds with a purge/embargo at least equal to the maximum forward horizon to prevent overlapping label leakage. Tune thresholds only on training windows; report untouched test precision, recall, F1, balanced accuracy, false-alert rate, coverage, lead time and adverse excursion. Include different volatility/liquidity regimes and delisted/suspended contract handling. Do not publish probabilities until calibration and out-of-sample stability are demonstrated.

## Limitations
A live socket, REST market endpoints, and local SQLite must be tested together in the deployment environment. This implementation is an integrated first architecture, not a backtested or production-certified strategy. Funding/OI are sampled on scan cadence; liquidation information is present only if exposed in public trade events. Social attention and market-cap factors require an independently validated data source and are not fabricated from Futures fields.


## Final candidate-selection objective

The primary goal is a research-grounded **pre-move daily candidate scanner** for severe pump/dump-style directional moves. It evaluates the full eligible Kraken Futures universe and ranks every qualifying contract in both directions. The scanner must identify coins whose indicator changes place them among the five strongest market-wide leaders in abnormal participation, directional order flow and supporting derivatives/liquidity context, ideally before the main price expansion. Five is the indicator-leader cohort, not a fixed output quota: retain and rank all candidates that genuinely qualify, flag the top five, and do not force-fill. A candidate may be detected before the main move or after an initial small move; do not impose a fixed +5% cutoff. Penalize measurable exhaustion and weak remaining continuation evidence. The research target is a subsequent directional move exceeding 10% within 12 hours; this is an outcome for backtesting, not a live guarantee. Keep bullish and bearish rankings explicit, do not double-count correlated features, and never present an uncalibrated heuristic score as probability.
