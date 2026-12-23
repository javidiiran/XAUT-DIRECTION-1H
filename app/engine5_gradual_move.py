from app.models import EngineResult

class GradualMoveEngine:
    TARGET_RETURN = 0.10
    HORIZON_HOURS = (3, 12)

    def evaluate(self, snapshot):
        return EngineResult('gradual_move', snapshot.symbol, snapshot.timestamp_ms, 'awaiting_history',
            {'target_up':0.10, 'target_down':-0.10, 'horizon_hours':(3,12),
             'persistence_score':None, 'efficiency_ratio':None, 'gradualness_score':None,
             'abrupt_spike_flag':None, 'probability_up_10pct':None, 'probability_down_10pct':None},
            ['Requires persisted multi-timeframe candles and chronological walk-forward calibration.',
             'Probabilities intentionally null until validated out-of-sample.'])
