"""Volatile rolling history for live scanning; nothing is written to disk."""
from collections import defaultdict, deque
from datetime import datetime
from zoneinfo import ZoneInfo


class MemoryHistoryStore:
    """Bounded RAM-only state. It is intentionally empty after process restart."""

    def __init__(self, snapshot_limit=500, candle_limits=None, event_limit=5000):
        self.snapshot_limit = max(50, int(snapshot_limit))
        self.candle_limits = candle_limits or {"30s": 2400, "1m": 1800, "5m": 200, "15m": 100}
        self.event_limit = max(100, int(event_limit))
        self._snapshots = defaultdict(lambda: deque(maxlen=self.snapshot_limit))
        self._candles = defaultdict(lambda: defaultdict(deque))
        self._events = deque(maxlen=self.event_limit)
        self._alerts = {}
        self._rankings = {}
        self._daily_leaders = {}

    def save(self, snapshot):
        payload = {
            "trades": list(snapshot.trades[-500:]),
            "source_status": dict(snapshot.source_status),
            "bid": snapshot.bid, "ask": snapshot.ask,
            "bid_depth": snapshot.bid_depth, "ask_depth": snapshot.ask_depth,
            "book_updates": list(snapshot.book_updates[-500:]),
        }
        self._snapshots[snapshot.symbol].append({
            "timestamp_ms": int(snapshot.timestamp_ms), "price": snapshot.price,
            "open_interest": snapshot.open_interest, "funding_rate": snapshot.funding_rate,
            **payload,
        })
        for candle in snapshot.candles:
            try:
                resolution = str(candle["resolution"])
                limit = int(self.candle_limits.get(resolution, 500))
                key = (snapshot.symbol, resolution)
                if key not in self._candles or self._candles[key].maxlen != limit:
                    existing = list(self._candles[key])[-limit:]
                    self._candles[key] = deque(existing, maxlen=limit)
                rows = self._candles[key]
                item = {**candle, "time": int(candle["time"]), "resolution": resolution}
                if rows and rows[-1]["time"] == item["time"]:
                    rows[-1] = item
                elif not rows or rows[-1]["time"] < item["time"]:
                    rows.append(item)
                else:
                    merged = {x["time"]: x for x in rows}
                    merged[item["time"]] = item
                    self._candles[key] = deque(
                        (merged[t] for t in sorted(merged)[-limit:]), maxlen=limit
                    )
            except (KeyError, TypeError, ValueError):
                continue

    def recent(self, symbol, before_ms, limit=500):
        rows = [x for x in self._snapshots.get(symbol, ()) if x["timestamp_ms"] < int(before_ms)]
        return rows[-max(0, int(limit)):]

    def load_candles(self, symbol, resolution, before_ms, limit=300):
        rows = self._candles.get((symbol, resolution), ())
        eligible = [dict(x) for x in rows if int(x.get("time", 0)) < int(before_ms)]
        return eligible[-max(0, int(limit)):]

    def save_event(self, event):
        self._events.append(event)

    def alert_due(self, symbol, direction, timestamp_ms, cooldown_ms):
        previous = self._alerts.get((str(symbol), str(direction)))
        return previous is None or int(timestamp_ms) - previous >= int(cooldown_ms)

    def record_alert_sent(self, symbol, direction, timestamp_ms):
        self._alerts[(str(symbol), str(direction))] = int(timestamp_ms)

    def save_ranking(self, timestamp_ms, candidates, timezone_name="Asia/Tehran"):
        local_date = datetime.fromtimestamp(
            int(timestamp_ms) / 1000, tz=ZoneInfo(timezone_name)
        ).date().isoformat()
        copied = [dict(x) for x in candidates]
        self._rankings[local_date] = {"timestamp_ms": int(timestamp_ms), "candidates": copied}
        leaders = self._daily_leaders.setdefault(local_date, {})
        for candidate in copied:
            symbol, direction, score = (
                candidate.get("symbol"), candidate.get("direction"), candidate.get("ranking_score")
            )
            if direction not in ("up", "down") or not symbol or not isinstance(score, (int, float)):
                continue
            key = (str(symbol), direction)
            prior = leaders.get(key)
            if prior is None or float(score) > prior["daily_best_score"]:
                leaders[key] = {
                    **candidate, "daily_best_score": float(score),
                    "daily_best_timestamp_ms": int(timestamp_ms),
                }
        # Keep only the current and previous two Tehran trading dates in RAM.
        for old_date in sorted(self._rankings)[:-3]:
            self._rankings.pop(old_date, None)
            self._daily_leaders.pop(old_date, None)
        return local_date

    def daily_leaders(self, local_date):
        leaders = list(self._daily_leaders.get(str(local_date), {}).values())
        output = []
        for direction in ("down", "up"):
            group = sorted(
                (x for x in leaders if x.get("direction") == direction),
                key=lambda x: x["daily_best_score"], reverse=True
            )
            for rank, candidate in enumerate(group, 1):
                output.append({
                    **candidate, "daily_directional_rank": rank,
                    "top_ten_daily_leader": rank <= 10,
                })
        return output

    def latest_ranking(self, local_date):
        value = self._rankings.get(str(local_date))
        return None if value is None else {
            "timestamp_ms": value["timestamp_ms"],
            "candidates": [dict(x) for x in value["candidates"]],
        }
