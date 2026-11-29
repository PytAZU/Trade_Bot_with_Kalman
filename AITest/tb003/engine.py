"""Same deterministic closed-bar path for REST, WebSocket and historical replay."""
from copy import deepcopy
from threading import RLock
from .storage import Repository, encode
from .candles import CandleProcessor
from .strategy import ModelSession
from .execution import PaperBroker, FuturesBroker, Portfolio, OrderManager, D
from .risk import RiskManager
from .models import GateError, ConflictError, Candle, GapError

class TradingEngine:
    def __init__(self,config,db_path=':memory:',*,allow_test_orders=False):
        if allow_test_orders and config.market!='spot': raise GateError('Futures test orders disabled')
        self.config=config; self._lock=RLock(); self._test_orders=allow_test_orders
        self.repo=Repository(db_path,config,allow_test_orders)
        self.processor=CandleProcessor(self.repo,config.step_ms)
        self._fault=None; self._mark=None; self._phase=None
        try:
            self.broker=PaperBroker(config) if config.market=='spot' else FuturesBroker()
            self._model=ModelSession(config)
            prev=None
            for candle,phase,result in self.repo.history():
                if prev is not None and candle.timestamp!=prev+config.step_ms: raise ConflictError('journal gap')
                replay=self._model.advance(candle,phase)
                if encode(replay)!=encode(result['model']): raise ConflictError('journal model replay mismatch')
                self._mark=candle.close; self._phase=phase; prev=candle.timestamp
            saved=self.repo.state()
            if saved is None and prev is not None: raise ConflictError('journal has no account checkpoint')
            self._portfolio=Portfolio(config.initial_balance,saved)
            if self._portfolio.state.get('model_fault'):
                f=self._portfolio.state['model_fault'];self._fault=f['reason'];self._mark=f['last_close']
            if saved is None:
                with self.repo.transaction(): self.repo.put_state(self._portfolio.state)
        except BaseException:
            self.repo.close(); raise
    def _check(self):
        if self._fault: raise GateError(f'engine halted: {self._fault}')
    @property
    def last_timestamp(self):
        with self._lock:
            f=self._portfolio.state.get('model_fault')
            return f['last_timestamp'] if f else self.repo.last_timestamp()
    @property
    def fault(self):
        with self._lock:return self._fault
    @property
    def warmup_complete(self):
        with self._lock: return self._model.count>=self.config.warmup_count
    def process(self,candle,*,phase='stream'):
        if not isinstance(candle,Candle) or phase not in ('warmup','stream'): raise ValueError('invalid input')
        with self._lock:
            if self._portfolio.state.get('model_fault'):
                return self._protection_only(candle)
            self._check()
            try:
                failure=None
                with self.repo.transaction():
                    if self.repo.last_timestamp()!= (self._model.display[-1]['candle']['timestamp'] if self._model.display else None) or encode(self.repo.state())!=encode(self._portfolio.state): raise ConflictError('concurrent writer detected')
                    if self.processor.classify(candle)=='duplicate': return None
                    if phase=='warmup' and (self._phase=='stream' or self._portfolio.position or self._portfolio.state['orders']): raise GateError('warmup only before trading/streaming')
                    # Stage model and portfolio until durable commit succeeds.
                    model=deepcopy(self._model); portfolio=Portfolio(self.config.initial_balance,self._portfolio.state)
                    try:
                        result=model.advance(candle,phase)
                    except Exception as exc:
                        # No invalid model state or invented signal is committed. Price-only
                        # protection for an existing Spot position remains transactional.
                        failure=f'{type(exc).__name__}: {exc}'
                        self._record_protection(portfolio,candle,failure)
                    if failure is None:
                        if phase=='stream':
                            if portfolio.state['last_event_time']>candle.timestamp: raise GateError('event timestamp is ahead of bar start')
                            if self.config.market=='spot': RiskManager(self.config,portfolio,OrderManager(portfolio,self.broker)).on_closed_candle(candle,result['ou'])
                        equity=portfolio.equity(candle.close) if self.config.market=='spot' else None
                        self.repo.put_candle(candle,phase,dict(model=result,equity=equity))
                        self._write_fills(portfolio)
                        self.repo.put_state(portfolio.state)
                if failure is not None:
                    self._portfolio,self._mark,self._fault=portfolio,candle.close,failure
                    return None
                self._model,self._portfolio,self._mark,self._phase=model,portfolio,candle.close,phase
                return deepcopy(result)
            except (ConflictError,):
                self._fault='data or concurrent writer conflict'; raise
            except (OSError, ArithmeticError):
                self._fault='storage or numerical failure'; raise
            except Exception as exc:
                from .models import GapError
                if not isinstance(exc,GapError): self._fault=f'{type(exc).__name__}: {exc}'
                raise
    def _write_fills(self,portfolio):
        for fill in portfolio.state['fills'][len(self._portfolio.state['fills']):]:
            self.repo.put_event(fill['id'],fill['timestamp'],'risk_fill',fill)
    def _record_protection(self,portfolio,candle,reason):
        if self.config.market=='spot':
            if portfolio.state['last_event_time']>candle.timestamp:raise GateError('event timestamp is ahead of bar start')
            orders=OrderManager(portfolio,self.broker)
            for order_id in orders.orders:orders.cancel(order_id)
            RiskManager(self.config,portfolio,orders).on_closed_candle(candle,{})
            portfolio.equity(candle.close)
        portfolio.state['model_fault']=dict(reason=reason,last_timestamp=candle.timestamp,last_close=candle.close)
        self.repo.put_event(f'protection:{candle.timestamp}',candle.timestamp,'protection_only',candle.as_dict())
        self._write_fills(portfolio)
        self.repo.put_state(portfolio.state)
    def _protection_only(self,candle):
        """Only valid contiguous confirmed bars, no new orders/model after a persistent fault."""
        f=self._portfolio.state['model_fault'];candle.validate_interval(self.config.step_ms)
        with self.repo.transaction():
            if encode(self.repo.state())!=encode(self._portfolio.state):raise ConflictError('concurrent protection writer')
            if candle.timestamp<=f['last_timestamp']:
                old=self.repo.event(f'protection:{candle.timestamp}')
                if old and old[2]==candle.as_dict():return None
                if self.repo.candle(candle.timestamp)==candle:return None
                raise ConflictError('changed protection-only candle')
            if candle.timestamp!=f['last_timestamp']+self.config.step_ms:raise GapError('protection gap')
            if self.config.market!='spot' or self._portfolio.position is None:raise GateError('model halted; explicit reconciliation required')
            p=Portfolio(self.config.initial_balance,self._portfolio.state)
            self._record_protection(p,candle,f['reason'])
        self._portfolio,self._mark=p,candle.close
        return None
    def test_event(self,event_id,timestamp,kind,**payload):
        """Explicit injected events only in isolated test DB; never exposed by runtime/API."""
        with self._lock:
            self._check()
            if not self._test_orders or self.config.market!='spot': raise GateError('new orders locked')
            if type(timestamp) is not int or not isinstance(event_id,str) or not event_id or event_id.startswith('risk:'): raise ValueError('invalid event')
            # Normalize JSON payload before event identity comparisons.
            from json import loads
            payload=loads(encode(payload))
            with self.repo.transaction():
                old=self.repo.event(event_id)
                if old is not None:
                    if old==(timestamp,kind,payload): return False
                    raise ConflictError('event id reused with different payload')
                if encode(self.repo.state())!=encode(self._portfolio.state): raise ConflictError('concurrent account writer')
                last=self.repo.last_timestamp()
                if last is not None and timestamp<last+self.config.step_ms: raise GateError('event predates close of latest candle')
                p=Portfolio(self.config.initial_balance,self._portfolio.state)
                if timestamp<p.state['last_event_time']: raise GateError('out-of-order execution event')
                om=OrderManager(p,self.broker)
                if kind=='submit': om.submit(timestamp=timestamp,**payload)
                elif kind=='fill':
                    if payload.get('at_next_open') and (last is None or timestamp!=last+self.config.step_ms):raise GateError('next-open test fill must be at the next bar boundary')
                    om.fill(timestamp=timestamp,fill_id=event_id,**payload)
                elif kind=='cancel': om.cancel(**payload)
                else: raise ValueError('unknown event type')
                p.state['last_event_time']=timestamp
                self.repo.put_event(event_id,timestamp,kind,payload);self.repo.put_state(p.state)
            self._portfolio=p;return True
    def plan_candidate(self,horizon,*,instrument,policy_mean_fraction=None,policy_lower_fraction=None,uncertainty_buffer=0.):
        """Read-only mathematical order proposal, not an authorization or fill.
        Explicit instrument limits and fees are required; no defaults inferred from Bybit.
        """
        from .entry_plan import plan_entry
        with self._lock:
            self._check()
            if not self._model.display:return dict(passes=False,reason='no_observations',entry_enabled=False)
            m=self._model.display[-1]['result'];signal=m['research_signal']
            if signal not in ('BUY','SELL'):return dict(passes=False,reason='no_research_signal',entry_enabled=False)
            pred=m['forecasts'].get(str(horizon),{}).get('kalman_ou')
            if pred is None:return dict(passes=False,reason='no_forecast',entry_enabled=False)
            if self.config.market!='spot':raise GateError('futures portfolio not integrated')
            p=Portfolio(self.config.initial_balance,self._portfolio.state)
            if p.position or any(o['status'] in ('NEW','PARTIAL') for o in p.state['orders'].values()):
                return dict(passes=False,reason='position_or_order_exists',entry_enabled=False)
            equity=float(p.equity(self._mark)['equity']);available=float(p.state['cash'])
            allowed={'risk_fraction','margin_fraction','quantity_step','min_quantity','min_notional','liquidity_quantity','cost_rate'}
            if set(instrument)!=allowed:raise ValueError('explicit instrument/risk inputs required')
            plan=plan_entry(direction=signal,market='spot',entry=self._mark,equity=equity,available_margin=available,leverage=1.,stop_pct=self.config.price_stop_pct,forecast_delta=pred,policy_mean_fraction=policy_mean_fraction,policy_lower_fraction=policy_lower_fraction,uncertainty_buffer=uncertainty_buffer,**instrument)
            return dict(plan,entry_enabled=False,signal_timestamp=m['timestamp']+self.config.step_ms)
    def snapshot(self):
        with self._lock:
            p=Portfolio(self.config.initial_balance,self._portfolio.state)
            return deepcopy(dict(market=self.config.market,symbol=self.config.symbol,interval_minutes=self.config.interval_minutes,
                last_timestamp=self.repo.last_timestamp(),warmup_complete=self._model.count>=self.config.warmup_count,
                count=self._model.count,last_protection_timestamp=(p.state.get('model_fault') or {}).get('last_timestamp'),entry_enabled=False,execution='disabled' if not self._test_orders else 'synthetic test events only',fault=self._fault,
                bars=list(self._model.display),portfolio=p.state,equity=p.equity(self._mark) if self._mark is not None and self.config.market=='spot' else None))
    def close(self):
        with self._lock: self.repo.close()
