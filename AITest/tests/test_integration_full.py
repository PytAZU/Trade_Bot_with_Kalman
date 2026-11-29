"""Tests against the assembled project and original template, not mocked math."""
import asyncio,csv,json,sqlite3
from pathlib import Path
from threading import Thread,Event
from urllib.request import urlopen
import pytest
from test_tb003 import CFG, STEP, candle, series, submit, fill, MockREST, ws_payload
from tb003.engine import TradingEngine
from tb003.models import GateError,ConflictError
from tb003.feeds import BybitDataFeed
from tb003.legacy import load_archive
from tb003.app import optional_chart_builder
from tb003.web import Dashboard
from tb003.forecast_review import review
from tb003.storage import encode
ROOT=Path(__file__).resolve().parents[1]


def test_all_17_original_blobs_and_math_preserved():
    from build_tb003 import MANIFEST,blob_hash
    import hashlib
    source=ROOT/'legacy_source'
    for name,sha in MANIFEST['source_blobs'].items():
        p=source/'tb001_original'/name
        if not p.exists():p=source/('main.py.reference' if name=='main.py' else name)
        assert blob_hash(p.read_bytes())==sha, name
    for name in ('kalman_filter.py','ou_mean_reversion.py','demo_safety.py','research.py'):
        assert (ROOT/name).read_bytes()==(ROOT/'TB001_patch'/name).read_bytes()


def test_legacy_archive_exact_and_idempotent(tmp_path):
    db=tmp_path/'archive.db';a=load_archive(ROOT,db);assert a['spot']['account']['trades_count']==0
    assert a['futures']['account']['trades_count']==21 and a['futures']['account']['balance']==9776.293546525025
    assert load_archive(ROOT,db)==a
    with sqlite3.connect(db) as conn:
        for market,raw in conn.execute('SELECT market,raw FROM legacy_accounts'):
            assert raw==(ROOT/'legacy_source'/f'demo_trader_state_{market}.json').read_bytes()


def test_legacy_open_position_refuses(tmp_path):
    a=json.loads((ROOT/'legacy_source/demo_trader_state_spot.json').read_text());a['position']={'direction':'BUY'}
    (tmp_path/'demo_trader_state_spot.json').write_text(json.dumps(a))
    with pytest.raises(GateError):load_archive(tmp_path,tmp_path/'db')


def test_original_view_and_local_plotly(tmp_path):
    from dataclasses import replace
    a=load_archive(ROOT,tmp_path/'archive.db');e=TradingEngine(CFG);f=TradingEngine(replace(CFG,market='futures'))
    e.process(candle(0));e.process(candle(1));f.process(candle(0,200));srv=Dashboard({'spot':e,'futures':f},port=0,chart_builder=optional_chart_builder(),legacy_archive=a);t=Thread(target=srv.serve_forever);t.start()
    base=f'http://127.0.0.1:{srv.server_port}'
    try:
        with urlopen(base) as r:html=r.read().decode();assert '/assets/plotly.min.js' in html and 'legacyTrades' in html and 'cdn.socket.io' not in html
        with urlopen(base+'/assets/plotly.min.js') as r:assert len(r.read())>100000 and 'javascript' in r.headers['Content-Type']
        s=json.load(urlopen(base+'/api/view?market=spot'));assert s['count']==2 and json.loads(s['chart_json'])['data'][0]['type']=='candlestick'
        u=json.load(urlopen(base+'/api/view?market=futures'));assert u['equity'] is None and u['legacy_archive']['account']['trades_count']==21
        assert e.last_timestamp==STEP and f.last_timestamp==0
    finally:srv.shutdown();srv.server_close();t.join();e.close();f.close()


def test_model_failure_protects_then_restart(tmp_path,monkeypatch):
    from tb003.strategy import ModelSession
    db=tmp_path/'risk.db';e=TradingEngine(CFG,db,allow_test_orders=True);e.process(candle(0));submit(e);e.process(candle(1));fill(e)
    with monkeypatch.context() as p:
        def fail(*a):raise FloatingPointError('injected model failure')
        p.setattr(ModelSession,'advance',fail)
        assert e.process(candle(2)) is None
    s=e.snapshot();assert s['fault'] and s['count']==2 and s['portfolio']['position'] and s['portfolio']['orders']['o']['status']=='CANCELLED'
    e.close();e=TradingEngine(CFG,db,allow_test_orders=True)
    assert e.last_timestamp==2*STEP and e.fault
    assert e.process(candle(2)) is None
    assert e.process(candle(3,98,99,97,98)) is None
    assert e.snapshot()['portfolio']['position'] is None and e.snapshot()['count']==2
    assert e.repo.event('risk:180000')[1]=='risk_fill'
    assert e.process(candle(3,98,99,97,98)) is None
    with pytest.raises(GateError):e.process(candle(4))
    with pytest.raises(GateError):submit(e,order_id='blocked',time=4*STEP)
    e.close()


def test_actual_websocket_loop_reconnect_and_pre_ack(monkeypatch):
    import websockets
    data=series(24);e=TradingEngine(CFG);rest=MockREST(data,18*STEP+1);f=BybitDataFeed(e,http_get=rest,reconnect_delay=0);stop=Event();calls=[]
    class FakeWS:
        def __init__(self,messages):self.messages=iter(messages)
        async def __aenter__(self):return self
        async def __aexit__(self,*_):pass
        async def send(self,msg):assert json.loads(msg)['args']==[f.topic]
        async def recv(self):
            msg=next(self.messages)
            if isinstance(msg,Exception):raise msg
            if msg=='last':stop.set();return json.dumps(ws_payload(f,data[22]))
            return json.dumps(msg)
    def connect(url,**kwargs):
        assert url==f.ws_url and kwargs['ssl'].check_hostname
        calls.append(url)
        if len(calls)==1:return FakeWS([ws_payload(f,data[17]),{'op':'subscribe','success':True},ws_payload(f,data[18]),OSError('disconnect')])
        rest.now=22*STEP+1
        return FakeWS([{'op':'subscribe','success':True},'last'])
    monkeypatch.setattr(websockets,'connect',connect)
    asyncio.run(asyncio.wait_for(f.run(stop),timeout=10))
    assert len(calls)==2 and e.last_timestamp==22*STEP and e.snapshot()['count']==23
    e.close()


def test_fixed_horizon_report_causal(tmp_path):
    path=tmp_path/'input.csv';data=series(65)
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(data[0].as_dict()));w.writeheader();w.writerows([c.as_dict() for c in data])
    out=tmp_path/'forecast.csv';result=review(path,CFG,30,3,out,quantity=1.,costs=.1)
    assert result['eligible_holdout_rows']==32
    rows=list(csv.DictReader(out.open()));assert all(int(r['target_timestamp'])-int(r['timestamp'])==3*STEP for r in rows)
    assert float(rows[0]['actual_delta'])==data[33].close-data[30].close
    data[-1]=candle(64,999)
    with path.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(data[0].as_dict()));w.writeheader();w.writerows([c.as_dict() for c in data])
    review(path,CFG,30,3,out,quantity=1.,costs=.1)
    rows2=list(csv.DictReader(out.open()));assert rows[:-1]==rows2[:-1] and rows[-1]['predicted_delta']==rows2[-1]['predicted_delta']


def test_actual_tb001_net_and_risk_quantity_in_report(tmp_path):
    from tb003.app import config_for
    from research import expected_net,risk_quantity
    src=list(csv.DictReader((ROOT/'examples/synthetic_ohlcv.csv').open()))
    # Reflection of synthetic OHLC produces the opposite candidate without changing strategy code.
    for r in src:
        o,h,l,c=map(float,(r['open'],r['high'],r['low'],r['close']))
        r.update(open=200000-o,high=200000-l,low=200000-h,close=200000-c)
    p=tmp_path/'reflected.csv'
    with p.open('w',newline='') as f:
        w=csv.DictWriter(f,fieldnames=list(src[0]));w.writeheader();w.writerows(src)
    risk=dict(risk_fraction=.01,stop=99000.,cost_per_unit=10.,available_margin=10000.,leverage=1.,quantity_step=.0001,min_quantity=.0001,min_notional=5.,liquidity_quantity=1.)
    report=tmp_path/'out.csv';review(p,config_for('spot'),301,5,report,quantity=.01,costs=1.2,risk=risk)
    rows=list(csv.DictReader(report.open()));buys=[r for r in rows if r['candidate_signal']=='BUY']
    assert buys
    for r in buys:
        entry=float(next(c['close'] for c in src if c['timestamp']==r['timestamp']))
        assert float(r['expected_net'])==expected_net('BUY',.01,float(r['predicted_delta']),1.2)
        assert float(r['risk_quantity'])==risk_quantity(equity=10000.,entry=entry,**risk)
