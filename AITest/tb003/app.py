"""Entry point of TB-003; never imports legacy collector/trader/web server."""
import argparse,asyncio,csv,json,logging,signal,threading
from pathlib import Path
from .models import EngineConfig,GateError
from .engine import TradingEngine
from .feeds import HistoricalDataFeed,BybitDataFeed
from .storage import encode
from .web import Dashboard
from .legacy import load_archive

def config_for(market):
    try: from config import Config
    except ModuleNotFoundError as e:
        if e.name!='config':raise
        return EngineConfig(market=market)
    c=Config()
    if c.KALMAN_DELTA_T!=c.OU_DELTA_T:raise ValueError('Kalman and OU time units differ; mathematical approval required')
    return EngineConfig(market=market,symbol=c.SYMBOL,interval_minutes=c.TIMEFRAME,q_level=c.KALMAN_Q_LEVEL,q_trend=c.KALMAN_Q_TREND,r=c.KALMAN_R,delta_t=c.KALMAN_DELTA_T,ou_window=c.OU_WINDOW,ou_min_obs=c.OU_MIN_OBS,entry_z=c.OU_ENTRY_Z,exit_z=c.OU_EXIT_Z,stop_z=c.OU_STOP_Z,display_count=c.MAX_CANDLES,kalman_warmup=getattr(c,'TB003_KALMAN_WARMUP',100),initial_balance=str(c.DEMO_INITIAL_BALANCE),max_holding_period=c.DEMO_MAX_POSITION_MINUTES/c.TIMEFRAME*c.OU_DELTA_T if c.DEMO_MAX_POSITION_MINUTES>0 else 60.,price_stop_pct=c.DEMO_PRICE_STOP_PCT,price_trailing_pct=c.DEMO_PRICE_TRAILING_PCT,trailing_activation_z=c.DEMO_TRAILING_ACTIVATION_Z,trailing_reversal_z=c.DEMO_TRAILING_REVERSAL_Z,max_position_minutes=c.DEMO_MAX_POSITION_MINUTES,taker_fee=str(c.DEMO_FEE_RATE_TAKER),maker_fee=str(c.DEMO_FEE_RATE_MAKER),slippage=str(c.DEMO_SLIPPAGE),spread=str(getattr(c,'TB003_SPREAD',0)))

def check_legacy_ack(root,ack):
    paths=list(Path(root).glob('demo_trader_state*.json'))+list((Path(root)/'legacy_source').glob('demo_trader_state*.json'))
    if paths and not ack:
        raise GateError('Legacy JSON exists. No automatic migration. Preserve original account and explicitly use --new-research-account for a separate empty virtual account.')

def optional_chart_builder():
    try:
        from chart_builder import ChartBuilder
        from config import Config
    except ModuleNotFoundError as e:
        if e.name in ('chart_builder','config','plotly'):return None
        raise
    return ChartBuilder(Config())

def write_report(engine,path):
    path=Path(path);path.parent.mkdir(parents=True,exist_ok=True)
    # Export derived observations, not a PnL proof; UTC timestamps, explicit phases.
    with path.open('w',encoding='utf-8',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=['timestamp','phase','close','fair_price','spread','z','ready','candidate_signal','entry_enabled','equity','drawdown'])
        writer.writeheader()
        for c,phase,row in engine.repo.history():
            m=row['model'];writer.writerow(dict(timestamp=c.timestamp,phase=phase,close=c.close,fair_price=m['fair_price'],spread=m['spread'],z=m['ou']['z'],ready=m['ou']['ready'],candidate_signal=m['candidate_signal'],entry_enabled=False,equity=row['equity']['equity'],drawdown=row['equity']['drawdown']))

def run_demo(args):
    archive=load_archive(Path(__file__).resolve().parents[1],Path(args.db_dir)/'legacy_archive.sqlite3')
    # Both ledgers are explicitly separate. Never import an open legacy position.
    if archive: print('Legacy accounts archived read-only; new research account is separate.',flush=True)
    stop=threading.Event(); engines={};feeds={};threads=[];server=None
    try:
        for market in ('spot','futures'):
            cfg=config_for(market); engines[market]=TradingEngine(cfg,Path(args.db_dir)/f'{market}.sqlite3');feeds[market]=BybitDataFeed(engines[market])
        server=Dashboard(engines,feeds,args.port,chart_builder=optional_chart_builder(),legacy_archive=archive);server.timeout=.5
        for market,feed in feeds.items():
            t=threading.Thread(target=lambda f=feed:asyncio.run(f.run(stop)),name=f'feed-{market}');t.start();threads.append(t)
        def handle(*_):stop.set()
        signal.signal(signal.SIGINT,handle);signal.signal(signal.SIGTERM,handle)
        print(f'TB-003 research dashboard: http://127.0.0.1:{server.server_port}/',flush=True)
        while not stop.is_set():server.handle_request()
    finally:
        stop.set()
        if server is not None:server.server_close()
        for t in threads:t.join()
        for e in engines.values():e.close()

def run_preview(args):
    """Offline UI preview from supplied CSV, no requests to Bybit and no fills."""
    import tempfile
    with tempfile.TemporaryDirectory(prefix='tb003-preview-') as tmp:
        archive=load_archive(Path(__file__).resolve().parents[1],Path(tmp)/'archive.sqlite3')
        engines={m:TradingEngine(config_for(m)) for m in ('spot','futures')}
        stop=threading.Event();server=None
        try:
            HistoricalDataFeed.from_csv(args.csv).run(engines['spot'])
            server=Dashboard(engines,port=args.port,chart_builder=optional_chart_builder(),legacy_archive=archive,source="offline_preview");server.timeout=.5
            signal.signal(signal.SIGINT,lambda *_:stop.set());signal.signal(signal.SIGTERM,lambda *_:stop.set())
            print(f'OFFLINE PREVIEW: http://127.0.0.1:{server.server_port}/',flush=True)
            while not stop.is_set():server.handle_request()
        finally:
            if server is not None:server.server_close()
            for engine in engines.values():engine.close()

def main(argv=None):
    p=argparse.ArgumentParser(description='TradeBot TB-003: research only; no new orders or Futures backtest')
    sp=p.add_subparsers(dest='mode',required=True)
    demo=sp.add_parser('demo',help='public Spot and Futures market data, entries blocked')
    demo.add_argument('--db-dir',default='tb003_state/demo');demo.add_argument('--port',type=int,default=5000);demo.add_argument('--new-research-account',action='store_true',help='deprecated compatibility flag; legacy accounts always archived separately')
    replay=sp.add_parser('replay',help='Spot model replay, no strategy fills')
    replay.add_argument('--csv',required=True);replay.add_argument('--db',default='tb003_state/replay.sqlite3');replay.add_argument('--report',default='tb003_state/replay.csv');replay.add_argument('--market',choices=['spot'],default='spot')
    cal=sp.add_parser('calibrate',help='offline candidate, not applied');cal.add_argument('--csv',required=True);cal.add_argument('--train-count',type=int,required=True);cal.add_argument('--output',required=True);cal.add_argument('--maxiter',type=int,default=100)
    rev=sp.add_parser('evaluate',help='fixed-horizon causal Spot research report, not a trading backtest')
    rev.add_argument('--csv',required=True);rev.add_argument('--train-count',type=int,required=True);rev.add_argument('--horizon',type=int,required=True);rev.add_argument('--output',required=True);rev.add_argument('--quantity',type=float);rev.add_argument('--costs',type=float);rev.add_argument('--risk-json',help='explicit risk_quantity arguments other than equity and entry')
    validation=sp.add_parser('validate-strategy',help='TB004 offline walk-forward diagnostic; no final holdout or trades')
    validation.add_argument('--csv',required=True);validation.add_argument('--output',required=True)
    validation.add_argument('--train',type=int,required=True);validation.add_argument('--test',type=int,required=True)
    validation.add_argument('--horizon',type=int,required=True);validation.add_argument('--final-holdout',type=int,required=True)
    validation.add_argument('--window',type=int,choices=[200,500,1000],default=500)
    validation.add_argument('--block',type=int,default=10);validation.add_argument('--cost-rate',type=float,default=.0014)
    validation.add_argument('--calibrate',action='store_true')
    preview=sp.add_parser('preview',help='offline UI with Spot CSV; Futures archive only')
    preview.add_argument('--csv',default='examples/synthetic_ohlcv.csv');preview.add_argument('--port',type=int,default=5000)
    import sys
    if argv is None:argv=sys.argv[1:]
    if not argv:argv=['demo']
    a=p.parse_args(argv);logging.basicConfig(level=logging.INFO,format='%(asctime)s %(levelname)s %(name)s %(message)s')
    if a.mode=='demo':run_demo(a)
    elif a.mode=='preview':run_preview(a)
    elif a.mode=='evaluate':
        from .forecast_review import review
        risk=json.loads(Path(a.risk_json).read_text(encoding='utf-8')) if a.risk_json else None
        print(encode(review(a.csv,config_for('spot'),a.train_count,a.horizon,a.output,quantity=a.quantity,costs=a.costs,risk=risk)))
    elif a.mode=='validate-strategy':
        from dataclasses import replace
        from .validation import validate
        cfg=replace(config_for('spot'),ou_window=a.window,ou_min_obs=a.window)
        report=validate(a.csv,cfg,a.train,a.test,a.horizon,a.final_holdout,a.output,calibrate=a.calibrate,block=a.block,cost_rate=a.cost_rate)
        print(encode({k:v for k,v in report.items() if k!='rows'}))
    elif a.mode=='calibrate':
        from .research_tools import calibration_candidate
        print(encode(calibration_candidate(a.csv,config_for('spot'),a.train_count,a.output,a.maxiter)))
    else:
        engine=TradingEngine(config_for('spot'),a.db)
        try:
            rows=HistoricalDataFeed.from_csv(a.csv).run(engine);write_report(engine,a.report)
            print(encode(dict(new_bars=len(rows),total_bars=engine.snapshot()['count'],entries_enabled=False,report=str(a.report))))
        finally:engine.close()

if __name__=='__main__':main()
