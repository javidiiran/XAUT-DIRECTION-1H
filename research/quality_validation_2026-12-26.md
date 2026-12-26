# Pump/Dump alert-quality validation — 2026-12-26

## Decision

Do not deploy a new probability model or lower the production alert threshold yet. The strongest single chronological holdout result did not remain stable under expanding-window walk-forward validation. Quality-first alerting remains the objective; a lower discovery rate is acceptable only when false alerts are demonstrably rare.

## Dataset and method

- 30-day four-group event timeline: 623 labeled windows, comprising 351 cases (154 up/Pump, 197 down/Dump) and 272 matched quiet controls (154 up, 118 down).
- Predictor window: the one-hour pre-move context only. Daily outcome fields and post-event outcomes were excluded from predictors.
- Features evaluated: per-symbol activity relative to its own baseline, direction-aligned CVD/trade flow, order-book depth imbalance, open-interest changes, and funding context.
- Evaluation: chronological expanding-window validation with four folds. Thresholds below are exploratory operating points, not production-calibrated probabilities.

## Walk-forward results

| Model | OOF AUC | Threshold | Recall | Precision | Control false-positive rate |
|---|---:|---:|---:|---:|---:|
| Logistic | 0.589 | 0.60 | 37.9% | 72.4% | 20.3% |
| Logistic | 0.589 | 0.70 | 27.3% | 75.2% | 12.6% |
| Logistic | 0.589 | 0.80 | 19.9% | 76.5% | 8.6% |
| Random forest | 0.633 | 0.60 | 41.8% | 73.4% | 21.2% |
| Random forest | 0.633 | 0.70 | 23.2% | 74.2% | 11.3% |
| Random forest | 0.633 | 0.80 | 7.4% | 67.6% | 5.0% |
| HistGradientBoosting | 0.633 | 0.60 | 48.6% | 69.3% | 30.2% |
| HistGradientBoosting | 0.633 | 0.70 | 31.8% | 69.2% | 19.8% |
| HistGradientBoosting | 0.633 | 0.80 | 16.4% | 72.9% | 8.6% |

Direction-specific logistic OOF results were also weak/unstable: Pump AUC 0.613; Dump AUC 0.583. Direction-specific thresholds are not approved because the folds and especially the Dump sample are small.

A single 70/30 holdout gave logistic AUC 0.740 and, at threshold 0.70, 28.6% recall, 90.9% precision and 2.9% false-positive rate. This did not reproduce across expanding-window folds; it must not be used to set production thresholds.

## Additional indicator checks

- Direction-aligned order-book depth imbalance had weak event discrimination (AUC roughly 0.53–0.55).
- Absolute spread looked predictive by itself, but its relative change versus the instrument's own baseline was weak (AUC 0.543). Adding spread to the core event model reduced holdout AUC from 0.740 to 0.727.
- Therefore no new predictive indicator was added. Spread remains an execution/liquidity risk measure, not a directional confirmation.

## Production logic correction

CVD, buy/sell notional ratio, and notional imbalance are derived from the same taker-trade stream. They now count as one trade-flow confirmation family, using a majority vote among available trade-derived observations. Checksum-valid OFI remains a separate, optional order-book family.

The candidate still requires separate activity and directional-flow evidence. Missing OI or sparse L2/OFI alone does not veto an otherwise qualified candidate. No production alert score threshold was lowered and no unvalidated ML model was enabled.

## Verification

- Main-branch change: `2449967478505bd9e4a3f29b0e8e25d282ecf7e0`.
- GitHub Actions run `51943976866`: success.
- Python tests, Docker build, and Docker Compose configuration all passed.

## Next validation gate

Before enabling any new alert threshold, repeat the evaluation with more chronological periods and report Pump and Dump separately. A candidate operating point must show high precision and low control false-positive rate in more than one unseen time block. The current evidence does not yet justify claiming that the engine meets the user's quality target.
