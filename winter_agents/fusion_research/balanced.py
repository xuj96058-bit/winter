"""One opportunity set, one disclosed budget and one common realised calendar for all arms."""
from __future__ import annotations
from collections import Counter
import gzip,json,math
import numpy as np
import pandas as pd
from . import models,modeling,bridge,material,comparison,targets
from .boundary import registered,require,artifact,latest,fingerprint
from ..alpha_lab import protocol
from ..phase11 import portfolio_risk as risk

KIND='fusion_balanced'
MODULES=['balanced',*models.MODULES]
ARMS=('A','price','linear','ten','D','R','X','Y','financial','institutional','factors','context','liquidity',
      'fee_target','rates','macro','volatility','industry','earnings','analysts','combined','short_volume','momentum','lottery')
CLEAN=tuple(x for x in ARMS if x not in ('earnings','analysts','industry','short_volume','rates','macro','volatility','combined'))
TITLES={**modeling.LABELS,'momentum':'二十日動量','lottery':'預定種子等權抽樣'}
DESIGN=dict(arms=ARMS,seed=protocol.SEED,clean=CLEAN,shared='one weight per anchor, every arm including controls',
    formula_filter=True,baseline='price',timing='buy each scheduled close signal on following open; liquidate ten sessions later',
    extra_benchmarks=['equal-dollar seeded subset','momentum','formula','cash'],positive_filter=False,
    controls='all price, liquidity, realised marks, risk, out-of-time folds and fees as Phase 13',
    ignored='hold/replacement forecasts are not stock entry comparators',
    outcomes='all-or-none full marks and capacity, after selection; no survivors substituted',
    status='hypothetical repeated round-trips, not the full portfolio ledger')
def verified(key):
    d=latest(KIND,key)
    require(d['code']==fingerprint(MODULES) and d['same_exposure'],'共同預算版本錯誤')
    return d
def records(doc):
    raw=gzip.decompress(artifact(doc,'balanced.jsonl.gz').read_bytes())
    return [json.loads(line) for line in raw.splitlines()]
def choose(names,k,mask,rank,day,seed=protocol.SEED):
    ids=np.flatnonzero(mask)
    if rank is None:
        rng=np.random.default_rng(int(protocol.digest([day,seed,'lottery'])[:16],16))
        ids=rng.choice(ids,k,replace=False)
    else:ids=comparison.order(rank,ids,k)
    require(len(ids)==k and len(np.unique(ids))==k and (mask[ids]).all(),'篩選前候選不同')
    return ids
def run_equal(ds,forecasts,labels):
    cal=comparison.Calendar(ds,labels)
    grid={k:forecasts[k].to_numpy(float).reshape(cal.shape) for k in ARMS if k in forecasts}
    grid['momentum']=ds.frame.f_mom20.to_numpy(float).reshape(cal.shape)
    require(set(grid)==set(ARMS)-{'lottery'},'預測組不完整')
    tick=ds.run.tick
    rows=[]
    for state in cal.context:
        tick()
        i,day=state['index'],state['day']
        v,b=state['vol'],state['beta']
        ok=np.isfinite(grid['A'][i])&(grid['A'][i]>0)&state['ready']
        common=ok&np.isfinite(v)&np.isfinite(b)&(v>0.)
        for values in grid.values():common &= np.isfinite(values[i])
        eligible=int(common.sum())
        item={'day':day,'regime':state['regime'],'candidates':int(ok.sum()),'eligible':eligible,
             'arms':{},'status':'not_mature' if i+11>=cal.shape[0] else 'few_eligible'}
        rows.append(item)
        if i+11>=cal.shape[0] or eligible<comparison.DESIGN['min_stocks']:continue
        k=min(comparison.DESIGN['slots'],eligible//2)
        rank={m:(None if m=='lottery' else grid[m][i]) for m in ARMS}
        chosen={m:choose(cal.names,k,common,values,day) for m,values in rank.items()}
        w=min(min(comparison.match_budget(ids,ids,v,b),risk.VOL_LIMIT/risk.SLOTS/float(v[ids].max())) for ids in chosen.values())
        require(w>0 and w*k<=.8+1.e-10,'共同倉位錯誤')
        item.update(status='unconfirmed',weight=w,exposure=w*k,slots=k,
                    entry=cal.days[i+1-cal.offset],exit=cal.days[i+11-cal.offset],
                    signal_set=protocol.digest(cal.names[common].tolist()),
                    choice_set=protocol.digest({m:cal.names[ids].tolist() for m,ids in chosen.items()}))
        pending={}
        for m,ids in chosen.items():
            result=comparison.pnl(state,ids,w)
            if result is None:
                pending[m]='missing_exit_or_capacity'
                continue
            gross,charge=result
            net=gross-charge
            stock=dict(zip(cal.names[ids].tolist(),net.tolist()))
            beta=float(w*b[ids].sum())
            vol=float(w*v[ids].sum())
            require(abs(beta)<=risk.BETA_LIMIT+1.e-9 and vol<=risk.VOL_LIMIT+1.e-9 and
                    np.max(v[ids]*w)<=risk.VOL_LIMIT/risk.SLOTS+1.e-9 and len(stock)==k,'共同風險或名額不同')
            item['arms'][m]=dict(net=float(net.sum()),gross=float(gross.sum()),cost=float(charge.sum()),
                   double=float(net.sum()-charge.sum()),beta=beta,vol=vol,by_stock=stock,exposure=w*k)
        if pending:
            item.update(blocked=pending,arms={})
            continue
        require(len(item['arms'])==len(ARMS),'配對帳簿缺失')
        item['status']='paired'
    return rows

def stats(records,key,baseline='price'):
    rows=[]
    for item in records:
        if item['status']!='paired':continue
        model,b=item['arms'][key],item['arms'][baseline]
        require(item['exposure']==model['exposure']==b['exposure'],'配對倉位不同')
        shares=Counter(model['by_stock'])
        shares.subtract(b['by_stock'])
        gap=model['net']-b['net']
        require(abs(sum(shares.values())-gap)<1.e-10,'貢獻不符')
        rows.append(dict(day=item['day'],year=item['day'][:4],regime=item['regime'],status='paired',
            contribution=shares,delta=gap,double_delta=model['double']-b['double'],raw_delta=model['gross']-b['gross'],
            exposure=item['exposure'],common=item['eligible'],labeled=item['eligible'],model_beta=model['beta'],
            base_beta=b['beta'],model_vol_bound=model['vol'],base_vol_bound=b['vol']))
    result=comparison.summarise(rows)
    result.pop('ic');result.pop('neutral')
    result['net_mean']=comparison.mean(r['arms'][key]['net'] for r in records if r['status']=='paired')
    result['gross_mean']=comparison.mean(r['arms'][key]['gross'] for r in records if r['status']=='paired')
    return result
def evaluate(key):
    base=models.verified(key)
    source=material.verified(key)
    with registered(key,KIND,dict(DESIGN,predictions=base['signature'],material=source['signature']),MODULES,12000) as run:
        ds=bridge.Dataset(run,source)
        require(ds.tape_hash==base['tape'],'執行資料不同')
        run.note(.21,'復核每段的實際開盤及成本一致性')
        labels,audit=targets.calculate(ds)
        require(audit==base['target_audit'],'標籤不同')
        forecasts=models.vectors(base)
        run.note(.32,'每個調倉日重建相同候選池、總倉位及風險上限')
        rows=run_equal(ds,forecasts,labels)
        valid=[r for r in rows if r['status']=='paired']
        require(valid and all(a['exit']<=b['entry'] and a['day']<a['entry']<a['exit'] for a,b in zip(valid,valid[1:])),
                '持有區間錯誤')
        trace=run.at/'balanced.jsonl.gz'
        with gzip.GzipFile(filename=str(trace),mode='xb',compresslevel=4,mtime=0) as f:
            for row in rows:f.write(protocol.encode(row).encode()+b'\n')
        run.note(.62,'核對每期費後差異、成本倍增、剔除最大個股及年度拆解')
        pairs={k:stats(rows,k) for k in ARMS}
        references={k:{m:stats(rows,k,m)['average_delta'] for m in ('A','lottery','momentum')} for k in ARMS}
        shared={r['dates_hash'] for r in pairs.values()}
        require(len(shared)==1,'評估日期不同')
        table=[]
        for k,r in pairs.items():
            table.append({'方法':TITLES[k],'期間數':r['pairs'],'相對價格 bp':models.metric_text(r['average_delta'],1.e4),
              '雙倍摩擦 bp':models.metric_text(r['stress_delta'],1.e4),'相對動量 bp':models.metric_text(references[k]['momentum'],1.e4),
              '剔除單股後最低 bp':models.metric_text(r['min_deleted'],1.e4),'勝出年份':r['positive_years']})
        return run.complete(dict(pairs=pairs,comparisons=references,public_rows=table,same_exposure=True,
               statuses=dict(Counter(r['status'] for r in rows)),dates_hash=next(iter(shared)),common=len(valid),
               source_models=base['id'],tape=ds.tape_hash,
               summary='每期以同一筆名義倉位預留成本。所有方法使用同一批日期。為選股拆解，不能把各期差異視作可成交的累計收益。'),
               len(rows)*len(ARMS)+len(references)*4+1)
if __name__=='__main__':
    import runtime,sys
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    for k in sys.argv[1:]:evaluate(k)
