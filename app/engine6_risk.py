"""Engine 6: hard data/liquidity gate and evidence-based event classification."""
from app.models import EngineResult,ScanEvent
class RiskClassificationEngine:
    def __init__(self,max_spread_fraction=0.01,min_depth_quote=10000,low_volume_percentile=0.10):
        self.max_spread_fraction=float(max_spread_fraction);self.min_depth_quote=float(min_depth_quote)
        self.low_volume_percentile=float(low_volume_percentile)
    def evaluate(self,snapshot):
        spread=None
        if snapshot.bid and snapshot.ask and snapshot.bid>0 and snapshot.ask>=snapshot.bid:
            spread=(snapshot.ask-snapshot.bid)/((snapshot.ask+snapshot.bid)/2)
        depth=min(snapshot.bid_depth,snapshot.ask_depth) if snapshot.bid_depth is not None and snapshot.ask_depth is not None else None
        q=snapshot.source_status or {};flags=[]
        if spread is None:flags.append("spread_missing")
        elif spread>self.max_spread_fraction:flags.append("spread_too_wide")
        if depth is None:flags.append("l2_depth_missing")
        elif depth<self.min_depth_quote:flags.append("thin_l2_depth")
        if q.get("trades")!="ok":flags.append("trade_stream_not_ready")
        if q.get("orderbook")!="stream_ok_checksum_valid":flags.append("l2_book_not_checksum_valid")
        if q.get("stream_status")!="connected":flags.append("stream_not_connected")
        stale=q.get("ticker_age_seconds")
        if isinstance(stale,(int,float)) and stale>30:flags.append("stale_ticker")
        percentile=q.get("quote_volume_percentile");low_volume=percentile is not None and percentile<=self.low_volume_percentile
        if low_volume:flags.append("low_universe_quote_volume")
        score=min(100,30*(spread is None or spread>self.max_spread_fraction)+25*(depth is None or depth<self.min_depth_quote)+
            25*(q.get("trades")!="ok")+20*(q.get("stream_status")!="connected")+10*low_volume)
        gate="blocked" if score>=50 else "degraded" if flags else "usable"
        return EngineResult("risk",snapshot.symbol,snapshot.timestamp_ms,"blocked" if gate=="blocked" else "partial" if flags else "ready",
            {"spread_fraction":spread,"minimum_side_depth_quote":depth,"quote_volume_24h":snapshot.quote_volume,
             "quote_volume_percentile":percentile,"descriptive_risk_index":int(score),"risk_flags":flags,
             "data_quality_gate":gate,"classification":"pending_evidence"},
            ["Risk thresholds are initial heuristics and must be calibrated; the index is not a probability."])
    def classify(self,snapshot,results):
        by={r.engine:r for r in results}
        av=by.get("activity").values if by.get("activity") else {};fv=by.get("order_flow").values if by.get("order_flow") else {}
        dv=by.get("derivatives").values if by.get("derivatives") else {};mv=by.get("gradual_move").values if by.get("gradual_move") else {}
        rv=by.get("risk").values if by.get("risk") else {};direction="undetermined";event="monitoring";reasons=[]
        if rv.get("data_quality_gate")=="blocked":
            event="data_or_liquidity_block";reasons.extend(rv.get("risk_flags",[]))
        else:
            net=mv.get("net_return_3h");flow=fv.get("notional_imbalance")
            activity=av.get("relative_volume");trade_count=av.get("relative_trade_count")
            micro_volume=av.get("relative_volume_30s");micro_trades=av.get("relative_trade_count_30s")
            price_direction="up" if net is not None and net>0 else "down" if net is not None and net<0 else "undetermined"
            flow_up=flow is not None and flow>0.10;flow_down=flow is not None and flow<-0.10
            flow_aligned=(price_direction=="up" and flow_up) or (price_direction=="down" and flow_down)
            flow_opposed=(price_direction=="up" and flow_down) or (price_direction=="down" and flow_up)
            if flow_aligned or flow_opposed:direction=price_direction
            active=any(x is not None and x>=1.5 for x in (activity,trade_count,micro_volume,micro_trades))
            gradual=mv.get("gradualness_score");path=mv.get("path_metrics",{}).get("3h",{})
            retracement=path.get("retracement_fraction") if path else None;oi=dv.get("open_interest_change_fraction")
            if mv.get("abrupt_spike_flag") is True:
                if active and retracement is not None and retracement>=0.02:
                    event="suspected_pump_dump";reasons.extend(["abrupt_price_expansion","participation_anomaly","material_retracement"])
                else:event="suspected_abrupt_move";reasons.append("single_bar_dominates_recent_path")
            elif flow_opposed and retracement is not None and retracement>=0.02:
                event="exhaustion_watch";reasons.append("price_retracement_with_opposing_taker_flow")
            elif oi is not None and oi<=-0.02 and flow_aligned:
                event="squeeze_candidate";reasons.append("open_interest_contraction_with_aligned_price_and_taker_flow")
            elif active and flow_aligned and gradual is not None and gradual>=0.15:
                event="sustained_move_candidate";reasons.extend(["participation_anomaly","directional_taker_flow","gradual_price_path"])
                if oi is not None and oi>0:reasons.append("open_interest_expansion_context")
            elif active:event="early_anomaly";reasons.append("activity_anomaly_without_full_directional_confirmation")
            elif flow_aligned:event="directional_impulse";reasons.append("price_and_taker_flow_aligned")
            else:event="monitoring";reasons.append("insufficient_independent_confirmation")
        return ScanEvent(snapshot.symbol,snapshot.timestamp_ms,direction,event,av.get("activity_score"),
            fv.get("notional_imbalance"),dv,mv.get("persistence_score"),rv.get("descriptive_risk_index"),
            None,None,reasons,{r.engine:{"status":r.status,"values":r.values,"reasons":r.reasons} for r in results})


## Final candidate-selection objective

The scanner does **not** target a fixed daily output count or a hard cap of five symbols. It evaluates every eligible Kraken Futures contract and ranks both bullish and bearish candidates by research-grounded evidence of a further directional move exceeding 10% within the next 12 hours. The desired candidates are those whose feature changes place them among the five strongest qualifying setups in the market-wide ranking. Five is a rank threshold/reference, not an output quota: return every candidate that genuinely meets the qualifying top-five evidence standard, and return fewer when fewer qualify. Do not force-fill. A move may be pre-breakout or already underway (including after its first 5%); manipulation status and exact entry timing are not selection requirements. Penalize exhausted moves and insufficient remaining runway. Rank continuation potential, not past return alone. Keep bullish and bearish rankings explicit and preserve per-feature evidence; do not double-count correlated features or present uncalibrated scores as probabilities.
