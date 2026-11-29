"""Pure pre-trade risk and expectancy plan. Does not authorize any execution."""
import math
from research import risk_quantity,expected_net


def plan_entry(*,direction,market,entry,equity,available_margin,leverage,risk_fraction,stop_pct,
               margin_fraction,quantity_step,min_quantity,min_notional,liquidity_quantity,
               forecast_delta,cost_rate,policy_mean_fraction,policy_lower_fraction,uncertainty_buffer=0.):
    if direction not in ('BUY','SELL') or market not in ('spot','futures'):raise ValueError('invalid side/market')
    if market=='spot' and leverage!=1:raise ValueError('spot leverage unsupported')
    if not all(math.isfinite(x) for x in (entry,equity,available_margin,leverage,risk_fraction,stop_pct,margin_fraction,quantity_step,min_quantity,min_notional,liquidity_quantity,forecast_delta,cost_rate,uncertainty_buffer)) or not 0<stop_pct<1 or not 0<margin_fraction<=1 or not 0<=cost_rate<1 or uncertainty_buffer<0:raise ValueError('invalid plan inputs')
    if market=='spot' and direction=='SELL':return dict(quantity=0.,passes=False,reason='spot_short_forbidden')
    d=1 if direction=='BUY' else -1
    stop=entry*(1-d*stop_pct)
    # Full turnover cost counted in risk and reserved conservatively in available margin.
    q=risk_quantity(equity,risk_fraction,entry,stop,entry*cost_rate,min(available_margin,equity*margin_fraction),leverage,quantity_step,min_quantity,min_notional,liquidity_quantity,margin_fee_rate=cost_rate)
    base=dict(quantity=q,stop=stop,planned_loss=q*entry*(stop_pct+cost_rate),nominal=q*entry,margin=q*entry/leverage)
    if q<=0:return dict(**base,passes=False,reason='size_below_limits')
    net=expected_net(direction,q,forecast_delta,q*entry*cost_rate)
    base['fixed_horizon_net']=net
    if policy_mean_fraction is None or policy_lower_fraction is None:return dict(**base,passes=False,reason='policy_evidence_missing')
    if not all(math.isfinite(x) for x in (policy_mean_fraction,policy_lower_fraction)) or policy_lower_fraction>policy_mean_fraction:raise ValueError('invalid policy evidence')
    base['policy_net_estimate']=q*entry*policy_mean_fraction
    base['policy_lower_net']=q*entry*policy_lower_fraction
    passes=net>q*entry*uncertainty_buffer and policy_lower_fraction>uncertainty_buffer
    return dict(**base,passes=passes,reason='research_filter_passed_not_authorized' if passes else 'nonpositive_net_or_uncertainty')
