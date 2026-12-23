"""Engine 4: OI/funding changes and public liquidation flow context."""
from app.models import EngineResult

class DerivativesEngine:
    def __init__(self,change_threshold=0.02):
        self.change_threshold=float(change_threshold)

    def evaluate(self,snapshot,history=None):
        history=history or []
        oi_rows=[x for x in history if x.get("open_interest") is not None]
        funding_rows=[x for x in history if x.get("funding_rate") is not None]
        oi_change=funding_change=None
        if snapshot.open_interest is not None and oi_rows:
            old=float(oi_rows[-1]["open_interest"])
            if old>0: oi_change=(float(snapshot.open_interest)-old)/old
        if snapshot.funding_rate is not None and funding_rows:
            funding_change=float(snapshot.funding_rate)-float(funding_rows[-1]["funding_rate"])
        liq_buy=liq_sell=0.0; have_liq=False
        for t in snapshot.trades or []:
            if str(t.get("type","")).lower()!="liquidation": continue
            try: value=float(t["qty"])*float(t["price"])
            except (KeyError,TypeError,ValueError): continue
            if value<=0: continue
            have_liq=True
            if str(t.get("side","")).lower()=="buy": liq_buy+=value
            elif str(t.get("side","")).lower()=="sell": liq_sell+=value
        oi_state="unknown"
        if oi_change is not None:
            oi_state="expanding" if oi_change>self.change_threshold else "contracting" if oi_change<-self.change_threshold else "stable"
        funding_state="unknown" if snapshot.funding_rate is None else (
            "crowded_long_positive" if snapshot.funding_rate>0 else
            "crowded_short_negative" if snapshot.funding_rate<0 else "near_zero")
        return EngineResult("derivatives",snapshot.symbol,snapshot.timestamp_ms,
            "ready" if oi_change is not None or have_liq else "partial",
            {"open_interest":snapshot.open_interest,"open_interest_change_fraction":oi_change,
             "funding_rate":snapshot.funding_rate,"funding_rate_change":funding_change,
             "oi_state":oi_state,"funding_state":funding_state,
             "liquidation_buy_notional":liq_buy if have_liq else None,
             "liquidation_sell_notional":liq_sell if have_liq else None,
             "history_samples_oi":len(oi_rows),"history_samples_funding":len(funding_rows)},
            ["OI expansion is not inherently bullish or bearish; interpret with price and taker flow.",
             "Funding extremes must be calibrated against contract history."])
