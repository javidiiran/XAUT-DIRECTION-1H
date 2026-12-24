from app.telegram_notifier import TelegramNotifier


class _Response:
    def raise_for_status(self):
        return None

    def json(self):
        return {"ok": True}


class _Client:
    def __init__(self):
        self.calls = []

    def post(self, url, json):
        self.calls.append((url, json))
        return _Response()

    def close(self):
        pass


def test_telegram_notifier_is_disabled_without_credentials():
    notifier = TelegramNotifier()
    assert notifier.enabled is False
    assert notifier.send({"symbol": "PF_TEST"}, 1_000_000) is False


def test_telegram_message_has_direction_score_and_tehran_timestamp():
    client = _Client()
    notifier = TelegramNotifier("token", "chat", client=client)
    candidate = {
        "symbol": "PF_TEST",
        "direction": "up",
        "ranking_score": 72.5,
        "initial_move_pct": 1.4,
        "directional_market_rank": 2,
        "best_observed_path_horizon": "3h",
        "candidate_stage": "early_move_under_2pct",
    }
    assert notifier.send(candidate, 1_000_000) is True
    assert len(client.calls) == 1
    url, payload = client.calls[0]
    assert url.endswith("/sendMessage")
    assert payload["chat_id"] == "chat"
    assert "PUMP / BUY" in payload["text"]
    assert "72.5/100" in payload["text"]
    assert "Time (Tehran):" in payload["text"]
