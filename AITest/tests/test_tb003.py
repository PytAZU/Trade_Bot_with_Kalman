from dataclasses import replace
from pathlib import Path
from threading import Thread
import json, math, csv, sqlite3
from urllib.request import urlopen,Request
from urllib.error import HTTPError
import pytest
from tb003.models import Candle,EngineConfig,GapError,ConflictError,GateError,DataError
from tb003.engine import TradingEngine
from tb003.feeds import HistoricalDataFeed,BybitDataFeed
from tb003.execution import D,FuturesBroker
from tb003.web import Dashboard
from tb003.storage import encode
from tb003.app import main,check_legacy_ack
from tb003.research_tools import split_manifest

STEP=60000
CFG=EngineConfig(kalman_warmup=5,ou_window=12,ou_min_obs=8,display_count=100,price_stop_pct=.005,price_trailing_pct=0)

def candle(i,p=100,h=None,l=None,c=None):
    c=p if c is None else c
    return Candle(i*STEP,p,max(p,c) if h is None else h,min(p,c) if l is None else l,c,10.)

def series(n=60):return [candle(i,100+math.sin(i*.41)+.3*math.cos(i*.89)) for i in range(n)]

def ws_payload(feed,c,confirm=True):
    d=c.as_dict();d['start']=d.pop('timestamp');d['confirm']=confirm
    return {'topic':feed.topic,'data':[d]}

class Response:
    def __init__(self,data):self.data=data
    def raise_for_status(self):pass
    def json(self):return self.data

class MockREST:
    def __init__(self,items,now):self.items=items;self.now=now;self.calls=[]
    def __call__(self,url,params,timeout,verify):
        assert verify is True and timeout==10 and url.startswith('https://api.bybit.com/')
        self.calls.append((url,params))
        if url.endswith('/time'):return Response(dict(retCode=0,time=self.now))
        rows=[[str(getattr(c,k)) for k in ('timestamp','open','high','low','close','volume')] for c in reversed(self.items) if params['start']<=c.timestamp<=params['end']]
        return Response(dict(retCode=0,result={'list':rows}))

def test_duplicate_old_and_new_do_not_mutate():
    e=TradingEngine(CFG); data=series(10)
    for c in data:e.process(c,phase='warmup')
    before=encode(e.snapshot())
    assert e.process(data[0],phase='warmup') is None and e.process(data[-1],phase='warmup') is None
    assert encode(e.snapshot())==before;e.close()

def test_conflicting_duplicate_fails_closed():
    e=TradingEngine(CFG);e.process(candle(0));
    with pytest.raises(ConflictError):e.process(candle(0,101))
    assert e.snapshot()['count']==1 and e.snapshot()['fault']
    with pytest.raises(GateError):e.process(candle(1))
    e.close()

def test_gap_can_be_recovered():
    e=TradingEngine(CFG);e.process(candle(0))
    with pytest.raises(GapError):e.process(candle(2))
    assert e.snapshot()['count']==1 and e.snapshot()['fault'] is None
    e.process(candle(1));e.process(candle(2));assert e.snapshot()['count']==3;e.close()

@pytest.mark.parametrize('args',[(0,100,99,100,100,1),(0,100,100,99,100,-1),(0,100,float('nan'),99,100,1)])
def test_invalid_candles(args):
    with pytest.raises(DataError):Candle(*args)

def test_history_and_ws_same_real_engine():
    data=series();h=TradingEngine(CFG);l=TradingEngine(CFG)
    HistoricalDataFeed(data).run(h)
    rest=MockREST(data[:CFG.warmup_count],CFG.warmup_count*STEP+1);feed=BybitDataFeed(l,http_get=rest)
    feed.recover()
    assert l.warmup_complete
    for c in data[CFG.warmup_count:]:
        assert feed.accept(ws_payload(feed,c,False))==0
        assert feed.accept(ws_payload(feed,c))==1
        assert feed.accept(ws_payload(feed,c))==0
    assert encode(h.snapshot())==encode(l.snapshot());h.close();l.close()

def test_rest_does_not_use_current_candle_and_restores_gap():
    data=series();e=TradingEngine(CFG); rest=MockREST(data,20*STEP+1);f=BybitDataFeed(e,http_get=rest);f.recover()
    assert e.last_timestamp==19*STEP and e.snapshot()['count']==CFG.warmup_count
    rest.now=24*STEP+3;assert f.accept(ws_payload(f,data[23]))==1
    assert e.last_timestamp==23*STEP and e.snapshot()['count']==CFG.warmup_count+4
    assert all(row['candle']['timestamp']<24*STEP for row in e.snapshot()['bars']);e.close()

def test_rest_incomplete_history_fails_before_mutation():
    e=TradingEngine(CFG); data=series(30); rest=MockREST([c for c in data if c.timestamp!=18*STEP],20*STEP);f=BybitDataFeed(e,http_get=rest)
    with pytest.raises(GapError):f.recover()
    assert e.snapshot()['count']==0;e.close()

def test_rest_pages():
    e=TradingEngine(CFG);data=series(1020);rest=MockREST(data,1020*STEP);f=BybitDataFeed(e,http_get=rest)
    assert f.range(0,1019*STEP)==data
    assert len(rest.calls)==2;e.close()

def test_kalman_warmup_separate_from_ou_and_display():
    cfg=replace(CFG,display_count=3);e=TradingEngine(cfg)
    for c in series(cfg.kalman_warmup):e.process(c,phase='warmup')
    assert e._model.ou.get_status()['buffer_len']==0
    for c in series(cfg.warmup_count)[cfg.kalman_warmup:]:e.process(c,phase='warmup')
    assert e.warmup_complete and len(e.snapshot()['bars'])==3 and e._model.ou.get_status()['buffer_len']==cfg.ou_window
    assert all(x['result']['candidate_signal']=='FLAT' for x in e.snapshot()['bars']);e.close()

def test_prefix_causality():
    a=series(40);b=a[:30]+[candle(i,500+i) for i in range(30,40)]
    e1=TradingEngine(CFG);e2=TradingEngine(CFG)
    x=HistoricalDataFeed(a).run(e1);y=HistoricalDataFeed(b).run(e2)
    assert encode(x[:30])==encode(y[:30]);e1.close();e2.close()

def test_sqlite_recovery_and_config_identity(tmp_path):
    db=tmp_path/'state.sqlite';e=TradingEngine(CFG,db);data=series();HistoricalDataFeed(data[:25]).run(e);before=encode(e.snapshot());e.close()
    e=TradingEngine(CFG,db);assert encode(e.snapshot())==before;HistoricalDataFeed(data).run(e)
    ref=TradingEngine(CFG);HistoricalDataFeed(data).run(ref);assert encode(e.snapshot())==encode(ref.snapshot());e.close();ref.close()
    with pytest.raises(ConflictError):TradingEngine(replace(CFG,r=501),db)

def test_atomic_rollback_on_account_write_failure(tmp_path,monkeypatch):
    db=tmp_path/'state.sqlite';e=TradingEngine(CFG,db);e.process(candle(0));before=e.snapshot()
    def fail(*a,**k):raise OSError('injected write failure')
    monkeypatch.setattr(e.repo,'put_state',fail)
    with pytest.raises(OSError):e.process(candle(1))
    assert e.repo.last_timestamp()==0 and e.snapshot()['count']==1;e.close()
    e=TradingEngine(CFG,db);assert encode(e.snapshot())==encode(before);e.process(candle(1));e.close()

def test_two_writers_cannot_overwrite(tmp_path):
    db=tmp_path/'state.sqlite';a=TradingEngine(CFG,db);b=TradingEngine(CFG,db)
    a.process(candle(0));
    with pytest.raises(ConflictError):b.process(candle(0))
    a.close();b.close()

def test_runtime_gate_and_futures_gate():
    e=TradingEngine(CFG)
    with pytest.raises(GateError):e.test_event('e',0,'submit',order_id='o',side='BUY',quantity='1',expires=STEP)
    e.close()
    with pytest.raises(GateError):TradingEngine(replace(CFG,market='futures'),allow_test_orders=True)
    for name in ('quote','fee','margin','funding','liquidation'):
        with pytest.raises(GateError):getattr(FuturesBroker(),name)()

def submit(e,order_id='o',side='BUY',quantity='2',time=STEP,expiry=8*STEP,limit='100'):
    return e.test_event('submit-'+order_id,time,'submit',order_id=order_id,side=side,quantity=quantity,expires=expiry,limit=limit)

def fill(e,fill_id='f1',order_id='o',qty='1',time=2*STEP,price='100',liquidity='maker'):
    return e.test_event(fill_id,time,'fill',order_id=order_id,quantity=qty,reference=price,liquidity=liquidity)

def test_partial_fill_dedupe_and_restore(tmp_path):
    db=tmp_path/'orders.sqlite';e=TradingEngine(CFG,db,allow_test_orders=True)
    e.process(candle(0));submit(e);e.process(candle(1));assert fill(e)
    assert not fill(e);p=e.snapshot()['portfolio'];assert p['orders']['o']['status']=='PARTIAL' and D(p['quantity'])==D(1) and D(p['fees'])==D('.02')
    with pytest.raises(ConflictError):fill(e,qty='.5')
    with pytest.raises(GateError):fill(e,fill_id='overfill',qty='1.1')
    e.process(candle(2));e.close();e=TradingEngine(CFG,db,allow_test_orders=True)
    assert not fill(e);assert fill(e,fill_id='f2',time=3*STEP)
    p=e.snapshot()['portfolio'];assert p['orders']['o']['status']=='FILLED' and D(p['quantity'])==2 and D(p['fees'])==D('.04')
    e.close()

def test_stale_order_and_cancel():
    e=TradingEngine(CFG,allow_test_orders=True);e.process(candle(0));submit(e,expiry=2*STEP);e.process(candle(1))
    with pytest.raises(GateError):fill(e)
    e.process(candle(2));assert e.snapshot()['portfolio']['orders']['o']['status']=='EXPIRED'
    submit(e,order_id='o2',time=3*STEP);assert e.test_event('cancel',3*STEP,'cancel',order_id='o2')
    with pytest.raises(GateError):fill(e,order_id='o2',time=4*STEP)
    e.close()

def test_real_engine_risk_without_ready_and_no_double_cost():
    e=TradingEngine(CFG,allow_test_orders=True);e.process(candle(0));submit(e);e.process(candle(1));fill(e)
    result=e.process(candle(2,98,99,97,98))
    assert not result['ou']['ready'];s=e.snapshot();p=s['portfolio'];assert p['position'] is None and p['orders']['o']['status']=='CANCELLED'
    assert p['fills'][-1]['reason']=='price_stop';exit_price=D('98')*(1-D(CFG.slippage))
    total_fee=D('.02')+exit_price*D(CFG.taker_fee);expected=D('10000')-100+exit_price-total_fee
    assert D(p['cash'])==expected and D(p['fees'])==total_fee and D(s['equity']['equity'])==expected
    assert e.repo.event('risk:120000')[1]=='risk_fill'
    assert e.process(candle(2,98,99,97,98)) is None and len(e.snapshot()['portfolio']['fills'])==2;e.close()

def test_explicit_partial_sell_accounting():
    cfg=replace(CFG,price_stop_pct=0);e=TradingEngine(cfg,allow_test_orders=True)
    e.process(candle(0));submit(e);e.process(candle(1));fill(e,qty='2');e.process(candle(2))
    submit(e,'sell','SELL','1',3*STEP,8*STEP,'105');e.process(candle(3))
    fill(e,'f2','sell','1',4*STEP,'105');e.process(candle(4,105));p=e.snapshot()['portfolio']
    assert D(p['quantity'])==1 and D(p['cost'])==D('100.02') and D(p['realized'])==D('4.959')
    assert D(p['fees'])==D('.061');e.close()

def test_dashboard_independent_markets_and_read_only():
    spot=TradingEngine(CFG);fut=TradingEngine(replace(CFG,market='futures'));spot.process(candle(0));fut.process(candle(0,200));server=Dashboard({'spot':spot,'futures':fut},port=0)
    t=Thread(target=server.serve_forever);t.start();base=f'http://127.0.0.1:{server.server_port}'
    try:
        a=json.load(urlopen(base+'/api/snapshot?market=spot'));b=json.load(urlopen(base+'/api/snapshot?market=futures'))
        assert a['bars'][-1]['candle']['close']==100 and b['bars'][-1]['candle']['close']==200
        spot.process(candle(1));assert json.load(urlopen(base+'/api/snapshot?market=spot'))['count']==2
        with pytest.raises(HTTPError) as err:urlopen(Request(base+'/api/demo/reset',data=b'{}',method='POST'))
        assert err.value.code==405
        with pytest.raises(HTTPError) as err:urlopen(Request(base+'/api/snapshot',headers={'Host':'evil.test'}))
        assert err.value.code==403
    finally:server.shutdown();server.server_close();t.join();spot.close();fut.close()

def test_snapshot_copy_not_shared():
    e=TradingEngine(CFG);e.process(candle(0));s=e.snapshot();s['bars'][0]['candle']['close']=9;s['portfolio']['cash']='0';assert e.snapshot()['bars'][0]['candle']['close']==100 and e.snapshot()['portfolio']['cash']=='10000';e.close()

def test_cli_and_csv_report(tmp_path):
    path=tmp_path/'data.csv';data=series(25)
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(data[0].as_dict()));w.writeheader();w.writerows([c.as_dict() for c in data])
    report=tmp_path/'report.csv';main(['replay','--csv',str(path),'--db',str(tmp_path/'replay.sqlite'),'--report',str(report)])
    with report.open() as f:rows=list(csv.DictReader(f))
    assert len(rows)==25 and all(r['entry_enabled']=='False' for r in rows)
    with pytest.raises(SystemExit):main(['replay','--csv',str(path),'--market','futures'])

def test_legacy_account_ack(tmp_path):
    (tmp_path/'demo_trader_state_spot.json').write_text('{}')
    with pytest.raises(GateError):check_legacy_ack(tmp_path,False)
    check_legacy_ack(tmp_path,True)

def test_purged_split_manifest():
    m=split_manifest(1000,300,100,60,200)
    assert m and all(x['train_end_exclusive']-1+60<x['test_start'] and x['test_end_exclusive']-1+60<800 for x in m)

def test_original_config_and_chart_builder():
    from build_tb003 import blob_hash,MANIFEST
    from tb003.app import config_for,optional_chart_builder
    from config import Config
    from ssl import CERT_REQUIRED
    for name in ('config.py','chart_builder.py'):
        assert blob_hash((Path(__file__).parents[1]/'base_reference'/name).read_bytes())==MANIFEST['source_blobs'][name]
    assert Config.FLASK_HOST=='127.0.0.1' and Config.create_ssl_context().verify_mode==CERT_REQUIRED
    cfg=config_for('spot');assert cfg.ou_window==200 and cfg.warmup_count==301 and cfg.display_count==100
    e=TradingEngine(cfg);e.process(candle(0));e.process(candle(1));srv=Dashboard({'spot':e},port=0,chart_builder=optional_chart_builder());t=Thread(target=srv.serve_forever);t.start()
    try:
        j=json.load(urlopen(f'http://127.0.0.1:{srv.server_port}/api/chart_json'))
        assert any(x['type']=='candlestick' for x in j['data'])
    finally:srv.shutdown();srv.server_close();t.join();e.close()

def test_builder_hash_guard_and_fixture(tmp_path,monkeypatch):
    import build_tb003 as b
    from TB001_patch import apply as patch
    source=tmp_path/'base';source.mkdir()
    fixture={'config.py':(Path(__file__).parents[1]/'base_reference/config.py').read_bytes(),'chart_builder.py':(Path(__file__).parents[1]/'base_reference/chart_builder.py').read_bytes(),'main.py':b'print("legacy")\n','kalman_filter.py':b'#old k\n','ou_mean_reversion.py':b'#old ou\n','demo_trader.py':b'class DemoTrader:\n    def update(self, candle, ou_status, timestamp): pass\n    def _manage_position(self, candle, ou_status, timestamp): pass\n','requirements.txt':b'numpy\n'}
    for name,value in fixture.items():(source/name).write_bytes(value)
    manifest={'repository':'fixture/repo','commit':'fixture','source_blobs':{k:b.blob_hash(v) for k,v in fixture.items()},'mutable_state_files':['demo_trader_state_spot.json']}
    monkeypatch.setattr(patch,'BASE',{k:manifest['source_blobs'][k] for k in patch.BASE})
    (source/'demo_trader_state_spot.json').write_text('{}')
    (source/'main.py').write_text('changed')
    with pytest.raises(RuntimeError):b.build(source,tmp_path/'bad',manifest)
    assert not (tmp_path/'bad').exists()
    (source/'main.py').write_bytes(fixture['main.py'])
    out=b.build(source,tmp_path/'result',manifest)
    assert (out/'main.py').exists() and (out/'legacy_source/main.py.reference').read_bytes()==fixture['main.py']
    assert (out/'legacy_source/demo_trader_state_spot.json').exists() and (source/'demo_trader.py').read_bytes()==fixture['demo_trader.py']
    with pytest.raises(RuntimeError):b.build(source,out,manifest)

def test_abrupt_exit_rolls_back_sqlite(tmp_path):
    import subprocess,sys
    path=tmp_path/'crash.sqlite';e=TradingEngine(CFG,path);e.process(candle(0));before=encode(e.snapshot());e.close()
    code='''import os,sys\nfrom tb003.engine import TradingEngine\nfrom tb003.models import EngineConfig,Candle\nfrom tb003.storage import encode\nimport json\ne=TradingEngine(EngineConfig(**json.loads(sys.argv[2])),sys.argv[1])\nold=e.repo.put_state\ndef kill(s):\n old(s);os._exit(73)\ne.repo.put_state=kill\ne.process(Candle(60000,101,101,101,101,10))\n'''
    from dataclasses import asdict
    r=subprocess.run([sys.executable,'-c',code,str(path),json.dumps(asdict(CFG))],check=False)
    assert r.returncode==73
    e=TradingEngine(CFG,path);assert encode(e.snapshot())==before;e.process(candle(1));e.close()
