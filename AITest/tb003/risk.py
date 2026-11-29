"""Invoke the supplied TB-001 protective code, independently of OU readiness."""
from demo_safety import manage_position
from .models import GateError

class RiskManager:
    def __init__(self,cfg,portfolio,orders):
        self.portfolio,self.orders=portfolio,orders
        self.leverage=1.
        for k in ('exit_z','stop_z','price_stop_pct','price_trailing_pct','trailing_activation_z','trailing_reversal_z','max_position_minutes'):
            setattr(self,k,getattr(cfg,k))
    @property
    def position(self): return self.portfolio.position
    def _close_position(self,price,timestamp,reason): self.orders.close_for_risk(price,timestamp,reason)
    def _liquidate(self,*args): raise GateError('Futures liquidation model not approved')
    def save_state(self): pass # committed atomically by TradingEngine, not separately
    def on_closed_candle(self,candle,status):
        self.orders.expire(candle.timestamp)
        if self.position is not None:
            # Position from a synthetic fill must exist before the bar starts;
            # otherwise intrabar ordering is not known and cannot be simulated.
            if self.position['entry_time']>candle.timestamp: raise GateError('intrabar protection requires finer data')
            manage_position(self,candle.as_dict(),status,candle.timestamp)
