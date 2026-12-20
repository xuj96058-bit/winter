"""Admit by historical identity and use, never by return, completeness or survival."""
from __future__ import annotations
from pathlib import Path
import json, os, re, subprocess, tempfile
from collections import Counter
import pandas as pd
import runtime
from ..alpha_lab import protocol, service, hub, identity, registry
from ..alpha_lab.hub_io import Snapshot
from ..continuous import samples
from ..strategy_rsi import journal
from .breadth_reader import LO, HI
from .boundary import require, db_file
from . import campaign

def project(rid='conflicts'):
    require(os.environ.get('WINTER_ISOLATED_TEST')!='1','測試環境不可開啟正式資料')
    db_file()
    exe=runtime.ROOT/'engine/.venv-market/Scripts/python.exe'
    script=Path(__file__).with_name('breadth_reader.py')
    env={k:v for k,v in os.environ.items() if k.upper() in {'WINDIR','SYSTEMROOT','TEMP','TMP','PATH','SYSTEMDRIVE'}}
    env.update(OPENBLAS_NUM_THREADS='1',OMP_NUM_THREADS='1',MKL_NUM_THREADS='1',PYTHONUTF8='1')
    with tempfile.TemporaryDirectory(prefix='winter-cohort-') as tmp:
        p=subprocess.run([str(exe),'-I','-B','-X','utf8',str(script),rid],env=env,cwd=tmp,capture_output=True,
            timeout=120,creationflags=getattr(subprocess,'CREATE_NO_WINDOW',0))
        require(p.returncode==0,'投影失敗 '+p.stderr.decode('utf8','replace')[-350:])
        files=['aliases'] if rid=='conflicts' else ['industry','vol','rates','extra']
        return {k:pd.read_parquet(Path(tmp)/(k+'.parquet')) for k in files}
def aliases(base,extra):
    unions={k:set(v) for k,v in base.items()}
    for a,b in [*extra,('YHOO','AABA')]:
        if not isinstance(a,str) or not isinstance(b,str):continue
        keys=identity.keys(a,{})|identity.keys(re.sub(r'-[0-9]{6}$','',b),{})
        joined=set(keys)
        for key in keys:joined.update(unions.get(key,()))
        for key in joined:unions[key]=joined
    return {k:frozenset(v) for k,v in unions.items()}
def quarantine():
    witness=set()
    with registry.db() as a:
        for row in a.execute("""select signature,body from protocols where json_type(body,'$.witness') is not null"""):
            doc=json.loads(row[1])
            require(protocol.digest(doc)==row[0] and type(doc['witness']) is list,'保留名單不符')
            witness.update(doc['witness'])
    require(witness,'未找到歷史保留樣本')
    return sorted(witness)
def keys(names,aliases):
    return set().union(*(identity.keys(s,aliases) for s in names))
def exclude_new(k):
    return int(protocol.digest(['winter-fixed-2026-reserve',min(k)])[:12],16)%5==0
def select(available,links,history,witness):
    prior=keys([x['symbol'] for x in history if x['role'] in protocol.ALLOW],links)
    blocked=keys([x['symbol'] for x in history if x['role'] not in protocol.ALLOW and x['lo']<=HI and x['hi']>=LO],links)
    sealed=keys(witness,links)
    ambiguous=keys(['AABA','YHOO'],links)
    marks=Counter()
    selected=[]
    for s in sorted(set(available)):
        k=identity.keys(s,links)
        if not k:marks['invalid']+=1
        elif k&sealed:marks['historical_witness']+=1
        elif k&blocked:marks['locked_or_nondev']+=1
        elif k&ambiguous:marks['identifier_conflict']+=1
        elif not k&prior and exclude_new(k):marks['unused_buffer']+=1
        else:
            selected.append(s)
            marks['already_researched' if k&prior else 'new_dev']+=1
    debit=sorted(keys(selected,links))
    require(not set(debit)&(sealed|blocked|ambiguous) and len(available)==sum(marks.values()),'股票身份隔離錯誤')
    return dict(symbols=selected,debits=debit,counts=dict(marks),universe=len(available),prior_witness_count=len(witness),
        conflicts=protocol.digest(sorted(sealed|blocked|ambiguous)),selection=protocol.digest(selected))
def preflight():
    root=service.market_root()
    src=Snapshot(root)
    names=hub.admissions(root,LO,HI)
    links=aliases(identity.aliases(root,LO,HI),project()['aliases'].itertuples(index=False,name=None))
    witness=quarantine()
    result=select(names,links,samples.snapshot(),witness)
    require(100<=len(result['symbols'])<=1024,'可用股票數目不符')
    return result,names,links,src.version
def reserve(run,pre):
    result,names,links,version=pre
    require(run.signed['design']['admissions']==result,'股票池有變')
    root=service.market_root()
    src=Snapshot(root,run.tick)
    require(src.version==version==run.signed['design']['market_hub'],'快照已更新')
    witness=quarantine()
    with journal.connection() as db:
        db.execute('begin immediate')
        samples.sync(db)
        review=select(names,links,samples.rows(db),witness)
        require(review==result,'樣本用途自登記後有變')
        for k in result['debits']:samples._append(db,run.rid,k,LO,HI,'alpha_dev')
        ids=[r[0] for r in db.execute("select symbol from a3_external where run=? and lo=? and hi=? and role='alpha_dev' order by symbol",
                                     (run.rid,LO,HI))]
        require(ids==result['debits'],'登記與實際身份不同')
    run.names=result['symbols']
    run.src=src
    run.cal=protocol.dates(root,run.signed['config'])
    require(len(run.cal)*len(run.names)<=4_000_000,'超過證券日上限')
    run.boundary=dict(witness_quotes=0,independent_quotes=0,debits=len(ids),development_symbols=len(run.names),
        day_lo=LO,day_hi=HI,selection=result['selection'],excluded_names=len(names)-len(run.names),reserve='hash20pct_of_unused',
        linked_witnesses=result['prior_witness_count'],rule='no_crosswindow_witness_or_overlapping_protected_roles')
    run.note(.07,'已逐一核實保留用途、歷史別名和部門樣本帳')
    return project(run.rid)
if __name__=='__main__':
    import runtime
    runtime.configure()
    result,_,_,_=preflight()
    print({k:v for k,v in result.items() if k not in ('symbols','debits')},len(result['symbols']))
