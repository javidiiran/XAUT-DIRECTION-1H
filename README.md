# Kraken Futures Gradual Pump & Dump Scanner

Clean-room seven-engine scanner for gradual directional moves on Kraken Futures only.

## Target
- Pump target: +10%; dump target: -10%.
- Horizons: 3h, 6h and 12h.
- Detect developing pressure before target completion; a 30–60m warning is a research objective, not a guarantee.
- Separate gradual moves from abrupt one-bar jumps and liquidation/squeeze events.
- No spot or Binance dependency and no order execution.

## Seven engines
0. Orchestrator: durable history, scheduling, stream health, freshness and sequential handoff.
1. Market data: tradeable Kraken Futures universe, REST ticker bootstrap and Unified WebSocket v2 trade/L2 streams.
2. Activity anomaly: per-contract completed 1m relative volume, trade-count ratio and acceleration.
3. Order flow: aggressor-side buy/sell flow, CVD, equal-notional VPIN buckets and checksum-validated incremental L2 OFI.
4. Derivatives: OI/funding changes and liquidation flow context; OI alone is never directional.
5. Gradual move: 3h/6h/12h path persistence, efficiency, retracement and abruptness.
6. Risk/classification: data-quality and liquidity gate; event classes include early anomaly, directional impulse, sustained candidate, abrupt move and liquidation/squeeze.

## Research basis
See docs/RESEARCH.md for the primary studies, limitations and the evidence-to-feature mapping. In particular, VPIN is treated as a contested candidate feature, not a standalone trigger.

## Research feature families
Participation anomaly; high-frequency trade/price-jump context; order-flow toxicity (VPIN); taker imbalance/CVD; L2 OFI/depth pressure; derivatives positioning; price-path persistence and gradualness. Related features are grouped to avoid double counting. These are candidate predictors, not guaranteed triggers.

## Data and validation rules
- Public Unified WebSocket endpoint: `wss://uws.kraken.com/v2/public`, `asset_class=derivatives`.
- Missing data stays null; a static book snapshot is not substituted for incremental OFI.
- L2 book updates are used only while checksum validation remains valid.
- Completed bars only for activity/path features; event timestamps are UTC.
- Forward labels live in the offline backtest module, never in live feature calculations.
- No predictive probabilities or production weights until chronological walk-forward validation.
- Report precision, recall, F1, balanced accuracy, false-alert rate, coverage, lead-time distribution and adverse excursion.
- Engine 1 currently enriches top quote-volume contracts with REST candles; the live trade/L2 stream subscribes to the complete explicitly tradeable Futures universe. Per-contract bar history warms from stream uptime and persists to SQLite.

## Run
Python 3.11+: `pip install -r requirements.txt`; `python -m app`; tests: `pytest -q`.

## Readiness
This is the first integrated research architecture, not yet a validated trading signal. Production readiness still requires live Kraken connection verification, historical replay/backtests, parameter calibration across regimes and long-running reconnect/data-gap tests.


## Final candidate-selection objective

The scanner does **not** target a fixed daily output count or a hard cap of five symbols. It evaluates every eligible Kraken Futures contract and ranks both bullish and bearish candidates by research-grounded evidence of a further directional move exceeding 10% within the next 12 hours. The desired candidates are those whose feature changes place them among the five strongest qualifying setups in the market-wide ranking. Five is a rank threshold/reference, not an output quota: return every candidate that genuinely meets the qualifying top-five evidence standard, and return fewer when fewer qualify. Do not force-fill. A move may be pre-breakout or already underway (including after its first 5%); manipulation status and exact entry timing are not selection requirements. Penalize exhausted moves and insufficient remaining runway. Rank continuation potential, not past return alone. Keep bullish and bearish rankings explicit and preserve per-feature evidence; do not double-count correlated features or present uncalibrated scores as probabilities.
