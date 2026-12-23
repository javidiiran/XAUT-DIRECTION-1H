"""Engine 0: resilient lifecycle, persistent history and evidence handoff."""
import time
from app.kraken_client import KrakenFuturesClient
from app.kraken_stream import KrakenMarketStream
from app.history import HistoryStore
from app.engine1_market_data import MarketDataEngine
from app.engine2_activity import ActivityAnomalyEngine
from app.engine3_order_flow import OrderFlowEngine
from app.engine4_derivatives import DerivativesEngine
from app.engine5_gradual_move import GradualMoveEngine
from app.engine6_risk import RiskClassificationEngine

class Orchestrator:
    def __init__(self,settings,client=None,history=None,stream=None):
        self.settings=settings;self.client=client or KrakenFuturesClient(settings.base_url)
        self.history=history or HistoryStore(getattr(settings,"history_db_path","data/market_history.sqlite3"))
        self.stream=stream or KrakenMarketStream()
        self.market_engine=MarketDataEngine(self.client,enrichment_limit=settings.enrichment_limit,
            candle_count=settings.candle_count,min_quote_volume_usd=settings.min_quote_volume_usd)
        self.activity=ActivityAnomalyEngine(resolution="1m",baseline_bars=60,min_samples=20)
        self.flow=OrderFlowEngine();self.derivatives=DerivativesEngine()
        self.gradual=GradualMoveEngine();self.risk=RiskClassificationEngine()

    def run_once(self):
        snapshots=self.market_engine.collect(enrich=True)
        self.stream.start([s.symbol for s in snapshots])
        events=[]
        for snapshot in snapshots:
            self.stream.apply(snapshot)
            for resolution,limit in (("1m",1800),("5m",200),("15m",100)):
                prior=self.history.load_candles(snapshot.symbol,resolution,snapshot.timestamp_ms,limit)
                merged={c["time"]:c for c in prior}
                merged.update({c["time"]:c for c in snapshot.candles if c.get("resolution")==resolution})
                snapshot.candles=[c for c in snapshot.candles if c.get("resolution")!=resolution]
                snapshot.candles.extend({**c,"resolution":resolution} for c in merged.values())
            snapshot.candles.sort(key=lambda c:(c.get("resolution",""),c.get("time",0)))
            prior_snapshots=self.history.recent(snapshot.symbol,snapshot.timestamp_ms,limit=500)
            results=[self.activity.evaluate(snapshot),self.flow.evaluate(snapshot),
                self.derivatives.evaluate(snapshot,prior_snapshots),self.gradual.evaluate(snapshot),self.risk.evaluate(snapshot)]
            event=self.risk.classify(snapshot,results)
            event.evidence={r.engine:{"status":r.status,"values":r.values,"reasons":r.reasons} for r in results}
            self.history.save(snapshot);self.history.save_event(event);events.append(event)
            print({"symbol":event.symbol,"direction":event.direction,"class":event.event_class,
                "activity":event.activity_score,"flow":event.flow_score,"risk":event.risk_score,
                "reasons":event.reasons},flush=True)
        return events

    def run_forever(self):
        interval=max(5,int(self.settings.scan_interval_seconds))
        while True:
            started=time.monotonic()
            try:self.run_once()
            except Exception as exc:print(f"scan_cycle_error={type(exc).__name__}:{exc}",flush=True)
            time.sleep(max(0.0,interval-(time.monotonic()-started)))

    def close(self):
        self.stream.close();self.client.close()
