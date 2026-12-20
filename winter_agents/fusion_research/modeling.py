"""Fold-purged models in Alpha Lab. Use the same design, learners and predictor as Phase 11."""
from __future__ import annotations
import hashlib
from pathlib import Path
import numpy as np
import pandas as pd
from ..alpha_lab import alpha_models as ml,learning,protocol,validation
from . import availability,material,bridge,replay,targets
from .boundary import latest,require,artifact,sha,fingerprint

MODELS={
 'price':('xgboost',(), 'original'),
 'linear':('ridge',(), 'original'),
 'ten':('xgboost',('simple',),'original'),
 'financial':('xgboost',('financial',),'original'),
 'institutional':('xgboost',('institutional',),'original'),
 'factors':('xgboost',('factor',),'original'),
 'context':('xgboost',('risk',),'original'),
 'rates':('xgboost',('rates',),'original'),
 'macro':('xgboost',('macro',),'original'),
 'volatility':('xgboost',('vol',),'original'),
 'earnings':('xgboost',('earnings',),'original'),
 'analysts':('xgboost',('analyst',),'original'),
 'industry':('xgboost',('industry',),'original'),
 'short_volume':('xgboost',('shorts',),'original'),
 'combined':('xgboost',('vol','rates','macro','industry','financial','institutional','earnings','analyst'),'original'),
 'liquidity':('xgboost',('risk','cost'),'original'),
 'fee_target':('xgboost',('risk','cost'),'cost'),
 'adaptive':('xgboost',('risk','cost'),'adaptive'),
 'keep':('xgboost',('risk','cost'),'hold'),
 'reference':('xgboost',('reference',),'original')}
LABELS={'price':'價格七項','linear':'線性嶺迴歸','ten':'簡單十項','financial':'加財報','institutional':'加機構及內部人',
        'factors':'加因子庫','context':'加市況風險','rates':'加利率曲線','macro':'加宏觀','volatility':'加波動率',
        'earnings':'公布後盈利差異','analysts':'公布後分析師數','industry':'加歷史行業','short_volume':'加沽空成交比例',
        'combined':'多組探索資料','liquidity':'加成本與風險','fee_target':'改用實際費率模型','adaptive':'允許提前退出',
        'keep':'續持相對立即賣出','A':'原公式','D':'原特徵模型','R':'原特徵與修正市況','X':'完整特徵 XGBoost',
        'Y':'完整特徵 LightGBM','action':'買入、續持及替換','reference':'復算核對'}
def reference(key):
    doc=latest(replay.KIND,key)
    require(doc['code']==fingerprint(replay.MODULES) and doc['prior_verified']==56,'必須先重現原策略')
    return doc
def retrained(ds,doc):
    require(ds.tape_hash==doc['tape'] and ds.run.old['id']==doc['source'],'使用了不同的執行環境')
    with np.load(artifact(doc,'retrained.npz'),allow_pickle=False) as arrays:
        frame=pd.DataFrame(arrays['matrix'],columns=arrays['columns'].tolist())
    frame['fold']=frame.fold.astype(int)
    require(learning._fingerprints(frame)==doc['scores']['hashes'],'修正後分數指紋有變')
    return frame

def setup(ds):
    aux,audit=availability.derive(ds)
    costs=targets.actual_cost_at_close(ds)
    costs.loc[~ds.frame.eligible,:]=np.nan
    combined=pd.concat([ds.corrected,aux,costs],axis=1)
    require(combined.columns.is_unique and not (set(combined)&set(ds.frame)),'特徵名稱衝突')
    group={}
    group['simple']=[k for k in ('f_mom60','f_amihud','f_drawdown') if k in ds.base]
    group['reference']=[k for k in ds.base if k not in ds.basic]
    group['financial']=[k for k in combined if k.startswith('f_filing_') and '13f' not in k]
    group['institutional']=[k for k in ds.base if '13f' in k or k.startswith('f_insider_')]+[k for k in combined if k.startswith('f_filing_13f_')]
    group['risk']=[k for k in combined if k.startswith('f_context_')]
    group['factor']=[k for k in combined if k.startswith('f_lab_')]
    for name in ('cost',*availability.UNVERIFIED):group[name]=[k for k in combined if k.startswith('f_'+name+'_')]
    combined=pd.concat([ds.frame,combined],axis=1)
    return combined,group,audit
def fingerprint_array(x):
    return hashlib.sha256(np.ascontiguousarray(x,dtype='<f8').tobytes()).hexdigest()

def fit(ds,frame,features,y,model):
    cfg=ds.cfg
    cal=validation.calendar(frame,features,ds.basic,cfg['train_days'],cfg['folds'],())
    out=np.full(len(frame),np.nan)
    details=[]
    native=ml.backends([model])
    for number in range(1,cfg['folds']+1):
        ds.run.tick()
        train,test,removed,pending=cal.split(number)
        train=learning._subset('filtered',cal,train)
        test=learning._subset('filtered',cal,test)
        seed=(protocol.SEED+number)%(2**31)
        cutoff=cal.days[cal.first[number-1]-1]
        require(not cal.witness.any() and np.isfinite(cal.y[train]).all() and (cal.end[train]<cutoff).all()
                and (cal.formula[train]>0).all() and (cal.formula[test]>0).all(),'訓練與預測日曆不同')
        data=ml.design(frame,cal,train,features,seed)
        require(np.isin(data.ids,train).all() and len(np.unique(data.ids))==len(data.ids),'樣本外的訓練資料')
        fit=ml.fit(model,data,cal.y[data.ids],native,seed)
        n,held,h=learning._score(frame,data,test,fit,out,cal.witness,ds.run.tick)
        require(n==len(test) and not held,'評估候選出現變動')
        details.append(dict(fold=number,train=len(data.ids),predictions=n,last_label=str(max(cal.end[data.ids])),
              price_cutoff=str(cutoff),first_forecast=str(cal.days[cal.first[number-1]]),purged=int(removed),
              incomplete=int(pending),seed=seed,model_digest=fit.details.get('model_sha256'),
              target_digest=fit.details['target_sha256'],training_rows=fingerprint_array(data.ids),scored_rows=h,used=data.columns))
    mask=(cal.fold>0)&cal.eligible&(cal.formula>0)
    require(np.array_equal(np.isfinite(out),mask) and not np.isinf(out).any(),'評估範圍與公式條件有變')
    return out,details

def model(ds,frame,groups,labels,spec):
    impl,blocks,y=spec
    new=[k for block in blocks for k in groups[block]]
    features=ds.base if 'reference' in blocks else [*ds.basic,*new]
    exploratory=any(k in availability.UNVERIFIED for k in blocks)
    availability.authorize(features,ds.base,{c for cols in groups.values() for c in cols},exploratory=exploratory)
    temp=frame
    if y!='original':
        outcome=labels['adaptive' if y=='hold' else y]
        temp=frame.assign(target=outcome['hold' if y=='hold' else 'target'],label_end=outcome['label_end'])
    require(temp.eligible.equals(frame.eligible) and temp.formula.equals(frame.formula),'新標籤影響了候選資格')
    out,folds=fit(ds,temp,features,y,impl)
    scored=(ds.scores.fold>0)&ds.frame.eligible&(ds.frame.formula>0)
    count=int(scored.sum())
    f=frame.loc[scored,new] if new else frame.loc[scored,ds.basic]
    effective=sorted({k for fold in folds for k in fold['used'] if k in new})
    row=dict(algorithm=impl,blocks=blocks,label=y,exploratory=exploratory,features=list(features),
             requested=len(features),score_rows=count,signal_hash=fingerprint_array(out),
             with_any=int(f.notna().any(axis=1).sum()),with_all=int(f.notna().all(axis=1).sum()),
             missing_all=int(f.isna().all(axis=1).sum()),lost_if_complete=int((~f.notna().all(axis=1)).sum()),
             coverage={k:float(f[k].notna().mean()) for k in f},effective=effective,
             folds=folds,used_folds=sum(any(k in row['used'] for k in new) for row in folds))
    return out,row
