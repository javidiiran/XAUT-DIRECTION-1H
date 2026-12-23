"""Durable, append-only SQLite history for chronological feature calculations."""
import json
import sqlite3
from pathlib import Path

class HistoryStore:
    def __init__(self, path="data/market_history.sqlite3"):
        self.path = str(path)
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS snapshots (
                symbol TEXT NOT NULL, timestamp_ms INTEGER NOT NULL,
                price REAL, open_interest REAL, funding_rate REAL,
                payload TEXT NOT NULL, PRIMARY KEY(symbol,timestamp_ms))""")
            db.execute("CREATE INDEX IF NOT EXISTS ix_snapshots_symbol_time ON snapshots(symbol,timestamp_ms)")

    def _connect(self):
        return sqlite3.connect(self.path, timeout=15)

    def save(self, snapshot):
        payload = {
            "candles": snapshot.candles, "trades": snapshot.trades,
            "source_status": snapshot.source_status,
            "bid": snapshot.bid, "ask": snapshot.ask,
            "bid_depth": snapshot.bid_depth, "ask_depth": snapshot.ask_depth,
        }
        with self._connect() as db:
            db.execute("""INSERT OR REPLACE INTO snapshots
                (symbol,timestamp_ms,price,open_interest,funding_rate,payload)
                VALUES (?,?,?,?,?,?)""",
                (snapshot.symbol, snapshot.timestamp_ms, snapshot.price,
                 snapshot.open_interest, snapshot.funding_rate,
                 json.dumps(payload, separators=(",", ":"), allow_nan=False)))

    def recent(self, symbol, before_ms, limit=500):
        with self._connect() as db:
            rows = db.execute("""SELECT timestamp_ms,price,open_interest,funding_rate,payload
                FROM snapshots WHERE symbol=? AND timestamp_ms<?
                ORDER BY timestamp_ms DESC LIMIT ?""",
                (symbol, int(before_ms), int(limit))).fetchall()
        result=[]
        for ts, price, oi, funding, raw in reversed(rows):
            item=json.loads(raw)
            item.update({"timestamp_ms":ts,"price":price,"open_interest":oi,"funding_rate":funding})
            result.append(item)
        return result
