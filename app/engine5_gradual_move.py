"""Engine 5: multi-horizon path persistence, efficiency and abrupt-move rejection."""
from math import sqrt
from app.models import EngineResult
class GradualMoveEngine:
    TARGET_RETURN=0.10
    HORIZONS_HOURS=(3,6,12)
    def __init__(self,abrupt_bar_fraction=0.45,abrupt_min_bar_return=0.02):
        self.abrupt_bar_fraction=float(abrupt_bar_fraction);self.abrupt_min_bar_return=float(abrupt_min_bar_return)
    @staticmethod
    def _path(bars):
        closes=[float(x["close"]) for x in bars if float(x.get("close",0))>0]
        if len(closes)<3:return None
        moves=[closes[i]/closes[i-1]-1 for i in range(1,len(closes))]
        net=closes[-1]/closes[0]-1;total=sum(abs(x) for x in moves)
        direction=1 if net>0 else -1 if net<0 else 0
        efficiency=abs(net)/total if total else 0.0
        signed=sum(1 if x*direction>0 else -1 if x*direction<0 else 0 for x in moves)/len(moves) if direction else 0
        largest=max((abs(x) for x in moves),default=0.0);largest_share=largest/total if total else 0.0
        if direction>0:peak=max(closes);retrace=max(0.0,peak/closes[-1]-1)
        elif direction<0:trough=min(closes);retrace=max(0.0,closes[-1]/trough-1)
        else:retrace=0.0
        return {"net_return":net,"path_efficiency":efficiency,"signed_persistence":signed,
            "largest_bar_return":largest,"largest_move_share":largest_share,"retracement_fraction":retrace,
            "direction":direction,"bars":len(closes),"realized_volatility":sqrt(sum(x*x for x in moves))}
    def evaluate(self,snapshot):
        bars=sorted([x for x in snapshot.candles if x.get("resolution")=="5m"
            and x.get("time",0)+300000<=snapshot.timestamp_ms],key=lambda x:x.get("time",0))
        metrics={}
        for hours in self.HORIZONS_HOURS:
            window=hours*12
            metrics[f"{hours}h"]=self._path(bars[-(window+1):]) if len(bars)>=window+1 else None
        primary=metrics["3h"]
        base={"target_up":0.10,"target_down":-0.10,"horizon_hours":(3,12),
            "evaluation_horizons_hours":(3,6,12),"path_metrics":metrics,
            "btc_return_3h":snapshot.source_status.get("btc_return_3h"),
            "relative_strength_3h":snapshot.source_status.get("relative_strength_3h"),
            "probability_up_10pct":None,"probability_down_10pct":None}
        if primary is None:
            return EngineResult("gradual_move",snapshot.symbol,snapshot.timestamp_ms,"warming_up",
                {**base,"persistence_score":None,"efficiency_ratio":None,"gradualness_score":None,
                 "abrupt_spike_flag":None},["Insufficient completed 5m history for 3h path analysis."])
        abrupt=(primary["largest_bar_return"]>=self.abrupt_min_bar_return and
                primary["largest_move_share"]>=self.abrupt_bar_fraction)
        gradual=max(0.0,min(1.0,primary["path_efficiency"]*(1-primary["largest_move_share"])))
        return EngineResult("gradual_move",snapshot.symbol,snapshot.timestamp_ms,"ready",
            {**base,"net_return_3h":primary["net_return"],"persistence_score":abs(primary["signed_persistence"]),
             "directional_persistence":primary["signed_persistence"],"efficiency_ratio":primary["path_efficiency"],
             "gradualness_score":gradual,"abrupt_spike_flag":abrupt},
            ["Descriptive path features only; no forecast probability until walk-forward calibration."])
