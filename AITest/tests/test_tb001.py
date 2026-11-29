import math
import sys
from pathlib import Path
from threading import RLock
import numpy as np
import pytest
sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from kalman_filter import KalmanFilter
from ou_mean_reversion import OUMeanReversion, ar1_to_ou
from research import (expected_price_change, expected_net, risk_quantity, EquityTracker,
                      walk_forward_splits, calibrate_kalman, innovation_nll)
from demo_safety import directed_z_action, update, manage_position
from TB001_patch.apply import patch_demo, blob_hash


def generate_ar(n=650, phi=.75, seed=67):
    rng=np.random.default_rng(seed)
    x=np.empty(n);x[0]=0.
    for i in range(1,n):x[i]=phi*x[i-1]+rng.normal(0,2)
    return x

@pytest.mark.parametrize('values,reason',[(np.arange(80.),'phi_out_of_range'),(1.01**np.arange(80),'phi_out_of_range'),(np.ones(80),'constant_or_degenerate'),((-0.8)**np.arange(80),'phi_out_of_range')])
def test_invalid_ou(values,reason):
    m=OUMeanReversion(window=80,min_obs=60)
    for x in values: status=m.update(x)
    assert status['is_ready'] and not status['is_valid'] and not status['ready']
    assert status['signal']=='FLAT'
    # Linear trend may evaluate slightly below one due to rounding; residuals still degenerate.
    assert status['invalid_reason'] in (reason,'zero_residual_variance','uncertain_phi')

@pytest.mark.parametrize('dt',[.5,1.,5.])
def test_exact_ou(dt):
    r=ar1_to_ou(.9,1,2,dt)
    assert r['mu']==pytest.approx(10)
    assert r['stat_var']==pytest.approx(21.05263157894737)
    assert r['half_life']==pytest.approx(6.57881347896*dt)
    assert r['sigma']**2/(2*r['theta'])==pytest.approx(r['stat_var'])


def test_causal_z_and_valid_fit():
    m=OUMeanReversion(window=500,min_obs=500,entry_z=2.4,stop_z=4.5)
    for x in generate_ar(500):st=m.update(x)
    f=st['next_fit']; assert f['is_valid'],f
    target=f['mu']+3*f['stat_std']
    st=m.update(target)
    assert st['z']==pytest.approx(3)
    assert st['phi_raw']==f['phi_raw']
    assert st['mu']==f['mu']
    assert st['signal']=='SELL'
    assert st['target_time']==pytest.approx(math.log(6)/f['theta'])
    assert st['next_fit']['mu']!=f['mu']


def test_horizon_blocks_entry():
    m=OUMeanReversion(window=500,min_obs=500,max_holding_period=.1)
    for x in generate_ar(500):st=m.update(x)
    f=st['next_fit']; assert f['is_valid']
    st=m.update(f['mu']-2.5*f['stat_std'])
    assert st['signal']=='FLAT' and st['target_time']>.1


def test_nonfinite_spread_resets():
    m=OUMeanReversion()
    m.update(1.)
    st=m.update(float('nan'))
    assert not st['ready'] and st['buffer_len']==0 and st['invalid_reason']=='nonfinite_data'


def test_kalman_long_run():
    k=KalmanFilter(q_level=.05,q_trend=.005,r=500.)
    rng=np.random.default_rng(23)
    seq=1e5+np.cumsum(rng.normal(0,30,10000));seq[3000]+=5e4
    for x in seq:
        assert math.isfinite(k.update(x))
        assert np.array_equal(k.P,k.P.T)
        assert np.linalg.eigvalsh(k.P).min()>=-1e-10
    assert k.innovation_variance>0
    state=k.x.copy()
    with pytest.raises(ValueError):k.update(float('nan'))
    assert np.array_equal(k.x,state)

@pytest.mark.parametrize('params',[dict(r=0),dict(q_level=-1),dict(delta_t=0)])
def test_invalid_kalman(params):
    with pytest.raises(ValueError):KalmanFilter(**params)


def test_calibration():
    rng=np.random.default_rng(13);state=np.array([100.,.1]);prices=[]
    for i in range(140):
        state=np.array([state[0]+state[1],state[1]])+rng.normal(0,[.2,.03]); prices.append(state[0]+rng.normal(0,1.5))
    r=calibrate_kalman(prices,initial=(.05,.005,500.),maxiter=60)
    assert r['success'],r
    assert r['nll']<r['initial_nll']
    assert all(r[k]>0 for k in ('q_level','q_trend','r'))
    assert innovation_nll(prices,r['q_level'],r['q_trend'],r['r'])==pytest.approx(r['nll'])


def test_forecast_and_net():
    assert expected_price_change(2,10,0,.9,2)==pytest.approx(2.1)
    assert expected_net('BUY',1,.08,.09)<0
    assert expected_net('SELL',1,-.08,.09)<0


def test_risk_quantity():
    args=dict(equity=100,risk_fraction=.005,entry=100,stop=99.5,cost_per_unit=.09,available_margin=100,quantity_step=.001,min_quantity=.001,min_notional=1,liquidity_quantity=100)
    a=risk_quantity(**args,leverage=1);b=risk_quantity(**args,leverage=10)
    assert a==b and a*.59<=.5
    args['min_notional']=1000
    assert risk_quantity(**args,leverage=10)==0


def test_equity():
    t=EquityTracker(100)
    assert t.update(100,-2)['drawdown']==pytest.approx(.02)
    assert t.update(100,10)['equity']==110
    assert t.update(100,-3)['maximum_drawdown']==pytest.approx(13/110)


def test_split_purge_final_holdout():
    splits=list(walk_forward_splits(1000,300,100,60,200))
    assert splits
    for train,test in splits:
        assert train[-1]+60<test[0]
        assert test[-1]+60<800

@pytest.mark.parametrize('direction,z,expected',[('BUY',1,'exit'),('SELL',-1,'exit'),('BUY',-5,'stop'),('SELL',5,'stop'),('BUY',-2,None),('SELL',2,None)])
def test_directed_exit(direction,z,expected):
    assert directed_z_action(direction,z,.5,4.5)==expected


class Harness:
    """Test double only: tests overlay, not the original DemoTrader."""
    def __init__(self,direction='BUY',snapshot=True):
        self.position=dict(direction=direction,entry_price=100,amount=1,entry_time=0,margin_used=0,best_price=100)
        if snapshot:self.position.update(ou_mu_entry=0,ou_std_entry=100)
        self._lock=RLock();self.pending_order=None;self.leverage=1;self.price_stop_pct=.005;self.price_trailing_pct=.004
        self.stop_z=4.5;self.exit_z=.5;self.trailing_activation_z=1.2;self.trailing_reversal_z=.6;self.max_position_minutes=60
        self.closed=None;self.cancelled=False
    def _manage_position(self,*args):manage_position(self,*args)
    def _close_position(self,p,ts,reason):self.closed=(p,reason);self.position=None
    def _liquidate(self,*args):raise AssertionError('Unexpected liquidation')
    def save_state(self):pass
    def _cancel_pending(self,reason):self.pending_order=None;self.cancelled=True


def candle(o,h,l,c):return dict(open=o,high=h,low=l,close=c)


def test_stop_without_ou_and_gap():
    x=Harness();update(x,candle(98,99,97,98),{'ready':False},60000)
    assert x.closed==(98,'price_stop')


def test_trailing_avoids_unknown_intrabar_order():
    x=Harness();update(x,candle(100,101,99.9,101),{'ready':False},60000)
    assert x.closed is None
    update(x,candle(100.5,101,100.4,100.9),{'ready':False},120000)
    assert x.closed==(100.5,'price_trailing')


def test_entry_snapshot_and_next_open_exit():
    x=Harness();update(x,candle(100,100.1,99.9,100),dict(ready=True,is_valid=True,spread=100,z=-3,mu=1000,stat_std=400),60000)
    assert x.position['exit_requested']=='exit' and x.closed is None
    update(x,candle(100.2,100.3,100,100.2),{'ready':False},120000)
    assert x.closed==(100.2,'exit')


def test_time_stop_without_ou():
    x=Harness();update(x,candle(100,100,100,100),{'ready':False},3600000)
    assert x.position['exit_requested']=='time_stop'
    update(x,candle(100,100,100,100),{'ready':False},3660000)
    assert x.closed==(100,'time_stop')


def test_research_entry_lock():
    x=Harness();x.position=None;x.pending_order={'direction':'BUY'}
    update(x,candle(100,101,99,100),dict(ready=True,is_valid=True,signal='BUY',z=-3),60000)
    assert x.cancelled and x.position is None and x.pending_order is None


def test_ast_patch_structure():
    source='class DemoTrader:\n    def update(self, candle, ou_status, timestamp):\n        pass\n    def _manage_position(self,candle,ou_status,timestamp):\n        pass\n    def other(self):\n        return 1\n'
    result=patch_demo(source)
    assert 'from demo_safety import update' in result and 'from demo_safety import manage_position' in result
    assert 'return 1' in result
    compile(result,'fixture','exec')
    assert blob_hash(b'')=='e69de29bb2d1d6434b8b29ae775ad8c2e48c5391'
