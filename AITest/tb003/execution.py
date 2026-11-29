"""Explicit simulated fills only. No live broker, no automatic strategy entries."""
from decimal import Decimal
from copy import deepcopy
from typing import Protocol
from .models import GateError, ConflictError

def D(v):
    x=Decimal(str(v))
    if not x.is_finite(): raise ValueError('non-finite decimal')
    return x

def positive(v):
    x=D(v)
    if x<=0: raise ValueError('expected positive amount')
    return x

class Broker(Protocol):
    def quote(self,reference,side,liquidity): ...
    def fee(self,quantity,price,liquidity): ...

class PaperBroker:
    """Illustrative cost inputs, not Bybit fee/market data or fill guarantees."""
    def __init__(self,cfg):
        self.maker,self.taker,self.slippage,self.spread=map(D,(cfg.maker_fee,cfg.taker_fee,cfg.slippage,cfg.spread))
        if min(self.maker,self.taker,self.slippage,self.spread)<0 or self.maker>=1 or self.taker>=1 or self.slippage+self.spread/2>=1: raise ValueError('invalid cost assumptions')
    def quote(self,reference,side,liquidity):
        if side not in ('BUY','SELL') or liquidity not in ('maker','taker'): raise ValueError('invalid fill type')
        p=positive(reference)
        if liquidity=='maker': return p
        return p*(1+(1 if side=='BUY' else -1)*(self.spread/2+self.slippage))
    def fee(self,quantity,price,liquidity):
        if liquidity not in ('maker','taker'): raise ValueError('invalid liquidity type')
        return positive(quantity)*positive(price)*(self.maker if liquidity=='maker' else self.taker)

class FuturesBroker:
    """Infrastructure boundary: deliberately not a liquidation or margin model."""
    def quote(self,*a,**k): raise GateError('Futures execution blocked pending TB-17/TB-002/economic approval')
    fee=quote
    def margin(self,*a,**k): return self.quote()
    funding=liquidation=margin

class Portfolio:
    """Spot research ledger. Cash excludes inventory; equity = cash + mark * units."""
    def __init__(self,initial,state=None):
        initial=positive(initial)
        self.state=deepcopy(state) if state is not None else dict(initial=str(initial),cash=str(initial),quantity='0',cost='0',fees='0',realized='0',orders={},fills=[],position=None,peak=str(initial),max_drawdown='0',last_event_time=-1)
        for key in ('initial','cash','quantity','cost','fees','realized','peak','max_drawdown'): D(self.state[key])
        if D(self.state['initial'])!=initial or min(D(self.state[k]) for k in ('cash','quantity','cost','fees'))<0: raise ValueError('invalid account state')
    @property
    def position(self): return self.state['position']
    def equity(self,mark):
        s=self.state; equity=D(s['cash'])+D(s['quantity'])*positive(mark)
        peak=max(equity,D(s['peak'])); dd=1-equity/peak
        s['peak']=str(peak); s['max_drawdown']=str(max(dd,D(s['max_drawdown'])))
        return dict(cash=s['cash'],quantity=s['quantity'],equity=str(equity),unrealized=str(D(s['quantity'])*D(mark)-D(s['cost'])),realized=s['realized'],fees=s['fees'],drawdown=str(dd),max_drawdown=s['max_drawdown'])
    def fill(self,order,qty,price,fee,timestamp,liquidity,fill_id,reason=None):
        s=self.state; q,p,f=positive(qty),positive(price),D(fee)
        if f<0: raise ValueError('negative fee')
        cash,held,cost=D(s['cash']),D(s['quantity']),D(s['cost'])
        if order['side']=='BUY':
            if cash<q*p+f: raise GateError('insufficient cash')
            new_held=held+q; new_cost=cost+q*p+f
            if held>0: # no pyramiding beyond partial fills of same entry
                if s['position'].get('entry_order_id')!=order['id']: raise GateError('additional entry not allowed')
            pos=s['position'] or dict(direction='BUY',entry_time=timestamp,entry_order_id=order['id'],best_price=float(p),**order.get('normalization',{}))
            pos['entry_price']=float((D(str(pos['entry_price']))*held+q*p)/new_held) if held else float(p)
            pos['amount']=float(new_held);pos['margin_used']=0.
            if order.get('signal_snapshot') is not None:pos['signal_snapshot']=deepcopy(order['signal_snapshot'])
            s.update(cash=str(cash-q*p-f),quantity=str(new_held),cost=str(new_cost),position=pos)
        else:
            if q>held: raise GateError('insufficient inventory')
            allocation=cost if q==held else cost*q/held
            realized=q*p-f-allocation
            s.update(cash=str(cash+q*p-f),quantity=str(held-q),cost=str(cost-allocation),realized=str(D(s['realized'])+realized))
            if q==held: s['position']=None
            else: s['position']['amount']=float(held-q)
        s['fees']=str(D(s['fees'])+f)
        s['fills'].append(dict(id=fill_id,order_id=order['id'],side=order['side'],qty=str(q),price=str(p),fee=str(f),timestamp=timestamp,liquidity=liquidity,reason=reason))

class OrderManager:
    def __init__(self,portfolio,broker): self.portfolio,self.broker=portfolio,broker
    @property
    def orders(self): return self.portfolio.state['orders']
    def submit(self,order_id,side,quantity,timestamp,expires,limit=None,normalization=None,signal_snapshot=None):
        if not isinstance(order_id,str) or not order_id or order_id.startswith('risk:') or order_id in self.orders: raise ConflictError('duplicate/invalid order id')
        if side not in ('BUY','SELL') or type(timestamp) is not int or type(expires) is not int or expires<=timestamp: raise ValueError('invalid order')
        q=positive(quantity); limit=str(positive(limit)) if limit is not None else None
        if normalization is not None:
            if set(normalization)!={'ou_mu_entry','ou_std_entry'} or D(normalization['ou_std_entry'])<=0: raise ValueError('invalid entry normalization')
            normalization={k:float(D(v)) for k,v in normalization.items()}
        if any(o['status'] in ('NEW','PARTIAL') for o in self.orders.values()): raise GateError('one active test order per session')
        if side=='BUY' and self.portfolio.position: raise GateError('additional entry not allowed')
        if side=='SELL' and q>D(self.portfolio.state['quantity']): raise GateError('insufficient inventory')
        self.orders[order_id]=dict(id=order_id,side=side,qty=str(q),filled='0',created=timestamp,expires=expires,limit=limit,status='NEW',normalization=normalization or {},signal_snapshot=deepcopy(signal_snapshot))
    def expire(self,timestamp):
        for o in self.orders.values():
            if o['status'] in ('NEW','PARTIAL') and timestamp>=o['expires']: o['status']='EXPIRED'
    def cancel(self,order_id):
        o=self.orders[order_id]
        if o['status'] in ('NEW','PARTIAL'): o['status']='CANCELLED'
    def fill(self,order_id,fill_id,quantity,reference,timestamp,liquidity,*,at_next_open=False):
        o=self.orders[order_id]; q=positive(quantity)
        same_open=at_next_open is True and o['limit'] is None and liquidity=='taker' and o['status']=='NEW' and timestamp==o['created']
        if o['status'] not in ('NEW','PARTIAL') or not (o['created']<timestamp<o['expires'] or (same_open and timestamp<o['expires'])): raise GateError('order not fillable at timestamp')
        remaining=D(o['qty'])-D(o['filled'])
        if q>remaining: raise GateError('overfill')
        if liquidity=='maker' and o['limit'] is None: raise GateError('market order cannot claim maker')
        p=self.broker.quote(reference,o['side'],liquidity)
        if o['limit'] is not None and ((o['side']=='BUY' and p>D(o['limit'])) or (o['side']=='SELL' and p<D(o['limit']))): raise GateError('fill violates limit')
        self.portfolio.fill(o,q,p,self.broker.fee(q,p,liquidity),timestamp,liquidity,fill_id)
        o['filled']=str(D(o['filled'])+q); o['status']='FILLED' if q==remaining else 'PARTIAL'
    def close_for_risk(self,reference,timestamp,reason):
        for o in self.orders.values(): self.cancel(o['id'])
        q=D(self.portfolio.state['quantity'])
        if q<=0: return
        p=self.broker.quote(reference,'SELL','taker')
        oid=f'risk:{timestamp}'; o=dict(id=oid,side='SELL',qty=str(q),filled=str(q),status='FILLED',created=timestamp,expires=timestamp,limit=None,normalization={})
        if oid in self.orders: raise ConflictError('duplicate risk order')
        self.orders[oid]=o
        self.portfolio.fill(o,q,p,self.broker.fee(q,p,'taker'),timestamp,'taker',oid,reason)
