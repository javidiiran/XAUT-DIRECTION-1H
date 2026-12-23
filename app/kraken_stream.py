"""Public Kraken Unified WebSocket v2 market-data stream for Futures only."""
from __future__ import annotations
from collections import defaultdict, deque
from datetime import datetime
from decimal import Decimal
import json, threading, time, zlib
import websocket

class KrakenMarketStream:
    URL="wss://uws.kraken.com/v2/public"
    def __init__(self, book_depth=100, trade_limit=5000, book_update_limit=2000):
        self.book_depth=int(book_depth)
        self.trade_limit=int(trade_limit)
        self.book_update_limit=int(book_update_limit)
        self._lock=threading.RLock()
        self._trades=defaultdict(lambda: deque(maxlen=self.trade_limit))
        self._book_updates=defaultdict(lambda: deque(maxlen=self.book_update_limit))
        self._minute_bars=defaultdict(lambda: deque(maxlen=2400))
        self._current_minute={}
        self._books={}
        self._book_valid={}
        self._symbols=[]
        self._thread=None
        self._stop=threading.Event()
        self._ws=None
        self.status="stopped"
        self.last_message_ms=None
        self.last_error=None

    @staticmethod
    def _time_ms(value):
        if isinstance(value,(int,float,Decimal)):
            n=int(value)
            return n if n>10**12 else n*1000
        if isinstance(value,str):
            return int(datetime.fromisoformat(value.replace("Z","+00:00")).timestamp()*1000)
        return None

    @staticmethod
    def _digits(value):
        return format(Decimal(value),"f").replace(".","").lstrip("0")

    def _checksum(self,book):
        asks=sorted(book["asks"].items(),key=lambda x:x[0])[:10]
        bids=sorted(book["bids"].items(),key=lambda x:x[0],reverse=True)[:10]
        raw="".join(self._digits(p)+self._digits(q) for p,q in asks+bids)
        return zlib.crc32(raw.encode()) & 0xffffffff

    def _apply_book(self,item):
        symbol=item.get("symbol")
        if not symbol: return
        kind=item.get("type")
        with self._lock:
            if kind=="snapshot":
                book={"bids":{},"asks":{}}
                for side in ("bids","asks"):
                    for level in item.get(side,[]) or []:
                        p=Decimal(str(level["price"])); q=Decimal(str(level["qty"]))
                        if q>0: book[side][p]=q
                self._books[symbol]=book
            elif kind=="update":
                book=self._books.get(symbol)
                if book is None:
                    self._book_valid[symbol]=False
                    return
                ofi=0.0
                for side in ("bids","asks"):
                    for level in item.get(side,[]) or []:
                        p=Decimal(str(level["price"])); q=Decimal(str(level["qty"]))
                        old=book[side].get(p,Decimal("0"))
                        if q<=0: book[side].pop(p,None)
                        else: book[side][p]=q
                        delta=float(q-old)*float(p)
                        ofi += delta if side=="bids" else -delta
                for side,reverse in (("bids",True),("asks",False)):
                    ordered=sorted(book[side].items(),key=lambda x:x[0],reverse=reverse)[:self.book_depth]
                    book[side]=dict(ordered)
                if item.get("checksum") is not None:
                    valid=self._checksum(book)==int(item["checksum"])
                    self._book_valid[symbol]=valid
                    if not valid:
                        self._books.pop(symbol,None)
                        return
                self._book_updates[symbol].append({"timestamp_ms":self._time_ms(item.get("timestamp")) or int(time.time()*1000),
                    "bid_delta":ofi,"ask_delta":0.0,"checksum_valid":self._book_valid.get(symbol,False)})
                return
            book=self._books.get(symbol)
            if book is not None and item.get("checksum") is not None:
                valid=self._checksum(book)==int(item["checksum"])
                self._book_valid[symbol]=valid
                if not valid: self._books.pop(symbol,None)

    def _record_trade(self,trade):
        symbol=trade.get("symbol")
        if not symbol: return
        try:
            ts=self._time_ms(trade.get("timestamp"))
            qty=float(trade["qty"]); price=float(trade["price"])
            side=str(trade["side"]).lower()
            if ts is None or qty<=0 or price<=0 or side not in ("buy","sell"): return
        except (KeyError,TypeError,ValueError,OverflowError): return
        normalized={"timestamp_ms":ts,"time":ts,"trade_id":trade.get("trade_id"),
            "side":side,"type":"fill","qty":qty,"price":price}
        with self._lock:
            self._trades[symbol].append(normalized)
            minute=(ts//60000)*60000
            current=self._current_minute.get(symbol)
            if current is None or current["time"]!=minute:
                if current is not None: self._minute_bars[symbol].append(current)
                current={"time":minute,"open":price,"high":price,"low":price,
                         "close":price,"volume":0.0,"trades":0}
                self._current_minute[symbol]=current
            current["high"]=max(current["high"],price)
            current["low"]=min(current["low"],price)
            current["close"]=price
            current["volume"]+=qty
            current["trades"]+=1

    def _on_message(self,ws,raw):
        try:
            msg=json.loads(raw,parse_float=Decimal,parse_int=Decimal)
            channel=msg.get("channel")
            data=msg.get("data") or []
            if isinstance(data,dict): data=[data]
            for item in data:
                if channel=="trade":
                    self._record_trade(item)
                elif channel=="book":
                    item=dict(item)
                    item["type"]=msg.get("type")
                    self._apply_book(item)
            with self._lock:
                self.last_message_ms=int(time.time()*1000)
                self.status="connected"
        except Exception as exc:
            self.last_error=f"{type(exc).__name__}:{exc}"

    def _on_open(self,ws):
        self.status="subscribing"
        for channel in ("trade","book"):
            for start in range(0,len(self._symbols),50):
                symbols=self._symbols[start:start+50]
                params={"channel":channel,"asset_class":"derivatives","symbol":symbols,"snapshot":True}
                if channel=="book": params["depth"]=self.book_depth
                ws.send(json.dumps({"method":"subscribe","params":params}))

    def _on_error(self,ws,error):
        self.last_error=str(error)
        self.status="error"

    def _on_close(self,ws,code,msg):
        if not self._stop.is_set(): self.status="disconnected"

    def _run(self):
        delay=1
        while not self._stop.is_set():
            try:
                self._ws=websocket.WebSocketApp(self.URL,on_open=self._on_open,
                    on_message=self._on_message,on_error=self._on_error,on_close=self._on_close)
                self._ws.run_forever(ping_interval=25,ping_timeout=10)
                delay=1
            except Exception as exc:
                self.last_error=f"{type(exc).__name__}:{exc}"
            if not self._stop.is_set():
                self.status="reconnecting"
                self._stop.wait(delay)
                delay=min(30,delay*2)

    def start(self,symbols):
        clean=sorted({str(x).upper() for x in symbols if x})
        if self._thread and self._thread.is_alive():
            if clean!=self._symbols:
                self._symbols=clean
                if self._ws:
                    self._on_open(self._ws)
            return
        self._symbols=clean
        self._stop.clear()
        self._thread=threading.Thread(target=self._run,name="kraken-futures-stream",daemon=True)
        self._thread.start()

    def candles(self,symbol,resolution="1m"):
        with self._lock:
            bars=list(self._minute_bars.get(symbol,[]))
            current=self._current_minute.get(symbol)
            if current: bars.append(dict(current))
        if resolution=="1m":
            return [{**x,"resolution":"1m"} for x in bars]
        if resolution not in ("5m","15m"): return []
        width=5 if resolution=="5m" else 15
        grouped={}
        for bar in bars:
            bucket=(bar["time"]//(width*60000))*(width*60000)
            row=grouped.get(bucket)
            if row is None:
                grouped[bucket]={"time":bucket,"open":bar["open"],"high":bar["high"],
                    "low":bar["low"],"close":bar["close"],"volume":bar["volume"],"trades":bar["trades"]}
            else:
                row["high"]=max(row["high"],bar["high"]); row["low"]=min(row["low"],bar["low"])
                row["close"]=bar["close"]; row["volume"]+=bar["volume"]; row["trades"]+=bar["trades"]
        return [{**v,"resolution":resolution} for _,v in sorted(grouped.items())]

    def apply(self,snapshot):
        with self._lock:
            trades=list(self._trades.get(snapshot.symbol,[]))
            updates=list(self._book_updates.get(snapshot.symbol,[]))
            book=self._books.get(snapshot.symbol)
            valid=self._book_valid.get(snapshot.symbol,False)
        if trades:
            snapshot.trades=trades
            snapshot.source_status["trades"]="ok"
        else:
            snapshot.source_status["trades"]="stream_pending"
        snapshot.book_updates=updates
        if book is not None and valid:
            bids=sorted(book["bids"].items(),reverse=True)
            asks=sorted(book["asks"].items())
            if bids and asks:
                snapshot.bid=float(bids[0][0]); snapshot.ask=float(asks[0][0])
                snapshot.bid_depth=sum(float(p*q) for p,q in bids)
                snapshot.ask_depth=sum(float(p*q) for p,q in asks)
                snapshot.source_status["orderbook"]="stream_ok_checksum_valid"
        else:
            snapshot.source_status["orderbook"]="stream_pending_or_checksum_invalid"
        for resolution in ("1m","5m","15m"):
            live=self.candles(snapshot.symbol,resolution)
            if live:
                snapshot.candles=[c for c in snapshot.candles if c.get("resolution")!=resolution]
                snapshot.candles.extend(live)
        snapshot.source_status["stream_status"]=self.status
        snapshot.source_status["stream_last_message_ms"]=self.last_message_ms
        snapshot.source_status["stream_error"]=self.last_error
        return snapshot

    def close(self):
        self._stop.set()
        if self._ws:
            try: self._ws.close()
            except Exception: pass
        if self._thread and self._thread.is_alive(): self._thread.join(timeout=3)
        self.status="stopped"
