"""Stage only hashed public formula metadata and an isolated numerical reference runtime.

This does not import Winter, evaluate factors, read performance or copy any private run.
"""
from __future__ import annotations
import json, os, shutil, gzip, hashlib
from pathlib import Path

PIN='ae85d152b7a4cbfc6a49564290ea8e73dc76de88afc58c8c66c5928d27def5b6'
PACKAGES=('numpy','scipy','pandas','statsmodels','patsy','dateutil','tzdata','packaging','pytz')
INFO=PACKAGES+('python_dateutil',)
def _ignore(path,names):
    result=set()
    for k in names:
        p=Path(path)/k
        if k in ('__pycache__','tests','benchmarks','examples') or p.suffix.lower() in ('.pyc','.pem','.key','.pth','.log','.sqlite3','.db'):
            result.add(k)
        elif p.is_symlink() or getattr(p,'is_junction',lambda:False)():
            raise ValueError('Unexpected link in numerical dependency')
    return result

def stage_science(root:Path,copy_root:Path):
    if os.name!='nt':raise ValueError('The independent numerical worker uses Windows CPython 3.12')
    f=copy_root/'tests/fixtures/phase7-public-catalog.json.gz'
    with gzip.open(f,'rb') as stream:doc=stream.read(4_000_001)
    if len(doc)>4_000_000 or hashlib.sha256(doc).hexdigest()!=PIN:
        raise ValueError('Unexpected public catalog')
    target=copy_root/'engine/memory_training/private/quant_factor_lab/test_reference'
    target.mkdir(parents=True,exist_ok=False)
    (target/'catalog.json').write_bytes(b'{"body":'+doc+b'}')
    src=(root/'engine/.venv-gsquant').resolve(strict=True)
    dst=copy_root/'engine/.venv-gsquant'
    if not src.is_relative_to(root.resolve()) or dst.exists():raise ValueError('Reference environment path')
    config=dict(kv.split(' = ',1) for kv in (src/'pyvenv.cfg').read_text(encoding='utf-8').splitlines() if ' = ' in kv)
    if not config['version'].startswith('3.12.') or not Path(config['home']).is_absolute():raise ValueError('Require CPython 3.12')
    (dst/'Scripts').mkdir(parents=True)
    (dst/'pyvenv.cfg').write_text('home = '+config['home']+'\ninclude-system-site-packages = false\nversion = '+config['version']+'\n',encoding='utf-8')
    exe=src/'Scripts/python.exe'
    if exe.resolve()!=exe:raise ValueError('Unexpected interpreter link')
    shutil.copyfile(exe,dst/'Scripts/python.exe')
    dep=src/'Lib/site-packages'
    include=dst/'Lib/site-packages'
    include.mkdir(parents=True)
    versions=[]
    for p in sorted(dep.iterdir()):
        info=p.name.endswith('.dist-info') and p.name.split('-')[0] in INFO
        if not info and p.name not in PACKAGES and p.name not in [x+'.libs' for x in PACKAGES]:continue
        if p.resolve()!=p or not p.is_dir():raise ValueError('Dependency type')
        if info:versions.append(p.name)
        shutil.copytree(p,include/p.name,ignore=_ignore)
    if not all((include/k).is_dir() for k in PACKAGES[:6]):raise ValueError('Incomplete reference runtime')
    return {'packages':versions,'catalog':PIN,'python':config['version']}
