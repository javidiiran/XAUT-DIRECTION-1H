from dataclasses import dataclass
import os

@dataclass(frozen=True)
class Settings:
    base_url:str="https://futures.kraken.com"
    scan_interval_seconds:int=60
    watchlist_refresh_seconds:int=300
    min_quote_volume_usd:float=0.0
    enrichment_limit:int=40
    candle_count:int=200
    history_db_path:str="data/market_history.sqlite3"
    telegram_bot_token:str=""
    telegram_chat_id:str=""
    telegram_alert_cooldown_seconds:int=21600

    @classmethod
    def from_env(cls):
        return cls(base_url=os.getenv("KRAKEN_FUTURES_BASE_URL","https://futures.kraken.com"),
            scan_interval_seconds=int(os.getenv("SCAN_INTERVAL_SECONDS","60")),
            watchlist_refresh_seconds=int(os.getenv("WATCHLIST_REFRESH_SECONDS","300")),
            min_quote_volume_usd=float(os.getenv("MIN_QUOTE_VOLUME_USD","0")),
            enrichment_limit=int(os.getenv("ENRICHMENT_LIMIT","40")),
            candle_count=int(os.getenv("CANDLE_COUNT","200")),
            history_db_path=os.getenv("HISTORY_DB_PATH","data/market_history.sqlite3"),\n            telegram_bot_token=os.getenv("TELEGRAM_BOT_TOKEN",""),\n            telegram_chat_id=os.getenv("TELEGRAM_CHAT_ID",""),\n            telegram_alert_cooldown_seconds=int(os.getenv("TELEGRAM_ALERT_COOLDOWN_SECONDS","21600")))
