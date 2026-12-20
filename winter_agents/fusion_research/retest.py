"""Three frozen hypotheses on the identical Phase 11 tape. Register a test before reading outcomes."""
from __future__ import annotations
import sys
if __name__=='__main__':
    import runtime
    runtime.configure()
import numpy as np
from ..alpha_lab import protocol,registry
from ..phase11 import experiments
from . import boundary as b,diagnostic as diag,campaign,execution_lab as ex,bridge,models,modeling,targets,material,comparison,followup
from .boundary import require

KIND='fusion_retest'
MODULES=['retest','execution_lab',*diag.MODULES]
SPEC={'cost':('xgboost',('simple','cost'),'cost'),'quality':('lightgbm',('financial','cost'),'cost'),
      'relative':('xgboost',(),'rank'),'no_financial':('lightgbm',('cost',),'cost'),'no_rank':('xgboost',(),'cost')}
ALT={'cost':'no_hurdle','quality':'no_financial','relative':'no_rank'}
REF={'cost':'liquidity','quality':'price','relative':'no_rank'}
LABELS={'price':'原價格模型','cost':'交易成本門檻','quality':'財務品質','relative':'相對排名',
    'no_hurdle':'移除額外門檻','no_financial':'移除財務欄位','no_rank':'保留淨收益數值'}
DESIGN=dict(training=SPEC,ablation=ALT,original_reference=REF,control='price',
    task='increment over price and one-component ablation control. Identical eligibility and budget at each anchor.',
    rank='mid-CDF of executable net returns within dated positive formula candidates, centered on zero. Not a return forecast.',
    execution=ex.POLICY,pairs=comparison.DESIGN,rank_horizon=10,adhoc=False,
    qualification='Original 13 diagnostics plus strict cost scenarios only. No selection, no promotion, no change to qualification.',
    interpretation='Three dated development segments, historical histories were already used. Cash returns cannot be added across segments.')

def relative_label(net,frame):
    valid=net.target.notna() & frame.eligible & (frame.formula>0)
    y=net.target.where(valid)
    grp=y.groupby(frame.day)
    size=grp.transform('count')
    value=((grp.rank(method='average')-.5)/size.where(size>=2)-.5)
    out=net.assign(target=value,label_end=net.label_end.where(value.notna()))
    require(value.notna().any() and value.dropna().abs().max()<=.5 and
            (value.isna()==out.label_end.isna()).all() and
            (out.label_end.groupby(frame.day).nunique()<=1).all(),'同日排名標籤混用到期日或未成熟報酬')
    return out
def inputs(run,model,inp):
    ds=bridge.Dataset(run,inp)
    require(ds.tape_hash==model['tape'],'歷史行情版本有變')
    frame,groups,inventory=modeling.setup(ds)
    labs,audit=targets.calculate(ds)
    require(audit==model['target_audit'],'標籤或成交費率不符')
    labs['rank']=relative_label(labs['cost'],ds.frame)
    return ds,frame,groups,labs,inventory,models.vectors(model)
def match(row,cash,book=None):
    require(row['complete']==bool(cash['performance_usable']) and row['first_gap']==cash['first_gap'],'清算狀態不同')
    if row['complete']:
        require(abs(row['net']-cash['net'])<1.e-10 and abs(row['drawdown']-cash['drawdown'])<1.e-10 and
            abs(row['fee']*100000-cash['cost_usd'])<1.e-6 and row['fills']==cash['fills'],'原帳戶數字不符')
        if book is not None:
            require(row['ledger']==protocol.digest(book['orders']) and row['decisions']==protocol.digest(book['targets']),
                '逐筆委託或持倉決策有差異')
    return True

def old_checks(run,ds,key,signal,events,q,vs,replica,exploratory,base,stress):
    cash={}
    for scenario in experiments.CASES:
        book,stats=ds.run_book('X/regime',{'X':signal},ds.after,scenario)
        cash[scenario]=models.book_info(run,book,stats,key+'_'+scenario,scenario=='strict')
        if scenario=='strict':
            match(base,cash[scenario],book)
            link=diag.concordance(events,book['decisions'])
            reasons=diag.attribution(book['closed']) if cash[scenario]['performance_usable'] else {}
        del book
    verdict=followup.classify(q,cash,vs,replica,exploratory)
    axes=diag.axes(q,cash['strict'],link,reasons,verdict['criteria'],stress['net'])
    return dict(criteria=verdict['criteria'],legacy_label=verdict['classification'],link=link,axes=axes,
                attribution=reasons,original_cases=cash)

def books_for(run,feed,signal,rules,name,file,start=0,stop=None,scope='whole'):
    data={}
    for rule in rules:
        entry=ex.path(feed,signal,rule,tick=run.tick,trace=True,start=start,stop=stop)
        ex.write(file,dict(scope=scope,method=name,**entry))
        compact=ex.compact(entry)
        compact['change']=ex.diff(entry,data.get('base',entry))
        data[rule]=compact
    return data
def compare_pair(cal,name,control,candidate,file):
    events,q=cal.compare(name,control,candidate)
    for r in events:ex.write(file,r)
    return events,q
def rerun(key):
    require(key in diag.ORDER,'只許已使用的三段開發期')
    diagnosis=diag.verified(campaign.checked(diag.KIND),diag.KIND)
    model=models.verified(key)
    inp=material.verified(key)
    old={}
    for r in diagnosis['reviews']:
        if r['window']==key and r['method'] in diag.METHODS:
            d=diag.verified(registry.read(r['run']),'fusion_followup')
            require(r['signature']==d['signature'] and d['dataset']==model['id'],'原題版本有變')
            old[r['method']]=d
    design=dict(DESIGN,diagnosis=diagnosis['signature'],model=model['signature'],inspected={k:d['signature'] for k,d in old.items()})
    with b.registered(key,KIND,design,MODULES,9000) as run:
        run.note(.035,'固定原版本、標籤和 154 個證券代碼')
        ds,frame,groups,labs,inventory,forecasts=inputs(run,model,inp)
        used=0
        values={'price':forecasts.price.to_numpy(float),'liquidity':forecasts.liquidity.to_numpy(float)}
        training={}
        for i,(name,spec) in enumerate(SPEC.items()):
            run.note(.22+.04*i,'各折剔除未到期收益，重新訓練 · '+LABELS[name])
            raw,meta=modeling.model(ds,frame,groups,labs,spec)
            if name=='cost':
                values['no_hurdle']=raw
                raw=followup.transform(ds,raw,'hurdle',frame,forecasts)
            values[name]=np.asarray(raw,float)
            training[name]=meta
            used+=int(ds.cfg['folds']*(meta['requested']+1))
        hashes={k:modeling.fingerprint_array(v) for k,v in values.items()}
        for k,d in old.items():require(hashes[k]==d['scores_hash'],'重訓未能重現原預測 '+k)
        np.savez_compressed(run.at/'forecasts.npz',**values)
        feed=ex.Source(ds)
        cal=comparison.Calendar(ds,labs)
        books={}
        results={}
        rows=[]
        with ex.stream(run,'books.jsonl.gz') as file, ex.stream(run,'ranks.jsonl.gz') as pairs:
            for i,k in enumerate(['price',*diag.METHODS,*ALT.values()]):
                run.note(.43+i*.075,'固定每日分數，逐一改動交易條件 · '+LABELS[k])
                signal=models.signal(ds,values[k])
                require(all(set(s).issubset(set(ds.permitted[d])) for d,s in signal.items()),'股票池越界')
                books[k]=books_for(run,feed,signal,ex.BASE_ARMS if k in ALT.values() else ex.VARIANTS,k,file)
                used+=len(books[k])
                if k=='price':match(books[k]['base'],model['cash']['price']['strict/regime'])
                if k not in diag.METHODS:continue
                events,q=compare_pair(cal,k,values['price'],values[k],pairs)
                _,ab=compare_pair(cal,k+'~'+ALT[k],values[ALT[k]],values[k],pairs)
                vs=q if REF[k]=='price' else ab if REF[k]==ALT[k] else compare_pair(cal,k+'~'+REF[k],values[REF[k]],values[k],pairs)[1]
                replica=[name for name,h in model['hashes'].items() if h==hashes[k]]
                base=books[k]['base']
                info=old_checks(run,ds,k,signal,events,q,vs,replica,training[k]['exploratory'],base,books[k]['double'])
                used+=len(events)*(3 if k=='cost' else 2)+len(experiments.CASES)+2
                if k in old:
                    require(q==old[k]['pairs'] and info['criteria']==old[k]['outcome']['criteria'] and
                            info['original_cases']['strict']['ledger_hash']==old[k]['cash']['strict']['ledger_hash'],
                            '舊題配對、原驗收或交易逐筆核對不一致')
                    match(base,old[k]['cash']['strict'])
                results[k]=dict(pairs=q,reference=vs,ablation=ab,replica=replica,score_hash=hashes[k],
                                  replayed=old.get(k,{}).get('id'),**info)
                rows.append(dict(方法=LABELS[k],相對價格基點=diag.bp(q['average_delta']),去掉一項後的差距基點=diag.bp(ab['average_delta']),
                    原帳戶=diag.pct(base['net']),雙倍成本=diag.pct(books[k]['double']['net']),原檢查=str(sum(info['criteria'].values()))+'/13',
                    研究層級=info['axes']['tier']))
        run.note(.97,'核對逐筆入帳、成對比較和舊題結果')
        return run.complete(dict(tape=ds.tape_hash,dataset=model['id'],source_diagnosis=diagnosis['id'],
            summary='三個方向、同一配對日曆、逐項移除特徵及單項交易變動，限開發研究。',public_rows=rows,
            results=results,books=books,training=training,hashes=hashes,windows=[ds.days[0],ds.days[-1]],dates=len(ds.days),
            original_cases_use_conditional_stresses=True,comparisons_strict=True),int(used))

def checked(key):
    r=diag.verified(b.latest(KIND,key),KIND)
    require(set(r['results'])==set(diag.METHODS) and r['code']==b.fingerprint(MODULES) and r['window']==key,'候選實驗版本不符')
    return r
def vectors(r):
    with np.load(b.artifact(r,'forecasts.npz'),allow_pickle=False) as data:
        scores={name:data[name] for name in data.files}
    require({k:modeling.fingerprint_array(v) for k,v in scores.items()}==r['hashes'],'候選分數驗證失敗')
    return scores
if __name__=='__main__':
    diag.offline()
    for window in sys.argv[1:]:rerun(window)
