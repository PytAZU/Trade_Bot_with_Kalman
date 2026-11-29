"""Bybit public market-data adapter; REST only for closed and missing bars."""
import asyncio, csv, json, logging, ssl, math, time
from pathlib import Path
from .models import Candle, GapError, ConflictError, GateError, DataError

log=logging.getLogger(__name__)

class HistoricalDataFeed:
    def __init__(self,candles): self.candles=list(candles)
    @classmethod
    def from_csv(cls,path):
        with Path(path).open(encoding='utf-8-sig',newline='') as f:
            return cls(Candle.from_dict(row) for row in csv.DictReader(f))
    def run(self,engine):
        if not self.candles: raise DataError('empty historical feed')
        ordered=engine.processor.validate_batch(self.candles)
        results=[]
        for c in ordered:
            result=engine.process(c,phase='stream' if engine.warmup_complete else 'warmup')
            if engine.fault:raise GateError('historical replay halted on model fault')
            if result is not None:results.append(result)
        return results

class BybitDataFeed:
    def __init__(self,engine,*,http_get=None,base_url='https://api.bybit.com/v5/market',reconnect_delay=5):
        import requests
        self.engine=engine; self.cfg=engine.config; self.get=http_get or requests.get
        if base_url!='https://api.bybit.com/v5/market': raise ValueError('only verified official endpoint supported')
        self.base_url=base_url; self.category='spot' if self.cfg.market=='spot' else 'linear'
        self.ws_url=f'wss://stream.bybit.com/v5/public/{self.category}'
        self.topic=f'kline.{self.cfg.interval_minutes}.{self.cfg.symbol}'
        self.context=ssl.create_default_context(); self.reconnect_delay=reconnect_delay
        self.connected=False; self.last_error=None; self.ticker=None
    def _get(self,path,params=None):
        response=self.get(f'{self.base_url}/{path}',params=params,timeout=10,verify=True)
        response.raise_for_status(); data=response.json()
        if data.get('retCode')!=0: raise DataError(f'Bybit REST retCode={data.get("retCode")}')
        return data
    def refresh_ticker(self):
        """Non-model 24h statistics; failure does not block candles or alter model."""
        try:
            data=self._get('tickers',dict(category=self.category,symbol=self.cfg.symbol))
            item=next(x for x in data['result']['list'] if x['symbol']==self.cfg.symbol)
            values=dict(high=float(item['highPrice24h']),low=float(item['lowPrice24h']),volume=float(item['volume24h']))
            if not all(math.isfinite(v) for v in values.values()) or not 0<values['low']<=values['high'] or values['volume']<0:raise DataError('invalid ticker')
            self.ticker=dict(**values,timestamp=int(data['time']))
        except Exception as exc:
            self.ticker=None;log.warning('%s ticker unavailable: %s',self.cfg.market,exc)
    async def ticker_loop(self,stop):
        while not stop.is_set():
            await asyncio.to_thread(self.refresh_ticker)
            for _ in range(60):
                if stop.is_set():return
                await asyncio.sleep(1)
    def server_time_ms(self):
        data=self._get('time')
        return int(data['time']) if 'time' in data else int(data['result']['timeNano'])//1000000
    def last_closed(self):
        step=self.cfg.step_ms
        return self.server_time_ms()//step*step-step
    def range(self,start,end):
        if end<start:return []
        step=self.cfg.step_ms
        if start<0 or start%step or end%step: raise DataError('invalid range')
        out=[]; cursor=start
        while cursor<=end:
            page_end=min(end,cursor+999*step)
            data=self._get('kline',dict(category=self.category,symbol=self.cfg.symbol,interval=str(self.cfg.interval_minutes),start=cursor,end=page_end+step-1,limit=1000))
            candles=[Candle.from_rest(row) for row in data['result']['list']]
            out.extend(self.engine.processor.validate_batch(candles,cursor,page_end))
            cursor=page_end+step
        return out
    def recover(self,until=None):
        last_closed=self.last_closed()
        end=last_closed if until is None else min(until,last_closed)
        last=self.engine.last_timestamp
        start=end-(self.cfg.warmup_count-1)*self.cfg.step_ms if last is None else last+self.cfg.step_ms
        if start>end: return
        for c in self.range(start,end):
            self.engine.process(c,phase='stream' if self.engine.warmup_complete else 'warmup')
    def accept(self,data):
        if data.get('topic')!=self.topic: return 0
        rows=data.get('data',[])
        if not isinstance(rows,list): raise DataError('invalid websocket payload')
        closed=[]
        for row in rows:
            # Never infer closed from arrival of a newer forming bar.
            if row.get('confirm') is True: closed.append(Candle.from_ws(row))
        count=0
        for c in sorted(closed,key=lambda c:c.timestamp):
            last=self.engine.last_timestamp
            if last is None or c.timestamp>last+self.cfg.step_ms:
                self.recover(c.timestamp-self.cfg.step_ms)
            result=self.engine.process(c,phase='stream' if self.engine.warmup_complete else 'warmup')
            count+=result is not None
        return count
    async def run(self,stop):
        # Ticker stats are independent; cancel the wait without delaying trading shutdown.
        task=asyncio.create_task(self.ticker_loop(stop))
        try:await self._run_candles(stop)
        finally:
            task.cancel()
            try:await task
            except asyncio.CancelledError:pass
    async def _run_candles(self,stop):
        import websockets
        while not stop.is_set():
            try:
                async with websockets.connect(self.ws_url,ssl=self.context,ping_interval=20,ping_timeout=10,close_timeout=3,open_timeout=10,max_queue=1024) as ws:
                    await ws.send(json.dumps(dict(op='subscribe',args=[self.topic])))
                    # Catch up *after* subscribing; websocket messages received during REST are queued.
                    buffered=[]; deadline=time.monotonic()+15
                    while True:
                        first=json.loads(await asyncio.wait_for(ws.recv(),timeout=max(0,deadline-time.monotonic())))
                        if first.get('op')=='subscribe' or ('success' in first and first.get('op') is None):
                            if first.get('success') is not True:raise DataError('subscription not acknowledged')
                            break
                        if first.get('topic')==self.topic:
                            buffered.append(first)
                            if len(buffered)>1024:raise DataError('pre-ack buffer exceeded')
                    await asyncio.to_thread(self.recover)
                    for message in buffered:await asyncio.to_thread(self.accept,message)
                    self.connected=True;self.last_error=None
                    while not stop.is_set():
                        try: raw=await asyncio.wait_for(ws.recv(),timeout=5)
                        except asyncio.TimeoutError:
                            await asyncio.to_thread(self.recover)
                            continue
                        await asyncio.to_thread(self.accept,json.loads(raw))
            except (ConflictError,GateError) as exc:
                self.last_error=str(exc);log.error('%s halted: %s',self.cfg.market,exc);return
            except Exception as exc:
                self.last_error=f'{type(exc).__name__}: {exc}';log.warning('%s reconnect: %s',self.cfg.market,exc)
            finally:self.connected=False
            if not stop.is_set(): await asyncio.to_thread(stop.wait,self.reconnect_delay)
