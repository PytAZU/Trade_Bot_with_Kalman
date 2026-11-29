"""Lossless import of legacy simulator accounts as an immutable historical archive.
No legacy balance is represented as a newly validated ledger or a futures equity.
"""
import hashlib
import json
import sqlite3
from pathlib import Path
from .execution import D
from .models import GateError, ConflictError
from .storage import encode


def load_archive(root, db_path):
    root = Path(root)
    records = {}
    for market in ('spot', 'futures'):
        name = f'demo_trader_state_{market}.json'
        candidates = [p for p in (root / 'legacy_source' / name, root / name) if p.exists()]
        if not candidates:
            continue
        raw = candidates[0].read_bytes()
        if any(p.read_bytes() != raw for p in candidates):
            raise ConflictError(f'Conflicting legacy files: {name}')
        s = json.loads(raw)
        for k in ('balance','initial_balance','total_pnl','total_fees','leverage'):
            D(s[k])
        if s['initial_balance'] <= 0 or s['total_fees'] < 0:
            raise GateError(f'Invalid historical account: {market}')
        if s['position'] is not None or s['pending_order'] is not None:
            raise GateError(f'Legacy {market} has an open position/order; explicit reconciliation required. No silent migration.')
        if not isinstance(s['trades'], list) or s['trades_count'] != len(s['trades']):
            raise GateError(f'Invalid historical trade count: {market}')
        for t in s['trades']:
            if t['direction'] not in ('BUY','SELL') or t['exit_time'] < t['entry_time']:
                raise GateError(f'Invalid historical trade: {market}')
            for k in ('entry_price','exit_price','amount','pnl','fee'):
                D(t[k])
        records[market] = (hashlib.sha256(raw).hexdigest(), raw, s)
    db_path = Path(db_path); db_path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(db_path) as db:
        db.execute('CREATE TABLE IF NOT EXISTS legacy_accounts(market TEXT PRIMARY KEY, sha256 TEXT NOT NULL, raw BLOB NOT NULL)')
        for market, (sha, raw, _) in records.items():
            prior = db.execute('SELECT sha256,raw FROM legacy_accounts WHERE market=?',(market,)).fetchone()
            if prior is not None and prior != (sha,raw):
                raise ConflictError(f'Archived {market} differs; preserve DB and reconcile explicitly')
            db.execute('INSERT OR IGNORE INTO legacy_accounts VALUES(?,?,?)',(market,sha,raw))
        saved = dict((m, (h,b)) for m,h,b in db.execute('SELECT market,sha256,raw FROM legacy_accounts'))
        if set(saved) != set(records):
            raise ConflictError('Legacy source missing or archive market mismatch')
    return {m: dict(sha256=h, status='legacy simulation; archived, not recalculated', account=s) for m,(h,_,s) in records.items()}
