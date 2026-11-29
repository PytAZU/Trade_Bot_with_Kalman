"""Research-only utilities. No exchange calls, no live order execution."""
from dataclasses import dataclass
import math
import numpy as np
from scipy.optimize import minimize
from kalman_filter import KalmanFilter


def expected_price_change(trend, spread, mu, phi, h, dt=1.):
    if not isinstance(h, int) or h < 1 or not 0 < phi < 1 or dt <= 0 or not all(map(math.isfinite, (trend, spread, mu, phi, dt))):
        raise ValueError('Invalid forecast parameters')
    return h*dt*trend + (mu-spread)*(-math.expm1(h*math.log(phi)))


def innovation_nll(prices, q_level, q_trend, r, dt=1.):
    k = KalmanFilter(dt, q_level, q_trend, r)
    nll = 0.
    for price in prices:
        k.update(price)
        if k.innovation is not None:
            s = k.innovation_variance
            nll += .5*(math.log(s)+k.innovation**2/s)
    return nll


def calibrate_kalman(train_prices, initial=(.05,.005,500.), dt=1., maxiter=100):
    """Conditional likelihood after first observation; caller must supply TRAIN only."""
    x = np.asarray(train_prices, dtype=float)
    if x.ndim != 1 or len(x)<30 or not np.isfinite(x).all():
        raise ValueError('Invalid training observations')
    initial = np.asarray(initial, dtype=float)
    if initial.shape != (3,) or not np.isfinite(initial).all() or np.any(initial <= 0):
        raise ValueError('Invalid initial Q/R')
    def objective(log_params):
        return innovation_nll(x, *np.exp(log_params), dt=dt)
    log_initial = np.log(initial)
    res = minimize(objective, log_initial, method='L-BFGS-B', bounds=[(-25,25)]*3, options={'maxiter':maxiter})
    ql, qt, r = map(float, np.exp(res.x))
    return dict(q_level=ql, q_trend=qt, r=r, nll=float(res.fun), initial_nll=objective(log_initial),
                success=bool(res.success), message=str(res.message), sample_count=len(x))


def expected_net(direction, qty, forecast_delta, costs):
    if direction not in ('BUY','SELL') or qty <= 0 or costs < 0 or not all(map(math.isfinite, (qty, forecast_delta, costs))):
        raise ValueError('Invalid expected PnL inputs')
    return (1 if direction=='BUY' else -1)*qty*forecast_delta-costs


def risk_quantity(equity, risk_fraction, entry, stop, cost_per_unit, available_margin,
                  leverage, quantity_step, min_quantity, min_notional, liquidity_quantity,
                  *, margin_fee_rate=0.):
    """Planned risk only; not a loss guarantee. All prices in quote currency."""
    from decimal import Decimal, ROUND_FLOOR
    vals = (equity,risk_fraction,entry,stop,cost_per_unit,available_margin,leverage,
            quantity_step,min_quantity,min_notional,liquidity_quantity,margin_fee_rate)
    if not all(map(math.isfinite, vals)) or min(vals)<0 or not (0<risk_fraction<=1 and entry>0 and stop>0 and entry!=stop and leverage>=1 and quantity_step>0):
        raise ValueError('Invalid risk inputs')
    q = min(equity*risk_fraction/(abs(entry-stop)+cost_per_unit),
            available_margin/(entry*(1/leverage+margin_fee_rate)), liquidity_quantity)
    step=Decimal(str(quantity_step))
    result=float((Decimal(str(q))/step).to_integral_value(rounding=ROUND_FLOOR)*step)
    # Float conversion may round slightly above the calculated bound.
    if result>q:
        result=float(max(Decimal(0),Decimal(str(result))-step))
    return result if result>=min_quantity and result*entry>=min_notional else 0.


@dataclass
class EquityTracker:
    peak: float
    maximum_drawdown: float=0.
    def update(self, balance, unrealized):
        if not all(map(math.isfinite,(balance,unrealized,self.peak))) or self.peak<=0:
            raise ValueError('Invalid equity values')
        equity=balance+unrealized
        self.peak=max(self.peak,equity)
        dd=1-equity/self.peak
        self.maximum_drawdown=max(self.maximum_drawdown,dd)
        return dict(equity=equity,drawdown=dd,maximum_drawdown=self.maximum_drawdown)


def walk_forward_splits(n, train, test, horizon, final_holdout):
    """Indices of labelled examples; training labels must end before test starts.
    Final holdout reserved, never yielded. Expanding window, no overlap of test blocks.
    """
    if not all(isinstance(v,int) for v in (n,train,test,horizon,final_holdout)) or min(train,test,horizon,final_holdout)<1 or train<=horizon or n<=train+test+final_holdout+horizon:
        raise ValueError('Invalid walk-forward settings')
    final_start=n-final_holdout
    for start in range(train,final_start-test-horizon+1,test):
        yield range(0,start-horizon),range(start,start+test)
