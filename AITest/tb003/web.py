"""Loopback-only, read-only research dashboard. Browser never mutates trading state."""
from http.server import BaseHTTPRequestHandler,ThreadingHTTPServer
from urllib.parse import urlsplit,parse_qs
from .storage import encode
import json
from pathlib import Path
from copy import deepcopy

ROOT=Path(__file__).resolve().parents[1]

PAGE='''<!doctype html><html lang="ru"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>TradeBot TB-003</title><style>body{font:15px system-ui;background:#101722;color:#e5eaf0;margin:24px auto;max-width:1050px;padding:0 20px}h1{font-size:26px}p{line-height:1.5}select{padding:6px;background:#233040;color:white}section{background:#182332;border:1px solid #334356;padding:16px;margin:16px 0;border-radius:9px}svg{width:100%;height:250px}pre{white-space:pre-wrap;overflow-wrap:anywhere}small{color:#adbac7}.warn{color:#f4c87d}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(150px,1fr));gap:12px}.metrics strong{display:block;font-size:22px}button{padding:6px}</style><h1>TradeBot / TB-003</h1><p class="warn">Исследовательский режим. Новые сделки и фьючерсное исполнение заблокированы.</p><label>Рынок <select id="market"><option value="spot">Spot</option><option value="futures">Futures — данные</option></select></label><section class="metrics"><div><small>Цена закрытия</small><strong id="price">—</strong></div><div><small>Kalman</small><strong id="fair">—</strong></div><div><small>Z-score</small><strong id="z">—</strong></div><div><small>Equity (вирт.)</small><strong id="equity">—</strong></div></section><section><h3>Закрытые свечи / Kalman</h3><small>Белая линия — close; голубая — Kalman. UTC.</small><svg id="chart" viewBox="0 0 900 250" role="img" aria-label="График цен"><polyline id="p1" stroke="#e5eaf0" stroke-width="2" fill="none"/><polyline id="p2" stroke="#64b5f6" stroke-width="2" fill="none"/></svg><small id="range"></small></section><section><h3>Диагностика</h3><pre id="status">Ожидание данных…</pre></section><script>
const $=x=>document.getElementById(x);let busy=false;const fmt=x=>x==null?'—':Number(x).toLocaleString('ru-RU',{maximumFractionDigits:4});
async function refresh(){if(busy)return;busy=true;try{const m=$('market').value;const r=await fetch('/api/snapshot?market='+encodeURIComponent(m),{cache:'no-store'});if(!r.ok)throw Error('HTTP '+r.status);const s=await r.json();if(m!==$('market').value)return;const b=s.bars;const last=b.at(-1);$('price').textContent=fmt(last?.candle.close);$('fair').textContent=fmt(last?.result.fair_price);$('z').textContent=fmt(last?.result.ou.z);$('equity').textContent=fmt(s.equity?.equity);$('status').textContent=JSON.stringify({market:s.market,symbol:s.symbol,feed:s.feed,count:s.count,last_timestamp_utc:s.last_timestamp==null?null:new Date(s.last_timestamp).toISOString(),warmup_complete:s.warmup_complete,entry_enabled:s.entry_enabled,fault:s.fault,model:last?.result.ou,equity:s.equity},null,2);const v=b.flatMap(x=>[x.candle.close,x.result.fair_price]);const min=Math.min(...v),max=Math.max(...v);const points=fn=>b.map((x,i)=>`${10+880*i/Math.max(1,b.length-1)},${240-230*(fn(x)-min)/(max-min||1)}`).join(' ');$('p1').setAttribute('points',points(x=>x.candle.close));$('p2').setAttribute('points',points(x=>x.result.fair_price));$('range').textContent=b.length?`${fmt(min)} – ${fmt(max)}`:'';}catch(e){$('status').textContent=String(e)}finally{busy=false}}
$('market').addEventListener('change',refresh);refresh();setInterval(refresh,2000);
</script></html>'''

class Dashboard(ThreadingHTTPServer):
    daemon_threads=False
    def __init__(self,engines,feeds=None,port=5000,*,chart_builder=None,legacy_archive=None,source="public_market_data"):
        self.engines,self.feeds,self.chart_builder=engines,feeds or {},chart_builder
        self.legacy_archive=deepcopy(legacy_archive or {})
        self.source=source
        super().__init__(('127.0.0.1',port),Handler)

class Handler(BaseHTTPRequestHandler):
    def setup(self):
        super().setup(); self.connection.settimeout(5)
    def _send(self,code,payload,ctype='application/json; charset=utf-8'):
        data=payload if isinstance(payload,bytes) else payload.encode('utf-8');self.send_response(code)
        self.send_header('Content-Type',ctype);self.send_header('Content-Length',str(len(data)))
        self.send_header('Cache-Control','no-store');self.send_header('X-Content-Type-Options','nosniff');self.send_header('X-Frame-Options','DENY')
        self.send_header('Content-Security-Policy',"default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers();self.wfile.write(data)
    def _allowed(self):
        port=self.server.server_port;hosts=(f'127.0.0.1:{port}',f'localhost:{port}')
        if self.headers.get('Host') not in hosts:return False
        origin=self.headers.get('Origin')
        return origin is None or origin in tuple('http://'+h for h in hosts)
    def do_POST(self):
        self._send(405 if self._allowed() else 403,'{"error":"read-only API"}')
    do_PUT=do_DELETE=do_PATCH=do_POST
    def do_GET(self):
        if not self._allowed(): self._send(403,'{"error":"invalid host/origin"}');return
        path=urlsplit(self.path)
        if path.path=='/':
            template=ROOT/'templates'/'index.html'
            self._send(200,template.read_text(encoding='utf-8') if template.is_file() and self.server.chart_builder else PAGE,'text/html; charset=utf-8');return
        if path.path=='/assets/plotly.min.js':
            import plotly
            asset=Path(plotly.__file__).parent/'package_data'/'plotly.min.js'
            if not asset.is_file():self._send(404,'{"error":"Plotly asset missing"}');return
            self._send(200,asset.read_bytes(),'application/javascript; charset=utf-8');return
        if path.path not in ('/api/snapshot','/api/chart_json','/api/view','/api/status','/api/stats'):
            self._send(404,'{"error":"not found"}');return
        market=parse_qs(path.query).get('market',['spot'])[0]
        if market not in self.server.engines:self._send(404,'{"error":"market unavailable"}');return
        s=self.server.engines[market].snapshot(); feed=self.server.feeds.get(market)
        s['feed']=dict(connected=feed.connected,last_error=feed.last_error,ticker=deepcopy(getattr(feed,'ticker',None))) if feed is not None else dict(connected=False,last_error=None,ticker=None)
        s['legacy_archive']=self.server.legacy_archive.get(market)
        s['source']=self.server.source
        if path.path=='/api/status':
            self._send(200,encode(dict(market_mode=market,leverage=1 if market=='spot' else None,is_connected=s['feed']['connected'],candles_count=s['count'],entry_enabled=False,fault=s['fault'])));return
        if path.path=='/api/stats':
            self._send(200,encode(s['feed']));return
        if path.path in ('/api/chart_json','/api/view'):
            builder=self.server.chart_builder
            if builder is None:self._send(503,'{"error":"legacy ChartBuilder unavailable"}');return
            # Plotly runs after releasing the engine lock, using an immutable copy.
            b=s['bars']; fig=builder.build_chart([x['candle'] for x in b],s['symbol'],str(s['interval_minutes']),kalman_estimates=[x['result']['fair_price'] for x in b],z_history=[x['result']['ou']['z'] for x in b])
            if fig:
                chart=json.loads(fig);chart['layout']['title']['text']=f"{s['symbol']} • {market.upper()} • {s['interval_minutes']} min • {'offline replay' if s['source']=='offline_preview' else 'closed candles'}"
                fig=encode(chart)
            if path.path=='/api/chart_json':self._send(200,fig or 'null');return
            s['chart_json']=fig
        self._send(200,encode(s))
    def log_message(self,*args):pass
