"""Forensic cash and clock check of the archived Alpha Lab 8.1 / 8.2 source and current engine.

Only signed archived development code may be restored temporarily. No dispatch,
independent routine, witness evaluation, current trading account or remote I/O.
"""
from __future__ import annotations
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace
import json,sys,os,math,shutil,tempfile,hashlib,importlib,types,gzip
import pandas as pd
import numpy as np
from ..alpha_lab import study,learning,registry,replay,protocol
from . import heritage as old
from .boundary import require,registered,latest,artifact,sha,fingerprint
KIND='fusion_forensic'
MODULES=old.MODULES+['forensic']
ARCHIVES={'original81':'8aa24e5b17d3659810df3bfc5820d996219a4502b4404effec780b4798e2fb0d',
          'original82':'b9b93ac69ca7173ad702dfd7f7b90e192ee32cf015cf8aff002f4fd18fa5da09'}
EXTRA=('quant_science/estimators.py','quant_science/algebra.py','continuous/samples.py',
       'lab_data_sources.py','lab_data_calendar.py','quant_statistics.py')
DESIGN=dict(versions=ARCHIVES,contract='old ledger replay only, never a current deployment or a return estimate',
    data='use same authorized members, no protected observations. Replay never computes a witness score.',
    accounting='v8.1 same-open proceeds and slots; 8.2 and later only pre-existing purchasing power',
    indices='reserve inert empty array slots to preserve historical numeric stock indices and dense daily event ordinals',
    order_limit='sparse breakout includes skipped event ordinals that are unknowable without sealed data. Reconcile by daily values instead.',
    verification='separate metrics, original digest of equity, order digest, cost stress and numerical curve at 1e-8',
    model_selection=False)
def checked_files(folder,version):
    root=Path(study.__file__).resolve().parent.parent
    folder=folder.resolve()
    source=folder/'winter_agents/alpha_lab'
    files={q.name:q for q in source.glob('*.py') if q.name not in ('ui.py','ui_report.py')}
    for name in EXTRA+(('continuous/alpha_exchange.py',) if version=='original82' else ()):
        path=folder/'winter_agents'/name
        files[name]=path if path.is_file() else root/name
    require(all(p.resolve()==p and p.is_file() and p.stat().st_size<=1000000 for p in files.values()),'舊版位置或大小異常')
    # Read once, validate bytes against the original ledger, and import exactly those bytes.
    raw={k:f.read_bytes() for k,f in files.items()}
    require(protocol.digest({k:hashlib.sha256(v).hexdigest() for k,v in raw.items()})==ARCHIVES[version],'原始研究引擎指紋不符')
    return raw
def load_engines(root,targets):
    engines={protocol.engine_hash():SimpleNamespace(study=study,learning=learning,protocol=protocol,replay=replay,tag='current')}
    material={}
    for version,h in ARCHIVES.items():
        if h not in targets:continue
        raw=checked_files(root/version,version)
        material[version]=raw
    return engines,material
@contextmanager
def scope(root,docs):
    targets={r['source']['seal']['engine'] for r in docs}
    engines,raw=load_engines(root,targets)
    created=[]
    with tempfile.TemporaryDirectory(prefix='winter-historical-study-') as tmp:
        try:
            for version,files in raw.items():
                path=Path(tmp)/version
                path.mkdir()
                key='winter_agents._cash_review_'+version
                require(key not in sys.modules,'歷史重現器已載入')
                for name,code in files.items():
                    if '/' not in name and name not in ('worker.py','service.py','independent.py'):
                        with (path/name).open('xb') as f:f.write(code)
                pkg=types.ModuleType(key)
                pkg.__package__=key
                pkg.__path__=[str(path)]
                sys.modules[key]=pkg
                created.append(key)
                eng=SimpleNamespace(tag=version)
                for m in ('protocol','study','learning','replay'):
                    setattr(eng,m,importlib.import_module(key+'.'+m))
                engines[ARCHIVES[version]]=eng
            require(targets<=set(engines),'找不到對應的已登記引擎')
            yield engines
        finally:
            for k in list(sys.modules):
                if any(k==prefix or k.startswith(prefix+'.') for prefix in created):sys.modules.pop(k,None)

def empty_slots(tape,score,original_names):
    """No new market rows. Align ledger coordinates AFTER fitting and candidate generation."""
    ordinary=list(tape.names)
    mapping=pd.Index(sorted(original_names)).get_indexer(ordinary)
    width=len(original_names)
    before=len(ordinary)
    require((mapping>=0).all() and len(set(mapping))==before and not tape.diagnostic.any() and width>before,'非原已用股票')
    def width_array(values,pad):
        shape=(*values.shape[:-1],width)
        a=np.full(shape,pad,dtype=values.dtype)
        a[...,mapping]=values
        return a
    tape.names=width_array(np.asarray(tape.names,dtype=object),'')
    tape.codes=mapping[tape.codes]
    tape.close=width_array(tape.close,np.nan)
    tape.opens=width_array(tape.opens,np.nan)
    tape.tiebreak=width_array(tape.tiebreak,0)
    if tape.intraday:return score
    require(len(tape.clock)==len(tape.days)*before,'不規則的日線事件日曆')
    def events(values,pad):
        return width_array(values.reshape(-1,before),pad).ravel()
    for key in ('codes','diagnostic','active','fold','clock','step','end','entry','exit','delayed','quality','delay_quality'):
        if not hasattr(tape,key):continue
        values=getattr(tape,key)
        setattr(tape,key,events(values,np.nan if values.dtype.kind=='f' else 0))
    require(not np.any(tape.names[tape.codes[tape.active]]==''),'空陣列欄位不應產生訊號')
    return pd.DataFrame({k:events(score[k].to_numpy(),0 if k=='fold' else np.nan) for k in score})
def curve(record):
    with registry.db() as db:
        row=db.execute('select body,signature from stages where id=? and n=?',(record['run'],record['round'])).fetchone()
    doc=json.loads(row[0])
    require(protocol.digest(doc)==row[1]==record['signature'],'歷史摘要不符')
    return doc['trace']['curves']
def check(run,names,record,engine,panel_cache,compare):
    plan=record['source']
    cfg=plan['config']
    agenda=plan['agenda']
    seed=engine.protocol.SEED
    cal=protocol.dates(run.root,old.configuration(record))
    key=protocol.digest([engine.tag,cfg['start'],cfg['end'],cfg['extras'],names])
    if panel_cache.get('key')!=key:
        panel_cache.clear()
        panel,usage=engine.study._panel(run.root,names,cal,cfg,plan['selection']['protected_from'],run.src.version,run.tick)
        panel_cache.update(key=key,values=(panel,usage))
    panel,usage=panel_cache['values']
    rows,features,basic,audit=engine.study.prepare(run.root,panel,cfg,usage,run.tick)
    require(set(rows.symbol)<=set(names) and not set(rows.symbol)&set(plan['witness']),'不准計算保留股票')
    scores,detail=engine.learning.predict(rows,features=features,basic=basic,seed=seed,folds=cfg['folds'],
         train_days=cfg['train_days'],witness=(),tick=run.tick)
    require(not detail['witness'],'保留名單未清空')
    tape=engine.replay.Tape(rows,panel,scores.fold,(),cfg)
    scores=empty_slots(tape,scores,plan['names'])
    required=record['books']
    quota=None
    answers={}
    primary=agenda['primary']
    history=curve(record)
    trials=int(detail['trials'])
    for method in [k for k in scores if k!='fold']+['turnover']:
        if method not in required:continue
        if method=='turnover':
            values=scores.raw if primary not in ('filtered','xgb_filtered') else (scores.formula>0).astype(float)
            limits=quota
        else:values,limits=scores[method],None
        opt={'method':method} if engine.tag=='current' else {}
        book,returns,limits_used=tape.run(values,quotas=limits,tick=run.tick,**opt)
        if method==primary:quota=limits_used
        stress=tape.run(values,quotas=limits,friction=2.,tick=run.tick,**opt)[0]
        trials+=2
        r=required[method]
        actual=np.round(np.cumprod(1+returns)-1,10)
        expected=np.asarray(history[method],float)
        require(actual.shape==expected.shape,'曲線日期不同')
        matched=dict(volume=book['trades']==r['trades'],close=abs(book['net']-r['net'])<1e-9,
                     days=bool(np.allclose(actual,expected,atol=1e-8,rtol=0)),equity=book['curve_sha256']==r['curve_sha256'],
                     orders=book['trades_sha256']==r['trades_sha256'],stress=abs(stress['net']-r['stress_net'])<1.e-9)
        current=compare['methods'][method]['old']
        answers[method]=dict(tests=matched,ledger_complete=book['matched'],old_net=r['net'],
                 reproduction=book['net'],current_net=current['net'],current_raw=current['raw_for_integrity'],
                 current_value_difference=current['raw_for_integrity']-book['net'],old_trades=book['trades'],new_trades=current['trades'],
                 numerical=all(matched[m] for m in ('volume','close','days','stress')),max_curve_error=float(np.max(np.abs(actual-expected))),
                 byte_identical=all(matched.values()),orders_ordinal_incomparable=bool(tape.intraday and not matched['orders']))
    require(set(answers)==set(required),'核對項目不完整')
    return dict(run=record['run'],round=record['round'],method=primary,engine=engine.tag,reconciliation=answers,
                count=len(answers),scope=cfg['mode'],trials=trials)

def verify(key,archive):
    docs=old.candidates(key)
    prev=latest(old.KIND,key)
    require(prev['code']==fingerprint(old.MODULES),'覆核版本有變')
    prior=json.loads(gzip.decompress(artifact(prev,'portfolio.json.gz').read_bytes()))
    reference={(s['original'],s['round']):prior[s['group']] for s in prev['studies']}
    with scope(archive,docs) as engines:
        with registered(key,KIND,dict(DESIGN,review=prev['signature']),MODULES,12000) as run:
            names=old.audit_members(run,docs)
            cache={}
            records=[]
            for i,r in enumerate(docs):
                engine=engines[r['source']['seal']['engine']]
                run.note(.05+.92*i/len(docs),engine.tag+' 原本執行規則及陣列順序，核對第 '+str(i+1)+' 輪')
                verified=check(run,names,r,engine,cache,reference[r['run'],r['round']])
                records.append(verified)
            a=[r for s in records for r in s['reconciliation'].values()]
            total=sum(r['trials'] for r in records)
            return run.complete(dict(rounds=len(records),records=records,methods=len(a),
                    numerical=sum(r['numerical'] for r in a),exact=sum(r['byte_identical'] for r in a),
                    equal_orders=sum(r['tests']['orders'] for r in a),equal_equity=sum(r['tests']['equity'] for r in a),
                    rejected=sum(not r['ledger_complete'] for r in a),
                    restrictions='historical only; same-open recycling is prohibited on current accounts'),total)
if __name__=='__main__':
    import runtime
    runtime.configure()
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    for key in sys.argv[2:]:
        result=verify(key,Path(sys.argv[1]).resolve())
        print(result['methods'],result['numerical'],result['exact'],flush=True)
