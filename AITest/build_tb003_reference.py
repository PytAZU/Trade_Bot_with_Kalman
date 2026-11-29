"""Assemble the pinned original repository and TB-003 in a NEW output directory.
Original source is never modified. GitHub is accessed only if --github is chosen.
"""
import argparse,ast,hashlib,json,os,shutil,subprocess,tempfile,zipfile
from pathlib import Path,PurePosixPath
from TB001_patch.apply import blob_hash,apply as apply_tb001

HERE=Path(__file__).resolve().parent
MANIFEST=json.loads((HERE/'base_manifest.json').read_text(encoding='utf-8'))

def verify_base(root,manifest=MANIFEST):
    root=Path(root).resolve();verified={}
    for name,expected in manifest['source_blobs'].items():
        p=root/name
        if not p.is_file() or p.is_symlink():raise RuntimeError(f'Missing/non-regular base source: {name}')
        b=p.read_bytes();actual=blob_hash(b)
        if actual!=expected and blob_hash(b.replace(b'\r\n',b'\n'))!=expected:raise RuntimeError(f'Unexpected Git blob: {name} ({actual}); no files modified')
        verified[name]=expected
    return verified

def safe_extract(path,dest):
    with zipfile.ZipFile(path) as z:
        total=0
        for i in z.infolist():
            p=PurePosixPath(i.filename)
            if p.is_absolute() or '..' in p.parts or '\\' in i.filename or ':' in i.filename or (i.external_attr>>16)&0o170000==0o120000:raise RuntimeError('unsafe archive member')
            total+=i.file_size
            if total>100*1024*1024:raise RuntimeError('archive exceeds safety limit')
        z.extractall(dest)
    roots=[p for p in Path(dest).iterdir() if p.is_dir() and (p/'config.py').exists()]
    if (Path(dest)/'config.py').exists():return Path(dest)
    if len(roots)!=1:raise RuntimeError('cannot locate unique project root')
    return roots[0]

def harden_config(source):
    tree=ast.parse(source);lines=source.splitlines(keepends=True)
    cls=next(n for n in tree.body if isinstance(n,ast.ClassDef) and n.name=='Config')
    edits=[]
    for n in cls.body:
        if isinstance(n,ast.Assign) and any(isinstance(t,ast.Name) and t.id in ('FLASK_HOST','SECRET_KEY') for t in n.targets):
            name=n.targets[0].id
            replacement='    FLASK_HOST = "127.0.0.1"\n' if name=='FLASK_HOST' else '    SECRET_KEY = os.urandom(32).hex()\n'
            edits.append((n.lineno,n.end_lineno,replacement))
        if isinstance(n,ast.FunctionDef) and n.name=='create_ssl_context':
            edits.append((n.lineno,n.end_lineno,'    def create_ssl_context():\n        return ssl.create_default_context(cafile=certifi.where())\n'))
    if len(edits)!=3:raise RuntimeError('legacy Config shape changed')
    for a,b,replacement in sorted(edits,reverse=True):lines[a-1:b]=[replacement]
    result=''.join(lines);ast.parse(result);return result

def build(source,out,manifest=MANIFEST):
    source=Path(source).resolve();out=Path(out).resolve()
    if out.exists() or source==out or source in out.parents:raise RuntimeError('Output must be a new directory outside source tree')
    verified=verify_base(source,manifest)
    out.parent.mkdir(parents=True,exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='tb003-build-',dir=out.parent) as temp:
        root=Path(temp)/'project';root.mkdir()
        legacy=root/'legacy_source';legacy.mkdir()
        for name in list(verified)+manifest['mutable_state_files']:
            src=source/name
            if not src.exists():continue
            if not src.is_file() or src.is_symlink():raise RuntimeError(f'unsafe source member {name}')
            dest=legacy/name;dest.parent.mkdir(parents=True,exist_ok=True);shutil.copyfile(src,dest)
        # Run original TB-001 installer against the verified reference copy; originals retained in tb001_original.
        apply_tb001(legacy,True)
        (legacy/'main.py').rename(legacy/'main.py.reference')
        (legacy/'DO_NOT_RUN.txt').write_text('Архив исходников для сравнения. Старое приложение содержит прежние риски. Не запускать. Запускайте main.py из корня TB-003.\n',encoding='utf-8')
        for name in ('tb003','TB001_patch','tests','examples','base_reference'):
            if (HERE/name).exists():shutil.copytree(HERE/name,root/name,ignore=shutil.ignore_patterns('__pycache__','.pytest_cache','*.pyc'))
        for name in ('main.py','kalman_filter.py','ou_mean_reversion.py','demo_safety.py','research.py','requirements.txt','requirements-test.txt','pytest.ini','README_RU.md','TB003_REPORT.md','test_results.txt','environment.txt','base_manifest.json','build_tb003.py'):
            if (HERE/name).exists():shutil.copyfile(HERE/name,root/name)
        # Verify exactly the same mathematics as the applied overlay.
        for name in ('kalman_filter.py','ou_mean_reversion.py','demo_safety.py','research.py'):
            if (root/name).read_bytes()!=(legacy/name).read_bytes():raise RuntimeError(f'TB001 mismatch: {name}')
        (root/'config.py').write_text(harden_config((legacy/'config.py').read_text(encoding='utf-8')),encoding='utf-8')
        shutil.copyfile(legacy/'chart_builder.py',root/'chart_builder.py')
        (root/'BUILD_PROVENANCE.json').write_text(json.dumps(dict(repository=manifest['repository'],commit=manifest['commit'],verified_source_blobs=verified,legacy_account_migrated=False,legacy_reference='legacy_source',status='assembled; run local tests before use'),ensure_ascii=False,indent=2),encoding='utf-8')
        for p in root.glob('*.py'):compile(p.read_bytes(),str(p),'exec')
        for p in (root/'tb003').glob('*.py'):compile(p.read_bytes(),str(p),'exec')
        os.replace(root,out)
    return out

def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    source=p.add_mutually_exclusive_group(required=True);source.add_argument('--source',help='Original extracted directory or original ZIP');source.add_argument('--github',action='store_true',help='Clone the pinned GitHub commit using local Git credentials')
    p.add_argument('--output',required=True);p.add_argument('--zip',action='store_true',help='Also produce OUTPUT.zip');a=p.parse_args(argv)
    out=Path(a.output).resolve()
    if out.exists() or (a.zip and Path(str(out)+'.zip').exists()):p.error('output already exists')
    with tempfile.TemporaryDirectory(prefix='tb003-base-') as temp:
        if a.github:
            repo=Path(temp)/'source';subprocess.run(['git','clone','--no-checkout',f'https://github.com/{MANIFEST["repository"]}.git',str(repo)],check=True)
            subprocess.run(['git','-C',str(repo),'checkout','--detach',MANIFEST['commit']],check=True)
        else:
            repo=Path(a.source).resolve()
            if repo.is_file():repo=safe_extract(repo,Path(temp)/'unzip')
        build(repo,out)
    if a.zip:shutil.make_archive(str(out),'zip',out.parent,out.name)
    print('Assembled:',out);print('Run: python -m pip install -r requirements-test.txt && python -m pytest -q')

if __name__=='__main__':main()
