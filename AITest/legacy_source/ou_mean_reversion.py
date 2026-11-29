"""Causal rolling AR(1)/OU estimates and signals. Times are in delta_t units."""
from collections import deque
from dataclasses import dataclass, asdict
import math
import numpy as np
from scipy.stats import t as student_t
from statsmodels.tsa.stattools import adfuller


@dataclass(frozen=True)
class OUFit:
    is_ready: bool = False
    is_valid: bool = False
    invalid_reason: str = 'insufficient_history'
    sample_count: int = 0
    phi_raw: float | None = None
    phi_confidence_interval: tuple | None = None
    adf_pvalue: float | None = None
    theta: float | None = None
    mu: float | None = None
    sigma: float | None = None  # OU diffusion
    sigma_epsilon: float | None = None
    stat_var: float | None = None
    stat_std: float | None = None
    half_life: float | None = None


def ar1_to_ou(phi, c, sigma_epsilon, delta_t):
    if not all(map(math.isfinite, (phi, c, sigma_epsilon, delta_t))) or not 0 < phi < 1 or sigma_epsilon <= 0 or delta_t <= 0:
        raise ValueError('Invalid AR(1)/OU parameters')
    theta = -math.log(phi) / delta_t
    mu = c / (1 - phi)
    var = sigma_epsilon**2 / ((1-phi)*(1+phi))
    return dict(theta=theta, mu=mu, stat_var=var, stat_std=math.sqrt(var),
                sigma=math.sqrt(2*theta*var), sigma_epsilon=sigma_epsilon,
                half_life=math.log(2)/theta)


class OUMeanReversion:
    def __init__(self, window=200, min_obs=50, entry_z=2.0, exit_z=0.5,
                 stop_z=3.5, delta_t=1., *, alpha=.05, min_half_life=0.,
                 max_half_life=math.inf, max_holding_period=60.):
        if not isinstance(window, int) or not isinstance(min_obs, int) or not 5 <= min_obs <= window:
            raise ValueError('Invalid OU window')
        if not all(map(math.isfinite, (entry_z, exit_z, stop_z, delta_t, alpha, min_half_life, max_holding_period))) or not (0 < exit_z < entry_z < stop_z and delta_t > 0 and 0 < alpha < 1 and 0 <= min_half_life <= max_half_life and max_holding_period > 0):
            raise ValueError('Invalid OU configuration')
        self.window, self.min_obs = window, min_obs
        self.entry_z, self.exit_z, self.stop_z, self.delta_t = entry_z, exit_z, stop_z, delta_t
        self.alpha, self.min_half_life, self.max_half_life = alpha, min_half_life, max_half_life
        self.max_holding_period = max_holding_period
        self.spread_buffer = deque(maxlen=window)
        self._next_fit = OUFit()
        self._status = self._result(None, OUFit(), None, 'FLAT', None)
        self.theta = self.mu = self.sigma = self.current_z = None
        self.ready = False
        self.current_signal = 'FLAT'

    def _fit(self):
        n = len(self.spread_buffer)
        if n < self.min_obs:
            return OUFit(sample_count=n)
        d = dict(is_ready=True, sample_count=n)
        x = np.asarray(self.spread_buffer, dtype=float)
        if not np.isfinite(x).all():
            return OUFit(**d, invalid_reason='nonfinite_data')
        a, b = x[:-1], x[1:]
        # Center and scale to avoid a badly conditioned regression intercept.
        center, scale = float(a.mean()), float(a.std())
        if scale <= np.finfo(float).eps * max(1., np.max(np.abs(a))) * 16:
            return OUFit(**d, invalid_reason='constant_or_degenerate')
        design = np.column_stack((np.ones(len(a)), (a-center)/scale))
        try:
            beta, _, rank, _ = np.linalg.lstsq(design, b, rcond=None)
        except np.linalg.LinAlgError:
            return OUFit(**d, invalid_reason='regression_failed')
        if rank != 2:
            return OUFit(**d, invalid_reason='rank_deficient')
        phi = float(beta[1]/scale)
        c = float(beta[0] - phi*center)
        d['phi_raw'] = phi
        if not math.isfinite(phi) or not 0 < phi < 1:
            return OUFit(**d, invalid_reason='phi_out_of_range')
        err = b - design @ beta
        df = len(a)-2
        se = float(np.sqrt(err @ err / df))
        if not math.isfinite(se) or se <= np.finfo(float).eps * max(1., np.max(np.abs(b))) * 16:
            return OUFit(**d, invalid_reason='zero_residual_variance')
        # Provisional classical OLS interval; not valid for unit-root inference.
        phi_se = se / (scale * math.sqrt(len(a)))
        critical = float(student_t.ppf(1-self.alpha/2, df))
        ci = (phi-critical*phi_se, phi+critical*phi_se)
        d['phi_confidence_interval'] = ci
        try:
            d.update(ar1_to_ou(phi, c, se, self.delta_t))
        except (ValueError, OverflowError):
            return OUFit(**d, invalid_reason='invalid_ou_parameters')
        if not all(math.isfinite(d[k]) for k in ('theta','mu','sigma','stat_var','stat_std','half_life')):
            return OUFit(**d, invalid_reason='nonfinite_parameters')
        if not 0 < ci[0] < ci[1] < 1:
            return OUFit(**d, invalid_reason='uncertain_phi')
        try:
            d['adf_pvalue'] = float(adfuller(x, regression='c', autolag='AIC')[1])
        except (ValueError, np.linalg.LinAlgError):
            return OUFit(**d, invalid_reason='adf_failed')
        if not math.isfinite(d['adf_pvalue']) or d['adf_pvalue'] >= self.alpha:
            return OUFit(**d, invalid_reason='adf_not_rejected')
        if not self.min_half_life <= d['half_life'] <= self.max_half_life:
            return OUFit(**d, invalid_reason='half_life_out_of_range')
        return OUFit(**d, is_valid=True, invalid_reason='')

    def update(self, spread):
        spread = float(spread)
        if not math.isfinite(spread):
            self.spread_buffer.clear()
            self._next_fit = OUFit(invalid_reason='nonfinite_data')
            fit = self._next_fit
            z, signal, target = None, 'FLAT', None
            spread = None
        else:
            # Decision uses only the model fitted through t-1.
            fit = self._next_fit
            z, signal, target = None, 'FLAT', None
            if fit.is_valid:
                z = (spread-fit.mu)/fit.stat_std
                if math.isfinite(z):
                    signal = self._evaluate_signal(z)
                    if signal in ('BUY','SELL'):
                        target = math.log(abs(z)/self.exit_z)/fit.theta
                        if target > self.max_holding_period:
                            signal = 'FLAT'
                else:
                    z, signal = None, 'FLAT'
            self.spread_buffer.append(spread)
            self._next_fit = self._fit()
        self._status = self._result(spread, fit, z, signal, target)
        self.theta, self.mu, self.sigma = fit.theta, fit.mu, fit.sigma
        self.ready, self.current_z, self.current_signal = self._status['ready'], z, signal
        return self.get_status()

    def _evaluate_signal(self, z):
        if abs(z) >= self.stop_z: return 'STOP'
        if z >= self.entry_z: return 'SELL'
        if z <= -self.entry_z: return 'BUY'
        return 'FLAT'

    def _result(self, spread, fit, z, signal, target):
        return dict(asdict(fit), spread=spread, z=z, signal=signal,
                    ready=bool(fit.is_valid and z is not None), target_time=target,
                    buffer_len=len(self.spread_buffer), next_fit=asdict(self._next_fit))

    def get_status(self):
        import copy
        return copy.deepcopy(self._status)
