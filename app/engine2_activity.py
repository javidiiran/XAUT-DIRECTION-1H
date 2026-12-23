"""Engine 2: instrument-relative participation anomaly from completed 1m bars."""
from statistics import median
from app.models import EngineResult

class ActivityAnomalyEngine:
    def __init__(self,resolution="1m",baseline_bars=60,min_samples=20):
        self.resolution=resolution; self.baseline_bars=max(5,int(baseline_bars))
        self.min_samples=max(5,int(min_samples))

    @staticmethod
    def _interval_ms(resolution):
        return {"1m":60000,"5m":300000,"15m":900000}.get(resolution)

    def evaluate(self,snapshot):
        interval=self._interval_ms(self.resolution)
        if interval is None: raise ValueError(f"Unsupported resolution: {self.resolution}")
        bars=sorted([c for c in snapshot.candles if c.get("resolution")==self.resolution
            and isinstance(c.get("time"),(int,float)) and c["time"]+interval<=snapshot.timestamp_ms],
            key=lambda c:c["time"])
        if len(bars)<self.min_samples+1:
            return EngineResult("activity",snapshot.symbol,snapshot.timestamp_ms,"warming_up",
                {"activity_score":None,"relative_volume":None,"relative_trade_count":None,
                 "acceleration_ratio":None,"baseline_samples":max(0,len(bars)-1),"resolution":self.resolution},
                ["Insufficient completed instrument-specific history."])
        current=bars[-1]; hist=bars[-(self.baseline_bars+1):-1]
        vols=[float(x.get("volume",0)) for x in hist if float(x.get("volume",0))>=0]
        counts=[float(x.get("trades",0)) for x in hist if float(x.get("trades",0))>=0]
        base=median(vols) if vols else 0
        count_base=median(counts) if counts else 0
        volume=float(current.get("volume",0)); trades=float(current.get("trades",0))
        rv=volume/base if base>0 else None
        rt=trades/count_base if count_base>0 else None
        recent=bars[-min(3,len(bars)):]
        recent_mean=sum(float(x.get("volume",0)) for x in recent)/len(recent)
        accel=recent_mean/base if base>0 else None
        # These related measurements remain separate features, not independent votes.
        score=None if rv is None else min(100.0,max(0.0,25.0*(rv-1.0)))
        reasons=[]
        if rv is not None and rv>=2: reasons.append("one_minute_volume_at_least_2x_own_median")
        if rt is not None and rt>=2: reasons.append("one_minute_trade_count_at_least_2x_own_median")
        if accel is not None and accel>=1.5: reasons.append("three_bar_volume_acceleration")
        if not reasons: reasons.append("no_material_participation_anomaly")
        return EngineResult("activity",snapshot.symbol,snapshot.timestamp_ms,
            "ready" if rv is not None else "zero_volume_baseline",
            {"activity_score":score,"relative_volume":rv,"relative_trade_count":rt,
             "acceleration_ratio":accel,"current_bar_volume":volume,"current_bar_trades":trades,
             "baseline_median_volume":base,"baseline_median_trades":count_base,
             "baseline_samples":len(hist),"bar_time":current["time"],"resolution":self.resolution},reasons)
