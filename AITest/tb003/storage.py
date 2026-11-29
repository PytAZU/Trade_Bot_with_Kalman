"""Single writer per database; candle, signal and account state commit atomically."""
import sqlite3, json, hashlib
from contextlib import contextmanager
from pathlib import Path
from dataclasses import asdict
from .models import Candle, ConflictError

SCHEMA_VERSION=1

def encode(obj): return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':'),allow_nan=False)

def identity(config, test_orders):
    from importlib.metadata import version
    import kalman_filter, ou_mean_reversion, demo_safety, research
    libs={n:version(n) for n in ('numpy','scipy','statsmodels')}
    hashes={m.__name__:hashlib.sha256(Path(m.__file__).read_bytes()).hexdigest() for m in (kalman_filter,ou_mean_reversion,demo_safety,research)}
    # Check the engine itself, not just the mathematical patch.
    hashes.update({p.name:hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(Path(__file__).parent.glob('*.py'))})
    return encode(dict(schema=SCHEMA_VERSION,config=asdict(config),test_orders=test_orders,libs=libs,hashes=hashes))

class Repository:
    def __init__(self,path,config,test_orders=False):
        if str(path)!=':memory:': Path(path).parent.mkdir(parents=True,exist_ok=True)
        self.db=sqlite3.connect(str(path),timeout=5,check_same_thread=False,isolation_level=None)
        try:
            self.db.execute('PRAGMA busy_timeout=5000')
            self.db.execute('PRAGMA journal_mode=WAL')
            self.db.execute('PRAGMA synchronous=FULL')
            self.db.execute('PRAGMA foreign_keys=ON')
            self.db.executescript('''
            CREATE TABLE IF NOT EXISTS metadata (id INTEGER PRIMARY KEY CHECK(id=1), identity TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS candles (timestamp INTEGER PRIMARY KEY, payload TEXT NOT NULL, phase TEXT NOT NULL CHECK(phase IN ('warmup','stream')), result TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS account (id INTEGER PRIMARY KEY CHECK(id=1), payload TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS events (id TEXT PRIMARY KEY, timestamp INTEGER NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL);
            ''')
            ident=identity(config,test_orders)
            with self.transaction():
                row=self.db.execute('SELECT identity FROM metadata WHERE id=1').fetchone()
                if row is None: self.db.execute('INSERT INTO metadata VALUES(1,?)',(ident,))
                elif row[0]!=ident: raise ConflictError('DB belongs to different code/config/dependencies; use a fresh DB or explicit migration')
            if self.db.execute('PRAGMA quick_check').fetchone()[0]!='ok': raise ConflictError('SQLite integrity check failed')
        except BaseException:
            self.db.close(); raise
    @contextmanager
    def transaction(self):
        self.db.execute('BEGIN IMMEDIATE')
        try:
            yield
            self.db.execute('COMMIT')
        except BaseException:
            if self.db.in_transaction: self.db.execute('ROLLBACK')
            raise
    def candle(self,ts):
        row=self.db.execute('SELECT payload FROM candles WHERE timestamp=?',(ts,)).fetchone()
        return Candle.from_dict(json.loads(row[0])) if row else None
    def last_timestamp(self): return self.db.execute('SELECT max(timestamp) FROM candles').fetchone()[0]
    def history(self):
        for p,phase,r in self.db.execute('SELECT payload,phase,result FROM candles ORDER BY timestamp'):
            yield Candle.from_dict(json.loads(p)),phase,json.loads(r)
    def state(self):
        row=self.db.execute('SELECT payload FROM account WHERE id=1').fetchone()
        return json.loads(row[0]) if row else None
    def put_state(self,state):
        self.db.execute('INSERT INTO account VALUES(1,?) ON CONFLICT(id) DO UPDATE SET payload=excluded.payload',(encode(state),))
    def put_candle(self,candle,phase,result):
        self.db.execute('INSERT INTO candles VALUES(?,?,?,?)',(candle.timestamp,encode(candle.as_dict()),phase,encode(result)))
    def event(self,event_id):
        row=self.db.execute('SELECT timestamp,kind,payload FROM events WHERE id=?',(event_id,)).fetchone()
        return (row[0],row[1],json.loads(row[2])) if row else None
    def put_event(self,event_id,timestamp,kind,payload):
        self.db.execute('INSERT INTO events VALUES(?,?,?,?)',(event_id,timestamp,kind,encode(payload)))
    def close(self): self.db.close()
