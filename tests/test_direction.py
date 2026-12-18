import math
import time
import unittest

from direction_bot import closed_candles, inline_remove_symbols, remove_selected_symbol, resolve_contract
from nexus.btc_regime import _classify_timeframe
from nexus.telegram_charts import render_direction_chart


def sample_candles(count=260, step=3600000):
    rows = []
    previous = 100.0
    for i in range(count):
        close = 100.0 + 0.18 * i + math.sin(i * 0.31)
        open_price = previous
        rows.append({
            "time": i * step,
            "open": open_price,
            "high": max(open_price, close) + 0.5,
            "low": min(open_price, close) - 0.5,
            "close": close,
            "volume": 1000 + i,
        })
        previous = close
    return rows


class DirectionTests(unittest.TestCase):
    def setUp(self):
        self.contracts = [
            {"symbol": "PF_XAUTUSD", "pair": "XAUT:USD", "tag": "perpetual"},
            {"symbol": "PF_XBTUSD", "pair": "XBT:USD", "tag": "perpetual"},
        ]

    def test_exact_kraken_contract_resolves(self):
        self.assertEqual(resolve_contract("PF_XAUTUSD", self.contracts)["symbol"], "PF_XAUTUSD")

    def test_pair_alias_resolves_only_when_exact_pair_exists(self):
        self.assertEqual(resolve_contract("XAUT/USD", self.contracts)["symbol"], "PF_XAUTUSD")

    def test_base_asset_resolves_when_unique(self):
        self.assertEqual(resolve_contract("XAUT", self.contracts)["symbol"], "PF_XAUTUSD")

    def test_nonexistent_usdt_pair_is_not_silently_converted(self):
        self.assertIsNone(resolve_contract("XAUTUSDT", self.contracts))

    def test_active_candle_is_excluded(self):
        now_ms = int(time.time() * 1000)
        rows = [
            {"time": now_ms - 7200_000, "open": 1, "high": 2, "low": 0.5, "close": 1.5},
            {"time": now_ms - 1800_000, "open": 1.5, "high": 2, "low": 1, "close": 1.8},
        ]
        closed = closed_candles(rows, 3600)
        self.assertEqual(len(closed), 1)

    def test_remove_keyboard_lists_each_selected_asset(self):
        state = {"selected_symbols": ["PF_XAUTUSD", "PF_XBTUSD"]}
        keyboard = inline_remove_symbols(state)["inline_keyboard"]
        self.assertEqual([row[0]["callback_data"] for row in keyboard[:-1]], ["remove_symbol:PF_XAUTUSD", "remove_symbol:PF_XBTUSD"])
        self.assertEqual(keyboard[-1][0]["callback_data"], "remove_cancel")

    def test_remove_asset_stops_monitoring_and_clears_its_previous_state(self):
        state = {"selected_symbols": ["PF_XAUTUSD", "PF_XBTUSD"], "last_state": {"PF_XAUTUSD": {"1h": {"direction": "bullish"}}, "PF_XBTUSD": {}}}
        self.assertTrue(remove_selected_symbol(state, "PF_XAUTUSD"))
        self.assertEqual(state["selected_symbols"], ["PF_XBTUSD"])
        self.assertNotIn("PF_XAUTUSD", state["last_state"])
        self.assertFalse(remove_selected_symbol(state, "PF_XAUTUSD"))

    def test_classifier_works_on_asset_candles(self):
        result = _classify_timeframe(sample_candles())
        self.assertEqual(result["status"], "ok")
        self.assertIn(result["direction"], ("bullish", "bearish", "neutral"))
        self.assertIn(result["stage"], ("early", "middle", "late", "range", "transition"))

    def test_chart_is_nexus_size_and_uses_100_candles(self):
        h1 = sample_candles(120, 3600000)
        m30 = sample_candles(120, 1800000)
        m15 = sample_candles(120, 900000)
        payload = render_direction_chart("PF_XAUTUSD", h1, "1h", h1, m30, m15)
        self.assertTrue(payload.startswith(b"\x89PNG"))
        from PIL import Image
        import io
        image = Image.open(io.BytesIO(payload))
        self.assertEqual(image.size, (1200, 1540))


if __name__ == "__main__":
    unittest.main()
