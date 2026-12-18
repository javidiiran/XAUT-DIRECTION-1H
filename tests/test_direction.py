import math
import time
import unittest

from unittest.mock import patch

from direction_bot import closed_candles, inline_remove_symbols, main_menu, remove_selected_symbol, report_current_status, resolve_contract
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

    def test_main_menu_exposes_current_status_report_button(self):
        with patch("direction_bot.send_message") as send:
            main_menu({"selected_symbols": ["PF_XAUTUSD"], "timeframe": "1h"})
        markup = send.call_args.args[1]
        callbacks = [button["callback_data"] for row in markup["inline_keyboard"] for button in row]
        self.assertIn("report_current", callbacks)

    def test_current_status_report_covers_every_selected_asset(self):
        state = {"selected_symbols": ["PF_XAUTUSD", "PF_XBTUSD"], "timeframe": "1h"}
        result = {
            "status": "ok", "direction_fa": "صعودی", "stage_fa": "ابتدایی",
            "trend_strength_fa": "قوی", "trend_score": 80, "confidence": 90,
            "adx14": 25, "rsi14": 60,
        }
        with patch("direction_bot.KrakenPublicClient"), patch("direction_bot.analyze_symbol", return_value=result), patch("direction_bot.build_extended_report", return_value="Technical Rating / Impulse"), patch("direction_bot.fetch_direction_charts", return_value=[("1h", b"1"), ("30m", b"2"), ("15m", b"3")]), patch("direction_bot.send_photo") as photo, patch("direction_bot.send_message") as send, patch("direction_bot.main_menu"):
            report_current_status(state)
        messages = [call.args[0] for call in send.call_args_list]
        self.assertTrue(any("PF_XAUTUSD" in message for message in messages))
        self.assertTrue(any("PF_XBTUSD" in message for message in messages))
        self.assertEqual(sum("ارز: PF_" in message and "گزارش وضعیت فعلی" in message for message in messages), 2)
        self.assertEqual(sum("Technical Rating / Impulse" in message for message in messages), 2)
        self.assertEqual(photo.call_count, 6)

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
