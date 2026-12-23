"""Engine 6: hard data/liquidity gate and evidence-based event classification."""
from app.models import EngineResult, ScanEvent

class RiskClassificationEngine:
    def __init__(self,max_spread_fraction=0.01,min_depth_quote=10000):
        self.max_spread_fraction=float(max_spread_fraction); self.min_depth_quote=float(min_depth_quote)

    def evaluate(self,snapshot):
        spread=None
        if snapshot.bid and snapshot.ask and snapshot.bid>0 and snapshot.ask>=snapshot.bid:
            spread=(snapshot.ask-snapshot.bid)/((snapshot.ask+snapshot.bid)/2)
        depth=min(snapshot.bid_depth,snapshot.ask_depth) if snapshot.bid_depth is not None and snapshot.ask_depth is not None else None
        q=snapshot.source_status or {}; flags=[]
        if spread is None: flags.append("spread_missing")
        elif spread>self.max_spread_fraction: flags.append("spread_too_wide")
        if depth is None: flags.append("l2_depth_missing")
        elif depth<self.min_depth_quote: flags.append("thin_l2_depth")
        if q.get("trades")!="ok": flags.append("trade_stream_not_ready")
        if q.get("orderbook")!="stream_ok_checksum_valid": flags.append("l2_book_not_checksum_valid")
        if q.get("stream_status")!="connected": flags.append("stream_not_connected")
        stale=q.get("ticker_age_seconds")
        if isinstance(stale,(int,float)) and stale>30: flags.append("stale_ticker")
        score=min(100,30*(spread is None or spread>self.max_spread_fraction)+25*(depth is None or depth<self.min_depth_quote)+
                  25*(q.get("trades")!="ok")+20*(q.get("stream_status")!="connected"))
        gate="blocked" if score>=50 else "degraded" if flags else "usable"
        return EngineResult("risk",snapshot.symbol,snapshot.timestamp_ms,
            "blocked" if gate=="blocked" else "partial" if flags else "ready",
            {"spread_fraction":spread,"minimum_side_depth_quote":depth,
             "descriptive_risk_index":int(score),"risk_flags":flags,"data_quality_gate":gate,
             "classification":"pending_evidence"},
            ["Risk index is a data/liquidity gate, not a probability or trade signal."])

    def classify(self,snapshot,results):
        by={r.engine:r for r in results}
        av=by.get("activity").values if by.get("activity") else {}
        fv=by.get("order_flow").values if by.get("order_flow") else {}
        dv=by.get("derivatives").values if by.get("derivatives") else {}
        mv=by.get("gradual_move").values if by.get("gradual_move") else {}
        rv=by.get("risk").values if by.get("risk") else {}
        direction="undetermined"; event="monitoring"; reasons=[]
        if rv.get("data_quality_gate")=="blocked":
            event="data_or_liquidity_block"; reasons.extend(rv.get("risk_flags",[]))
        elif mv.get("abrupt_spike_flag") is True:
            event="suspected_abrupt_move"; reasons.append("single_bar_dominates_recent_path")
        else:
            net=mv.get("net_return_3h"); flow=fv.get("notional_imbalance")
            activity=av.get("relative_volume"); trade_count=av.get("relative_trade_count")
            up=net is not None and net>0 and flow is not None and flow>0.10
            down=net is not None and net<0 and flow is not None and flow<-0.10
            if up: direction="up"
            elif down: direction="down"
            active=(activity is not None and activity>=1.5) or (trade_count is not None and trade_count>=1.5)
            gradual=mv.get("gradualness_score")
            oi=dv.get("open_interest_change_fraction")
            liq_buy=dv.get("liquidation_buy_notional") or 0
            liq_sell=dv.get("liquidation_sell_notional") or 0
            liquidation_dominant=(liq_buy+liq_sell)>0 and max(liq_buy,liq_sell)/(liq_buy+liq_sell)>=0.8
            if liquidation_dominant:
                event="squeeze_or_liquidation_event"; reasons.append("liquidation_flow_dominates")
            elif active and direction!="undetermined" and gradual is not None and gradual>=0.15:
                event="sustained_move_candidate"
                reasons.extend(["participation_anomaly","directional_taker_flow","gradual_price_path"])
                if oi is not None and oi>0: reasons.append("open_interest_expansion_context")
            elif active:
                event="early_anomaly"; reasons.append("activity_anomaly_without_full_directional_confirmation")
            elif direction!="undetermined":
                event="directional_impulse"; reasons.append("price_and_taker_flow_aligned")
            else:
                event="monitoring"; reasons.append("insufficient_independent_confirmation")
        return ScanEvent(snapshot.symbol,snapshot.timestamp_ms,direction,event,
            av.get("activity_score"),fv.get("notional_imbalance"),dv,mv.get("persistence_score"),
            rv.get("descriptive_risk_index"),None,None,reasons,
            {r.engine:{"status":r.status,"values":r.values,"reasons":r.reasons} for r in results})
