# Kraken Futures Gradual Pump & Dump Scanner

Clean-room seven-engine scanner for gradual directional moves on Kraken Futures only.

## Target
- Pump target: +10%; dump target: -10%.
- Horizons: 3h, 6h and 12h.
- Detect developing pressure before target completion; a 30–60m warning is a research objective, not a guarantee.
- Separate gradual moves from abrupt one-bar jumps and liquidation/squeeze events.
- No spot or Binance dependency and no order execution.

## Seven engines
0. Orchestrator: bounded in-memory rolling history, scheduling, stream health, freshness and sequential handoff.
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
- Engine 1 currently enriches top quote-volume contracts with REST candles; the live trade/L2 stream subscribes to the complete explicitly tradeable Futures universe. Per-contract bar history is held in bounded RAM buffers only; no market history is written to disk.
- After each fresh deployment or restart, contracts outside the REST-enrichment cohort need up to 3 hours of completed 5m stream history before path-based early-move evaluation is available; the 1m activity baseline also needs at least 20 completed bars. Until then, the scanner reports warm-up/rejection reasons instead of treating missing history as a zero move.

## Run
Python 3.11+: `pip install -r requirements.txt`; `python -m app`; tests: `pytest -q`.

## Deployment (Docker, RAM-only state)
1. Copy `.env.example` to `.env` on a Linux host with Docker Compose installed.
2. Set `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` in that private `.env` file to enable Telegram alerts. Never commit the real values.
3. Start with `docker compose up -d --build`.
4. Inspect live diagnostics with `docker compose logs -f scanner`; stop with `docker compose down`. Market history and alert cooldowns remain in RAM only and are discarded when the process restarts.
5. The container restarts automatically after process or host restarts. Telegram alerts are deduplicated per symbol/direction in RAM (default six hours); a restart resets this cooldown.

Without Telegram credentials the scanner still evaluates candidates in memory, and logs that alert delivery is disabled. A successful CI test run does not mean a host has been deployed or Telegram credentials have been configured.

## Readiness
This is the first integrated research architecture, not yet a validated trading signal. Production readiness still requires live Kraken connection verification, historical replay/backtests, parameter calibration across regimes and long-running reconnect/data-gap tests.


## Final candidate-selection objective

The primary goal is a research-grounded **pre-move daily candidate scanner** for severe pump/dump-style directional moves. It evaluates the full eligible Kraken Futures universe and ranks every qualifying contract in both directions. The scanner must identify coins whose indicator changes place them among the ten strongest market-wide leaders in abnormal participation, directional order flow and supporting derivatives/liquidity context, ideally before the main price expansion. Ten is the daily directional leader cohort, not a fixed output quota: retain and rank all candidates that genuinely qualify, flag the top ten, and do not force-fill. A candidate may be detected before the main move or after an initial small move; do not impose a fixed +5% cutoff. Penalize measurable exhaustion and weak remaining continuation evidence. The research target is a subsequent directional move exceeding 10% within 12 hours; this is an outcome for backtesting, not a live guarantee. Keep bullish and bearish rankings explicit, do not double-count correlated features, and never present an uncalibrated heuristic score as probability.
