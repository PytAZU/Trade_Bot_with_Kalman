import csv
from dataclasses import replace
from decimal import Decimal
import numpy as np
import pytest
from tb003.math_review import forecasts, innovation_diagnostics, WarmupMonitor, spread_diagnostics
from tb003.entry_plan import plan_entry
from tb003.futures_math import IsolatedPosition
from tb003.validation import block_interval, validate, policy_label
from tb003.models import EngineConfig, Candle, GateError
from tb003.engine import TradingEngine
from tb003.storage import encode
from test_tb003 import CFG, series, candle


def test_forecast_hypotheses_are_distinct():
    p=forecasts(1000,0,100,dict(ready=True,is_valid=True,mu=0,phi_raw=.9),10,1,900)
    assert p['kalman']==-100 and p['kalman_ou']==pytest.approx(-65.13215599) and p['zero']==0 and p['sma']==-100


def test_warmup_covariance_convergence():
    m=WarmupMonitor(tol=1e-5,steps=3)
    assert not m.update(np.eye(2))['converged']
    for _ in range(2):assert not m.update(np.eye(2))['converged']
    assert m.update(np.eye(2))['converged']
    assert not m.update(2*np.eye(2))['converged']


def test_upper_phi_time_is_more_conservative():
    o=dict(phi_confidence_interval=(.7,.98),phi_raw=.9,z=-2.4,sample_count=500)
    d=spread_diagnostics(o,.5,60,1)
    assert d['upper_nominal_target_time']>60 and not d['horizon_screen']


def test_innovation_diagnostics():
    rng=np.random.default_rng(41)
    x=rng.normal(size=1000);r=innovation_diagnostics(x)
    assert .8<r['nis']<1.2 and 0<=r['ljung_box_p']<=1
    assert innovation_diagnostics([1,2])['nis'] is None


def test_block_interval_deterministic_and_small_sample():
    assert block_interval([1]*20,4) is None
    assert block_interval([.002]*100,10)==pytest.approx([.002,.002])
    x=np.random.default_rng(4).normal(size=100)
    assert block_interval(x,10)==block_interval(x,10)


def plan(**kw):
    p=dict(direction='BUY',market='futures',entry=100000.,equity=100.,available_margin=100.,leverage=5.,risk_fraction=.005,stop_pct=.005,margin_fraction=1.,quantity_step=.0001,min_quantity=.0001,min_notional=5.,liquidity_quantity=1.,forecast_delta=300.,cost_rate=.0009,policy_mean_fraction=.002,policy_lower_fraction=.001)
    p.update(kw);return plan_entry(**p)


def test_small_capital_and_risk_bound():
    p=plan();assert p['quantity']==pytest.approx(.0008) and p['planned_loss']<=.5
    assert not plan(min_quantity=.001)['passes']
    assert not plan(margin_fraction=.1)['quantity']> .0005
    assert plan(leverage=20)['quantity']==p['quantity']


def test_entry_requires_positive_net_and_policy_evidence():
    assert plan()['passes']
    assert not plan(forecast_delta=80)['passes']
    assert not plan(policy_lower_fraction=None)['passes']
    assert not plan(policy_lower_fraction=-.001)['passes']
    assert not plan(market='spot',leverage=1,direction='SELL')['passes']
    assert plan(direction='SELL',forecast_delta=-300)['passes']


def test_bybit_documented_liquidation_example():
    p=IsolatedPosition('BUY','1','40000','50','.00055','3000')
    assert p.initial_margin==Decimal('821.560000')
    assert p.maintenance_margin('40000','.005','0')==Decimal('221.560000')
    assert p.liquidation_price('.005','0').quantize(Decimal('.01'))==Decimal('36380.25')
    assert p.liquidation_trigger('36000','.005','0')
    assert not p.liquidation_trigger('38000','.005','0')


def test_short_and_funding_accounting():
    p=IsolatedPosition('SELL','.001','100000','5','.0006')
    assert p.unrealized('99000')==Decimal('1')
    assert p.funding_paid('100000','.0001')==Decimal('-.01')
    assert p.closed_pnl('99000','.06','.0594','-.01')==Decimal('.8906')
    lp=p.liquidation_price('.005','0');assert lp>p.entry and p.liquidation_trigger(lp,'.005','0')


def test_actual_engine_diagnostics_and_readonly_plan():
    e=TradingEngine(CFG)
    for c in series(40):m=e.process(c)
    before=encode(e.snapshot());p=e.plan_candidate(10,instrument={})
    assert p['entry_enabled'] is False and not p['passes'] and encode(e.snapshot())==before
    assert set(m['forecasts']['10'])=={'zero','kalman','kalman_ou','sma'}
    assert 'converged' in m['warmup_diagnostics'];e.close()


def test_hypothetical_path_uses_next_open_and_entry_bar_stop():
    cfg=replace(CFG,price_trailing_pct=0,max_position_minutes=2)
    bars=[candle(0,100),candle(1,110,111,100,105),candle(2,105),candle(3,105),candle(4,105),candle(5,105)]
    results=[dict(ou=dict(mu=0,stat_std=1,ready=False)) for _ in bars]
    label=policy_label(cfg,bars,results,0,1.,2)
    assert label['reason']=='price_stop' and label['end_timestamp']==60000 and label['net']<0


def write_csv(path,bars):
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(bars[0].as_dict()));w.writeheader();w.writerows([c.as_dict() for c in bars])


def test_walk_forward_engine_final_holdout_untouched(tmp_path):
    cfg=replace(CFG,max_position_minutes=2)
    bars=series(110);path=tmp_path/'prices.csv';write_csv(path,bars)
    a=validate(path,cfg,35,20,3,20,tmp_path/'a.json',block=3)
    assert a['folds'] and not a['final_holdout_evaluated']
    assert all(r['target_timestamp']<90*60000 and not r['entry_enabled'] for r in a['rows'])
    bars[-1]=candle(109,10000);write_csv(path,bars)
    b=validate(path,cfg,35,20,3,20,tmp_path/'b.json',block=3)
    assert a['rows']==b['rows'] and a['folds']==b['folds']
    with pytest.raises(GateError):validate(path,replace(cfg,market='futures'),35,20,3,20,tmp_path/'f.json')


def test_synthetic_signal_to_actual_order_and_same_bar_protection():
    from tb003.synthetic_execution import attempt_next_open
    cfg=replace(CFG,initial_balance='100')
    e=TradingEngine(cfg,allow_test_orders=True)
    e.process(candle(0,100))
    # Inject only the mathematical candidate/evidence in an isolated test.
    # Every subsequent action uses the real ledger and order/risk engine.
    m=e._model.display[-1]['result'];m['research_signal']='BUY';m['forecasts']['10']['kalman_ou']=5.
    m['ou'].update(mu=0.,stat_std=1.,z=-3.,phi_raw=.8,theta=.223,half_life=3.1)
    instr=dict(risk_fraction=.005,margin_fraction=1.,quantity_step=.001,min_quantity=.001,min_notional=1.,liquidity_quantity=1.,cost_rate=.0014)
    bar=candle(1,100,101,98,99)
    assert not attempt_next_open(e,bar,10,instrument=instr,policy_mean_fraction=.02,policy_lower_fraction=None)['passes']
    plan=attempt_next_open(e,bar,10,instrument=instr,policy_mean_fraction=.02,policy_lower_fraction=.01)
    assert plan['synthetic_fill'] and plan['planned_loss']<=.5
    assert e.snapshot()['portfolio']['position']['signal_snapshot']['entry_z']==-3
    e.process(bar)
    s=e.snapshot()['portfolio'];assert s['position'] is None and len(s['fills'])==2
    assert s['fills'][-1]['reason']=='price_stop' and Decimal(s['realized'])<0
    assert e.repo.event('synthetic:60000:fill') is not None
    e.close()


def test_synthetic_next_open_rejects_bad_gap():
    from tb003.synthetic_execution import attempt_next_open
    e=TradingEngine(replace(CFG,initial_balance='100'),allow_test_orders=True);e.process(candle(0,100))
    m=e._model.display[-1]['result'];m['research_signal']='BUY';m['forecasts']['10']['kalman_ou']=2.
    instr=dict(risk_fraction=.005,margin_fraction=1.,quantity_step=.001,min_quantity=.001,min_notional=1.,liquidity_quantity=1.,cost_rate=.0014)
    plan=attempt_next_open(e,candle(1,110),10,instrument=instr,policy_mean_fraction=.02,policy_lower_fraction=.01)
    assert not plan['passes'] and not e.snapshot()['portfolio']['fills'];e.close()
