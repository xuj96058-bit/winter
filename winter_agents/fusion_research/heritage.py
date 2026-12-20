"""Reconcile all original Alpha Lab development rounds without ever feeding a witness row to a model."""
from __future__ import annotations
import gzip,sys,json,math
from collections import Counter
import numpy as np
import pandas as pd
from ..alpha_lab import registry,protocol,study,identity,learning,replay,hub
from ..continuous import samples
from ..strategy_rsi import journal
from . import bridge
from .boundary import registered,require,KEYS

KIND='fusion_heritage'
MODULES=['heritage','bridge','reader','material']
WINDOWS={'2022-03-07':'primary','2016-01-04':'legacy','2019-10-01':'daily'}
EXPECTED={'primary':3,'daily':2,'legacy':7}
RULES=dict(method='original non-witness stock calendars, deduplicate identical protocols and controls',
        engine='current Alpha Lab worker on archived settings. Report divergence, never overwrite prior receipts.',
        scope='full original warm-up limited to old protected intervals, score only from 2017 on',
        comparison='actual orders and daily curve hashes plus net values on the original contracts, including imperfect books',
        additions='compare both original and repaired common regime veto. Intraday uses prior close only.',
        policy='original research friction, delayed entry and 2x costs. Not comparable to adjusted Phase 11 cash returns',
        no_independent=True,archived_factors='historical issuer and factor enhancements exploratory')
def candidates(key):
    records=[]
    with registry.db() as db:
        query="""select p.id,p.n,p.body,p.signature,s.body,s.signature from protocols p join stages s using(id,n)
         join jobs j on p.id=j.id where j.state='completed' and json_extract(s.body,'$.kind')='development'
         and json_array_length(p.body,'$.witness') in (6,38) order by p.id,p.n"""
        for rid,n,raw,h,result,sig in db.execute(query):
            orig=json.loads(raw)
            if WINDOWS.get(orig['config']['start'])!=key:continue
            d=json.loads(result)
            require(protocol.digest(orig)==h and protocol.digest(d)==sig and d['protocol_hash']==h and
                    d['id']==rid and not d['execution_authorized'] and d['config']==orig['config'],'歷史紀錄無法驗證')
            books={m:{k:r[k] for k in ('trades','net','curve_sha256','trades_sha256','matched','stress_net','delayed_net')
                      if k in r} for m,r in d['portfolio'].items()}
            records.append(dict(run=rid,round=n,signature=sig,source=orig,books=books,
               original_hashes=d['learning'].get('ordinary_score_sha256',{})))
    require(len(records)==EXPECTED[key],'開發研究清單有變')
    return records
def configuration(record):
    old=record['source']
    c=old['config']
    model=c.get('model','lightgbm')
    return protocol.checked(dict(c,model=model,policy=c.get('policy','standard')))
def audit_members(run,docs):
    names=None
    for d in docs:
        item=d['source']
        c=item['config']
        allowed=sorted(set(item['names'])-set(item['witness']))
        n=len(allowed)
        require(n==(26 if run.key=='primary' else 154) and item['seal']['market']==run.src.version and
                (names is None or allowed==names),'原股票池和行情版本無法比較')
        if run.key!='primary':
            require(allowed==sorted(run.names) and c['start']==run.cal[0] and c['end']==run.cal[-1] and
                    item['selection']['protected_from']==run.win['protected_from'],'研究時段或非保留股票有變')
        else:
            require(c['mode']=='breakout' and c['start']=='2022-03-07' and c['end']=='2023-07-21' and
                    item['selection']['protected_from']=='2021-06-18','突破時段不符')
        names=allowed
    if run.key=='primary':
        lo,hi='2021-06-18','2023-07-21'
        aliases=identity.aliases(run.root,lo,hi)
        def keys(items):return {k for x in items for k in identity.keys(x,aliases)}
        holdouts=keys(run.doc['registration']['witness'])|keys([x for d in docs for x in d['source']['witness']])
        active=keys(names)
        require(active and not active.intersection(holdouts),'突破組與保留身份衝突')
        with journal.connection() as db:
            db.execute('BEGIN IMMEDIATE')
            samples.sync(db)
            require(not any(r['role'] not in protocol.ALLOW and r['lo']<=hi and r['hi']>=lo and
                      keys([r['symbol']])&active for r in samples.rows(db)),'樣本已被保留')
            documented=set()
            alias_gaps=[]
            primary_keys={k for s in names for k in identity.keys(s,{})}
            for d in docs:
                used={x[0] for x in db.execute("""select symbol from a3_external where run=? and role='alpha_dev'
                         and lo=? and hi=?""",(d['run'],lo,hi))}
                # Older records predate the alias ledger. Each must debit every direct
                # key and at least one same-cohort study must cover every alias too.
                require(primary_keys<=used,'缺少盤中股票直接用途登記')
                if active<=used:documented.update(active)
                elif active-used:alias_gaps.append(dict(run=d['run'],missing_conflict_keys=sorted(active-used)))
            require(documented==active and primary_keys<=active,'沒有完全覆蓋別名的同組原始紀錄')
            run.boundary.update(legacy_alias_differences=alias_gaps,permitted_direct=len(primary_keys),
                 verified_alias_keys=len(active),alias_scope='same cohort, same time, complete cross-run conflict guard')
            for k in sorted(active):samples._append(db,run.rid,k,lo,hi,'alpha_dev')
    run.boundary.update(independent_quotes=0,archived_development=len(names),archived_excluded=6 if run.key=='primary' else 38)
    return names
def committed(rows,market,intraday):
    hist=market.sort_values('day')[['day','original_regime','regime']].copy()
    hist.index=pd.DatetimeIndex(hist.day).strftime('%Y-%m-%d')
    if intraday:hist=hist.shift(1)
    cal=pd.DatetimeIndex(rows.day).strftime('%Y-%m-%d')
    require(np.isin(cal,hist.index).all(),'共同市況日曆不符')
    return {k:hist[k].isin(('up_calm','up_stress','down_calm')).reindex(cal).to_numpy(bool)
            for k in ('original_regime','regime')}
def compact(book):
    ok=bool(book['matched'] and not book['rejected'].get('no_fill'))
    return dict(complete=ok,trades=book['trades'],trades_hash=book['trades_sha256'],curve_hash=book['curve_sha256'],
         net=book['net'] if ok else None,raw_for_integrity=book['net'],unresolved=book['unresolved'],
         missing_marks=book['stale_marks'],quality=book.get('quality_issues'),fees=book['cost'],
         drawdown=book['drawdown'] if ok else None)
def calculate(run,names,record,market,panel_cache):
    cfg=configuration(record)
    orig=record['source']
    agenda=orig['agenda']
    cal=protocol.dates(run.root,cfg)
    start=orig['selection']['protected_from']
    require(cal[cfg['train_days']]>='2017-01-01','只重建近十年評分')
    key=protocol.digest([cfg['start'],cfg['end'],names,cfg['extras'],start])
    if panel_cache.get('key')!=key:
        panel_cache.clear()
        panel,usage=study._panel(run.root,names,cal,cfg,start,run.src.version,run.tick)
        panel_cache.update(key=key,values=(panel,usage))
    panel,usage=panel_cache['values']
    rows,features,basic,audit=study.prepare(run.root,panel,cfg,usage,run.tick)
    require(set(rows.symbol)<=set(names) and not set(rows.symbol)&set(orig['witness']),'候選股票有變')
    score,learning_audit=learning.predict(rows,features=features,basic=basic,folds=cfg['folds'],train_days=cfg['train_days'],
         witness=(),seed=protocol.SEED,tick=run.tick)
    require(not learning_audit['witness'],'不准重開保留股票')
    tape=replay.Tape(rows,panel,score.fold,(),cfg)
    require(not tape.diagnostic.any(),'預測含不可使用樣本')
    masks=committed(rows,market,cfg['mode']=='breakout')
    books={}
    primary=agenda['primary']
    quota=None
    trials=int(learning_audit['trials'])
    for method in [m for m in score if m!='fold']+['turnover']:
        if method=='turnover':
            values=score.raw if primary not in ('filtered','xgb_filtered') else (score.formula>0).astype(float)
            limits=quota
        else:values,limits=score[method],None
        normal,_,orders=tape.run(values,tick=run.tick,method=method,quotas=limits)
        if method==primary:quota=orders
        outcomes={'old':compact(normal)}
        for label,condition,fee,delay in [('double',None,2.,False),('delayed',None,1.,True),
                                         ('old_regime','original_regime',1.,False),('repaired','regime',1.,False),
                                         ('repaired_double','regime',2.,False)]:
            if method=='turnover' and condition:continue
            candidate=values if condition is None else np.where(masks[condition],np.asarray(values),np.nan)
            outcome=tape.run(candidate,friction=fee,delay=delay,quotas=limits,tick=run.tick,method=method)[0]
            outcomes[label]=compact(outcome)
        books[method]=outcomes
        trials+=len(outcomes)
    return dict(first=cal[cfg['train_days']],last=cal[-1],scored=len(cal)-cfg['train_days'],methods=books,
        training=learning_audit['ordinary_score_sha256'],trials=trials,eligible_rows=audit['eligible_rows'],labels=audit['labels'],
        coherence=bool(learning_audit['complete']),feature_count=len(features),event_digest=audit['event_signature'])

def check(old,sim):
    out={}
    for name,book in old['books'].items():
        require(name in sim['methods'],'原方法已缺失')
        m=sim['methods'][name]
        base=m['old']
        fields=dict(orders=base['trades_hash']==book.get('trades_sha256'),
              equity=base['curve_hash']==book.get('curve_sha256'),
              net=abs(base['raw_for_integrity']-book['net'])<1e-10,volume=base['trades']==book['trades'],
              stress=('stress_net' not in book or abs(m['double']['raw_for_integrity']-book['stress_net'])<1e-10),
              delayed=('delayed_net' not in book or abs(m['delayed']['raw_for_integrity']-book['delayed_net'])<1e-10))
        prediction=(sim['training'].get(name)==old['original_hashes'][name]) if name in old['original_hashes'] else None
        out[name]=dict(prior=book['net'],old_matched=book['matched'],scores=prediction,tests=fields,
                      exact_cash=all(fields.values()),unchanged_cash=fields['volume'] and fields['net'] and fields['equity'] and fields['orders'])
    pr=old['source']['agenda']['primary']
    methods=sim['methods'][pr]
    return dict(original=old['run'],round=old['round'],primary=pr,reference=old['source']['agenda']['control'],
           count=len(out),exact_cash=sum(r['exact_cash'] for r in out.values()),
           main_exact=out[pr]['exact_cash'],same_book=sum(r['unchanged_cash'] for r in out.values()),
           main_old=out[pr]['prior'],now=methods['old']['net'],repaired=methods['repaired']['net'],
           old_filter=methods['old_regime']['net'],double=methods['repaired_double']['net'],
           hashes=sum(r['scores'] is not None for r in out.values()),hash_matches=sum(r['scores'] is True for r in out.values()),checks=out)
def run_all(key):
    records=candidates(key)
    design=dict(RULES,reports=[dict(id=r['run'],round=r['round'],sha=r['signature']) for r in records])
    with registered(key,KIND,design,MODULES,12000) as run:
        names=audit_members(run,records)
        market=bridge.fetch(key,run.names)['market']
        cases={}
        tests=[]
        cache={}
        for i,d in enumerate(records):
            cfg=configuration(d)
            sig=protocol.digest([cfg,d['source']['agenda']['primary'],d['source']['agenda']['control']])
            run.note(.05+.90*i/len(records),'原 Alpha Lab 研究 '+str(i+1)+' / '+str(len(records))+'，只重建開發樣本')
            if sig not in cases:cases[sig]=calculate(run,names,d,market,cache)
            comparisons=check(d,cases[sig])
            tests.append(dict(group=sig,**comparisons))
        (run.at/'portfolio.json.gz').write_bytes(gzip.compress(protocol.encode(cases).encode(),mtime=0))
        used=sum(c['trials'] for c in cases.values())
        return run.complete(dict(studies=tests,rounds=len(tests),unique_experiments=len(cases),stock_ids=len(names),
                     portfolios=sum(s['count'] for s in tests),exact=sum(s['exact_cash'] for s in tests),
                     core_reproduced=sum(s['same_book'] for s in tests),score_hashes=sum(s['hashes'] for s in tests),
                     score_matches=sum(s['hash_matches'] for s in tests),warmup_only_earlier_data=True,
                     clock='previous_close' if key=='primary' else 'after_close'),used)
if __name__=='__main__':
    import runtime
    runtime.configure()
    for k in sys.argv[1:]:
        result=run_all(k)
        print(result['exact'],result['portfolios'],flush=True)
