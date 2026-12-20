"""Registered Phase 13. Rank diagnostics, matching, availability, ablation and cash ledgers stay distinct."""
from __future__ import annotations
from collections import Counter
import gzip
import numpy as np
import pandas as pd
from ..alpha_lab import protocol,alpha_models as ml
from ..phase11 import experiments,portfolio
from . import modeling,material,bridge,targets,availability,decisions,comparison,replay
from .boundary import registered,require,sha,latest,artifact,fingerprint

KIND='fusion_models'
MODULES=['reader','material','bridge','replay','availability','targets','modeling','comparison','decisions','models']
REFERENCE=('A','D','R','X','Y')
CASES=(('strict','fixed'),('strict','regime'),('conditional','regime'),('double','regime'),('thin','regime'))
DESIGN=dict(models=modeling.MODELS,reference=REFERENCE,fees=targets.DESIGN,release=availability.RULES,
    comparison=comparison.DESIGN,action_policy=decisions.POLICY,books=CASES,
    universe='original formula-passing, no expansion',source_access=bridge.ACCESS,
    matching='price, and liquidity or fee-matched neighbours',reuse='identical score vector, not a new trial benefit',
    required_check='reconstruct original D with Alpha Lab common folds',
    frozen={'min_pairs':20,'min_residual_dates':15,'development_only':True,
            'no_automatic_selection':True,'exploratory_never_released':True})
def verified(key):
    r=latest(KIND,key)
    require(r['code']==fingerprint(MODULES) and r['reference_verified'] and r['boundary']['witness_quotes']==0,'研究版本不一致')
    return r
def vectors(result):
    with np.load(artifact(result,'estimates.npz'),allow_pickle=False) as z:
        values=pd.DataFrame(z['scores'],columns=z['names'].tolist())
    require(all(modeling.fingerprint_array(values[k].to_numpy())==result['hashes'][k] for k in values) and
            list(values)==result['methods'],'分數不一致')
    return values
def signal(ds,vec):
    # Same as Phase 11 asof(). Only the X slot changes, in order to reuse the original policy unmodified.
    n=len(ds.run.names)
    dates=ds.days
    grid=np.asarray(vec,float).reshape(-1,n)[-len(dates):]
    names=np.asarray(ds.run.names)
    return {d:{str(s):float(v) for s,v in zip(names,grid[i]) if np.isfinite(v) and s in ds.permitted[d]}
            for i,d in enumerate(dates)}
def catalog_stats(train,metrics):
    if train.get('state')=='insufficient':return '資料不足'
    if not metrics or metrics['pairs']<20 or metrics['neutral']['days']<15:return '證據不足'
    if train.get('blocks') and train.get('used_folds')==0:return '沒有新增可用欄位'
    if train.get('same_as'):return '分數重覆'
    if metrics['average_delta'] is None or metrics['average_delta']<=0 or metrics['stress_delta']<=0:
        return '暫停'
    if (metrics['min_deleted'] is None or metrics['min_deleted']<=0 or metrics['positive_years']<2 or
        (metrics['neutral']['increment'] or 0)<=0 or train.get('exploratory') or
        not metrics['interval'] or metrics['interval'][0]<=0):
        return '限條件探索'
    return '保留作反證'
def book_info(run,book,summary,label,keep):
    out=replay.compact(summary)
    out['issues']=dict(summary['issues'])
    out['unresolved_symbols']=summary['unresolved_symbols']
    out['decision_sha256']=summary['decision_sha256']
    out['yearly']=summary['valued_years'] if summary['performance_usable'] else {}
    out['trace']=replay.save(run,book,label) if keep else None
    out['ledger_hash']=protocol.digest(book)
    return out
def metric_text(x,unit=1):
    return '—' if x is None else round(x*unit,3)
def evaluation(key):
    source=material.verified(key)
    prior=modeling.reference(key)
    design=dict(DESIGN,source_inputs=source['signature'],source_replay=prior['signature'])
    with registered(key,KIND,design,MODULES,36000) as run:
        ds=bridge.Dataset(run,source)
        after=modeling.retrained(ds,prior)
        run.note(.19,'建立按公布時間對齊的實驗欄位，標記資料缺失')
        combined,groups,inventory=modeling.setup(ds)
        run.note(.20,'以相同流動性和費率重建買入、持有及提前退出標籤')
        labels,audit=targets.calculate(ds)
        scores={k:after[k].to_numpy(float) for k in REFERENCE}
        train={}
        seen={modeling.fingerprint_array(x):k for k,x in scores.items()}
        used=0
        for i,(k,spec) in enumerate(modeling.MODELS.items()):
            run.note(.21+.19*i/len(modeling.MODELS),'開發樣本滾動擬合 · '+modeling.LABELS[k])
            try:
                values,report=modeling.model(ds,combined,groups,labels,spec)
            except ml.Insufficient:
                if k in ('price','reference'):raise
                train[k]=dict(state='insufficient',blocks=spec[1],label=spec[2])
                used+=ds.cfg['folds']*128
                continue
            used+=ds.cfg['folds']*(report['requested']+1)
            if k=='reference':
                require(np.array_equal(values,scores['D'],equal_nan=True),'統一研究器未能重現原公式子群預測')
                continue
            same=seen.get(report['signal_hash'])
            if same:report['same_as']=same
            else:seen[report['signal_hash']]=k
            train[k]=report
            scores[k]=values
        require(all(np.array_equal(np.isfinite(x),np.isfinite(scores['price'])) for k,x in scores.items() if k!='A'),
                '配對樣本範圍不一致')
        np.savez_compressed(run.at/'estimates.npz',scores=np.column_stack(list(scores.values())),names=np.array(list(scores),dtype='U'))
        pd.DataFrame.from_dict({k:dict(fit_rows=info.get('score_rows'),any_available=info.get('with_any'),
            complete=info.get('with_all'),missing_all=info.get('missing_all'),dropped_if_complete=info.get('lost_if_complete'),
            informative_folds=info.get('used_folds'),explore_only=info.get('exploratory')) for k,info in train.items()},
            orient='index').to_csv(run.at/'coverage.csv',encoding='utf-8-sig')
        del combined
        run.note(.405,'同日同股票配對、行業及 Beta 殘差、風險預算與剔除測試')
        cal=comparison.Calendar(ds,labels)
        reports={}
        neighbours={}
        pairs=[]
        for i,(k,vec) in enumerate(scores.items()):
            run.tick()
            # Restrict the original formula to the same positive candidate population for rank comparisons.
            if k=='A':vec=np.where(vec>0,vec,np.nan)
            records,report=cal.compare(k,scores['price'],vec)
            reports[k]=report
            pairs.extend(records)
            alt={'adaptive':'fee_target','fee_target':'liquidity','keep':'adaptive','X':'D','Y':'X','R':'D'}.get(k)
            if alt and alt in scores:
                records,report=cal.compare(k+' vs '+alt,scores[alt],vec)
                neighbours[k]=dict(versus=alt,matched=report)
                pairs.extend(records)
        with gzip.GzipFile(filename=str(run.at/'paired.jsonl.gz'),mode='xb',compresslevel=4,mtime=0) as f:
            for row in pairs:f.write(protocol.encode(row).encode('utf8')+b'\n')
        used+=len(pairs)
        del cal,labels
        # All comparisons on precisely the same evaluable dates as well as each pair's own calendar.
        common=set.intersection(*[{r['day'] for r in pairs if r['variant']==k and r['status']=='paired'} for k in scores])
        common_metrics={k:comparison.summarise([r for r in pairs if r['variant']==k and r['day'] in common]) for k in scores}
        del pairs
        rows=[]
        methods=[k for k in scores if k!='keep']
        maps={k:signal(ds,s) for k,s in scores.items()}
        require(maps['A']==ds.frozen['A'],'信號投影不一致')
        policy_available=all(k in scores for k in ('adaptive','keep','fee_target'))
        if policy_available:methods.append('action')
        cash={}
        turns={}
        daily={}
        for index,k in enumerate(methods):
            run.note(.43+.55*index/len(methods),'成交、交收與壓力測試 · '+modeling.LABELS[k])
            by_case={}
            for case,mode in CASES:
                alias=case+'/'+mode
                if k=='action' and mode=='fixed':continue
                same=train.get(k,{}).get('same_as')
                if same and same in cash and alias in cash[same]:
                    by_case[alias]=dict(cash[same][alias],share=same)
                    daily[k+'/'+alias]=daily[same+'/'+alias]
                    continue
                if k=='action':
                    book,stats,detail=decisions.exercise(ds,case,maps)
                    turns[alias]=detail
                else:
                    book,stats=ds.run_book('X/'+mode,{'X':maps[k]},ds.after,case)
                if k=='X' or k in REFERENCE and mode=='fixed':
                    expected=prior['books'][case+'/'+k+'/'+mode+'/D']
                    require(replay.same_or_missing(expected['net'],stats['net']) and
                            stats['decision_sha256']==expected['decision_sha256'],'原交易對照不符')
                by_case[alias]=book_info(run,book,stats,k+'_'+case+'_'+mode,k=='action' or
                                         (k in ('price','liquidity','fee_target','adaptive') and case in ('strict','conditional')))
                daily[k+'/'+alias]=np.asarray([[a['net'] if a['valid'] else np.nan,z['gross'] if a['valid'] else np.nan,
                      a['cost'] if a['valid'] else np.nan,a['turnover'] if a['valid'] else np.nan]
                      for a,z in zip(book['daily'],book['decisions'],strict=True)],dtype='<f8')
                del book
                used+=1
            cash[k]=by_case
            q=reports.get(k)
            tag=('決策覆核' if not q else '比較基準' if k=='price' else catalog_stats(train.get(k,{}),q))
            rows.append({'方法':modeling.LABELS[k],'配對期數':q['pairs'] if q else None,
                         '每期費後差異 bp':metric_text(q['average_delta'],1.e4) if q else None,
                         '調整行業及 Beta 後 IC':metric_text(q['neutral']['model']) if q else None,
                         '嚴格市況帳戶 %':metric_text(by_case['strict/regime']['net'],100),
                         '條件交收 %':metric_text(by_case['conditional/regime']['net'],100),
                         '雙倍摩擦 %':metric_text(by_case['double/regime']['net'],100),'研究用途':tag})
        np.savez_compressed(run.at/'books.npz',days=np.array(ds.days,dtype='U'),items=np.array(list(daily),dtype='U'),
            fields=np.array(['net','gross_exposure','cost_usd','turnover_usd'],dtype='U'),accounts=np.stack(list(daily.values())))
        disposition={k:catalog_stats(train.get(k,{}),reports.get(k)) if k!='price' else '比較基準' for k in set(scores)|set(train)}
        return run.complete(dict(training=train,availability=inventory,target_audit=audit,matched=reports,common=common_metrics,
             common_dates=sorted(common),secondary=neighbours,cash=cash,methods=list(scores),reference_verified=True,
             policy_stats=turns,classification=disposition,hashes={k:modeling.fingerprint_array(v) for k,v in scores.items()},
             public_rows=rows,summary='配對為每十個交易日、相同股票池與名義倉位，相對七項價格模型。嚴格與條件交收帳戶分列，— 為無法評估。',
             tape=ds.tape_hash),used+len(scores)+1)
if __name__=='__main__':
    import sys,runtime
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    for key in sys.argv[1:]:evaluation(key)
