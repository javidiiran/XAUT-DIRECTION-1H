"""Optional Telegram alert delivery for qualified scanner candidates."""
from datetime import datetime
from html import escape
from zoneinfo import ZoneInfo

import httpx


class TelegramNotifier:
    def __init__(self, bot_token="", chat_id="", client=None):
        self.bot_token = str(bot_token or "").strip()
        self.chat_id = str(chat_id or "").strip()
        self.enabled = bool(self.bot_token and self.chat_id)
        self.client = client or httpx.Client(timeout=12.0)

    @staticmethod
    def format_message(candidate, timestamp_ms):
        direction = candidate.get("direction", "unknown")
        direction_label = "PUMP / BUY" if direction == "up" else "DUMP / SELL"
        local_time = datetime.fromtimestamp(
            int(timestamp_ms) / 1000, tz=ZoneInfo("Asia/Tehran")
        ).strftime("%Y-%m-%d %H:%M:%S")
        score = candidate.get("ranking_score")
        move = candidate.get("initial_move_pct")
        rank = candidate.get("directional_market_rank")
        horizon = candidate.get("best_observed_path_horizon") or "n/a"
        lines = [
            f"<b>{direction_label} candidate</b>",
            f"Symbol: <code>{escape(str(candidate.get('symbol', '')))}</code>",
            f"Evidence rank: <b>{score if score is not None else 'n/a'}/100</b>",
            f"Initial move: {move if move is not None else 'n/a'}%",
            f"Market rank: {rank if rank is not None else 'n/a'}",
            f"Observed path: {escape(str(horizon))}",
            f"Stage: {escape(str(candidate.get('candidate_stage', 'n/a')))}",
            f"Time (Tehran): {local_time}",
            "<i>Heuristic research alert, not a calibrated probability or trade execution.</i>",
        ]
        return "\n".join(lines)

    def send(self, candidate, timestamp_ms):
        if not self.enabled:
            return False
        url = f"https://api.telegram.org/bot{self.bot_token}/sendMessage"
        response = self.client.post(url, json={
            "chat_id": self.chat_id,
            "text": self.format_message(candidate, timestamp_ms),
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        })
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, dict) or payload.get("ok") is not True:
            raise RuntimeError(f"Telegram rejected alert: {payload}")
        return True

    def close(self):
        if self.client:
            self.client.close()
