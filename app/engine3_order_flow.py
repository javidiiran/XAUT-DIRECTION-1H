"""Engine 3: taker flow, CVD, equal-notional VPIN and incremental L2 OFI."""
from app.models import EngineResult

class OrderFlowEngine:
    def __init__(self,bucket_count=50):
        self.bucket_count=max(10,int(bucket_count))
        self._cvd={}

    def evaluate(self,snapshot):
        trades=sorted(snapshot.trades or [],key=lambda x:x.get("timestamp_ms",0))
        buy=sell=buy_value=sell_value=liq_buy=liq_sell=0.0
        valid=[]
        for t in trades:
            try:
                qty=float(t["qty"]); price=float(t["price"]); side=str(t["side"]).lower()
                kind=str(t.get("type","fill")).lower()
            except (KeyError,TypeError,ValueError): continue
            if qty<=0 or price<=0 or side not in ("buy","sell"): continue
            value=qty*price; valid.append((value,side))
            if side=="buy":
                buy+=qty; buy_value+=value
                if kind=="liquidation": liq_buy+=value
            else:
                sell+=qty; sell_value+=value
                if kind=="liquidation": liq_sell+=value
        total=buy+sell; value_total=buy_value+sell_value
        imbalance=(buy-sell)/total if total else None
        value_imbalance=(buy_value-sell_value)/value_total if value_total else None
        cvd_delta=buy_value-sell_value if valid else None
        cvd=self._cvd.get(snapshot.symbol,0.0)+cvd_delta if cvd_delta is not None else None
        if cvd is not None: self._cvd[snapshot.symbol]=cvd
        bucket_size=value_total/self.bucket_count if value_total else 0
        buckets=[]; b=s=used=0.0
        if bucket_size:
            for value,side in valid:
                remaining=value
                while remaining>1e-12 and len(buckets)<self.bucket_count:
                    take=min(remaining,bucket_size-used)
                    if side=="buy": b+=take
                    else: s+=take
                    used+=take; remaining-=take
                    if used>=bucket_size-1e-8:
                        buckets.append(abs(b-s)/bucket_size); b=s=used=0.0
        vpin=sum(buckets)/len(buckets) if len(buckets)>=max(5,self.bucket_count//2) else None
        ofi=sum(float(u.get("bid_delta",0))-float(u.get("ask_delta",0)) for u in snapshot.book_updates
                if u.get("checksum_valid") is True) if any(u.get("checksum_valid") is True for u in snapshot.book_updates) else None
        return EngineResult("order_flow",snapshot.symbol,snapshot.timestamp_ms,
            "ready" if valid else "awaiting_trade_stream",
            {"aggressive_buy_qty":buy if valid else None,"aggressive_sell_qty":sell if valid else None,
             "buy_notional":buy_value if valid else None,"sell_notional":sell_value if valid else None,
             "trade_imbalance":imbalance,"notional_imbalance":value_imbalance,
             "cvd_delta":cvd_delta,"cvd_session":cvd,"vpin":vpin,"vpin_buckets":len(buckets),
             "ofi":ofi,"liquidation_buy_notional":liq_buy if valid else None,
             "liquidation_sell_notional":liq_sell if valid else None},
            ["VPIN is an equal-notional-bucket toxicity proxy, not a directional signal.",
             "OFI is only emitted from checksum-valid incremental L2 updates."])
