"""Engine 2: per-contract participation anomaly on 30s and 1m completed bars."""
from statistics import median
from app.models import EngineResult
class ActivityAnomalyEngine:
    def __init__(self,resolution="1m",baseline_bars=60,min_samples=20,micro_baseline_bars=120,micro_min_samples=40):
        self.resolution=resolution;self.baseline_bars=max(5,int(baseline_bars));self.min_samples=max(5,int(min_samples))
        self.micro_baseline_bars=max(10,int(micro_baseline_bars));self.micro_min_samples=max(10,int(micro_min_samples))
    @staticmethod
    def _interval_ms(resolution):return {"30s":30000,"1m":60000,"5m":300000,"15m":900000}.get(resolution)
    def _measure(self,snapshot,resolution,baseline_bars,min_samples):
        interval=self._interval_ms(resolution)
        bars=sorted([c for c in snapshot.candles if c.get("resolution")==resolution and
            isinstance(c.get("time"),(int,float)) and c["time"]+interval<=snapshot.timestamp_ms],key=lambda c:c["time"])
        if len(bars)<min_samples+1:return None
        current=bars[-1];hist=bars[-(baseline_bars+1):-1]
        vols=[float(x.get("volume",0)) for x in hist if float(x.get("volume",0))>=0]
        counts=[float(x.get("trades",0)) for x in hist if float(x.get("trades",0))>=0]
        base=median(vols) if vols else 0;count_base=median(counts) if counts else 0
        volume=float(current.get("volume",0));trades=float(current.get("trades",0))
        rv=volume/base if base>0 else None;rt=trades/count_base if count_base>0 else None
        recent=bars[-min(3,len(bars)):];recent_mean=sum(float(x.get("volume",0)) for x in recent)/len(recent)
        accel=recent_mean/base if base>0 else None
        return {"relative_volume":rv,"relative_trade_count":rt,"acceleration_ratio":accel,
            "activity_score":None if rv is None else min(100.0,max(0.0,25.0*(rv-1))),
            "current_volume":volume,"current_trades":trades,"baseline_median_volume":base,
            "baseline_median_trades":count_base,"baseline_samples":len(hist),"bar_time":current["time"]}
    def evaluate(self,snapshot):
        main=self._measure(snapshot,self.resolution,self.baseline_bars,self.min_samples)
        micro=self._measure(snapshot,"30s",self.micro_baseline_bars,self.micro_min_samples)
        if main is None:
            values={"activity_score":None,"relative_volume":None,"relative_trade_count":None,
                "acceleration_ratio":None,"baseline_samples":0,"resolution":self.resolution}
            reasons=["Insufficient completed instrument-specific 1m history."]
            status="warming_up"
        else:
            values={**main,"current_bar_volume":main["current_volume"],"current_bar_trades":main["current_trades"],"resolution":self.resolution};reasons=[];status="ready" if main["relative_volume"] is not None else "zero_volume_baseline"
            if main["relative_volume"] is not None and main["relative_volume"]>=2:reasons.append("latest_completed_bar_volume_at_least_2x_own_baseline")
            if main["relative_trade_count"] is not None and main["relative_trade_count"]>=2:reasons.append("latest_completed_bar_trade_count_at_least_2x_own_baseline")
            if main["acceleration_ratio"] is not None and main["acceleration_ratio"]>=1.5:reasons.append("three_bar_volume_acceleration")
        if micro is not None:
            for key,value in micro.items():values[f"{key}_30s"]=value
            if micro["relative_volume"] is not None and micro["relative_volume"]>=2:reasons.append("30s_volume_anomaly")
            if micro["relative_trade_count"] is not None and micro["relative_trade_count"]>=2:reasons.append("30s_trade_count_anomaly")
        else:
            for key in ("relative_volume","relative_trade_count","acceleration_ratio","activity_score"):
                values[f"{key}_30s"]=None
        if not reasons:reasons=["no_material_participation_anomaly"]
        return EngineResult("activity",snapshot.symbol,snapshot.timestamp_ms,status,values,reasons)
