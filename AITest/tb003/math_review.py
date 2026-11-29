"""TB-004 mathematical diagnostics. No trading authorization is inferred from OU."""
import math
from collections import deque
import numpy as np
from scipy.stats import chi2
from statsmodels.stats.diagnostic import acorr_ljungbox
from research import expected_price_change


def forecasts(price, trend, spread, ou, horizon, dt, mean):
    """Four distinct hypotheses, all in quote currency per unit of asset."""
    if horizon < 1 or not all(math.isfinite(x) for x in (price,trend,spread,dt,mean)) or dt<=0:
        raise ValueError('invalid forecast inputs')
    return dict(zero=0., kalman=horizon*dt*trend-spread,
                kalman_ou=expected_price_change(trend,spread,ou['mu'],ou['phi_raw'],horizon,dt) if ou.get('ready') and ou.get('is_valid') else None,
                sma=mean-price)


def innovation_diagnostics(values):
    """Normalized innovations; nominal iid Gaussian tests are diagnostics only."""
    v=np.asarray(values,dtype=float)
    if v.ndim!=1 or not np.isfinite(v).all(): raise ValueError('invalid innovations')
    n=len(v)
    if n<30:return dict(n=n,mean=None,nis=None,nis_interval=None,ljung_box_p=None)
    lag=min(10,n//5)
    nis=float(np.mean(v*v))
    p=float(acorr_ljungbox(v,lags=[lag],return_df=True)['lb_pvalue'].iloc[0]) if np.std(v)>0 else None
    return dict(n=n,mean=float(v.mean()),nis=nis,nis_interval=[float(chi2.ppf(.025,n)/n),float(chi2.ppf(.975,n)/n)],ljung_box_p=p if p is not None and math.isfinite(p) else None)


class WarmupMonitor:
    """Relative covariance convergence, independent of spread history length."""
    def __init__(self,tol=1e-5,steps=20):
        self.tol=tol;self.steps=steps;self.previous=None;self.streak=0
    def update(self,p):
        p=np.array(p,copy=True)
        change=None if self.previous is None else float(np.linalg.norm(p-self.previous)/max(np.linalg.norm(self.previous),np.finfo(float).tiny))
        self.streak=self.streak+1 if change is not None and change<=self.tol else 0
        self.previous=p
        return dict(relative_change=change,stable_steps=self.streak,converged=self.streak>=self.steps)


def spread_diagnostics(ou, exit_z, max_holding_period, dt):
    """Conservative horizon screen using upper nominal phi bound.
    Classical CI on filtered residuals is NOT a calibrated coverage guarantee.
    """
    ci=ou.get('phi_confidence_interval'); z=ou.get('z'); phi=ou.get('phi_raw')
    effective=None if phi is None or not 0<phi<1 else ou['sample_count']*(1-phi)/(1+phi)
    upper_time=None
    if ci and 0<ci[1]<1 and z is not None and abs(z)>exit_z:
        upper_time=-dt*math.log(abs(z)/exit_z)/math.log(ci[1])
    return dict(effective_mean_sample_approx=effective,upper_nominal_target_time=upper_time,
                horizon_screen=bool(upper_time is not None and upper_time<=max_holding_period),
                interval_kind='nominal OLS; filtered-spread coverage not established',adf_kind='diagnostic only')
