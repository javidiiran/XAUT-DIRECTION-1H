from app.models import EngineResult, ScanEvent

class RiskClassificationEngine:
    def evaluate(self, snapshot):
        spread = ((snapshot.ask - snapshot.bid) / ((snapshot.ask + snapshot.bid) / 2)
                  if snapshot.ask is not None and snapshot.bid is not None and snapshot.ask >= snapshot.bid and snapshot.ask + snapshot.bid > 0 else None)
        return EngineResult('risk', snapshot.symbol, snapshot.timestamp_ms, 'partial',
            {'spread_fraction':spread, 'risk_score':None, 'abrupt_move_excluded':None,
             'classification':'unclassified'},
            ['Requires L2 depth, spread history and intrahorizon price path to estimate trap/liquidity risk.'])

    def classify(self, snapshot, results):
        by_engine = {r.engine:r for r in results}
        activity = by_engine['activity'].values.get('activity_score')
        return ScanEvent(snapshot.symbol, snapshot.timestamp_ms, 'undetermined', 'monitoring',
            activity, None, by_engine['derivatives'].values, None, None,
            reasons=['Bootstrap only: no validated gradual +10%/-10% forecast is available yet.'])
