from app.models import EngineResult

class OrderFlowEngine:
    def evaluate(self, snapshot):
        trades = snapshot.trades or []
        buy = sell = 0.0
        for trade in trades:
            side = str(trade.get('side', '')).lower()
            try: size = float(trade.get('qty', trade.get('size', trade.get('amount', 0))))
            except (TypeError, ValueError): continue
            if side == 'buy': buy += size
            elif side == 'sell': sell += size
        total = buy + sell
        imbalance = (buy - sell) / total if total else None
        return EngineResult('order_flow', snapshot.symbol, snapshot.timestamp_ms,
            'ready' if trades else 'awaiting_trade_stream',
            {'aggressive_buy_volume':buy if trades else None,
             'aggressive_sell_volume':sell if trades else None,
             'trade_imbalance':imbalance, 'cvd_delta':buy-sell if trades else None,
             'vpin':None, 'ofi':None},
            ['Trade stream adapter, volume buckets for VPIN and timestamped L2 reconstruction for OFI are pending.'])
