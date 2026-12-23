"""Engine 0: long-running orchestration, durable history and sequential evidence handoff."""
import time
from app.kraken_client import KrakenFuturesClient
from app.history import HistoryStore
from app.engine1_market_data import MarketDataEngine
from app.engine2_activity import ActivityAnomalyEngine
from app.engine3_order_flow import OrderFlowEngine
from app.engine4_derivatives import DerivativesEngine
from app.engine5_gradual_move import GradualMoveEngine
from app.engine6_risk import RiskClassificationEngine

class Orchestrator:
    def __init__(self,settings,client=None,history=None):
        self.settings=settings
        self.client=client or KrakenFuturesClient(settings.base_url)
        self.history=history or HistoryStore()
        self.market_engine=MarketDataEngine(self.client,enrichment_limit=settings.enrichment_limit,
            candle_count=settings.candle_count,min_quote_volume_usd=settings.min_quote_volume_usd)
        self.activity=ActivityAnomalyEngine()
        self.flow=OrderFlowEngine()
        self.derivatives=DerivativesEngine()
        self.gradual=GradualMoveEngine()
        self.risk=RiskClassificationEngine()

    def run_once(self):
        snapshots=self.market_engine.collect(enrich=True)
        events=[]
        for snapshot in snapshots:
            prior=self.history.recent(snapshot.symbol,snapshot.timestamp_ms,limit=500)
            results=[]
            results.append(self.activity.evaluate(snapshot))
            results.append(self.flow.evaluate(snapshot))
            results.append(self.derivatives.evaluate(snapshot,prior))
            results.append(self.gradual.evaluate(snapshot))
            results.append(self.risk.evaluate(snapshot))
            event=self.risk.classify(snapshot,results)
            events.append(event)
            self.history.save(snapshot)
        return events

    def run_forever(self):
        interval=max(5,int(self.settings.scan_interval_seconds))
        while True:
            started=time.monotonic()
            try:
                self.run_once()
            except Exception as exc:
                print(f"scan_cycle_error={type(exc).__name__}:{exc}",flush=True)
            elapsed=time.monotonic()-started
            time.sleep(max(0.0,interval-elapsed))

    def close(self):
        self.client.close()
