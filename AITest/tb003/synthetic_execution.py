"""Explicit synthetic integration harness, not a real market or final backtest.
Only called with an isolated Spot test engine (no network). No REST/WS/API.
The evidence parameters are test inputs; they are NOT a strategy approval.
"""
from .models import GateError
from .entry_plan import plan_entry
from .execution import D


def attempt_next_open(engine,candle,horizon,*,instrument,policy_mean_fraction,policy_lower_fraction,uncertainty_buffer=0.):
    """Submit and fill at the first observable open *after* signal close.
    Caller must call process(candle) afterwards to apply same-bar protection.
    Same timestamp means ordered submit -> fill, not a trade before the signal.
    Only taker entries: no unobserved queue or maker-fill assumptions.
    """
    if not engine._test_orders or engine.config.market!='spot':raise GateError('isolated Spot test engine required')
    if engine.last_timestamp is None or candle.timestamp!=engine.last_timestamp+engine.config.step_ms:raise GateError('next contiguous bar required')
    pre=engine.plan_candidate(horizon,instrument=instrument,policy_mean_fraction=policy_mean_fraction,policy_lower_fraction=policy_lower_fraction,uncertainty_buffer=uncertainty_buffer)
    if not pre['passes']:return pre
    s=engine.snapshot();m=s['bars'][-1]['result'];ou=m['ou'];mark=s['bars'][-1]['candle']['close']
    target=mark+m['forecasts'][str(horizon)]['kalman_ou'];entry=float(engine.broker.quote(candle.open,'BUY','taker'))
    post=plan_entry(direction='BUY',market='spot',entry=entry,equity=float(s['equity']['equity']),available_margin=float(s['equity']['cash']),leverage=1.,stop_pct=engine.config.price_stop_pct,forecast_delta=target-entry,policy_mean_fraction=policy_mean_fraction,policy_lower_fraction=policy_lower_fraction,uncertainty_buffer=uncertainty_buffer,**instrument)
    # Conservatively reserve full cost rate, even though actual PnL accounts
    # for entry slippage in fill price. The reservation is not booked as a fee.
    if not post['passes']:return dict(post,entry_enabled=False,reason='next_open_revalidation_failed')
    t=candle.timestamp;oid=f'synthetic:{t}';q=post['quantity'];snapshot=dict(signal_timestamp=t,entry_z=ou['z'],phi=ou['phi_raw'],theta=ou['theta'],half_life=ou['half_life'],mu=ou['mu'],stat_std=ou['stat_std'],trend=m['trend'],fair_price=m['fair_price'],forecast_delta=target-entry,planned_loss=post['planned_loss'],expected_policy_net=post['policy_net_estimate'],version='TB004',provenance='synthetic supplied evidence; NOT accepted')
    engine.test_event(oid+':submit',t,'submit',order_id=oid,side='BUY',quantity=str(q),expires=t+engine.config.step_ms,normalization=dict(ou_mu_entry=ou['mu'],ou_std_entry=ou['stat_std']),signal_snapshot=snapshot)
    engine.test_event(oid+':fill',t,'fill',order_id=oid,quantity=str(q),reference=str(candle.open),liquidity='taker',at_next_open=True)
    return dict(post,entry_enabled=False,synthetic_fill=True,order_id=oid)
