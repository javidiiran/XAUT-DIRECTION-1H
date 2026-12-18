"""Extended per-asset trend, Technical Rating and Impulse MACD report data."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

from .btc_regime import _classify_timeframe
from .technical_ratings import fetch_technical_ratings
from .telegram_charts import _impulse_pair


TREND_CONFIG = {
    "1h": ("1h", 3600, 260),
    "4h": ("4h", 14400, 1040),
    "1d": ("1d", 86400, 6240),
}
IMPULSE_CONFIG = {
    "5m": ("5m", 300, 22),
    "15m": ("15m", 900, 65),
    "30m": ("30m", 1800, 130),
    "1h": ("1h", 3600, 260),
    "4h": ("4h", 14400, 1040),
    "1d": ("1d", 86400, 6240),
}
ORDER = ("5m", "15m", "30m", "1h", "4h", "1d")


def _closed(raw: list[dict[str, Any]], seconds: int) -> list[dict[str, Any]]:
    now_ms = int(datetime.now(timezone.utc).timestamp() * 1000)
    rows = []
    for candle in raw:
        try:
            stamp = float(candle["time"])
            if stamp < 10_000_000_000:
                stamp *= 1000
            values = {key: float(candle[key]) for key in ("open", "high", "low", "close")}
            volume = float(candle.get("volume") or 0)
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if stamp + seconds * 1000 > now_ms:
            continue
        rows.append({"time": int(stamp), **values, "volume": volume})
    unique = {row["time"]: row for row in rows}
    return [unique[key] for key in sorted(unique)]


def _circle(value: str | None) -> str:
    return {"BULLISH": "🟢", "BEARISH": "🔴", "NEUTRAL": "⚪"}.get(value or "", "⚫")


def _impulse_status(candles: list[dict[str, Any]]) -> tuple[str, str]:
    line, signal = _impulse_pair(candles)
    if not line or not signal:
        return "⚫", "داده ناکافی"
    current, trigger = line[-1], signal[-1]
    if current > trigger:
        direction = "صعودی"
        dot = "🟢"
    elif current < trigger:
        direction = "نزولی"
        dot = "🔴"
    else:
        direction = "خنثی"
        dot = "⚪"
    zero = "مثبت" if current > 0 else "منفی" if current < 0 else "روی صفر"
    return dot, f"{direction}، خط {zero} (خط={current:.6g}، سیگنال={trigger:.6g})"


def build_extended_report(client: Any, symbol: str) -> str:
    """Build the additional report sections from closed Kraken candles and NEXUS formulas."""
    lines = ["وضعیت فعلی روند ارز در سه تایم‌فریم:"]
    for label, (resolution, seconds, lookback_hours) in TREND_CONFIG.items():
        try:
            candles = _closed(client.get_candles(symbol, resolution, lookback_hours), seconds)
            if len(candles) < 200:
                lines.append(f"{label.upper()}: ⚫ داده ناکافی ({len(candles)} کندل بسته‌شده)")
                continue
            result = _classify_timeframe(candles)
            direction = result.get("direction_fa", "نامشخص")
            stage = result.get("stage_fa", "نامشخص")
            dot = "🟢" if result.get("direction") == "bullish" else "🔴" if result.get("direction") == "bearish" else "⚪"
            score = result.get("trend_score")
            score_text = f" | امتیاز جهت: {score}" if score is not None else ""
            lines.append(f"{label.upper()}: {dot} {direction} | مرحله: {stage}{score_text}")
        except Exception as exc:
            lines.append(f"{label.upper()}: ⚫ دریافت/تحلیل ناموفق ({type(exc).__name__})")

    lines.append("")
    try:
        rating = fetch_technical_ratings([symbol]).get(symbol, {})
        ratings = rating.get("ratings", {})
        rating_cells = [f"{tf}: {_circle(ratings.get(tf))}" for tf in ORDER]
        lines.append("Technical Rating | TradingView Recommend.All:")
        lines.append("  ".join(rating_cells))
    except Exception as exc:
        lines.append(f"Technical Rating: ⚫ در دسترس نیست ({type(exc).__name__})")

    lines.append("")
    lines.append("Impulse MACD در شش تایم‌فریم:")
    impulse_cells = []
    for label in ORDER:
        resolution, seconds, lookback_hours = IMPULSE_CONFIG[label]
        try:
            candles = _closed(client.get_candles(symbol, resolution, lookback_hours), seconds)
            dot, status = _impulse_status(candles)
            impulse_cells.append(f"{label}: {dot} {status}")
        except Exception as exc:
            impulse_cells.append(f"{label}: ⚫ ناموجود ({type(exc).__name__})")
    lines.extend(impulse_cells)
    return "\n".join(lines)
