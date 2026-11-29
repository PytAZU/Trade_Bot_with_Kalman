"""TB-001 core equations plus TB-004 causal research diagnostics."""
from collections import deque
from kalman_filter import KalmanFilter
from ou_mean_reversion import OUMeanReversion
from .math_review import WarmupMonitor, forecasts, spread_diagnostics

class ModelSession:
    def __init__(self,cfg):
        self.cfg=cfg
        self.kalman=KalmanFilter(cfg.delta_t,cfg.q_level,cfg.q_trend,cfg.r)
        self.ou=OUMeanReversion(cfg.ou_window,cfg.ou_min_obs,cfg.entry_z,cfg.exit_z,cfg.stop_z,cfg.delta_t,max_holding_period=cfg.max_holding_period)
        self.count=0
        self.stable_observations=0
        self.warmup_monitor=WarmupMonitor()
        self.innovations=deque(maxlen=cfg.ou_window)
        self.prices=deque(maxlen=cfg.ou_window)
        self.display=deque(maxlen=cfg.display_count)
    def advance(self,candle,phase):
        self.count+=1
        fair=self.kalman.update(candle.close)
        spread=candle.close-fair
        warm=self.warmup_monitor.update(self.kalman.P)
        self.prices.append(candle.close)
        self.stable_observations=self.stable_observations+1 if warm['converged'] and self.count>self.cfg.kalman_warmup else 0
        if self.kalman.innovation is not None:
            self.innovations.append(self.kalman.innovation/self.kalman.innovation_variance**.5)
        # Kalman-only warmup is independent of OU window and display length.
        status=self.ou.update(spread) if self.count>self.cfg.kalman_warmup else self.ou.get_status()
        result={'timestamp':candle.timestamp,'phase':phase,'fair_price':fair,'spread':spread,'ou':status,
                'trend':float(self.kalman.x[1,0]),'innovation':self.kalman.innovation,'innovation_variance':self.kalman.innovation_variance,
                'model_count':self.count,'candidate_signal':status.get('signal','FLAT') if phase=='stream' and self.count>=self.cfg.warmup_count else 'FLAT',
                'warmup_complete':self.count>=self.cfg.warmup_count,
                'entry_enabled':False,'gate':'TB004 research; independent acceptance pending'}
        result['warmup_diagnostics']=dict(warm,stable_ou_observations=self.stable_observations)
        result['spread_diagnostics']=spread_diagnostics(status,self.cfg.exit_z,self.cfg.max_holding_period,self.cfg.delta_t)
        result['forecasts']={str(h):forecasts(candle.close,result['trend'],spread,status,h,self.cfg.delta_t,sum(self.prices)/len(self.prices)) for h in (1,5,10,15,30,60)}
        result['research_signal']=result['candidate_signal'] if self.stable_observations>=self.cfg.ou_window and result['spread_diagnostics']['horizon_screen'] and status.get('next_fit',{}).get('is_valid') and status.get('sample_count',0)>=self.cfg.ou_window else 'FLAT'
        result['entry_gate_reason']='no independently accepted net trade expectancy; research only'
        self.display.append({'candle':candle.as_dict(),'result':result})
        return result
