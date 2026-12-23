"""Public Kraken Unified WebSocket v2 market-data stream for Futures only."""
from __future__ import annotations
from collections import defaultdict,deque,OrderedDict
from datetime import datetime
from decimal import Decimal
import json,threading,time,zlib,websocket

class KrakenMarketStream:
    URL="wss://uws.kraken.com/v2/public"
    def __init__(self,book_depth=100,trade_limit=5000,book_update_limit=2000):
        self.book_depth=int(book_depth);self.trade_limit=int(trade_limit);self.book_update_limit=int(book_update_limit)
        self._lock=threading.RLock();self._trades=defaultdict(lambda:deque(maxlen=self.trade_limit))
        self._trade_seen=defaultdict(set);self._trade_seen_order=defaultdict(deque)
        self._book_updates=defaultdict(lambda:deque(maxlen=self.book_update_limit))
        self._minute_bars=defaultdict(OrderedDict);self._books={};self._book_valid={}
        self._needs_book_resync=set();self._symbols=[];self._thread=None;self._stop=threading.Event()
        self._ws=None;self.status="stopped";self.last_message_ms=None;self.last_error=None

    @staticmethod
    def _time_ms(value):
        if isinstance(value,(int,float,Decimal)):
            n=int(value);return n if n>10**12 else n*1000
        if isinstance(value,str):return int(datetime.fromisoformat(value.replace("Z","+00:00")).timestamp()*1000)
        return None

    @staticmethod
    def _digits(value):return format(Decimal(value),"f").replace(".","").lstrip("0")

    def _checksum(self,book):
        asks=sorted(book["asks"].items(),key=lambda x:x[0])[:10]
        bids=sorted(book["bids"].items(),key=lambda x:x[0],reverse=True)[:10]
        raw="".join(self._digits(p)+self._digits(q) for p,q in asks+bids)
        return zlib.crc32(raw.encode())&0xffffffff

    def _apply_book(self,item,kind):
        symbol=item.get("symbol")
        if not symbol:return
        with self._lock:
            if kind=="snapshot":
                book={"bids":{},"asks":{}}
                for side in ("bids","asks"):
                    for level in item.get(side,[]) or []:
                        p=Decimal(str(level["price"]));q=Decimal(str(level["qty"]))
                        if q>0:book[side][p]=q
                self._books[symbol]=book
                valid=item.get("checksum") is not None and self._checksum(book)==int(item["checksum"])
                self._book_valid[symbol]=valid
                if not valid:self._books.pop(symbol,None);self._needs_book_resync.add(symbol)
                return
            if kind!="update":return
            book=self._books.get(symbol)
            if book is None:self._book_valid[symbol]=False;self._needs_book_resync.add(symbol);return
            old_bid=max(book["bids"]) if book["bids"] else None
            old_ask=min(book["asks"]) if book["asks"] else None
            old_bid_qty=book["bids"].get(old_bid,Decimal("0")) if old_bid is not None else Decimal("0")
            old_ask_qty=book["asks"].get(old_ask,Decimal("0")) if old_ask is not None else Decimal("0")
            for side in ("bids","asks"):
                for level in item.get(side,[]) or []:
                    p=Decimal(str(level["price"]));q=Decimal(str(level["qty"]))
                    if q<=0:book[side].pop(p,None)
                    else:book[side][p]=q
            for side,reverse in (("bids",True),("asks",False)):
                book[side]=dict(sorted(book[side].items(),key=lambda x:x[0],reverse=reverse)[:self.book_depth])
            if item.get("checksum") is None or self._checksum(book)!=int(item["checksum"]):
                self._book_valid[symbol]=False;self._books.pop(symbol,None);self._needs_book_resync.add(symbol);return
            new_bid=max(book["bids"]) if book["bids"] else None
            new_ask=min(book["asks"]) if book["asks"] else None
            new_bid_qty=book["bids"].get(new_bid,Decimal("0")) if new_bid is not None else Decimal("0")
            new_ask_qty=book["asks"].get(new_ask,Decimal("0")) if new_ask is not None else Decimal("0")
            bid_component=(new_bid_qty if old_bid is None or (new_bid is not None and new_bid>old_bid)
                else -old_bid_qty if new_bid is None or new_bid<old_bid else new_bid_qty-old_bid_qty)
            ask_component=(-new_ask_qty if old_ask is None or (new_ask is not None and new_ask<old_ask)
                else old_ask_qty if new_ask is None or new_ask>old_ask else old_ask_qty-new_ask_qty)
            self._book_valid[symbol]=True
            self._book_updates[symbol].append({"timestamp_ms":self._time_ms(item.get("timestamp")) or int(time.time()*1000),
                "bid_delta":float(bid_component+ask_component),"ask_delta":0.0,"checksum_valid":True})

    def _record_trade(self,t):
        symbol=t.get("symbol")
        if not symbol:return
        try:
            ts=self._time_ms(t.get("timestamp"));qty=float(t["qty"]);price=float(t["price"]);side=str(t["side"]).lower()
            if ts is None or qty<=0 or price<=0 or side not in ("buy","sell"):return
        except (KeyError,TypeError,ValueError,OverflowError):return
        raw_id=t.get("trade_id")
        trade_id=int(raw_id) if isinstance(raw_id,(Decimal,int)) else (str(raw_id) if raw_id is not None else None)
        key=str(trade_id) if trade_id is not None else f"{ts}:{price}:{qty}:{side}"
        with self._lock:
            seen=self._trade_seen[symbol]
            if key in seen:return
            seen.add(key);order=self._trade_seen_order[symbol];order.append(key)
            while len(order)>self.trade_limit*4:seen.discard(order.popleft())
            self._trades[symbol].append({"timestamp_ms":ts,"time":ts,"trade_id":trade_id,
                "side":side,"type":"fill","qty":qty,"price":price})
            minute=ts//60000*60000;bars=self._minute_bars[symbol];bar=bars.get(minute)
            if bar is None:
                bars[minute]={"time":minute,"open":price,"high":price,"low":price,"close":price,
                    "volume":qty,"trades":1,"first_trade_ms":ts,"last_trade_ms":ts}
            else:
                bar["high"]=max(bar["high"],price);bar["low"]=min(bar["low"],price)
                bar["volume"]+=qty;bar["trades"]+=1
                if ts<bar["first_trade_ms"]:bar["first_trade_ms"]=ts;bar["open"]=price
                if ts>=bar["last_trade_ms"]:bar["last_trade_ms"]=ts;bar["close"]=price
            while len(bars)>2400:bars.pop(min(bars))

    def _on_message(self,ws,raw):
        try:
            msg=json.loads(raw,parse_float=Decimal,parse_int=Decimal)
            result=msg.get("result")
            if isinstance(result,dict) and result.get("success") is False:
                self.last_error=str(result.get("error","subscription failed"));self.status="subscription_error";return
            channel=msg.get("channel");data=msg.get("data") or []
            data=[data] if isinstance(data,dict) else data
            if channel=="trade":
                data=sorted(data,key=lambda x:self._time_ms(x.get("timestamp")) or 0)
                for item in data:self._record_trade(item)
            elif channel=="book":
                for item in data:self._apply_book(item,msg.get("type"))
            if channel in ("trade","book") and data:
                with self._lock:self.last_message_ms=int(time.time()*1000);self.status="connected"
            elif isinstance(result,dict) and result.get("success") is True:self.status="subscribed"
        except Exception as exc:self.last_error=f"{type(exc).__name__}:{exc}"

    def _send_subscription(self,ws,method,channel,symbols):
        for start in range(0,len(symbols),50):
            params={"channel":channel,"asset_class":"derivatives","symbol":symbols[start:start+50]}
            if method=="subscribe":params["snapshot"]=True
            if channel=="book":params["depth"]=self.book_depth
            ws.send(json.dumps({"method":method,"params":params}))

    def _connected(self):return bool(self._ws and self._ws.sock and self._ws.sock.connected)
    def _on_open(self,ws):
        self.status="subscribing"
        for channel in ("trade","book"):self._send_subscription(ws,"subscribe",channel,self._symbols)
    def _on_error(self,ws,error):self.last_error=str(error);self.status="error"
    def _on_close(self,ws,code,msg):
        if not self._stop.is_set():self.status="disconnected"

    def _run(self):
        delay=1
        while not self._stop.is_set():
            try:
                self._ws=websocket.WebSocketApp(self.URL,on_open=self._on_open,on_message=self._on_message,
                    on_error=self._on_error,on_close=self._on_close)
                self._ws.run_forever(ping_interval=25,ping_timeout=10);delay=1
            except Exception as exc:self.last_error=f"{type(exc).__name__}:{exc}"
            if not self._stop.is_set():self.status="reconnecting";self._stop.wait(delay);delay=min(30,delay*2)

    def start(self,symbols):
        clean=sorted({str(x).upper() for x in symbols if x})
        if self._thread and self._thread.is_alive():
            old=set(self._symbols);new=set(clean)
            if old!=new and self._connected():
                for channel in ("trade","book"):
                    self._send_subscription(self._ws,"unsubscribe",channel,sorted(old-new))
                    self._send_subscription(self._ws,"subscribe",channel,sorted(new-old))
            self._symbols=clean;return
        self._symbols=clean;self._stop.clear()
        self._thread=threading.Thread(target=self._run,name="kraken-futures-stream",daemon=True);self._thread.start()

    def candles(self,symbol,resolution="1m"):
        with self._lock:bars=sorted(self._minute_bars.get(symbol,OrderedDict()).values(),key=lambda x:x["time"])
        bars=[{k:v for k,v in x.items() if k not in ("first_trade_ms","last_trade_ms")} for x in bars]
        if resolution=="1m":return [{**x,"resolution":"1m"} for x in bars]
        if resolution not in ("5m","15m"):return []
        width=5 if resolution=="5m" else 15;grouped={}
        for bar in bars:
            bucket=bar["time"]//(width*60000)*(width*60000);row=grouped.get(bucket)
            if row is None:grouped[bucket]={"time":bucket,"open":bar["open"],"high":bar["high"],
                "low":bar["low"],"close":bar["close"],"volume":bar["volume"],"trades":bar["trades"]}
            else:
                row["high"]=max(row["high"],bar["high"]);row["low"]=min(row["low"],bar["low"])
                row["close"]=bar["close"];row["volume"]+=bar["volume"];row["trades"]+=bar["trades"]
        return [{**v,"resolution":resolution} for _,v in sorted(grouped.items())]

    def apply(self,snapshot):
        with self._lock:
            trades=list(self._trades.get(snapshot.symbol,[]));updates=list(self._book_updates.get(snapshot.symbol,[]))
            book=self._books.get(snapshot.symbol);valid=self._book_valid.get(snapshot.symbol,False)
            resync=snapshot.symbol in self._needs_book_resync and self._connected()
            if resync:self._needs_book_resync.discard(snapshot.symbol)
        if resync:
            self._send_subscription(self._ws,"unsubscribe","book",[snapshot.symbol])
            self._send_subscription(self._ws,"subscribe","book",[snapshot.symbol])
        if trades:snapshot.trades=trades;snapshot.source_status["trades"]="ok"
        else:snapshot.source_status["trades"]="stream_pending"
        snapshot.book_updates=updates
        if book is not None and valid:
            bids=sorted(book["bids"].items(),reverse=True);asks=sorted(book["asks"].items())
            if bids and asks:
                snapshot.bid=float(bids[0][0]);snapshot.ask=float(asks[0][0])
                snapshot.bid_depth=sum(float(p*q) for p,q in bids);snapshot.ask_depth=sum(float(p*q) for p,q in asks)
                snapshot.source_status["orderbook"]="stream_ok_checksum_valid"
        else:snapshot.source_status["orderbook"]="stream_pending_or_checksum_invalid"
        for resolution in ("1m","5m","15m"):
            live=self.candles(snapshot.symbol,resolution)
            if live:
                merged={c["time"]:c for c in snapshot.candles if c.get("resolution")==resolution}
                merged.update({c["time"]:c for c in live})
                snapshot.candles=[c for c in snapshot.candles if c.get("resolution")!=resolution]
                snapshot.candles.extend(merged.values())
        snapshot.source_status.update({"stream_status":self.status,"stream_last_message_ms":self.last_message_ms,
            "stream_error":self.last_error})
        return snapshot

    def close(self):
        self._stop.set()
        if self._ws:
            try:self._ws.close()
            except Exception:pass
        if self._thread and self._thread.is_alive():self._thread.join(timeout=3)
        self.status="stopped"
