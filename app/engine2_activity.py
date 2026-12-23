from collections import defaultdict, deque
from statistics import median
from app.models import EngineResult

class ActivityAnomalyEngine:
    def __init__(self, window=288, min_samples=30):
        self.history = defaultdict(lambda: deque(maxlen=window))
        self.min_samples = min_samples

    def evaluate(self, snapshot):
        value = snapshot.quote_volume
        history = self.history[snapshot.symbol]
        baseline = median(history) if len(history) >= self.min_samples else None
        ratio = value / baseline if value is not None and baseline and baseline > 0 else None
        if value is not None and value > 0: history.append(value)
        score = min(100.0, ratio * 20.0) if ratio is not None else None
        return EngineResult('activity', snapshot.symbol, snapshot.timestamp_ms,
            'ready' if ratio is not None else 'warming_up',
            {'quote_volume':value, 'rolling_median':baseline, 'relative_volume':ratio,
             'activity_score':score, 'history_samples':len(history)},
            ['Per-symbol rolling baseline only; time-of-day normalization and durable history are pending.'])
