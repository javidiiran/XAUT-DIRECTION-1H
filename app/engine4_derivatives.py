from app.models import EngineResult

class DerivativesEngine:
    def evaluate(self, snapshot):
        return EngineResult('derivatives', snapshot.symbol, snapshot.timestamp_ms,
            'partial' if snapshot.open_interest is not None else 'missing',
            {'open_interest':snapshot.open_interest, 'funding_rate':snapshot.funding_rate,
             'open_interest_change':None, 'liquidation_flow':None,
             'positioning_interpretation':'insufficient_history'},
            ['Historical OI/funding and liquidation streams must be persisted before change/squeeze analysis.',
             'OI level alone cannot identify long versus short positioning.'])
