"""Causal forecast/risk diagnostics using unchanged TB-001 research functions.
Fixed settings, explicit holdout, no trading and no application of fitted candidates.
"""
import csv
import hashlib
from dataclasses import asdict
from pathlib import Path
from research import expected_price_change, expected_net, risk_quantity
from .feeds import HistoricalDataFeed
from .engine import TradingEngine
from .models import GateError
from .storage import encode


def review(csv_path, cfg, train_count, horizon, output, *, quantity=None, costs=None, risk=None):
    if cfg.market != 'spot':raise GateError('Futures review blocked')
    if type(horizon) is not int or horizon<1:raise ValueError('positive integer horizon required')
    if (quantity is None)!=(costs is None):raise ValueError('quantity and total costs must be specified together')
    if quantity is not None:expected_net('BUY',quantity,0.,costs)
    if risk is not None:
        if not isinstance(risk,dict) or risk.get('leverage')!=1 or {'entry','equity'} & risk.keys():raise ValueError('Spot risk inputs require leverage=1 and no override of equity/entry')
        required={'risk_fraction','stop','cost_per_unit','available_margin','leverage','quantity_step','min_quantity','min_notional','liquidity_quantity'}
        if not required<=risk.keys() or risk.keys()-required-{'margin_fee_rate'}:raise ValueError('invalid risk input fields')
    candles=HistoricalDataFeed.from_csv(csv_path).candles
    if type(train_count) is not int or train_count<cfg.warmup_count or train_count+horizon>=len(candles):raise ValueError('training prefix must cover warmup; holdout must contain labelled observations')
    for c in candles:c.validate_interval(cfg.step_ms)
    if any(b.timestamp-a.timestamp!=cfg.step_ms for a,b in zip(candles,candles[1:])):raise ValueError('review requires original ordered continuous CSV')
    rows=[];e=TradingEngine(cfg)
    try:
        for i,c in enumerate(candles):
            m=e.process(c,phase='warmup' if not e.warmup_complete else 'stream')
            if i<train_count or i+horizon>=len(candles):continue
            ou=m['ou'];pred=None;net=None;sizing=None
            if ou['ready'] and ou['is_valid']:
                pred=expected_price_change(m['trend'],m['spread'],ou['mu'],ou['phi_raw'],horizon,cfg.delta_t)
                if quantity is not None and m['candidate_signal'] in ('BUY','SELL'):
                    net=expected_net(m['candidate_signal'],quantity,pred,costs)
                # Risk inputs supplied explicitly by researcher; no inference from fee schedule or instrument.
                if risk is not None and m['candidate_signal']=='BUY':
                    equity=e.snapshot()['equity']
                    if risk['stop']>=c.close:raise ValueError('Spot BUY stop must be below entry')
                    if risk['available_margin']>float(equity['cash']):raise ValueError('available margin exceeds research cash')
                    sizing=risk_quantity(equity=float(equity['equity']),entry=c.close,**risk)
            # Label added ONLY to offline report, never passed into ModelSession or TradingEngine.
            actual=candles[i+horizon].close-c.close
            rows.append(dict(timestamp=c.timestamp,target_timestamp=candles[i+horizon].timestamp,ready=ou['ready'],candidate_signal=m['candidate_signal'],trend=m['trend'],spread=m['spread'],z=ou['z'],predicted_delta=pred,actual_delta=actual,expected_net=net,risk_quantity=sizing))
    finally:e.close()
    valid=[r for r in rows if r['predicted_delta'] is not None]
    n=len(valid)
    def mae(f):return sum(abs(f(r)-r['actual_delta']) for r in valid)/n if n else None
    out=Path(output);out.parent.mkdir(parents=True,exist_ok=True)
    with out.open('w',encoding='utf-8',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(rows[0]));w.writeheader();w.writerows(rows)
    result=dict(status='offline research only; fixed parameters; not PnL',source_sha256=hashlib.sha256(Path(csv_path).read_bytes()).hexdigest(),config=asdict(cfg),train_count=train_count,horizon_bars=horizon,eligible_holdout_rows=len(rows),valid_forecasts=n,mae=mae(lambda r:r['predicted_delta']),zero_change_baseline_mae=mae(lambda r:0),quantity=quantity,assumed_total_costs=costs,risk_inputs=risk)
    out.with_suffix('.summary.json').write_text(encode(result)+'\n',encoding='utf-8')
    return result
