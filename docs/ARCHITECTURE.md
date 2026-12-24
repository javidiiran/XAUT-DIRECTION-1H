# Seven-engine research architecture

## Objective
Rank all qualifying Kraken Futures pre-move candidates and flag the ten strongest pre-move anomaly leaders in each direction per daily selection cycle, considering both long and short directions. The primary outcome is a further absolute move greater than 10% within the next 12 hours. The move may be natural or manipulated, may be detected before it begins or after its first 5%; neither event origin nor a fixed pre-move lead time is a selection requirement. The decisive question is whether current, timestamped evidence supports meaningful continuation potential over the next 12 hours.

Do not force five picks: return fewer when evidence is weak or data quality is inadequate. A move already extended by 5% is not automatically late; penalize only measurable exhaustion, adverse flow, excessive retracement, poor remaining liquidity or an abrupt path with poor continuation evidence. Report whether a candidate is pre-move, early continuation or already extended as descriptive context, never as a hard eligibility rule. The +10% forward outcome is a research target, not a guaranteed forecast. No probability is emitted until calibrated on purged chronological out-of-sample tests.

## Research patterns translated into features
1. VPIN / order-flow toxicity: equal-volume buckets of trades classified by taker side.
2. Pump/dump detection on short sampling intervals: high-frequency trade count, relative volume, abnormal participation and price-jump contribution. Prior studies' specific sampling and lead-time results are not universal thresholds.
3. High-frequency price-jump context: spread, depth, trade intensity, aggressor imbalance, realized volatility and discontinuous price changes.
4. Small-cap pump context: lower liquidity, thinner depth, relative activity and volatility. Social/market-cap data are not inferred where Kraken Futures does not provide a reliable source.
5. Operational evidence chain (composite, not a separate research paper): activity increase → taker-flow/CVD shift → L2 and derivatives context → sustained price pressure → gradual path confirmation.

## Engines and contracts
- Engine 0 orchestrates collection, streaming, bounded in-memory rolling windows, freshness, reconnect and process-local alert deduplication. It does not create indicators.
- Engine 1 collects the tradeable Futures instrument/ticker universe via REST, then subscribes to trade and L2 book for all eligible contracts over Kraken Unified WebSocket v2. It timestamps and normalizes data.
- Engine 2 detects each contract's participation anomaly against its own completed 30s and 1m history: relative volume, relative trade count, median/MAD robust anomalies, 3-bar acceleration and rush-trade descriptors.
- Engine 3 calculates taker-side imbalance, CVD, persistent equal-volume VPIN buckets with per-contract VPIN anomaly context, and L2 OFI. OFI is emitted only from checksum-valid incremental book updates.
- Engine 4 measures OI/funding changes over 5m, 15m and 1h against timestamped in-memory observations and reports liquidation flow when the feed exposes it. OI growth is not interpreted as a direction by itself.
- Engine 5 describes 3h/6h/12h price paths using directional persistence, path efficiency, retracement, realized volatility and largest-bar share. It does not emit a forward probability.
- Engine 6 applies hard data-quality/liquidity gates, conditions candidate ranking on BTC multi-horizon regime and per-contract rolling beta/correlation, and classifies monitoring, early anomaly, directional impulse, sustained move candidate, abrupt move and liquidation/squeeze.

## Evidence combination
Do not add correlated indicators as separate votes. Volume ratio, trade count, CVD and trade imbalance are grouped by their evidence family. A continuation candidate is ranked by independent evidence families: participation anomaly; directional taker flow/CVD/OFI; directional path persistence and efficiency; derivatives context; relative strength; Bitcoin market transmission (as a rank modifier, never a hard veto); and liquidity/data quality. Correlated volume/trade-count measures form one family, not multiple votes. VPIN is toxicity/context, not directional evidence. Engine 6 must expose the component evidence and reasons behind each candidate score. The final daily selection ranks long and short candidates separately, flags up to ten in each direction, and retains the full qualified ranking and direction labels. Do not make "pump versus natural move" a gate. Do not impose a one-hour-before-start condition or reject solely because the first 5% has already occurred. A hard data-quality failure blocks an alert.

## Storage and no-lookahead
Live scanner state is held only in bounded RAM buffers: timestamped OI/funding references, completed candles, rolling feature state and process-local alert cooldowns. No market history, classified events or alert state is written to disk. A process restart clears these buffers and restarts warm-up. Stream bars are generated from actual Futures trades; no empty candles or missing values are fabricated. Engine 2 and Engine 5 use only completed candles. Offline forward labels are isolated in `app/backtest.py` and cannot enter live features. Forward labels include +10/-10 first-touch times within 3/6/12h, with 12h as the primary selection horizon; validation splits are chronological.

## Validation
Use chronological walk-forward folds with a purge/embargo at least equal to the maximum forward horizon to prevent overlapping label leakage. Tune thresholds only on training windows; report untouched test precision, recall, F1, balanced accuracy, false-alert rate, coverage, lead time and adverse excursion. Include different volatility/liquidity regimes and delisted/suspended contract handling. Do not publish probabilities until calibration and out-of-sample stability are demonstrated.

## Limitations
A live socket and REST market endpoints must be tested together in the deployment environment; the live scanner does not use a local database. This implementation is an integrated first architecture, not a backtested or production-certified strategy. Funding/OI are sampled on scan cadence; liquidation information is present only if exposed in public trade events. Social attention and market-cap factors require an independently validated data source and are not fabricated from Futures fields.


## Final candidate-selection objective

The primary goal is a research-grounded **pre-move daily candidate scanner** for severe pump/dump-style directional moves. It evaluates the full eligible Kraken Futures universe and ranks every qualifying contract in both directions. The scanner must identify coins whose indicator changes place them among the ten strongest market-wide leaders in abnormal participation, directional order flow and supporting derivatives/liquidity context, ideally before the main price expansion. Ten is the daily directional leader cohort, not a fixed output quota: retain and rank all candidates that genuinely qualify, flag the top ten, and do not force-fill. A candidate may be detected before the main move or after an initial small move; do not impose a fixed +5% cutoff. Penalize measurable exhaustion and weak remaining continuation evidence. The research target is a subsequent directional move exceeding 10% within 12 hours; this is an outcome for backtesting, not a live guarantee. Keep bullish and bearish rankings explicit, do not double-count correlated features, and never present an uncalibrated heuristic score as probability.


## Collection and evaluation cadence

- Trade and L2 streams remain continuous for the full eligible Futures universe; data capture is event-driven and does not wait for scan cycles.
- Live trades are aggregated into 30-second bars. Engine 2 compares 30-second activity with the contract's own 1-hour and up-to-7-hour history, and also measures 1-minute participation and rush-trade descriptors.
- Engine 0 evaluates features every 60 seconds by default. REST enrichment (order-book/candle recovery and validation for the configured enrichment subset) is throttled to the existing 300-second watchlist refresh setting; live WebSocket trades/book remain the primary high-frequency feed.
- Candidate ranking is market-wide and recalculated on each scan. Daily reports should use the current daily leader cohort and suppress unchanged repetitive alerts.
- Offline research datasets (separate from the live scanner) should support same-time-of-day baselines and walk-forward tests; the target is at least 7 days for initial intraday baselines and preferably 30 days for regime coverage. Preserve exchange timestamps and missing-data markers in that research dataset.

## Research-derived feature extraction

Engine 2 now emits per-contract median/MAD context, relative volume/trade-count ratios, 30-second short and longer-window ratios, three-bar acceleration, robust anomaly z-scores, rising-volume steps, and rush-trade descriptors when enough live trades are available. Engine 6 combines these as one participation family to avoid counting correlated measures multiple times. VPIN remains a toxicity/context variable; it is not used as a directional vote until incremental predictive value is demonstrated on Kraken Futures walk-forward data.

The short-chunk feature design is based on the 2023 pump/dump literature review and Fantazzini & Xiao's 30-second/one-hour setup. The exact window lengths are hypotheses to validate on Kraken Futures, not universal constants.


## Bitcoin market context

Engine 0 computes completed-candle BTC returns/trend at 15m, 1h, 4h and 12h, 1h realized volatility and largest 5m move; it also passes BTC's own relative activity, taker-flow imbalance, OFI, CVD delta and VPIN to every coin as market-wide context. For each contract it also estimates rolling 12h beta/correlation from timestamp-aligned 5m returns and a beta-adjusted 1h relative-strength residual. Engine 6 discounts coin participation when the same activity surge is broad across BTC, then applies direction-relative BTC price/flow transmission and beta-adjusted relative strength to ranking. It never uses BTC context alone to qualify a coin or satisfy independent confirmation requirements; missing history is neutral. A modest asymmetric downside sensitivity is provisional and must be tested against a no-asymmetry baseline. See docs/RESEARCH.md for cited evidence and validation requirements.
