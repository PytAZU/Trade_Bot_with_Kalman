"""Typed normalized input. Timestamps are candle START in UTC milliseconds."""
from dataclasses import dataclass, asdict
import math

class DataError(ValueError): pass
class GapError(DataError): pass
class ConflictError(DataError): pass
class GateError(RuntimeError): pass

@dataclass(frozen=True)
class Candle:
    timestamp: int
    open: float
    high: float
    low: float
    close: float
    volume: float
    def __post_init__(self):
        if type(self.timestamp) is not int or self.timestamp < 0:
            raise DataError('invalid candle start')
        for name in ('open','high','low','close','volume'):
            if isinstance(getattr(self,name),bool): raise DataError('boolean OHLCV')
            object.__setattr__(self,name,float(getattr(self,name)))
        if not all(math.isfinite(v) for v in (self.open,self.high,self.low,self.close,self.volume)) or not (0 < self.low <= min(self.open,self.close) <= max(self.open,self.close) <= self.high and self.volume >= 0):
            raise DataError('invalid OHLCV')
    def validate_interval(self, step_ms):
        if self.timestamp % step_ms: raise DataError('unaligned candle start')
        return self
    def as_dict(self): return asdict(self)
    @classmethod
    def from_dict(cls, d):
        raw=d['timestamp']
        if isinstance(raw,bool) or (isinstance(raw,float) and not raw.is_integer()): raise DataError('invalid timestamp')
        return cls(int(raw),*(float(d[k]) for k in ('open','high','low','close','volume')))
    @classmethod
    def from_rest(cls,row):
        return cls.from_dict(dict(zip(('timestamp','open','high','low','close','volume'),row)))
    @classmethod
    def from_ws(cls,row):
        return cls.from_dict(dict(timestamp=row['start'],**{k:row[k] for k in ('open','high','low','close','volume')}))

@dataclass(frozen=True)
class EngineConfig:
    market: str='spot'
    symbol: str='BTCUSDT'
    interval_minutes: int=1
    q_level: float=.05
    q_trend: float=.005
    r: float=500.
    delta_t: float=1.
    ou_window: int=200
    ou_min_obs: int=50
    entry_z: float=2.4
    exit_z: float=.5
    stop_z: float=4.5
    kalman_warmup: int=100
    max_holding_period: float=60.
    display_count: int=100
    initial_balance: str='10000'
    price_stop_pct: float=.005
    price_trailing_pct: float=.004
    trailing_activation_z: float=1.2
    trailing_reversal_z: float=.6
    max_position_minutes: float=60.
    taker_fee: str='0.0006'
    maker_fee: str='0.0002'
    slippage: str='0.0001'
    spread: str='0'  # no observed spread; explicit research assumption
    def __post_init__(self):
        if self.market not in ('spot','futures') or not self.symbol or not self.symbol.isalnum(): raise ValueError('invalid market/symbol')
        if type(self.interval_minutes) is not int or self.interval_minutes not in (1,3,5,15,30,60,120,240,360,720): raise ValueError('unsupported Bybit interval')
        if type(self.kalman_warmup) is not int or self.kalman_warmup<1 or type(self.display_count) is not int or self.display_count<1: raise ValueError('invalid warmup/display size')
        if not all(math.isfinite(v) for v in (self.price_stop_pct,self.price_trailing_pct,self.trailing_activation_z,self.trailing_reversal_z,self.max_position_minutes)) or not 0<=self.price_stop_pct<1 or not 0<=self.price_trailing_pct<1 or self.max_position_minutes<0 or self.trailing_activation_z<0 or self.trailing_reversal_z<0: raise ValueError('invalid protection config')
    @property
    def step_ms(self): return self.interval_minutes*60000
    @property
    def warmup_count(self): return self.kalman_warmup+self.ou_window+1
