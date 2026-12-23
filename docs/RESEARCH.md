# Research basis and implementation boundaries

The scanner translates published research into measurable features, not universal trading rules. Most cited studies examine coordinated pump events or equity-market microstructure, not Kraken Futures gradual plus/minus 10 percent paths. Every threshold and combination therefore requires venue-specific chronological validation.

## Pattern A — order-flow toxicity and VPIN
Easley, Lopez de Prado and O'Hara introduced VPIN as a volume-time order-flow-toxicity measure using buy/sell classified volume. The implementation uses Kraken taker-side trade classification and equal-volume buckets. VPIN is a context feature, never a direction vote by itself.

Important counter-evidence: Andersen and Bondarenko report that VPIN's apparent forecasting value can be mechanically related to trading intensity and that it may not predict volatility robustly. The scanner must compare VPIN against simpler volume and imbalance baselines and test incremental out-of-sample value before assigning it weight. The user's target is not pump-origin classification or a fixed pre-announcement lead: rank at most five strongest long/short candidates for a further >10% move over the next 12 hours. A candidate may be detected before the move or after its first 5%; continuation capacity and remaining runway matter more than origin.

## Pattern B — high-frequency pump/dump early detection
Fantazzini and Xiao (2023) study high-frequency pump/dump detection with 30-second chunks and a 1-hour moving window, reporting an experimental setup that flags events up to about 60 minutes before public announcement. This is not a guaranteed lead time and was not a Kraken Futures gradual-move study. It motivates short-interval trade intensity, volume acceleration and early-warning labels; the scanner starts with completed 1-minute bars plus raw trades and will evaluate 30-second aggregation in replay.

## Pattern C — high-frequency price jumps and liquidity
Market-microstructure research motivates measuring discontinuous price changes together with spread, depth, trade intensity and signed order flow. The scanner records largest-bar contribution, realized volatility, retracement, top-of-book OFI and depth/spread risk. A static book snapshot is not treated as OFI.

## Pattern D — small and less-liquid asset susceptibility
Charfeddine and Mahrous (2024) report associations between pump-event likelihood and lower market capitalization/volume, social attention, developer activity, exchange count and market volatility. Kraken Futures alone does not provide all those variables. The first implementation uses within-universe 24h quote-volume percentile, spread and depth as liquidity proxies. Market capitalization and social/developer attention remain unavailable until a separately validated source is integrated; they are not fabricated.

## Additional evidence: post-pump reversals
Li, Shin and Wang document short-lived price/volume/volatility episodes followed by rapid reversals. This motivates separate suspected-pump/dump and exhaustion-watch event classes instead of mixing them with gradual sustained candidates.

## Primary references
1. Easley, D., Lopez de Prado, M., and O'Hara, M. (2012). Flow Toxicity and Liquidity in a High Frequency World. Review of Financial Studies. https://www.stern.nyu.edu/sites/default/files/assets/documents/con_035928.pdf
2. Andersen, T. G., and Bondarenko, O. (2014). VPIN and the Flash Crash. Journal of Financial Markets, 17, 1–46. https://doi.org/10.1016/j.finmar.2013.05.005
3. Fantazzini, D., and Xiao, Y. (2023). Detecting Pump-and-Dumps with Crypto-Assets: Dealing with Imbalanced Datasets and Insiders' Anticipated Purchases. Econometrics, 11(3), 22. https://doi.org/10.3390/econometrics11030022
4. Charfeddine, L., and Mahrous, A. (2024). What drives cryptocurrency pump and dump schemes: Coin versus market factors? Finance Research Letters, 67, 105861. https://doi.org/10.1016/j.frl.2024.105861
5. Li, T., Shin, D., and Wang, B. (2025 online publication). Cryptocurrency Pump-and-Dump Schemes. Journal of Financial and Quantitative Analysis. https://www.cambridge.org/core/journals/journal-of-financial-and-quantitative-analysis/article/abs/cryptocurrency-pumpanddump-schemes/97149DCD519BAF838F269F98DC76D682

## Implementation cautions
- VPIN is a candidate toxicity feature and must be benchmarked against volume, trade count and signed imbalance.
- Social/media and market-cap factors are intentionally absent from the live scanner until reliable data sources and timestamped historical archives are available.
- Pump/dump labels and gradual plus/minus 10 percent labels are distinct tasks. Do not train on coordinated pump labels and claim that the model predicts organic gradual moves.
- A 30–60 minute lead time is not a selection requirement. Evaluate it as a descriptive metric only; primary evaluation is the 12-hour forward continuation outcome, including candidates detected after an initial 5% move.
- Use chronological splits with an embargo at least as long as the forward label horizon. Random splits leak overlapping future paths.


## Final candidate-selection objective

The scanner does **not** target a fixed daily output count or a hard cap of five symbols. It evaluates every eligible Kraken Futures contract and ranks both bullish and bearish candidates by research-grounded evidence of a further directional move exceeding 10% within the next 12 hours. The desired candidates are those whose feature changes place them among the five strongest qualifying setups in the market-wide ranking. Five is a rank threshold/reference, not an output quota: return every candidate that genuinely meets the qualifying top-five evidence standard, and return fewer when fewer qualify. Do not force-fill. A move may be pre-breakout or already underway (including after its first 5%); manipulation status and exact entry timing are not selection requirements. Penalize exhausted moves and insufficient remaining runway. Rank continuation potential, not past return alone. Keep bullish and bearish rankings explicit and preserve per-feature evidence; do not double-count correlated features or present uncalibrated scores as probabilities.
