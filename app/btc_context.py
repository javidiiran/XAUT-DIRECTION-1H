"""Bitcoin regime and coin-specific dependency context.

All inputs use completed, timestamp-aligned Kraken Futures 5m candles.
This module provides descriptive conditioning features, not a directional gate.
"""
from math import log, sqrt


def _returns(snapshot, resolution="5m"):
    candles = sorted(
        [c for c in snapshot.candles if c.get("resolution") == resolution
         and isinstance(c.get("time"), (int, float))
         and isinstance(c.get("close"), (int, float)) and c["close"] > 0
         and c["time"] + 300000 <= snapshot.timestamp_ms],
        key=lambda c: c["time"]
    )
    out = {}
    for previous, current in zip(candles, candles[1:]):
        if current["time"] - previous["time"] != 300000:
            continue
        out[current["time"]] = log(float(current["close"]) / float(previous["close"]))
    return out


def _window_return(snapshot, bars):
    candles = sorted(
        [c for c in snapshot.candles if c.get("resolution") == "5m"
         and isinstance(c.get("time"), (int, float))
         and isinstance(c.get("close"), (int, float)) and c["close"] > 0
         and c["time"] + 300000 <= snapshot.timestamp_ms],
        key=lambda c: c["time"]
    )
    if len(candles) < bars + 1:
        return None
    start, end = float(candles[-bars-1]["close"]), float(candles[-1]["close"])
    return end / start - 1.0 if start > 0 else None


def _trend_label(r15, r1h, r4h):
    values = ((r15, 0.15), (r1h, 0.35), (r4h, 0.50))
    score = 0.0
    used = 0.0
    for value, weight in values:
        if value is None:
            continue
        # Each horizon is normalized by an initial, conservative move threshold.
        threshold = {0.15: 0.002, 0.35: 0.005, 0.50: 0.012}[weight]
        score += weight * max(-1.0, min(1.0, value / threshold))
        used += weight
    if used == 0:
        return "unknown", None
    score /= used
    if score >= 0.30:
        return "bullish", score
    if score <= -0.30:
        return "bearish", score
    return "neutral", score


def _beta_corr(asset_returns, btc_returns, min_pairs=24):
    shared = sorted(set(asset_returns).intersection(btc_returns))
    pairs = [(asset_returns[t], btc_returns[t]) for t in shared[-144:]]
    if len(pairs) < min_pairs:
        return None, None, len(pairs)
    ax = [x for x, _ in pairs]
    bx = [y for _, y in pairs]
    am = sum(ax) / len(ax)
    bm = sum(bx) / len(bx)
    av = sum((x-am)**2 for x in ax) / (len(ax)-1)
    bv = sum((x-bm)**2 for x in bx) / (len(bx)-1)
    if bv <= 1e-16 or av <= 1e-16:
        return None, None, len(pairs)
    cov = sum((x-am)*(y-bm) for x, y in pairs) / (len(pairs)-1)
    beta = cov / bv
    corr = cov / sqrt(av*bv)
    return max(-5.0, min(5.0, beta)), max(-1.0, min(1.0, corr)), len(pairs)


def build_btc_context(btc_snapshot, asset_snapshot):
    if btc_snapshot is None:
        return {"available": False, "reason": "BTC snapshot unavailable"}
    r15 = _window_return(btc_snapshot, 3)
    r1h = _window_return(btc_snapshot, 12)
    r4h = _window_return(btc_snapshot, 48)
    r12h = _window_return(btc_snapshot, 144)
    trend, trend_score = _trend_label(r15, r1h, r4h)
    btc_returns = _returns(btc_snapshot)
    asset_returns = _returns(asset_snapshot) if asset_snapshot.symbol != btc_snapshot.symbol else btc_returns
    beta, corr, pairs = _beta_corr(asset_returns, btc_returns)
    own_1h = _window_return(asset_snapshot, 12)
    own_4h = _window_return(asset_snapshot, 48)
    residual_1h = None
    if own_1h is not None and r1h is not None and beta is not None:
        residual_1h = own_1h - beta * r1h
    # Short-term BTC realized volatility and jump proxy (not a probability).
    recent = [btc_returns[t] for t in sorted(btc_returns)[-12:]]
    rv_1h = sqrt(sum(x*x for x in recent)) if recent else None
    jump_5m = max((abs(x) for x in recent), default=None)
    return {
        "available": True, "btc_symbol": btc_snapshot.symbol,
        "btc_return_15m": r15, "btc_return_1h": r1h,
        "btc_return_4h": r4h, "btc_return_12h": r12h,
        "btc_trend": trend, "btc_trend_score": trend_score,
        "btc_realized_volatility_1h": rv_1h, "btc_largest_abs_5m_return_1h": jump_5m,
        "asset_return_1h": own_1h, "asset_return_4h": own_4h,
        "btc_beta_12h": beta, "btc_correlation_12h": corr,
        "btc_dependency_samples_12h": pairs,
        "relative_strength_residual_1h": residual_1h,
        "relative_strength_simple_1h": (own_1h-r1h) if own_1h is not None and r1h is not None else None,
        "method": "aligned_completed_5m_returns; rolling_12h_beta_correlation; trend_15m_1h_4h",
    }
