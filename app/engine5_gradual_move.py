"""Engine 5: price-path persistence, efficiency, retracement and abruptness."""
from math import log, sqrt
from statistics import median
from app.models import EngineResult

class GradualMoveEngine:
    TARGET_RETURN=0.10
    HORIZONS_HOURS=(3,6,12)

    def __init__(self, abrupt_bar_fraction=0.45):
        self.abrupt_bar_fraction=float(abrupt_bar_fraction)

    @staticmethod
    def _bars(snapshot,resolution="5m"):
        rows=[x for x in snapshot.candles if x.get("resolution")==resolution]
        return sorted(rows,key=lambda x:x.get("time",0))

    @staticmethod
    def _path(bars):
        closes=[float(x["close"]) for x in bars if float(x.get("close",0))>0]
        if len(closes)<3: return None
        net=closes[-1]/closes[0]-1
        moves=[closes[i]/closes[i-1]-1 for i in range(1,len(closes))]
        path=sum(abs(x) for x in moves)
        efficiency=abs(net)/path if path>0 else 0.0
        signed_persistence=(sum(1 for x in moves if x>0)-sum(1 for x in moves if x<0))/len(moves)
        direction=1 if net>0 else -1 if net<0 else 0
        favorable=[max(0.0,direction*x) for x in moves]
        adverse=[max(0.0,-direction*x) for x in moves]
        largest=max((abs(x) for x in moves),default=0.0)
        total_abs=sum(abs(x) for x in moves)
        largest_share=largest/total_abs if total_abs else 0.0
        peak=max(closes) if direction>0 else min(closes)
        retracement=(peak/closes[-1]-1) if direction>0 and peak>0 else ((closes[-1]/peak)-1 if direction<0 and peak>0 else 0.0)
        return {"net_return":net,"path_efficiency":efficiency,"signed_persistence":signed_persistence,
                "largest_bar_return":largest,"largest_move_share":largest_share,
                "retracement_fraction":max(0.0,retracement),"direction":direction,
                "bars":len(closes),"realized_volatility":sqrt(sum(x*x for x in moves))}

    def evaluate(self,snapshot):
        # 5m candles provide enough granularity for the 3h/6h/12h path windows.
        bars=self._bars(snapshot,"5m")
        metrics={}
        for hours in self.HORIZONS_HOURS:
            window=max(3,hours*12)
            sample=bars[-(window+1):]
            metrics[f"{hours}h"]=self._path(sample)
        primary=metrics["3h"]
        if primary is None:
            return EngineResult("gradual_move",snapshot.symbol,snapshot.timestamp_ms,"warming_up",{
                "target_up":0.10,"target_down":-0.10,"horizon_hours":(3,12),
                "path_metrics":metrics,"persistence_score":None,"efficiency_ratio":None,
                "gradualness_score":None,"abrupt_spike_flag":None,
                "probability_up_10pct":None,"probability_down_10pct":None},
                ["At least three usable completed 5m candles are required."])
        abrupt=primary["largest_bar_return"]>=self.abrupt_bar_fraction*max(abs(primary["net_return"]),0.01)
        persistence=abs(primary["signed_persistence"])
        gradualness=max(0.0,min(1.0,primary["path_efficiency"]*(1.0-primary["largest_move_share"])))
        return EngineResult("gradual_move",snapshot.symbol,snapshot.timestamp_ms,"ready",{
            "target_up":0.10,"target_down":-0.10,"horizon_hours":(3,12),
            "path_metrics":metrics,"net_return_3h":primary["net_return"],
            "persistence_score":persistence,"efficiency_ratio":primary["path_efficiency"],
            "gradualness_score":gradualness,"abrupt_spike_flag":abrupt,
            "probability_up_10pct":None,"probability_down_10pct":None},
            ["Path metrics are descriptive, not calibrated forecasts.",
             "Forward target probabilities remain null pending chronological walk-forward validation."])
