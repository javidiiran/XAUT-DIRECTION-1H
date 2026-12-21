import json
import math
import time
import unittest

from unittest.mock import patch

from direction_bot import _publish_nexus_btc_lifecycle_transition, closed_candles, fetch_futures_contracts, inline_remove_symbols, main_menu, main_menu_keyboard, process_callback, remove_selected_symbol, report_current_status, resolve_contract, scan_selected_assets
from nexus.market_data import KrakenPublicClient
from nexus.btc_regime import _classify_timeframe
from nexus.nexus_direction_core import analyze_asset, classify_asset_timeframe, _aggregate_15m_to_30m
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


def directional_candles(count=260, step=3600000, direction=1):
    rows = []
    previous = 100.0
    for i in range(count):
        close = 100.0 + direction * 0.4 * i + math.sin(i * 0.31)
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

    def test_contract_selector_keeps_open_markets_and_excludes_closed_underlyings(self):
        rows = [
            {"symbol": "PF_XAUTUSD", "tag": "perpetual", "isUnderlyingMarketClosed": False},
            {"symbol": "PF_XBTUSD", "tag": "perpetual", "isUnderlyingMarketClosed": True},
            {"symbol": "PF_ETHUSD", "tag": "perpetual"},
        ]
        response = type("Response", (), {
            "raise_for_status": lambda self: None,
            "json": lambda self: {"tickers": rows},
        })()
        with patch("direction_bot.HTTP.get", return_value=response):
            contracts = fetch_futures_contracts()
        self.assertEqual([row["symbol"] for row in contracts], ["PF_XAUTUSD", "PF_ETHUSD"])

    def test_market_universe_keeps_open_underlying_and_excludes_closed(self):
        client = KrakenPublicClient()
        rows = [
            {"symbol": "PF_XAUTUSD", "pair": "XAUT:USD", "tag": "perpetual", "isUnderlyingMarketClosed": False},
            {"symbol": "PF_XBTUSD", "pair": "XBT:USD", "tag": "perpetual", "isUnderlyingMarketClosed": True},
            {"symbol": "PF_ETHUSD", "pair": "ETH:USD", "tag": "perpetual"},
        ]
        with patch.object(client, "_get", return_value={"tickers": rows}), \
             patch.object(client, "_spot_crypto_asset_names", return_value={"XAUT", "XBT", "ETH"}):
            tickers = client.get_perpetual_tickers()
        self.assertEqual([row["symbol"] for row in tickers], ["PF_XAUTUSD", "PF_ETHUSD"])

    def test_nexus_engine1_asset_classifier_matches_expected_1h_direction(self):
        result = classify_asset_timeframe(directional_candles())
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["direction"], "bullish")
        self.assertIn(result["trend_stage"], ("early", "middle", "late", "range"))

    def test_nexus_engine1_requires_4h_confirmation_and_btc_direction_gate(self):
        h1 = directional_candles(260, 3600000, 1)
        h4_aligned = directional_candles(100, 4 * 3600000, 1)
        h4_opposed = directional_candles(100, 4 * 3600000, -1)
        m15 = directional_candles(280, 15 * 60 * 1000, 1)
        allowed = analyze_asset(h1, h4_aligned, m15, "bullish")
        opposed_4h = analyze_asset(h1, h4_opposed, m15, "bullish")
        opposed_btc = analyze_asset(h1, h4_aligned, m15, "bearish")
        self.assertTrue(allowed["four_hour_confirmed"])
        self.assertTrue(allowed["market_direction_allowed"])
        self.assertEqual(allowed["scan_direction_4h"], "bullish")
        self.assertFalse(opposed_4h["four_hour_confirmed"])
        self.assertFalse(opposed_4h["market_direction_allowed"])
        self.assertFalse(opposed_btc["market_direction_allowed"])
        self.assertFalse(opposed_btc["start_15m_ready"])
        self.assertFalse(opposed_btc["start_30m_ready"])

    def test_nexus_30m_trigger_uses_only_complete_15m_pairs(self):
        rows = directional_candles(101, 15 * 60 * 1000, 1)
        aggregated = _aggregate_15m_to_30m(rows)
        self.assertLessEqual(len(aggregated), len(rows) // 2 + 1)
        self.assertTrue(all(row["time"] % (30 * 60 * 1000) == 0 for row in aggregated))
        self.assertTrue(all(row["high"] >= row["low"] for row in aggregated))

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

    def test_main_menu_exposes_status_and_no_global_timeframe_button(self):
        with patch("direction_bot.send_message") as send:
            main_menu({"selected_symbols": ["PF_XAUTUSD"], "selected_timeframes": {"PF_XAUTUSD": "1h"}})
        markup = send.call_args.args[1]
        callbacks = [button["callback_data"] for row in markup["inline_keyboard"] for button in row]
        self.assertIn("report_current", callbacks)
        self.assertNotIn("tf_start", callbacks)
        self.assertIn("۱ ساعته", send.call_args.args[0])

    def test_main_menu_places_one_toggle_per_asset_before_final_asset_selection(self):
        state = {
            "selected_symbols": ["PF_XAUTUSD", "PF_XBTUSD"],
            "asset_enabled": {"PF_XAUTUSD": True, "PF_XBTUSD": False},
        }
        rows = main_menu_keyboard(state)["inline_keyboard"]
        self.assertEqual(rows[2][0]["text"], "🟩 PF_XAUTUSD")
        self.assertEqual(rows[2][0]["callback_data"], "toggle_asset:PF_XAUTUSD")
        self.assertEqual(rows[3][0]["text"], "🟥 PF_XBTUSD")
        self.assertEqual(rows[3][0]["callback_data"], "toggle_asset:PF_XBTUSD")
        self.assertEqual(rows[-1][0]["callback_data"], "asset_start")

    def test_asset_toggle_flips_state_and_edits_existing_telegram_keyboard(self):
        state = {"selected_symbols": ["PF_XAUTUSD"], "asset_enabled": {"PF_XAUTUSD": True}}
        callback = {
            "id": "callback-1",
            "data": "toggle_asset:PF_XAUTUSD",
            "message": {"message_id": 77, "chat": {"id": 123}},
        }
        with patch("direction_bot.telegram") as telegram_call:
            process_callback(callback, state)
        self.assertFalse(state["asset_enabled"]["PF_XAUTUSD"])
        edit = next(call for call in telegram_call.call_args_list if call.args[0] == "editMessageReplyMarkup")
        markup = json.loads(edit.args[1]["reply_markup"])
        self.assertEqual(markup["inline_keyboard"][2][0]["text"], "🟥 PF_XAUTUSD")
        self.assertEqual(edit.args[1]["message_id"], "77")

    def test_paused_asset_is_not_scanned_and_keeps_its_previous_baseline(self):
        state = {
            "selected_symbols": ["PF_XAUTUSD", "PF_XBTUSD"],
            "selected_timeframes": {"PF_XAUTUSD": "1h", "PF_XBTUSD": "4h"},
            "asset_enabled": {"PF_XAUTUSD": False, "PF_XBTUSD": True},
        }
        paused_signature = {"direction": "bearish", "stage": "late"}
        scan_state = {"last_state": {"PF_XAUTUSD": {"1h": paused_signature.copy()}}}
        result = {
            "status": "ok", "direction": "bullish", "stage": "middle",
            "direction_fa": "صعودی", "stage_fa": "میانی",
            "trend_strength_fa": "قوی", "trend_score": 80, "confidence": 90,
            "adx14": 25, "rsi14": 60, "last_closed_candle_time": 123456,
        }
        with patch("direction_bot.read_latest_snapshot", return_value={"assets": {}}), patch("direction_bot.KrakenPublicClient"), patch("direction_bot.analyze_symbol", return_value=result) as analyze, patch("direction_bot.build_extended_report", return_value="گزارش"), patch("direction_bot.send_message"), patch("direction_bot.fetch_direction_charts", return_value=[("1h", b"a"), ("30m", b"b"), ("15m", b"c")]), patch("direction_bot.send_photo"), patch("direction_bot.write_latest_snapshot") as publish, patch("direction_bot.write_scan_state"):
            scan_selected_assets(state, scan_state)
        analyze.assert_called_once()
        self.assertEqual(analyze.call_args.args[1:], ("PF_XBTUSD", "1h"))
        self.assertEqual(scan_state["last_state"]["PF_XAUTUSD"]["1h"], paused_signature)
        self.assertEqual(publish.call_args.args[0]["selected_symbols"], ["PF_XBTUSD"])

    def test_current_status_button_reads_saved_snapshot_without_live_scan(self):
        state = {"selected_symbols": ["PF_XAUTUSD", "PF_XBTUSD"], "selected_timeframes": {"PF_XAUTUSD": "1h", "PF_XBTUSD": "1h"}}
        snapshot = {
            "generated_at": "2026-12-18T20:00:00+00:00",
            "timeframes": {"PF_XAUTUSD": "1h", "PF_XBTUSD": "1h"},
            "selected_symbols": ["PF_XAUTUSD", "PF_XBTUSD"],
            "assets": {
                symbol: {
                    "status": "ok",
                    "last_success_at": "2026-12-18T20:00:00+00:00",
                    "report_text": f"DIRECTION | تغییر وضعیت روند\nارز: {symbol}\nTechnical Rating / Impulse",
                }
                for symbol in state["selected_symbols"]
            },
        }
        with patch("direction_bot.read_latest_snapshot", return_value=snapshot) as read_snapshot, patch("direction_bot.KrakenPublicClient") as client, patch("direction_bot.analyze_symbol") as analyze, patch("direction_bot.send_message") as send, patch("direction_bot.main_menu"):
            report_current_status(state)
        read_snapshot.assert_called_once()
        client.assert_not_called()
        analyze.assert_not_called()
        messages = [call.args[0] for call in send.call_args_list]
        self.assertTrue(any("PF_XAUTUSD" in message for message in messages))
        self.assertTrue(any("PF_XBTUSD" in message for message in messages))
        self.assertTrue(any("بدون اسکن جدید" in message for message in messages))

    def test_scan_persists_fresh_report_for_every_asset_even_without_direction_change(self):
        symbols = ["PF_XAUTUSD", "PF_XBTUSD"]
        state = {"selected_symbols": symbols, "selected_timeframes": {"PF_XAUTUSD": "1h", "PF_XBTUSD": "4h"}}
        signature = {"direction": "bullish", "stage": "middle"}
        scan_state = {"last_state": {"PF_XAUTUSD": {"1h": signature.copy()}, "PF_XBTUSD": {"1h": signature.copy()}}}
        result = {
            "status": "ok", "direction": "bullish", "stage": "middle",
            "direction_fa": "صعودی", "stage_fa": "میانی",
            "trend_strength_fa": "قوی", "trend_score": 80, "confidence": 90,
            "adx14": 25, "rsi14": 60, "last_closed_candle_time": 123456,
        }
        with patch("direction_bot.read_latest_snapshot", return_value={"assets": {}}), patch("direction_bot.KrakenPublicClient"), patch("direction_bot.analyze_symbol", return_value=result) as analyze, patch("direction_bot.build_extended_report", return_value="Technical Rating / Impulse"), patch("direction_bot.send_message") as send, patch("direction_bot.fetch_direction_charts") as charts, patch("direction_bot.write_latest_snapshot") as publish, patch("direction_bot.write_scan_state"):
            scan_selected_assets(state, scan_state)
        saved = publish.call_args.args[0]
        self.assertEqual(analyze.call_args_list[0].args[2], "1h")
        self.assertEqual(analyze.call_args_list[1].args[2], "1h")
        self.assertEqual(saved["timeframes"], {"PF_XAUTUSD": "1h", "PF_XBTUSD": "1h"})
        self.assertEqual(saved["selected_symbols"], symbols)
        self.assertEqual(set(saved["assets"]), set(symbols))
        self.assertTrue(all(saved["assets"][symbol]["status"] == "ok" for symbol in symbols))
        self.assertTrue(all("Technical Rating / Impulse" in saved["assets"][symbol]["report_text"] for symbol in symbols))
        send.assert_not_called()
        charts.assert_not_called()

    def test_nexus_lifecycle_report_baselines_then_reports_stage_change(self):
        state = {}
        early = {"timeframes": {"1h": {"status": "ok", "direction": "bullish", "stage": "early"}}}
        middle = {"timeframes": {"1h": {"status": "ok", "direction": "bullish", "stage": "middle"}}}
        with patch("direction_bot.send_message") as send:
            self.assertFalse(_publish_nexus_btc_lifecycle_transition(early, state))
            send.assert_not_called()
            self.assertTrue(_publish_nexus_btc_lifecycle_transition(middle, state))
        report = send.call_args.args[0]
        self.assertIn("NEXUS FUTURES | گزارش مستقل تغییر روند بیت‌کوین (1H)", report)
        self.assertIn("تغییر مرحله روند صعودی: شروع / انتقال ← ادامه", report)
        self.assertEqual(state["btc_lifecycle_1h_direction"], "bullish")
        self.assertEqual(state["btc_lifecycle_1h_stage_key"], "bullish:middle")

    def test_nexus_lifecycle_report_mirrors_direction_flip_and_three_hour_window(self):
        state = {
            "btc_lifecycle_1h_direction": "bullish",
            "btc_lifecycle_1h_stage_key": "bullish:middle",
        }
        bearish = {"timeframes": {"1h": {"status": "ok", "direction": "bearish", "stage": "early"}}}
        with patch("direction_bot.send_message") as send:
            self.assertTrue(_publish_nexus_btc_lifecycle_transition(bearish, state))
        report = send.call_args.args[0]
        self.assertIn("تغییر جهت: صعودی ← نزولی", report)
        self.assertIn("مرحله آغازین جهت جدید: شروع / انتقال", report)
        self.assertEqual(state["btc_direction_signal_window"]["direction"], "bearish")
        self.assertEqual(
            state["btc_direction_signal_window"]["trigger"],
            "reported_btc_1h_direction_flip",
        )

    def test_nexus_lifecycle_report_uses_neutral_transition_without_stage(self):
        state = {
            "btc_lifecycle_1h_direction": "bearish",
            "btc_lifecycle_1h_stage_key": "bearish:middle",
        }
        neutral = {"timeframes": {"1h": {"status": "ok", "direction": "neutral", "stage": "range"}}}
        with patch("direction_bot.send_message") as send:
            self.assertTrue(_publish_nexus_btc_lifecycle_transition(neutral, state))
        report = send.call_args.args[0]
        self.assertIn("جهت فعلی BTC: خنثی", report)
        self.assertIn("با خنثی شدن جهت BTC", report)
        self.assertIsNone(state["btc_lifecycle_1h_stage_key"])

    def test_btc_lifecycle_monitor_runs_even_when_no_assets_are_selected(self):
        state = {}
        scan_state = {
            "btc_lifecycle_1h_direction": "bullish",
            "btc_lifecycle_1h_stage_key": "bullish:middle",
        }
        bearish = {"timeframes": {"1h": {"status": "ok", "direction": "bearish", "stage": "early"}}}
        with patch("direction_bot.KrakenPublicClient"), \
             patch("direction_bot._load_btc_regime", return_value=bearish), \
             patch("direction_bot.send_message") as send, \
             patch("direction_bot.write_scan_state") as save_state, \
             patch("direction_bot.write_latest_snapshot") as save_snapshot:
            scan_selected_assets(state, scan_state)
        send.assert_called_once()
        save_state.assert_called_once_with(scan_state)
        save_snapshot.assert_not_called()
        self.assertIn("تغییر جهت: صعودی ← نزولی", send.call_args.args[0])

    def test_classifier_works_on_asset_candles(self):
        result = _classify_timeframe(sample_candles())
        self.assertEqual(result["status"], "ok")
        self.assertIn(result["direction"], ("bullish", "bearish", "neutral"))
        self.assertIn(result["stage"], ("early", "middle", "late", "range"))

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
