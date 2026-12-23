from app.btc_context import build_btc_context
from app.models import MarketSnapshot


def _snapshot(symbol, multiplier=1.0, count=160):
    candles = []
    price = 100.0
    for i in range(count):
        change = 0.001 if i % 2 else -0.0002
        price *= 1 + change * multiplier
        candles.append({
            "time": i * 300000, "open": price, "high": price * 1.001,
            "low": price * 0.999, "close": price, "volume": 1000,
            "trades": 20, "resolution": "5m"
        })
    return MarketSnapshot(symbol, count * 300000, price=price, candles=candles)


def test_btc_context_has_multi_horizon_regime_and_asset_dependency():
    btc = _snapshot("PF_XBTUSD", 1.0)
    asset = _snapshot("PF_ALTUSD", 1.8)
    context = build_btc_context(btc, asset)
    assert context["available"] is True
    assert context["btc_trend"] in {"bullish", "bearish", "neutral"}
    assert context["btc_return_1h"] is not None
    assert context["btc_return_4h"] is not None
    assert context["btc_beta_12h"] is not None
    assert context["btc_correlation_12h"] is not None
    assert context["btc_dependency_samples_12h"] >= 24
    assert context["relative_strength_residual_1h"] is not None


def test_btc_context_is_unavailable_without_btc_snapshot():
    asset = _snapshot("PF_ALTUSD")
    assert build_btc_context(None, asset)["available"] is False
