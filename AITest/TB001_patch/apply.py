"""Apply partial changes to a COPY of the known original TradeBot repository.
Checks Git blob hashes before modifying files. No network or exchange access.
"""
import argparse, hashlib, pathlib, shutil, ast, sys

BASE={
 'kalman_filter.py':'5e6a2fa93351fb6aa345889b21d111f88bfe6ec4',
 'ou_mean_reversion.py':'477983b4d9ce7cc43d441ea55fc6443675f6b0fb',
 'demo_trader.py':'8c45e2327e11ec34b1e26df4328d040f33678897',
}
HERE=pathlib.Path(__file__).resolve().parent

def blob_hash(data):
    return hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()

def patch_demo(source):
    tree=ast.parse(source)
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='DemoTrader')
    methods={n.name:n for n in cls.body if isinstance(n,ast.FunctionDef)}
    lines=source.splitlines(keepends=True)
    for name,target in sorted([('update','update'),('_manage_position','manage_position')],key=lambda p:methods[p[0]].lineno,reverse=True):
        node=methods[name]
        args='self, candle, ou_status, timestamp'
        lines[node.lineno-1:node.end_lineno]=[f'    def {name}({args}):\n',f'        from demo_safety import {target}\n',f'        return {target}({args})\n']
    result=''.join(lines)
    ast.parse(result)
    return result

def apply(root, confirm=False):
    root=pathlib.Path(root).resolve()
    for name,expected in BASE.items():
        data=(root/name).read_bytes()
        # Permit CRLF checkout only when LF normalization matches actual Git blob.
        if blob_hash(data)!=expected and blob_hash(data.replace(b'\r\n',b'\n'))!=expected:
            raise RuntimeError(f'{name}: unexpected Git blob, no changes applied')
    backup=root/'tb001_original'
    if backup.exists(): raise RuntimeError('Backup already exists; use a fresh copy')
    out={name:(HERE/name).read_bytes() for name in ('kalman_filter.py','ou_mean_reversion.py','research.py','demo_safety.py')}
    out['demo_trader.py']=patch_demo((root/'demo_trader.py').read_text(encoding='utf-8')).encode('utf-8')
    for name in ('research.py','demo_safety.py'):
        if (root/name).exists(): raise RuntimeError(f'Will not overwrite {name}')
    req=root/'requirements.txt'
    original=req.read_bytes() if req.exists() else b''
    out['requirements.txt']=original+b'\nscipy>=1.11\nstatsmodels>=0.14\n'
    for name,data in out.items():
        if name.endswith('.py'): compile(data,name,'exec')
    print('Base verified. Planned files:', ', '.join(out))
    if not confirm: return
    backup.mkdir()
    for name in out:
        if (root/name).exists(): shutil.copy2(root/name,backup/name)
    for name,data in out.items(): (root/name).write_bytes(data)
    print('Applied partial research overlay. NEW DEMO ENTRIES DISABLED. Backup:',backup)

if __name__=='__main__':
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('root');p.add_argument('--apply',action='store_true')
    a=p.parse_args();apply(a.root,a.apply)
