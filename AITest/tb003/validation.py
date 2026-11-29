"""Offline mathematical validation, not a trading backtest.
All predictions use actual TradingEngine; hypothetical path labels are isolated,
never credited to a real or demo account. No final holdout is evaluated here.
"""
import math
import hashlib
from dataclasses import asdict, replace
from pathlib import Path
import numpy as np
from .models import GateError
from .engine import TradingEngine
from .feeds import HistoricalDataFeed
from .math_review import forecasts, innovation_diagnostics
from .execution import PaperBroker, Portfolio, OrderManager, D
from .risk import RiskManager
from .storage import encode
from research import calibrate_kalman, walk_forward_splits


def block_interval(values, block, *, seed=24004, draws=999):
    """Moving-block percentile bootstrap; exploratory, not guaranteed coverage.
    Do not pretend a tiny or single-block sample has a reliable interval.
    """
    x=np.asarray(values,dtype=float)
    if x.ndim!=1 or not np.isfinite(x).all() or block<1 or draws<100:raise ValueError('invalid bootstrap input')
    if len(x)<max(30,5*block):return None
    rng=np.random.default_rng(seed);n=len(x);k=math.ceil(n/block)
    samples=[]
    for _ in range(draws):
        starts=rng.integers(0,n-block+1,k)
        indices=(starts[:,None]+np.arange(block)).ravel()[:n]
        samples.append(float(x[indices].mean()))
    return [float(v) for v in np.quantile(samples,[.025,.975])]


def policy_label(cfg, bars, results, i, quantity, max_bars):
    """Spot BUY hypothetical trade, same risk manager and fee/price functions.
    Entry at next open, exit at later open for close-based signals; hard stop
    can fire in entry bar. Terminal liquidation here means a forced research
    close, NOT exchange liquidation. No maker-fill or short assumptions.
    """
    if cfg.market!='spot':raise GateError('futures policy labels not approved')
    if i+max_bars+2>=len(bars):raise ValueError('label horizon not mature')
    if quantity<=0 or max_bars<1:raise ValueError('invalid label inputs')
    m=results[i];ou=m['ou'];first=bars[i+1];broker=PaperBroker(cfg)
    p=Portfolio('1000000000000');om=OrderManager(p,broker)
    entry=broker.quote(first.open,'BUY','taker');q=D(quantity)
    order=dict(id='label-entry',side='BUY',normalization={'ou_mu_entry':ou['mu'],'ou_std_entry':ou['stat_std']})
    p.fill(order,q,entry,broker.fee(q,entry,'taker'),first.timestamp,'taker','label-entry')
    risk=RiskManager(cfg,p,om)
    for j in range(i+1,i+max_bars+1):
        b=bars[j];risk.on_closed_candle(b,results[j]['ou'])
        if p.position is None:break
    if p.position is not None:
        b=bars[i+max_bars+1];om.close_for_risk(b.open,b.timestamp,'research_horizon')
    exit=p.state['fills'][-1]
    return dict(net=float(D(p.state['realized'])/q),end_timestamp=exit['timestamp'],reason=exit['reason'])


def validate(csv_path,cfg,train,test,horizon,final_holdout,output,*,calibrate=False,block=10,cost_rate=.0014):
    if cfg.market!='spot':raise GateError('only offline Spot research; final futures test blocked')
    if not 0<=cost_rate<1 or type(block) is not int or block<1:raise ValueError('invalid cost/bootstrap')
    if train<cfg.warmup_count+horizon:raise ValueError('training must cover warmup and purge')
    path=Path(csv_path);bars=HistoricalDataFeed.from_csv(path).candles
    for c in bars:c.validate_interval(cfg.step_ms)
    if any(b.timestamp-a.timestamp!=cfg.step_ms for a,b in zip(bars,bars[1:])):raise ValueError('non-contiguous or unsorted observations')
    # Longer purge covers dynamic exit labels, not only fixed-horizon forecasts.
    max_bars=max(1,math.ceil(cfg.max_position_minutes/cfg.interval_minutes))
    purge=max(horizon,max_bars+2)
    folds=list(walk_forward_splits(len(bars),train,test,purge,final_holdout))
    if not folds:raise ValueError('no complete folds')
    reports=[];all_rows=[]
    for tr,te in folds:
        if len(tr)<cfg.warmup_count:raise ValueError('purged training prefix too short')
        fold_cfg=cfg;cal=None
        if calibrate:
            cal=calibrate_kalman([bars[i].close for i in tr],(cfg.q_level,cfg.q_trend,cfg.r),dt=cfg.delta_t)
            if not cal['success'] or not math.isfinite(cal['nll']) or cal['nll']>cal['initial_nll']+1e-8:raise GateError('calibration failed; do not silently use candidate')
            fold_cfg=replace(cfg,q_level=cal['q_level'],q_trend=cal['q_trend'],r=cal['r'])
        end=te.stop+purge
        assert end<=len(bars)-final_holdout
        engine=TradingEngine(fold_cfg);res=[]
        try:
            for b in bars[:end]:
                m=engine.process(b,phase='stream' if engine.warmup_complete else 'warmup')
                if m is None:raise GateError('invalid replay')
                res.append(m)
        finally:engine.close()
        # Training path labels mature strictly before first test bar. A model
        # fitted on the same training prefix is in-sample; no validation claim.
        train_labels=[]
        for i in tr:
            if i+purge>=te.start or i+max_bars+2>=end:continue
            if res[i]['research_signal']=='BUY':train_labels.append(policy_label(fold_cfg,bars[:end],res,i,1.,max_bars)['net']/bars[i].close)
        prior_ci=block_interval(train_labels,block) if train_labels else None
        prior_mean=float(np.mean(train_labels)) if train_labels else None
        rows=[];policy=[]
        for i in te:
            m=res[i];price=bars[i].close;actual=bars[i+horizon].close-price
            sma=float(np.mean([b.close for b in bars[max(0,i-cfg.ou_window+1):i+1]]))
            preds=forecasts(price,m['trend'],m['spread'],m['ou'],horizon,fold_cfg.delta_t,sma)
            direction=m['research_signal'];d=1 if direction=='BUY' else -1 if direction=='SELL' else 0
            # Diagnostic forecast net; price difference is not policy expectancy.
            net=None if not d or preds['kalman_ou'] is None else d*preds['kalman_ou']/price-cost_rate
            label=policy_label(fold_cfg,bars[:end],res,i,1.,max_bars) if direction=='BUY' else None
            if label:policy.append(label['net']/price)
            rows.append(dict(timestamp=bars[i].timestamp,target_timestamp=bars[i+horizon].timestamp,actual=actual,forecasts=preds,signal=direction,forecast_net_fraction=net,policy_label=label,prior_policy_mean=prior_mean,prior_policy_interval=prior_ci,research_filter_passes=bool(direction=='BUY' and net is not None and net>0 and prior_ci is not None and prior_ci[0]>0),entry_enabled=False))
        common=[r for r in rows if r['forecasts']['kalman_ou'] is not None]
        metrics={}
        for k in ('zero','kalman','kalman_ou','sma'):
            errs=[abs(r['forecasts'][k]-r['actual']) for r in common]
            diffs=[e-abs(r['actual']) for e,r in zip(errs,common)]
            metrics[k]=dict(mae=float(np.mean(errs)) if errs else None,mae_difference_vs_zero_interval=block_interval(diffs,block) if diffs else None)
        directed=[(1 if r['signal']=='BUY' else -1)*r['actual']/bars[i].close-cost_rate for i,r in zip(te,rows) if r['signal'] in ('BUY','SELL')]
        norm=[m['innovation']/math.sqrt(m['innovation_variance']) for m in res[te.start:te.stop] if m['innovation'] is not None]
        reports.append(dict(train=[tr.start,tr.stop],test=[te.start,te.stop],calibration=cal,common_support=len(common),metrics=metrics,innovation=innovation_diagnostics(norm),directed_count=len(directed),directed_mean=float(np.mean(directed)) if directed else None,directed_interval=block_interval(directed,block) if directed else None,policy_count=len(policy),policy_mean=float(np.mean(policy)) if policy else None,policy_interval=block_interval(policy,block) if policy else None,training_policy_count=len(train_labels),training_policy_interval=prior_ci))
        all_rows.extend(rows)
    result=dict(status='research only; no accepted trading edge; no orders',input_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),config=asdict(cfg),horizon=horizon,purge_bars=purge,final_holdout_start=len(bars)-final_holdout,final_holdout_evaluated=False,cost_rate_assumption=cost_rate,bootstrap_block_observations=block,folds=reports,rows=all_rows)
    out=Path(output);out.parent.mkdir(parents=True,exist_ok=True);out.write_text(encode(result)+'\n',encoding='utf8')
    return result
