"""Durable SQLite history for snapshots, completed candles and classified events."""
import json, sqlite3
from pathlib import Path
from datetime import datetime
from zoneinfo import ZoneInfo

class HistoryStore:
    def __init__(self,path="data/market_history.sqlite3"):
        self.path=str(path); Path(self.path).parent.mkdir(parents=True,exist_ok=True)
        with self._connect() as db:
            db.execute("""CREATE TABLE IF NOT EXISTS snapshots(
                symbol TEXT NOT NULL,timestamp_ms INTEGER NOT NULL,price REAL,open_interest REAL,
                funding_rate REAL,payload TEXT NOT NULL,PRIMARY KEY(symbol,timestamp_ms))""")
            db.execute("""CREATE TABLE IF NOT EXISTS candles(
                symbol TEXT NOT NULL,resolution TEXT NOT NULL,time_ms INTEGER NOT NULL,
                open REAL,high REAL,low REAL,close REAL,volume REAL,trades REAL,
                PRIMARY KEY(symbol,resolution,time_ms))""")
            db.execute("""CREATE TABLE IF NOT EXISTS events(
                symbol TEXT NOT NULL,timestamp_ms INTEGER NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(symbol,timestamp_ms))""")
            db.execute("""CREATE TABLE IF NOT EXISTS ranking_snapshots(
                local_date TEXT NOT NULL,timestamp_ms INTEGER NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(timestamp_ms))""")
            db.execute("CREATE INDEX IF NOT EXISTS ix_rankings_date_time ON ranking_snapshots(local_date,timestamp_ms)")
            db.execute("""CREATE TABLE IF NOT EXISTS daily_leaders(
                local_date TEXT NOT NULL,symbol TEXT NOT NULL,direction TEXT NOT NULL,
                ranking_score REAL NOT NULL,timestamp_ms INTEGER NOT NULL,payload TEXT NOT NULL,
                PRIMARY KEY(local_date,symbol,direction))""")
            db.execute("CREATE INDEX IF NOT EXISTS ix_daily_leaders_date_direction ON daily_leaders(local_date,direction,ranking_score DESC)")
            db.execute("CREATE INDEX IF NOT EXISTS ix_snapshots_symbol_time ON snapshots(symbol,timestamp_ms)")
            db.execute("CREATE INDEX IF NOT EXISTS ix_candles_symbol_time ON candles(symbol,resolution,time_ms)")
            db.execute("""CREATE TABLE IF NOT EXISTS telegram_alerts(\n                symbol TEXT NOT NULL,direction TEXT NOT NULL,last_sent_ms INTEGER NOT NULL,\n                PRIMARY KEY(symbol,direction))""")

    def _connect(self): return sqlite3.connect(self.path,timeout=15)

    def save(self,snapshot):
        payload={"trades":snapshot.trades[-500:],"source_status":snapshot.source_status,
            "bid":snapshot.bid,"ask":snapshot.ask,"bid_depth":snapshot.bid_depth,
            "ask_depth":snapshot.ask_depth,"book_updates":snapshot.book_updates[-500:]}
        with self._connect() as db:
            db.execute("""INSERT OR REPLACE INTO snapshots
                (symbol,timestamp_ms,price,open_interest,funding_rate,payload) VALUES(?,?,?,?,?,?)""",
                (snapshot.symbol,snapshot.timestamp_ms,snapshot.price,snapshot.open_interest,
                 snapshot.funding_rate,json.dumps(payload,separators=(",",":"),allow_nan=False)))
            for c in snapshot.candles:
                try:
                    db.execute("""INSERT OR REPLACE INTO candles
                        (symbol,resolution,time_ms,open,high,low,close,volume,trades)
                        VALUES(?,?,?,?,?,?,?,?,?)""",
                        (snapshot.symbol,c["resolution"],int(c["time"]),float(c["open"]),
                         float(c["high"]),float(c["low"]),float(c["close"]),float(c["volume"]),
                         float(c.get("trades",0))))
                except (KeyError,TypeError,ValueError): continue

    def recent(self,symbol,before_ms,limit=500):
        with self._connect() as db:
            rows=db.execute("""SELECT timestamp_ms,price,open_interest,funding_rate,payload
                FROM snapshots WHERE symbol=? AND timestamp_ms<? ORDER BY timestamp_ms DESC LIMIT ?""",
                (symbol,int(before_ms),int(limit))).fetchall()
        out=[]
        for ts,price,oi,funding,raw in reversed(rows):
            item=json.loads(raw); item.update({"timestamp_ms":ts,"price":price,
                "open_interest":oi,"funding_rate":funding}); out.append(item)
        return out

    def load_candles(self,symbol,resolution,before_ms,limit=300):
        with self._connect() as db:
            rows=db.execute("""SELECT time_ms,open,high,low,close,volume,trades FROM candles
                WHERE symbol=? AND resolution=? AND time_ms<? ORDER BY time_ms DESC LIMIT ?""",
                (symbol,resolution,int(before_ms),int(limit))).fetchall()
        return [{"time":r[0],"open":r[1],"high":r[2],"low":r[3],"close":r[4],
                 "volume":r[5],"trades":r[6],"resolution":resolution} for r in reversed(rows)]

    def save_event(self,event):
        payload={k:getattr(event,k) for k in event.__dataclass_fields__}
        with self._connect() as db:
            db.execute("INSERT OR REPLACE INTO events(symbol,timestamp_ms,payload) VALUES(?,?,?)",
                (event.symbol,event.timestamp_ms,json.dumps(payload,separators=(",",":"),allow_nan=False)))


    def alert_due(self, symbol, direction, timestamp_ms, cooldown_ms):
        with self._connect() as db:
            row = db.execute(
                "SELECT last_sent_ms FROM telegram_alerts WHERE symbol=? AND direction=?",
                (str(symbol), str(direction))
            ).fetchone()
        return row is None or int(timestamp_ms) - int(row[0]) >= int(cooldown_ms)

    def record_alert_sent(self, symbol, direction, timestamp_ms):
        with self._connect() as db:
            db.execute(
                """INSERT INTO telegram_alerts(symbol,direction,last_sent_ms) VALUES(?,?,?)
                ON CONFLICT(symbol,direction) DO UPDATE SET last_sent_ms=excluded.last_sent_ms""",
                (str(symbol), str(direction), int(timestamp_ms))
            )

    def save_ranking(self, timestamp_ms, candidates, timezone_name="Asia/Tehran"):
        """Persist the complete qualifying market ranking under the local trading date."""
        local_date = datetime.fromtimestamp(
            int(timestamp_ms) / 1000, tz=ZoneInfo(timezone_name)
        ).date().isoformat()
        payload = json.dumps(candidates, separators=(",", ":"), allow_nan=False)
        with self._connect() as db:
            db.execute(
                "INSERT OR REPLACE INTO ranking_snapshots(local_date,timestamp_ms,payload) VALUES(?,?,?)",
                (local_date, int(timestamp_ms), payload)
            )
            for candidate in candidates:
                direction=candidate.get("direction")
                symbol=candidate.get("symbol")
                score=candidate.get("ranking_score")
                if direction not in ("up","down") or not symbol or not isinstance(score,(int,float)):
                    continue
                candidate_payload=json.dumps(candidate,separators=(",",":"),allow_nan=False)
                db.execute("""INSERT INTO daily_leaders
                    (local_date,symbol,direction,ranking_score,timestamp_ms,payload)
                    VALUES(?,?,?,?,?,?)
                    ON CONFLICT(local_date,symbol,direction) DO UPDATE SET
                    ranking_score=excluded.ranking_score,
                    timestamp_ms=excluded.timestamp_ms,
                    payload=excluded.payload
                    WHERE excluded.ranking_score>daily_leaders.ranking_score""",
                    (local_date,str(symbol),direction,float(score),int(timestamp_ms),candidate_payload))
        return local_date

    def daily_leaders(self, local_date):
        """Return each contract's strongest qualifying alert seen during the local day."""
        with self._connect() as db:
            rows=db.execute("""SELECT symbol,direction,ranking_score,timestamp_ms,payload
                FROM daily_leaders WHERE local_date=?
                ORDER BY direction ASC,ranking_score DESC""",(str(local_date),)).fetchall()
        out=[]
        ranks={"up":0,"down":0}
        for symbol,direction,score,ts,raw in rows:
            ranks[direction]+=1
            # Return every qualified daily leader; top ten is rank metadata only.
            candidate=json.loads(raw)
            candidate.update({"symbol":symbol,"direction":direction,
                "daily_best_score":score,"daily_best_timestamp_ms":ts,
                "daily_directional_rank":ranks[direction],
                "top_ten_daily_leader":ranks[direction] <= 10})
            out.append(candidate)
        return out

    def latest_ranking(self, local_date):
        with self._connect() as db:
            row = db.execute(
                "SELECT timestamp_ms,payload FROM ranking_snapshots WHERE local_date=? "
                "ORDER BY timestamp_ms DESC LIMIT 1", (str(local_date),)
            ).fetchone()
        if row is None:
            return None
        return {"timestamp_ms": row[0], "candidates": json.loads(row[1])}
