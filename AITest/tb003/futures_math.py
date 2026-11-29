"""Isolated USDT linear contract calculation primitives, NOT an execution broker.
Source: Bybit UTA liquidation rules (2026-10-15), maintenance margin,
initial margin, funding and closed P&L articles. Caller supplies historical
risk tier, fees and Mark Price; no unverified exchange defaults.
"""
from dataclasses import dataclass
from decimal import Decimal
from .execution import D, positive


@dataclass(frozen=True)
class IsolatedPosition:
    side: str
    quantity: Decimal
    entry: Decimal
    leverage: Decimal
    taker_fee: Decimal
    extra_margin: Decimal=Decimal(0)
    def __post_init__(self):
        if self.side not in ('BUY','SELL'):raise ValueError('invalid side')
        for k in ('quantity','entry','leverage','taker_fee','extra_margin'):
            object.__setattr__(self,k,D(getattr(self,k)))
        if min(self.quantity,self.entry)<=0 or self.leverage<1 or not 0<=self.taker_fee<1 or self.extra_margin<0:raise ValueError('invalid position')
    @property
    def sign(self):return 1 if self.side=='BUY' else -1
    @property
    def close_fee_reserve(self):return self.quantity*self.entry*(1-D(self.sign)/self.leverage)*self.taker_fee
    @property
    def initial_margin(self):return self.quantity*self.entry/self.leverage+self.close_fee_reserve
    def unrealized(self,mark):return D(self.sign)*self.quantity*(positive(mark)-self.entry)
    def funding_paid(self,mark,rate):return D(self.sign)*self.quantity*positive(mark)*D(rate)
    def closed_pnl(self,exit_price,entry_fee,exit_fee,funding_paid=0):
        a,b=D(entry_fee),D(exit_fee)
        if min(a,b)<0:raise ValueError('negative fee')
        return self.unrealized(exit_price)-a-b-D(funding_paid)
    def maintenance_margin(self,mark,mmr,deduction):
        m,d=_tier(mmr,deduction);base=self.quantity*positive(mark)*m-d
        if base<0:raise ValueError('inconsistent maintenance tier')
        return base+self.close_fee_reserve
    def liquidation_price(self,mmr,deduction):
        """Valid for the supplied tier only; recalculate if mark crosses tier.
        Return None for a nonpositive LONG trigger (not a live exchange quote).
        """
        m,d=_tier(mmr,deduction);q=self.quantity;p=self.entry;s=D(self.sign)
        if m>=1/self.leverage:raise ValueError('maintenance rate >= initial margin rate')
        numerator=q*p-s*(q*p/self.leverage+self.extra_margin/(1-s*self.taker_fee)+d)
        lp=numerator/(q*(1-s*m))
        return lp if lp>0 else None
    def liquidation_trigger(self,mark,mmr,deduction):
        mark=positive(mark);lp=self.liquidation_price(mmr,deduction)
        return lp is not None and (mark<=lp if self.sign==1 else mark>=lp)


def _tier(mmr,deduction):
    m,d=D(mmr),D(deduction)
    if not 0<=m<1 or d<0:raise ValueError('invalid maintenance tier')
    return m,d
