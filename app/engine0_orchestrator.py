"""Engine 0: resilient lifecycle, persistent history and evidence handoff."""
import time
from collections import Counter
from app.kraken_client import KrakenFuturesClient
from app.kraken_stream import KrakenMarketStream
from app.history import HistoryStore
from app.engine1_market_data import MarketDataEngine
from app.engine2_activity import ActivityAnomalyEngine
from app.engine3_order_flow import OrderFlowEngine
from app.engine4_derivatives import DerivativesEngine
from app.engine5_gradual_move import GradualMoveEngine
from app.engine6_risk import RiskClassificationEngine
from app.btc_context import build_btc_context
from app.telegram_notifier import TelegramNotifier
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
        self.notifier=TelegramNotifier(getattr(settings,"telegram_bot_token",""),getattr(settings,"telegram_chat_id",""))
        if not self.notifier.enabled:print("telegram_status=disabled_missing_TELEGRAM_BOT_TOKEN_or_TELEGRAM_CHAT_ID",flush=True)
        self._last_rest_enrichment=0.0
    @staticmethod
    def _return_3h(snapshot):
        bars=sorted([x for x in snapshot.candles if x.get("resolution")=="5m" and
            x.get("time",0)+300000<=snapshot.timestamp_ms],key=lambda x:x["time"])
        if len(bars)<37:return None
        start=float(bars[-37]["close"]);end=float(bars[-1]["close"])
        return end/start-1 if start>0 else None
    def run_once(self):
        now=time.monotonic()
        refresh=max(60,int(getattr(self.settings,"watchlist_refresh_seconds",300)))
        enrich=now-self._last_rest_enrichment>=refresh
        snapshots=self.market_engine.collect(enrich=enrich)
        if enrich:self._last_rest_enrichment=now
        self.stream.start([s.symbol for s in snapshots])
        for snapshot in snapshots:
            self.stream.apply(snapshot)
            for resolution,limit in (("30s",2400),("1m",1800),("5m",200),("15m",100)):
                prior=self.history.load_candles(snapshot.symbol,resolution,snapshot.timestamp_ms,limit)
                merged={c["time"]:c for c in prior}
                merged.update({c["time"]:c for c in snapshot.candles if c.get("resolution")==resolution})
                snapshot.candles=[c for c in snapshot.candles if c.get("resolution")!=resolution]
                snapshot.candles.extend({**c,"resolution":resolution} for c in merged.values())
            snapshot.candles.sort(key=lambda c:(c.get("resolution",""),c.get("time",0)))
        btc=next((s for s in snapshots if s.symbol in ("PF_XBTUSD","PI_XBTUSD")),None)
        volumes=sorted(s.quote_volume for s in snapshots if s.quote_volume is not None)
        for snapshot in snapshots:
            btc_context=build_btc_context(btc,snapshot)
            snapshot.source_status["btc_context"]=btc_context
            snapshot.source_status["btc_return_3h"]=self._return_3h(btc) if btc else None
            snapshot.source_status["relative_strength_3h"]=(
                self._return_3h(snapshot)-self._return_3h(btc)
                if btc and self._return_3h(snapshot) is not None and self._return_3h(btc) is not None else None)
            if snapshot.quote_volume is not None and volumes:
                rank=sum(1 for v in volumes if v<=snapshot.quote_volume)-1
                snapshot.source_status["quote_volume_percentile"]=rank/max(1,len(volumes)-1)
            else:snapshot.source_status["quote_volume_percentile"]=None
        # Compute BTC's own live activity and taker-flow once per cycle, then
        # expose them as market-wide context to every altcoin's feature interpretation.
        btc_activity_result=self.activity.evaluate(btc) if btc else None
        btc_flow_result=self.flow.evaluate(btc) if btc else None
        btc_market_context={}
        if btc_activity_result and btc_flow_result:
            ba=btc_activity_result.values; bf=btc_flow_result.values
            btc_market_context={
                "btc_relative_volume_1m":ba.get("relative_volume"),
                "btc_relative_trade_count_1m":ba.get("relative_trade_count"),
                "btc_activity_anomaly_score":ba.get("activity_score"),
                "btc_taker_notional_imbalance":bf.get("notional_imbalance"),
                "btc_taker_trade_imbalance":bf.get("trade_imbalance"),
                "btc_order_flow_imbalance":bf.get("ofi"),
                "btc_cvd_delta":bf.get("cvd_delta"),
                "btc_vpin":bf.get("vpin"),
            }
        for snapshot in snapshots:
            snapshot.source_status.setdefault("btc_context",{}).update(btc_market_context)
        events=[]
        for snapshot in snapshots:
            prior=self.history.recent(snapshot.symbol,snapshot.timestamp_ms,limit=500)
            activity_result=(btc_activity_result if btc and snapshot.symbol==btc.symbol
                             else self.activity.evaluate(snapshot))
            flow_result=(btc_flow_result if btc and snapshot.symbol==btc.symbol
                         else self.flow.evaluate(snapshot))
            results=[activity_result,flow_result,
                self.derivatives.evaluate(snapshot,prior),self.gradual.evaluate(snapshot),self.risk.evaluate(snapshot)]
            event=self.risk.classify(snapshot,results)
            self.history.save(snapshot);self.history.save_event(event);events.append(event)
            print({"symbol":event.symbol,"direction":event.direction,"class":event.event_class,
                "activity":event.activity_score,"flow":event.flow_score,"risk":event.risk_score,
                "candidate":event.evidence.get("continuation_candidate"),
                "reasons":event.reasons},flush=True)
        # One global market ranking across all scanned Kraken Futures contracts.
        ranked=self.risk.rank_candidates(events)
        rejection_counts=Counter()
        quality_counts=Counter()
        activity_status_counts=Counter()
        path_status_counts=Counter()
        for event in events:
            for item in event.evidence.get("candidate_rejection_diagnostics", []):
                rejection_counts[item.get("reason", "unknown")] += 1
            risk_values=(event.evidence.get("risk") or {}).get("values", {})
            quality_counts[risk_values.get("data_quality_gate", "unknown")] += 1
            activity_status=(event.evidence.get("activity") or {}).get("status", "unknown")
            activity_status_counts[activity_status] += 1
            path_status=(event.evidence.get("gradual_move") or {}).get("status", "unknown")
            path_status_counts[path_status] += 1
        print({"scan_health":{"contracts_scanned":len(events),"qualified_candidates":len(ranked),
            "data_quality":dict(quality_counts),"activity_status":dict(activity_status_counts),\n            "price_path_status":dict(path_status_counts),
            "stream_status":self.stream.status,"stream_last_error":self.stream.last_error,
            "candidate_rejection_counts":dict(rejection_counts)}},flush=True)
        ranking_timestamp=events[0].timestamp_ms if events else int(time.time()*1000)
        if self.notifier.enabled:
            cooldown_ms=max(0,int(getattr(self.settings,"telegram_alert_cooldown_seconds",21600)))*1000
            for candidate in ranked:
                symbol=candidate.get("symbol");direction=candidate.get("direction")
                if not symbol or direction not in ("up","down"):
                    continue
                if not self.history.alert_due(symbol,direction,ranking_timestamp,cooldown_ms):
                    continue
                try:
                    self.notifier.send(candidate,ranking_timestamp)
                    self.history.record_alert_sent(symbol,direction,ranking_timestamp)
                    print({"telegram_alert":"sent","symbol":symbol,"direction":direction},flush=True)
                except Exception as exc:
                    print({"telegram_alert":"error","symbol":symbol,"direction":direction,
                           "error":f"{type(exc).__name__}:{exc}"},flush=True)
        else:
            pass
        local_trading_date=self.history.save_ranking(ranking_timestamp,ranked,timezone_name="Asia/Tehran")
        daily_leaders=self.history.daily_leaders(local_trading_date)
        for event in events:
            event.evidence["market_wide_top_ten_by_direction"] = ranked
            event.evidence["daily_best_top_ten_by_direction"] = daily_leaders
            # Keep the legacy key as a compatibility alias for existing consumers.
            event.evidence["market_wide_top_five"] = ranked
            self.history.save_event(event)
        print({"local_trading_date":local_trading_date,
            "market_wide_indicator_leaders":ranked,
            "daily_best_leaders_so_far":daily_leaders,
            "note":"full qualified ranking persisted; up to ten leaders per direction are flagged; heuristic evidence rank, not calibrated probability"},flush=True)
        return events
    def run_forever(self):
        interval=max(5,int(self.settings.scan_interval_seconds))
        while True:
            started=time.monotonic()
            try:self.run_once()
            except Exception as exc:print(f"scan_cycle_error={type(exc).__name__}:{exc}",flush=True)
            time.sleep(max(0.0,interval-(time.monotonic()-started)))
    def close(self):
        self.stream.close();self.client.close();self.notifier.close()
