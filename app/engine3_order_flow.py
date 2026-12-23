"""Engine 3: taker flow, rolling VPIN and de-duplicated session CVD."""
from collections import deque
from statistics import median
from app.models import EngineResult

class OrderFlowEngine:
    def __init__(self,bucket_count=50,dedupe_limit=20000):
        self.bucket_count=max(10,int(bucket_count)); self.dedupe_limit=max(1000,int(dedupe_limit))
        self._cvd={}; self._seen={}; self._seen_order={}; self._vpin_state={}
        self._vpin_history={}

    def evaluate(self,snapshot):
        trades=sorted(snapshot.trades or [],key=lambda x:x.get("timestamp_ms",0))
        buy=sell=buy_value=sell_value=liq_buy=liq_sell=0.0
        valid=[]; total_trade_qty=0.0; new_cvd_delta=0.0; new_count=0; new_valid=[]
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
                new_valid.append((qty, side))
                while len(order)>self.dedupe_limit: seen.discard(order.popleft())
        total=buy+sell; notional=buy_value+sell_value
        imbalance=(buy-sell)/total if total else None
        value_imbalance=(buy_value-sell_value)/notional if notional else None
        cvd_delta=new_cvd_delta if new_count else None
        if cvd_delta is not None: self._cvd[snapshot.symbol]=self._cvd.get(snapshot.symbol,0.0)+cvd_delta
        cvd=self._cvd.get(snapshot.symbol)
        # VPIN uses persistent, equal-volume buckets over newly observed trades.
        # Bucket volume is initialized once per symbol from the first available trade buffer,
        # then remains fixed so bucket boundaries do not slide on every scan.
        state = self._vpin_state.get(snapshot.symbol)
        if state is None:
            state = {"bucket_volume": None, "used": 0.0, "buy": 0.0, "sell": 0.0,
                     "pending": [], "buckets": deque(maxlen=self.bucket_count)}
            self._vpin_state[snapshot.symbol] = state
        if state["bucket_volume"] is None:
            state["pending"].extend(new_valid)
            # Do not freeze an unstable bucket size from a handful of startup trades.
            if len(valid) >= max(100, self.bucket_count * 2):
                initial_volume = sum(qty for qty, _ in valid)
                state["bucket_volume"] = initial_volume / self.bucket_count if initial_volume > 0 else None
            pending = state["pending"] if state["bucket_volume"] else []
            if state["bucket_volume"]:
                state["pending"] = []
        else:
            pending = new_valid
        bucket_size = state["bucket_volume"]
        if bucket_size and bucket_size > 0:
            for qty, side in pending:
                remaining = qty
                while remaining > 1e-12:
                    take = min(remaining, bucket_size - state["used"])
                    if side == "buy": state["buy"] += take
                    else: state["sell"] += take
                    state["used"] += take
                    remaining -= take
                    if state["used"] >= bucket_size - 1e-10:
                        state["buckets"].append(abs(state["buy"] - state["sell"]) / bucket_size)
                        state["used"] = state["buy"] = state["sell"] = 0.0
        buckets = list(state["buckets"])
        vpin = sum(buckets) / len(buckets) if len(buckets) >= max(5, self.bucket_count // 2) else None
        vpin_history = self._vpin_history.setdefault(snapshot.symbol, deque(maxlen=240))
        prior_vpin = list(vpin_history)
        vpin_robust_z = None
        vpin_change_5scans = None
        if vpin is not None and len(prior_vpin) >= 10:
            center = median(prior_vpin)
            mad = median([abs(x - center) for x in prior_vpin])
            scale = 1.4826 * mad
            if scale > 1e-12:
                vpin_robust_z = (vpin - center) / scale
            elif abs(vpin - center) > 1e-12:
                vpin_robust_z = None
            else:
                vpin_robust_z = 0.0
            if len(prior_vpin) >= 5:
                vpin_change_5scans = vpin - prior_vpin[-5]
        if vpin is not None:
            vpin_history.append(vpin)
        valid_updates=[u for u in snapshot.book_updates if u.get("checksum_valid") is True]
        ofi=sum(float(u.get("bid_delta",0))-float(u.get("ask_delta",0)) for u in valid_updates) if valid_updates else None
        return EngineResult("order_flow",snapshot.symbol,snapshot.timestamp_ms,"ready" if valid else "awaiting_trade_stream",
            {"aggressive_buy_qty":buy if valid else None,"aggressive_sell_qty":sell if valid else None,
             "buy_notional":buy_value if valid else None,"sell_notional":sell_value if valid else None,
             "trade_imbalance":imbalance,"notional_imbalance":value_imbalance,
             "cvd_delta":cvd_delta,"cvd_session":cvd,"new_cvd_trades":new_count,
             "vpin":vpin,"vpin_robust_z":vpin_robust_z,"vpin_change_5scans":vpin_change_5scans,
             "vpin_history_samples":len(prior_vpin),"vpin_buckets":len(buckets),
             "vpin_bucket_volume":bucket_size if bucket_size else None,"ofi":ofi,
             "liquidation_buy_notional":liq_buy if liq_buy else None,
             "liquidation_sell_notional":liq_sell if liq_sell else None},
            ["VPIN uses equal-volume buckets over the current rolling trade buffer; it is a toxicity feature, not a directional forecast.",
             "CVD counts each trade ID once per process; restart resets the in-memory session accumulator.",
             "OFI is emitted only from checksum-valid incremental L2 updates."])
