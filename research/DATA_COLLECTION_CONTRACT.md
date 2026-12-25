# Research data collection contract

## Principle

A collection run discovers the sample and captures only the timestamped source data required for later analysis. It must not rank indicators, calculate composite scores, fit models, tune weights, or select a winning pattern. One completed raw-data artifact must support many independent analyses without another Kraken download.

## Collection sequence

1. **Universe discovery:** fetch 1h OHLCV for the current tradeable PF/PI universe over the last 30 completed Tehran days. Detect every daily +15% and -15% excursion from the Tehran-day open. Keep daily BTC regime context. Do not persist the full-universe candle history.
2. **Exact event anchoring:** fetch 5m OHLCV only for case symbol-days, only through the hourly 15% crossing candle. Record the first directional 0.5%, 2%, and 5% timestamps. Match quiet controls by date, contract family, and prior notional; align their windows to the corresponding case.
3. **Targeted predictor data:** for each usable case/control, collect 48h warm-up, 1h pre-move context, and the 0.5%-to-5% path. Collect the 10 relevant Kraken analytics series in their original timestamped form, including BTC context. Core historical liquidity series are orderbook, spreads, liquidity, and slippage; the other collected series are supplementary.
4. **Targeted microstructure data:** collect 5m OHLCV through 12h after the 5% touch for outcome labels. Collect individual executions and order events only from the 1h pre-move context through the 5% touch. Keep the 48h baseline as compact timestamped analytics and hourly OI, not individual ticks. Preserve raw trade side, quantity, price, timestamp, and raw order-event type/side/quantity/price. Collect hourly open interest for the same predictor window. Collect BTC 5m OHLCV for every event window.

## Raw feature coverage

| Research feature | Source data retained |
|---|---|
| Large-trade volume | Individual execution records and 5m trade buckets |
| CVD | Individual execution side/quantity/price; aggressor-differential and CVD series |
| Order-book imbalance | Timestamped Kraken orderbook analytics |
| Liquidity pulling | Individual order place/cancel events and 5m aggregates |
| Buy/sell volume ratio | Individual executions and 5m buy/sell notional |
| Trade-count delta | Individual executions and 5m trade counts |
| RVOL | 5m OHLCV volume |
| Open-interest delta | Raw hourly OI series |
| VPIN | Individual execution side/quantity sequence |
| ATR expansion | 5m OHLCV high/low/close |

## Artifact contents

- research_output/walk_forward_report.json: complete case/control manifest, event timestamps, windows, BTC regime, and coverage.
- research_output/daily_all_cases.csv: every hourly-discovered mover, including any case lacking a usable 5m window.
- research_output/event_windows.csv: usable case/control windows.
- research_output/universe_coverage.csv: 1h discovery coverage.
- research_output/universe_1h_ohlcv.csv.gz: compact full-universe 1h OHLCV, retained so later analyses can change daily thresholds, controls, or regime definitions without downloading again. No full-universe 5m archive is saved.
- four_group_event_output/four_group_raw_analytics_long.csv: raw timestamped Kraken analytics for selected symbols.
- four_group_event_output/btc_context_raw_analytics_long.csv: same analytics for BTC over the corresponding event windows.
- four_group_event_output/four_group_timestamped_timeline.csv: aligned timestamp grid, preserving nulls.
- four_group_event_output/four_group_coverage.json: per-source and per-event availability.
- microstructure_raw_output/raw_executions.csv.gz: individual trades for selected windows only.
- microstructure_raw_output/raw_order_events.csv.gz: individual order events for selected windows only.
- microstructure_raw_output/ohlcv_5m.csv: event/control OHLCV including the 12h forward outcome window.
- microstructure_raw_output/btc_context_5m.csv: BTC 5m context for each event/control.
- microstructure_raw_output/order_events_5m.csv, trades_5m_distributions.csv, and open_interest_hourly.csv: compact aligned source views.
- microstructure_raw_output/collection_coverage.json: per-symbol/event coverage and truncation checks.

## Non-negotiable quality rules

- Never convert missing data to zero.
- Never call an incomplete source complete; retain partial files and explicit coverage diagnostics.
- Never silently drop a qualifying case. If a source has no history, retain the case in the manifest and flag it.
- Do not persist full-universe 5m candles, full tick archives, or duplicated raw trade payloads.
- Do not apply weights or make predictive claims during collection.
- Keep the final GitHub Actions artifact available for 30 days so later analyses can retrieve it directly; the user should not need to download or re-upload it.
