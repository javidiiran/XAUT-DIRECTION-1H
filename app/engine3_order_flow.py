"""Engine 3: taker flow, rolling VPIN and de-duplicated session CVD."""
from collections import deque
from app.models import EngineResult

class OrderFlowEngine:
    def __init__(self,bucket_count=50,dedupe_limit=20000):
        self.bucket_count=max(10,int(bucket_count)); self.dedupe_limit=max(1000,int(dedupe_limit))
        self._cvd={}; self._seen={}; self._seen_order={}

    def evaluate(self,snapshot):
        trades=sorted(snapshot.trades or [],key=lambda x:x.get("timestamp_ms",0))
        buy=sell=buy_value=sell_value=liq_buy=liq_sell=0.0
        valid=[]; total_trade_qty=0.0; new_cvd_delta=0.0; new_count=0
        seen=self._seen.setdefault(snapshot.symbol,set())
        order=self._seen_order.setdefault(snapshot.symbol,deque())
        for t in trades:
            try:
                qty=float(t["qty"]); price=float(t["price"]); side=str(t["side"]).lower()
                kind=str(t.get("type","fill")).lower()
            except (KeyError,TypeError,ValueError): continue
            if qty<=0 or price<=0 or side not in ("buy","sell"): continue
            value=qty*price; valid.append((qty,side)); total_trade_qty+=qty
            if side=="buy":
                buy+=qty; buy_value+=value
                if kind=="liquidation": liq_buy+=value
            else:
                sell+=qty; sell_value+=value
                if kind=="liquidation": liq_sell+=value
            ident=t.get("trade_id")
            key=(str(ident) if ident is not None else f'{t.get("timestamp_ms")}:{price}:{qty}:{side}')
            if key not in seen:
                seen.add(key); order.append(key); new_count+=1
                new_cvd_delta += value if side=="buy" else -value
                while len(order)>self.dedupe_limit: seen.discard(order.popleft())
        total=buy+sell; notional=buy_value+sell_value
        imbalance=(buy-sell)/total if total else None
        value_imbalance=(buy_value-sell_value)/notional if notional else None
        cvd_delta=new_cvd_delta if new_count else None
        if cvd_delta is not None: self._cvd[snapshot.symbol]=self._cvd.get(snapshot.symbol,0.0)+cvd_delta
        cvd=self._cvd.get(snapshot.symbol)
        # VPIN uses equal-volume buckets (not equal-notional buckets).
        bucket_size=total_trade_qty/self.bucket_count if total_trade_qty else 0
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
        valid_updates=[u for u in snapshot.book_updates if u.get("checksum_valid") is True]
        ofi=sum(float(u.get("bid_delta",0))-float(u.get("ask_delta",0)) for u in valid_updates) if valid_updates else None
        return EngineResult("order_flow",snapshot.symbol,snapshot.timestamp_ms,"ready" if valid else "awaiting_trade_stream",
            {"aggressive_buy_qty":buy if valid else None,"aggressive_sell_qty":sell if valid else None,
             "buy_notional":buy_value if valid else None,"sell_notional":sell_value if valid else None,
             "trade_imbalance":imbalance,"notional_imbalance":value_imbalance,
             "cvd_delta":cvd_delta,"cvd_session":cvd,"new_cvd_trades":new_count,
             "vpin":vpin,"vpin_buckets":len(buckets),"vpin_bucket_volume":bucket_size if bucket_size else None,"ofi":ofi,
             "liquidation_buy_notional":liq_buy if liq_buy else None,
             "liquidation_sell_notional":liq_sell if liq_sell else None},
            ["VPIN uses equal-volume buckets over the current rolling trade buffer; it is a toxicity feature, not a directional forecast.",
             "CVD counts each trade ID once per process; restart resets the in-memory session accumulator.",
             "OFI is emitted only from checksum-valid incremental L2 updates."])
