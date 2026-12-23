"""Engine 1: normalize Kraken Futures instruments, tickers, L2 and OHLC candles."""
from __future__ import annotations
import time
from datetime import datetime
from app.models import MarketSnapshot

class MarketDataEngine:
    def __init__(self,client,enrichment_limit=40,candle_resolutions=("1m","5m","15m"),candle_count=200,min_quote_volume_usd=0.0):
        self.client=client; self.enrichment_limit=max(0,int(enrichment_limit))
        self.candle_resolutions=tuple(candle_resolutions); self.candle_count=max(1,int(candle_count))
        self.min_quote_volume_usd=float(min_quote_volume_usd)

    @staticmethod
    def _items(payload,key):
        if isinstance(payload,list): return payload
        value=payload.get(key) if isinstance(payload,dict) else None
        return value if isinstance(value,list) else []

    @staticmethod
    def _number(source,*keys):
        if not isinstance(source,dict): return None
        for key in keys:
            try:
                value=source.get(key)
                if value is not None:
                    parsed=float(value)
                    if parsed==parsed and abs(parsed)!=float("inf"): return parsed
            except (TypeError,ValueError): pass
        return None

    @staticmethod
    def _levels(payload):
        book=(payload.get("orderBook") or payload.get("orderbook") or payload.get("book") or payload) if isinstance(payload,dict) else {}
        if not isinstance(book,dict): return [],[]
        bids=book.get("bids") or book.get("buy") or []; asks=book.get("asks") or book.get("sell") or []
        return (bids if isinstance(bids,list) else [],asks if isinstance(asks,list) else [])

    @staticmethod
    def _level_values(level):
        if isinstance(level,dict):
            return MarketDataEngine._number(level,"price","priceLevel"),MarketDataEngine._number(level,"qty","size","quantity","volume")
        if isinstance(level,(list,tuple)) and len(level)>=2:
            try: return float(level[0]),float(level[1])
            except (TypeError,ValueError): pass
        return None,None

    @classmethod
    def _depth_quote(cls,levels):
        values=[p*q for p,q in (cls._level_values(x) for x in levels) if p is not None and q is not None and p>0 and q>=0]
        return sum(values) if values else None

    @staticmethod
    def _candles(payload):
        rows=payload.get("candles",[]) if isinstance(payload,dict) else []
        normalized=[]
        for row in rows if isinstance(rows,list) else []:
            if not isinstance(row,dict): continue
            try:
                stamp=int(row["time"])
                # Kraken Charts timestamps are seconds; all internal event times are milliseconds.
                if stamp<10**12: stamp*=1000
                candle={"time":stamp,"open":float(row["open"]),"high":float(row["high"]),
                    "low":float(row["low"]),"close":float(row["close"]),"volume":float(row["volume"])}
            except (KeyError,TypeError,ValueError): continue
            if min(candle["open"],candle["low"],candle["close"])<=0 or candle["high"]<candle["low"]: continue
            normalized.append(candle)
        return sorted(normalized,key=lambda x:x["time"])

    @staticmethod
    def _is_tradeable(instrument,ticker=None):
        if instrument.get("tradeable") is not True: return False
        if instrument.get("isExpired") is True or instrument.get("expired") is True: return False
        if str(instrument.get("status","")).lower() in {"inactive","delisted","expired","suspended"}: return False
        return not (isinstance(ticker,dict) and ticker.get("suspended") is True)

    def _enrich(self,snapshot):
        errors=[]
        try:
            bids,asks=self._levels(self.client.orderbook(snapshot.symbol))
            snapshot.bid_depth=self._depth_quote(bids); snapshot.ask_depth=self._depth_quote(asks)
            bp=[self._level_values(x)[0] for x in bids]; ap=[self._level_values(x)[0] for x in asks]
            bp=[x for x in bp if x is not None]; ap=[x for x in ap if x is not None]
            if bp: snapshot.bid=max(bp)
            if ap: snapshot.ask=min(ap)
            snapshot.source_status["rest_orderbook"]="ok" if bids and asks else "empty_or_unrecognized"
        except Exception as exc:
            snapshot.source_status["rest_orderbook"]="error"; errors.append(f"orderbook:{type(exc).__name__}:{exc}")
        for resolution in self.candle_resolutions:
            try:
                rows=self._candles(self.client.candles(snapshot.symbol,resolution=resolution))
                snapshot.candles.extend([{**x,"resolution":resolution} for x in rows[-self.candle_count:]])
                snapshot.source_status[f"candles_{resolution}"]="ok" if rows else "empty"
            except Exception as exc:
                snapshot.source_status[f"candles_{resolution}"]="error"
                errors.append(f"candles_{resolution}:{type(exc).__name__}:{exc}")
        snapshot.source_status["enrichment_errors"]=errors
        return snapshot

    def collect(self,enrich=True):
        instruments=self._items(self.client.instruments(),"instruments")
        tickers=self._items(self.client.tickers(),"tickers")
        if not instruments: raise RuntimeError("Kraken returned no instrument records")
        if not tickers: raise RuntimeError("Kraken returned no ticker records")
        imap={str(x.get("symbol","")).upper():x for x in instruments if isinstance(x,dict) and x.get("symbol")}
        tmap={str(x.get("symbol","")).upper():x for x in tickers if isinstance(x,dict) and x.get("symbol")}
        now=time.time_ns()//1_000_000; snapshots=[]
        for symbol,instrument in imap.items():
            ticker=tmap.get(symbol)
            if ticker is None or not self._is_tradeable(instrument,ticker): continue
            quote=self._number(ticker,"volumeQuote","quoteVolume")
            if quote is not None and quote<self.min_quote_volume_usd: continue
            last_time=ticker.get("lastTime"); age=None
            if isinstance(last_time,str):
                try: age=max(0.0,now/1000-datetime.fromisoformat(last_time.replace("Z","+00:00")).timestamp())
                except ValueError: pass
            snapshots.append(MarketSnapshot(symbol,now,price=self._number(ticker,"last","markPrice","lastPrice"),
                quote_volume=quote,trade_count=self._number(ticker,"trades","tradeCount"),
                open_interest=self._number(ticker,"openInterest"),funding_rate=self._number(ticker,"fundingRate"),
                bid=self._number(ticker,"bid"),ask=self._number(ticker,"ask"),
                source_status={"instruments":"ok","tickers":"ok","ticker_exchange_time":last_time,
                    "ticker_age_seconds":age,"trades":"not_streamed","orderbook":"not_requested",
                    "contract_type":instrument.get("type"),"is_tradeable":instrument.get("tradeable")}))
        snapshots.sort(key=lambda x:x.quote_volume or 0.0,reverse=True)
        if enrich:
            for snapshot in snapshots[:self.enrichment_limit]: self._enrich(snapshot)
        return snapshots
