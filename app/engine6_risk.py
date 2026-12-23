"""Engine 6: data-quality gate, liquidity risk and transparent event classification."""
from app.models import EngineResult, ScanEvent

class RiskClassificationEngine:
    def __init__(self,max_spread_fraction=0.01,min_depth_quote=10000):
        self.max_spread_fraction=float(max_spread_fraction)
        self.min_depth_quote=float(min_depth_quote)

    def evaluate(self,snapshot):
        spread=None
        if snapshot.bid and snapshot.ask and snapshot.bid>0 and snapshot.ask>=snapshot.bid:
            spread=(snapshot.ask-snapshot.bid)/((snapshot.ask+snapshot.bid)/2)
        depth=None
        if snapshot.bid_depth is not None and snapshot.ask_depth is not None:
            depth=min(snapshot.bid_depth,snapshot.ask_depth)
        quality=snapshot.source_status or {}
        stale=quality.get("ticker_age_seconds")
        flags=[]
        if spread is None: flags.append("spread_missing")
        elif spread>self.max_spread_fraction: flags.append("spread_too_wide")
        if depth is None: flags.append("l2_depth_missing")
        elif depth<self.min_depth_quote: flags.append("thin_l2_depth")
        if isinstance(stale,(int,float)) and stale>30: flags.append("stale_ticker")
        if quality.get("trades")=="not_streamed": flags.append("trade_stream_missing")
        if quality.get("orderbook") in ("not_requested","error","empty_or_unrecognized"): flags.append("l2_stream_or_snapshot_missing")
        risk_points=0
        risk_points+=30 if spread is None else (30 if spread>self.max_spread_fraction else 0)
        risk_points+=25 if depth is None else (25 if depth<self.min_depth_quote else 0)
        risk_points+=20 if isinstance(stale,(int,float)) and stale>30 else 0
        risk_points+=25 if quality.get("trades")=="not_streamed" else 0
        return EngineResult("risk",snapshot.symbol,snapshot.timestamp_ms,
            "blocked" if risk_points>=50 else ("partial" if flags else "ready"),{
            "spread_fraction":spread,"minimum_side_depth_quote":depth,
            "descriptive_risk_index":risk_points,"risk_flags":flags,
            "data_quality_gate":"blocked" if risk_points>=50 else ("degraded" if flags else "usable"),
            "classification":"pending_evidence"},
            ["Risk index is a transparent data/liquidity penalty, not a probability."])

    def classify(self,snapshot,results):
        by={r.engine:r for r in results}
        act=by.get("activity"); flow=by.get("order_flow"); deriv=by.get("derivatives")
        move=by.get("gradual_move"); risk=by.get("risk")
        mv=(move.values if move else {})
        av=(act.values if act else {})
        fv=(flow.values if flow else {})
        rv=(risk.values if risk else {})
        direction="undetermined"; event="monitoring"; reasons=[]
        if rv.get("data_quality_gate")=="blocked":
            event="data_or_liquidity_block"; reasons.extend(rv.get("risk_flags",[]))
        elif mv.get("abrupt_spike_flag") is True:
            event="suspected_abrupt_move"; reasons.append("price_path_is_dominated_by_large_bar")
        else:
            imbalance=fv.get("notional_imbalance")
            activity=av.get("relative_volume")
            net=mv.get("net_return_3h")
            evidence_up=(imbalance is not None and imbalance>0.10 and net is not None and net>0)
            evidence_down=(imbalance is not None and imbalance<-0.10 and net is not None and net<0)
            active=activity is not None and activity>=1.5
            gradual=mv.get("gradualness_score")
            if evidence_up: direction="up"
            elif evidence_down: direction="down"
            if active and direction!="undetermined" and gradual is not None and gradual>=0.15:
                event="sustained_move_candidate"; reasons.extend(["activity_anomaly","directional_aggressor_flow","gradual_price_path"])
            elif active: event="early_anomaly"; reasons.append("activity_anomaly_without_full_confirmation")
            elif direction!="undetermined": event="directional_impulse"; reasons.append("price_and_aggressor_flow_aligned")
            else: event="monitoring"; reasons.append("insufficient_independent_confirmation")
        return ScanEvent(snapshot.symbol,snapshot.timestamp_ms,direction,event,
            av.get("activity_score"),fv.get("notional_imbalance"),
            deriv.values if deriv else {},mv.get("persistence_score"),
            rv.get("descriptive_risk_index"),
            target_up_probability=None,target_down_probability=None,reasons=reasons)
