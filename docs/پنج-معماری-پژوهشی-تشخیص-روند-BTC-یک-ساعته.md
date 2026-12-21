# Research architectures for BTC 1H trend direction

> This is a research catalogue of candidate model families, not the implementation contract for motor_02. The current motor_02 scope is defined only in `docs/four-family-research-engine.md`: BTC Futures PF_XBTUSD, completed 1H candles, and three-class trend-onset detection. Its six-hour forward window is used only to define persistent onset labels, not as a second output timeframe.

Scope is strictly PF_XBTUSD. The prediction target is the 1H BTC regime/direction. 30m and 15m may only provide auxiliary evidence; 5m and all other assets are excluded.

## Five research anchors

1. **Gradojevic, Kukolj, Adcock & Djakovic (2023), “Forecasting Bitcoin with technical analysis: A not-so-random forest?”, International Journal of Forecasting 39(1), DOI 10.1016/j.ijforecast.2021.08.001.**
   - Data: hourly and daily BTC/USD.
   - Feature families: trend, momentum, volume, sentiment; compared nonlinear feed-forward ANN, SVM and Random Forest against random-walk/ARMAX benchmarks.
   - Result relevant here: hourly predictability varies with volatility regime; predictor importance changes by regime. Trend/momentum were more important in an earlier period, while sentiment/volume mattered more in later periods.
   - Published universal fixed indicator weights: **not specified**. The paper estimates pseudo-weights and Random Forest feature importance; those are sample/regime-dependent, not a transferable fixed weighting recipe.
   - Architecture to test: regime-conditioned Random Forest / feature-importance model, with volatility regime as a gating state.

2. **Jaquart, Dann & Weinhardt (2021), “Short-term bitcoin market prediction via machine learning”, Journal of Finance and Data Science 7, 45–66, DOI 10.1016/j.jfds.2021.03.001.**
   - Horizons: 1–60 minutes; models include GRU, LSTM, feed-forward network, logistic regression, gradient boosting and Random Forest.
   - Feature families: technical, blockchain, sentiment/interest, and cross-asset features. Technical features were most relevant overall; selected blockchain and sentiment features followed.
   - No fixed indicator weights: permutation importance is measured empirically. In the 60-minute no-memory model, recent BTC return windows dominate some tree models; tweet counts/transactions also appear, with model-dependent ranks.
   - Architecture to test: gradient-boosted trees / sequence model on BTC-only technical features and lagged BTC returns. Exclude blockchain, social and other-asset data initially unless equivalent reliable Kraken data is available.

3. **Shen, Urquhart & Wang (2022), “Bitcoin intraday time-series momentum”, Financial Review 57(2), 319–344, DOI 10.1111/fire.12290.**
   - Core predictor: early intraday return predicting later intraday return; trading volume used to proxy active trading time.
   - Conditioning variables: volume and volatility. Predictability was stronger in high/medium-volume and high-volatility sessions; insignificant in low-volume/low-volatility groups.
   - No multi-indicator fixed weights: the paper estimates regression coefficients, not a portable weighted RSI/MACD recipe.
   - Architecture to test: momentum continuation conditioned on volume/volatility regime; separately test reversal in low-volume or jump regimes.

4. **Tan & Tao (2023), “Trend-based forecast of cryptocurrency returns”, Economic Modelling 124, 106323, DOI 10.1016/j.econmod.2023.106323.**
   - Feature families: price-based trend signals and volume-based trend signals; machine learning is used to combine them.
   - Finding: price-based signals are more effective at shorter horizons; volume-based signals add more information at longer horizons.
   - No universal fixed weights are reported in the accessible study summary.
   - Architecture to test: horizon-dependent fusion, with price/structure evidence leading the 1H direction and volume acting as confirmation/regime context rather than a constant dominant weight.

5. **Corbet, Eraslan, Lucey & Sensoy (2019), “The effectiveness of technical trading rules in cryptocurrency markets”, Finance Research Letters 31, 32–37, DOI 10.1016/j.frl.2019.04.027.**
   - Rule families: variable-length moving-average (VMA), fixed-length moving-average (FMA), and trading-range breakout/support-resistance.
   - VMA compares short and long moving averages; 48 short/long and band scenarios were tested. The variable-length MA rule performed best in their high-frequency BTC sample.
   - No single transferable indicator weight; parameters are rule lengths/bands. This is a rule architecture rather than a weighted indicator ensemble.
   - Architecture to test: multi-speed MA state + rolling range breakout / support-resistance confirmation.

## Experimental policy

- Keep all five architectures as separate research candidates; do not blend them into the live classifier before validation.
- Use only closed BTC candles. The main state is 1H; 30m/15m are auxiliary only. Never use 5m or any altcoin.
- Use expanding walk-forward splits with purging of overlapping forward labels. Fit scalers, feature selection, model parameters and confidence thresholds on past/validation data only; test on the next unseen period.
- The primary target is three-way classification: bullish, bearish, neutral. The 80% success criterion means at least 80% overall correct three-class out-of-sample predictions, with at least 100 unseen predictions, at least 15% coverage, and at least 20 predictions for each class so the model cannot meet the target by predicting only one or two directions. Report each class precision/recall, macro recall and the full confusion matrix; per-class precision is monitored but is not a separate 80% gate.
- Report binary BUY/SELL precision separately as a diagnostic; it must not replace the primary three-class accuracy target.
- Compare close-return labels against close-confirmed first-passage ATR barriers, because first-passage labels may identify the onset of a new trend earlier. A barrier is hit only on a closed 1H candle; if neither side is crossed within the horizon, label neutral.
- Primary target horizon is the next closed 1H candle (one-hour direction), with 3h, 6h, 12h and 24h reported as separate robustness diagnostics. The horizon is a research label, not a claim that the trend stage itself lasts that long. 15m/30m are evidence only, not the target timeframe.
- Feature importance/weights must be recomputed within each training fold (prefer permutation importance or SHAP-like perturbation on held-out validation). Do not copy weights from a paper: most cited studies do not publish transferable fixed indicator weights.
- Keep the live direction engine unchanged until an architecture passes the above out-of-sample criteria across multiple market regimes.
