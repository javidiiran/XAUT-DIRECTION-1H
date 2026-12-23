# Architecture — initial seven-engine scaffold

## Objective
Identify gradual paths reaching +10% or -10% within 3–12 hours. The label must also constrain abrupt single-interval jumps and adverse excursion. Exact gradualness thresholds are research parameters to be calibrated on Kraken Futures history.

## Contracts
- E0 orchestrates and owns lifecycle/state; it computes no indicators.
- E1 collects Kraken Futures market data and exposes source freshness/availability.
- E2 detects unusual activity relative to each instrument's own baseline.
- E3 computes aggressor-side flow, CVD, VPIN and L2 OFI.
- E4 evaluates derivatives positioning, funding and squeeze context.
- E5 measures gradual path quality and forward target outcomes.
- E6 evaluates liquidity/trap risk, excludes abrupt moves and classifies candidates.

## Current completeness
This is the initial skeleton only. WebSocket trade/L2 ingestion, candle backfill, persistent storage, historical OI/funding/liquidation, VPIN buckets, calibrated probability models, alert transport and full integration tests are not yet implemented. Do not describe the scanner as live-ready.

## Data integrity
Store exchange event time and local ingestion time. A feature at decision time t may use only records available by t. Missing source data stays null and lowers data completeness; never silently substitute stale values. Chronological walk-forward validation is mandatory.

## Research label
Evaluate future 3h/6h/12h paths from each decision timestamp. A target label is valid only when the +10% or -10% barrier is reached, the adverse excursion remains within a calibrated limit, and no single short interval accounts for a dominant share of the path. Fit all thresholds on training periods only.
