"""Produce provisional offline calibration candidates with explicit provenance."""
from pathlib import Path
from dataclasses import asdict
import hashlib
from research import calibrate_kalman, walk_forward_splits
from .feeds import HistoricalDataFeed
from .storage import encode

def calibration_candidate(csv_path,config,train_count,output,maxiter=100):
    path=Path(csv_path)
    candles=HistoricalDataFeed.from_csv(path).candles
    if type(train_count) is not int or not 30<=train_count<len(candles): raise ValueError('explicit training prefix and untouched holdout required')
    for c in candles[:train_count]:c.validate_interval(config.step_ms)
    train=candles[:train_count]
    if any(b.timestamp-a.timestamp!=config.step_ms for a,b in zip(train,train[1:])): raise ValueError('training prefix not chronological/continuous')
    result=calibrate_kalman([c.close for c in train],(config.q_level,config.q_trend,config.r),dt=config.delta_t,maxiter=maxiter)
    out=dict(status='research candidate; NOT applied or accepted',source_sha256=hashlib.sha256(path.read_bytes()).hexdigest(),train_start=train[0].timestamp,train_end=train[-1].timestamp,train_count=train_count,holdout_count=len(candles)-train_count,config=asdict(config),result=result)
    Path(output).write_text(encode(out)+'\n',encoding='utf-8');return out

def split_manifest(n,train,test,horizon,final_holdout):
    return [dict(train_start=a.start,train_end_exclusive=a.stop,test_start=b.start,test_end_exclusive=b.stop) for a,b in walk_forward_splits(n,train,test,horizon,final_holdout)]
