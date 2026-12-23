"""Engine 4: derivatives positioning context from persisted OI/funding and liquidation flow."""
from app.models import EngineResult

class DerivativesEngine:
    def __init__(self, min_history=2):
        self.min_history=max(2,int(min_history))

    def evaluate(self,snapshot,history=None):
        history=history or []
        prior=[x for x in history if x.get("open_interest") is not None and x.get("funding_rate") is not None]
        oi_change=funding_change=None
        if snapshot.open_interest is not None:
            candidates=[x for x in history if x.get("open_interest") is not None]
            if candidates:
                old=float(candidates[-1]["open_interest"])
                if old>0: oi_change=(float(snapshot.open_interest)-old)/old
        if snapshot.funding_rate is not None:
            candidates=[x for x in history if x.get("funding_rate") is not None]
            if candidates: funding_change=float(snapshot.funding_rate)-float(candidates[-1]["funding_rate"])
        trades=snapshot.trades or []
        liq_buy=liq_sell=0.0
        have_liq=False
        for trade in trades:
            if str(trade.get("type","")).lower()!="liquidation": continue
            try: value=float(trade.get("qty",0))*float(trade.get("price",0))
            except (TypeError,ValueError): continue
            if value<=0: continue
            have_liq=True
            if str(trade.get("side","")).lower()=="buy": liq_buy+=value
            elif str(trade.get("side","")).lower()=="sell": liq_sell+=value
        # Interpretation remains contextual; OI expansion alone is not directional.
        context="insufficient_history"
        if oi_change is not None:
            if oi_change>0.02: context="open_interest_expansion"
            elif oi_change<-0.02: context="open_interest_contraction"
            else: context="open_interest_stable"
        if have_liq and liq_buy+liq_sell>0:
            context += "_with_liquidations"
        status="ready" if oi_change is not None or have_liq else "partial"
        return EngineResult("derivatives",snapshot.symbol,snapshot.timestamp_ms,status,{
            "open_interest":snapshot.open_interest,"open_interest_change_fraction":oi_change,
            "funding_rate":snapshot.funding_rate,"funding_rate_change":funding_change,
            "liquidation_buy_notional":liq_buy if have_liq else None,
            "liquidation_sell_notional":liq_sell if have_liq else None,
            "positioning_interpretation":context,
            "history_samples":len(prior),
        },["OI level is not a long/short direction signal.","Funding and OI changes require fresh timestamped history."])
