"""Engine 3: aggressor flow, CVD, equal-volume VPIN proxy and L2 OFI."""
from collections import deque
from app.models import EngineResult

class OrderFlowEngine:
    def __init__(self, bucket_count=50, history_limit=2000):
        self.bucket_count=max(10,int(bucket_count))
        self.history_limit=max(100,int(history_limit))
        self._cvd= {}

    @staticmethod
    def _trade_value(trade):
        try:
            qty=float(trade.get("qty", trade.get("size", 0)))
            price=float(trade.get("price", 0))
            return qty, price, str(trade.get("side","")).lower(), str(trade.get("type","fill")).lower()
        except (TypeError,ValueError):
            return None

    def evaluate(self, snapshot):
        trades=sorted(snapshot.trades or [], key=lambda x: x.get("timestamp_ms", x.get("time", 0)))
        buy=sell=buy_notional=sell_notional=liq_buy=liq_sell=0.0
        valid=[]
        for trade in trades:
            parsed=self._trade_value(trade)
            if not parsed: continue
            qty,price,side,kind=parsed
            if qty<=0 or price<=0 or side not in ("buy","sell"): continue
            valid.append((qty,price,side,kind))
            notional=qty*price
            if side=="buy":
                buy+=qty; buy_notional+=notional
                if kind=="liquidation": liq_buy+=notional
            else:
                sell+=qty; sell_notional+=notional
                if kind=="liquidation": liq_sell+=notional
        total=buy+sell
        imbalance=(buy-sell)/total if total else None
        notional_total=buy_notional+sell_notional
        notional_imbalance=(buy_notional-sell_notional)/notional_total if notional_total else None
        prior=self._cvd.get(snapshot.symbol,0.0)
        cvd_delta=buy_notional-sell_notional if valid else None
        cvd=prior+cvd_delta if cvd_delta is not None else None
        if cvd is not None: self._cvd[snapshot.symbol]=cvd

        # VPIN is calculated only when enough trade volume exists to fill equal-notional buckets.
        bucket_size=notional_total/self.bucket_count if notional_total>0 else 0
        buckets=[]
        if bucket_size>0 and valid:
            b=s=used=0.0
            for qty,price,side,_ in valid:
                remaining=qty*price
                while remaining>1e-12 and len(buckets)<self.bucket_count:
                    take=min(remaining,bucket_size-used)
                    if side=="buy": b+=take
                    else: s+=take
                    used+=take; remaining-=take
                    if used>=bucket_size-1e-9:
                        buckets.append(abs(b-s)/bucket_size); b=s=used=0.0
            vpin=sum(buckets)/len(buckets) if len(buckets)>=max(5,self.bucket_count//2) else None
        else: vpin=None

        # OFI requires timestamped incremental level changes; a static snapshot is not enough.
        updates=getattr(snapshot,"book_updates",[]) or []
        ofi=None
        if updates:
            ofi_sum=0.0; valid_updates=0
            for update in updates:
                try:
                    ofi_sum += float(update["bid_delta"]) - float(update["ask_delta"])
                    valid_updates+=1
                except (KeyError,TypeError,ValueError): continue
            if valid_updates: ofi=ofi_sum
        status="ready" if valid else "awaiting_trade_stream"
        reasons=[]
        if valid: reasons.append("aggressor_side_trade_flow_observed")
        if vpin is None: reasons.append("vpin_requires_more_equal_notional_buckets")
        if ofi is None: reasons.append("ofi_requires_incremental_timestamped_l2_updates")
        return EngineResult("order_flow",snapshot.symbol,snapshot.timestamp_ms,status,{
            "aggressive_buy_qty":buy if valid else None,"aggressive_sell_qty":sell if valid else None,
            "aggressive_buy_notional":buy_notional if valid else None,
            "aggressive_sell_notional":sell_notional if valid else None,
            "trade_imbalance":imbalance,"notional_imbalance":notional_imbalance,
            "cvd_delta":cvd_delta,"cvd_cumulative":cvd,"vpin":vpin,
            "vpin_buckets":len(buckets),"ofi":ofi,
            "liquidation_buy_notional":liq_buy if valid else None,
            "liquidation_sell_notional":liq_sell if valid else None,
        },reasons)
