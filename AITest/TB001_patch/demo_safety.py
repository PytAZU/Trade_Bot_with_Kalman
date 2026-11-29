"""Partial safety overlay for the existing DemoTrader, not a new execution engine.
New entries disabled pending TB-01/TB-08/TB-09/TB-17 acceptance.
Existing position safety uses legacy simulation accounting, not exchange liquidation.
"""
import math


def directed_z_action(direction, z, exit_z, stop_z):
    if direction not in ('BUY','SELL'):
        raise ValueError('Unknown direction')
    if z is None or not math.isfinite(z):
        return None
    progress=z if direction=='BUY' else -z
    if progress<=-stop_z: return 'stop'
    if progress>=-exit_z: return 'exit'
    return None


def manage_position(self, candle, ou_status, timestamp):
    pos=self.position
    direction=pos['direction']
    if direction not in ('BUY','SELL'):
        raise ValueError('Unknown position direction')
    buy=direction=='BUY'
    o,h,l,c=(float(candle[k]) for k in ('open','high','low','close'))
    if not all(map(math.isfinite,(o,h,l,c))) or not (0<l<=min(o,c)<=max(o,c)<=h):
        raise ValueError('Invalid OHLC; protection requires valid market data')
    entry=pos['entry_price']
    # Previously requested close is executable only on the next available candle.
    if pos.get('exit_requested') and timestamp>pos.get('exit_requested_at', timestamp):
        self._close_position(o,timestamp,reason=pos['exit_requested'])
        return
    # Retain legacy liquidation approximation strictly for existing demo positions.
    # Not a verified exchange formula (TB-17 remains open).
    margin=pos.get('margin_used',0.)
    if margin>0 and self.leverage>1:
        liq=entry-margin/pos['amount'] if buy else entry+margin/pos['amount']
        if (buy and l<=liq) or (not buy and h>=liq):
            self._liquidate(timestamp,liq,margin)
            return
    # Only stops that existed before this candle may use its high/low.
    stop_levels=[]
    if self.price_stop_pct>0:
        stop_levels.append((entry*(1-self.price_stop_pct if buy else 1+self.price_stop_pct),'price_stop'))
    best=pos.get('best_price',entry)
    if self.price_trailing_pct>0 and ((buy and best>entry) or (not buy and best<entry)):
        stop_levels.append((best*(1-self.price_trailing_pct if buy else 1+self.price_trailing_pct),'price_trailing'))
    if stop_levels:
        level,reason=(max if buy else min)(stop_levels,key=lambda t:t[0])
        if (buy and l<=level) or (not buy and h>=level):
            # A gap through the stop is not executed at the stale stop level.
            self._close_position(min(o,level) if buy else max(o,level),timestamp,reason=reason)
            return
    # New trailing level becomes active on the next candle only.
    pos['best_price']=max(best,h) if buy else min(best,l)
    z=None
    if ou_status.get('ready') and ou_status.get('is_valid'):
        # Existing legacy positions with no entry snapshot cannot use OU exits.
        mu,sd=pos.get('ou_mu_entry'),pos.get('ou_std_entry')
        spread=ou_status.get('spread')
        if all(isinstance(v,(int,float)) and math.isfinite(v) for v in (mu,sd,spread)) and sd>0:
            z=(spread-mu)/sd
    reason=directed_z_action(direction,z,self.exit_z,self.stop_z)
    if z is not None and reason is None:
        progress=z if buy else -z
        prev=pos.get('best_z_progress',progress)
        best_progress=max(prev,progress)
        pos['best_z_progress']=best_progress
        if best_progress>=-self.trailing_activation_z and progress<best_progress-self.trailing_reversal_z:
            reason='trailing_stop'
    if reason is None and self.max_position_minutes>0 and (timestamp-pos['entry_time'])/60000>=self.max_position_minutes:
        reason='time_stop'
    if reason:
        pos['exit_requested']=reason
        pos['exit_requested_at']=timestamp
    self.save_state()


def update(self, candle, ou_status, timestamp):
    with self._lock:
        if not isinstance(candle,dict):
            p=float(candle)
            candle=dict(open=p,high=p,low=p,close=p,volume=0)
        # No exchange orders exist in this legacy simulator. Cancel local pending
        # entries rather than invent fills while the execution module is unaccepted.
        if self.pending_order is not None:
            self._cancel_pending(reason='TB001_research_lock')
        if self.position is not None:
            self._manage_position(candle,ou_status,timestamp)
        # Intentionally no new entries until the remaining acceptance gates pass.
