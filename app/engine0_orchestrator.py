from app.kraken_client import KrakenFuturesClient
from app.engine1_market_data import MarketDataEngine
from app.engine2_activity import ActivityAnomalyEngine
from app.engine3_order_flow import OrderFlowEngine
from app.engine4_derivatives import DerivativesEngine
from app.engine5_gradual_move import GradualMoveEngine
from app.engine6_risk import RiskClassificationEngine

class Orchestrator:
    def __init__(self, settings):
        self.settings = settings
        self.client = KrakenFuturesClient(settings.base_url)
        self.market_engine = MarketDataEngine(
            self.client,
            enrichment_limit=settings.enrichment_limit,
            candle_count=settings.candle_count,
            min_quote_volume_usd=settings.min_quote_volume_usd,
        )
        self.engines = [ActivityAnomalyEngine(), OrderFlowEngine(), DerivativesEngine(), GradualMoveEngine()]
        self.risk_engine = RiskClassificationEngine()

    def run_once(self):
        try:
            snapshots = self.market_engine.collect(enrich=True)
            print(f"Engine 1: received {len(snapshots)} tradeable Kraken Futures contracts")
            events = []
            for snapshot in snapshots:
                results = [engine.evaluate(snapshot) for engine in self.engines]
                results.append(self.risk_engine.evaluate(snapshot))
                events.append(self.risk_engine.classify(snapshot, results))
            for event in events:
                print(event)
            return events
        finally:
            self.client.close()
