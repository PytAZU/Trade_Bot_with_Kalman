"""Deterministic mathematical diagnostics on fabricated prices, NOT market PnL."""
import csv,json
from pathlib import Path
from dataclasses import replace
import numpy as np
from tb003.models import Candle,EngineConfig
from tb003.strategy import ModelSession
from tb003.math_review import innovation_diagnostics
from tb003.validation import validate


def main():
    root=Path(__file__).resolve().parents[1];out=root/'reports_tb004';out.mkdir(exist_ok=True)
    n=840;cfg=EngineConfig(ou_window=500,ou_min_obs=500,initial_balance='100')
    summary=[]
    for name,seed in [('random_walk',410),('stationary_ar_price',411),('trend',412),('volatility_switch',413),('jump_and_regime',414)]:
        rng=np.random.default_rng(seed);eps=rng.normal(0,30,n)
        if name=='stationary_ar_price':
            x=np.zeros(n)
            for i in range(1,n):x[i]=.8*x[i-1]+eps[i]
            prices=100000+x
        elif name=='trend':prices=100000+np.cumsum(eps+8)
        elif name=='volatility_switch':prices=100000+np.cumsum(eps*np.where(np.arange(n)<650,1,5))
        elif name=='jump_and_regime':prices=100000+np.cumsum(eps+np.where(np.arange(n)<650,0,-12))+np.where(np.arange(n)>=650,900,0)
        else:prices=100000+np.cumsum(eps)
        bars=[Candle(i*60000,float(p),float(p),float(p),float(p),1) for i,p in enumerate(prices)]
        m=ModelSession(cfg);rows=[m.advance(c,'warmup' if i<cfg.warmup_count else 'stream') for i,c in enumerate(bars)]
        subset=rows[cfg.warmup_count:];last=rows[-1]
        summary.append(dict(name=name,seed=seed,n=n,eval_bars=len(subset),valid_spread=sum(r['ou']['is_valid'] for r in subset),raw_candidates=sum(r['candidate_signal'] in ('BUY','SELL') for r in subset),research_candidates=sum(r['research_signal'] in ('BUY','SELL') for r in subset),executable_entries=sum(r['entry_enabled'] for r in subset),last_phi=last['ou']['phi_raw'],last_half_life=last['ou']['half_life'],innovation=innovation_diagnostics(list(m.innovations))))
        if name=='random_walk':
            p=out/'synthetic_random_walk.csv'
            with p.open('w',newline='') as f:
                w=csv.DictWriter(f,fieldnames=list(bars[0].as_dict()));w.writeheader();w.writerows([b.as_dict() for b in bars])
            validate(p,cfg,665,40,10,70,out/'synthetic_walk_forward.json',block=5)
    (out/'synthetic_scenarios.json').write_text(json.dumps(summary,indent=2,allow_nan=False)+'\n')
    print(json.dumps(summary,indent=2))

if __name__=='__main__':main()
