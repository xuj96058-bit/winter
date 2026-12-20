"""Immutable Phase 12 addendum. Quarantine stale positions after an account stops verifying."""
from __future__ import annotations
from collections import Counter
import json
import pandas as pd
from . import intraday,replay,material
from .boundary import registered,require,latest,artifact,sha,fingerprint
from ..phase11 import archive
from ..alpha_lab import registry,protocol

KIND='fusion_reconciliation'
MODULES=['reconcile','intraday',*replay.MODULES]
DESIGN=dict(cases=['strict','conditional','double','thin'],methods=['A','B','C','D','H'],
    valid='both decision close and actual next opening must be verified',
    attribution='immediate cause from previous close; also track last binding restriction until new opportunity',
    intraday='old report may lack the single subsequently introduced overnight_breaches counter, require exact hash after zero extension')
def effective(foot):
    result={}
    last=None
    for day,record in foot.items():
        code=record['reason']
        if not record['valid']:code='invalid_account'
        if code=='between_anchors':
            code='wait_after_'+(last or 'unknown')
        elif code!='invested':
            last=code
        else:last=None
        result[day]=code
    return result

def compare(original,current):
    require(list(original)==list(current),'重播決策日曆不符')
    d=list(original)
    names=['raw_reopenings','eligible_decisions','invalid_decisions','planned_days','verified_next_days',
           'next_day_filled','returned_to_hold','became_cash','unverified_flat_days','unverified_invested_days','held_days']
    sums=dict.fromkeys(names,0)
    rows=[]
    cause=effective(original)
    chain=Counter()
    for i,day in enumerate(d):
        before,after=original[day],current[day]
        right=d[i+1] if i+1<len(d) else None
        valid=bool(before['valid'] and after['valid'])
        was_flat=bool(before['valid'] and not before['held'])
        if was_flat:chain[cause[day]]+=1
        if valid:
            sums['held_days']+=int(after['held'])
            sums['returned_to_hold']+=int(was_flat and after['held'])
            sums['became_cash']+=int(before['held'] and not after['held'])
        elif before['valid']:sums['unverified_flat_days' if was_flat else 'unverified_invested_days']+=1
        reopened=before['rebalance'] and before['regime']=='unknown' and after.get('repaired') not in (None,'unknown','down_stress')
        if reopened:
            sums['raw_reopenings']+=1
            sums['eligible_decisions' if valid else 'invalid_decisions']+=1
            sums['planned_days']+=int(valid and (after['target'] or 0.)>0)
            if valid and right and current[right]['valid'] and original[right]['valid']:
                sums['verified_next_days']+=1
                sums['next_day_filled']+=int(current[right]['buy_fills']>0)
        rows.append(dict(day=day,original_flat=was_flat,reopened=bool(reopened),old_valid=before['valid'],
            both_valid=valid,old_cause=before['reason'] if was_flat else None,old_chain=cause[day] if was_flat else None,
            regime=after.get('repaired'),current_cause=after['reason'] if valid else 'unverified',
            planned_gross=after['target'] if valid else None,next_day=right,
            buy_fills_next=current[right]['buy_fills'] if valid and right and current[right]['valid'] else None,
            held=after['held'] if valid else None,old_held=before['held'] if before['valid'] else None,
            gross=after['gross'] if valid else None,net=after['net'] if valid else None))
    return rows,dict(sums,flat_chain=dict(chain))
def review_daily(d,case):
    result=[]
    report={}
    orig=registry.read(d['source'])
    f={k:replay.footprint(archive.read(orig,case+'_X_regime') if k=='A' else
       replay.read(d,d['books'][case+'/X/regime/'+k]['trace'])) for k in DESIGN['methods']}
    for k,record in f.items():
        for day,r in record.items():r['repaired']=f['D'][day]['regime']
        rows,sums=compare(f['A'],record)
        s=d['books'][case+'/X/regime/'+k]
        sums.update(first_gap=s['first_gap'],valid_days=s['verified_days'],account_invested=s['invested_days'],
                    full_performance=s['performance_usable'],verified_net=s['net'])
        require(sums['raw_reopenings']==d['attribution']['reopened'],'市況重啟天數錯誤')
        result.extend(dict(case=case,cell=k,**r) for r in rows)
        report[k]=sums
    return result,report
def review_minute(study):
    docs={k:intraday.training_receipt(k) for k in intraday.RUNS}
    counters=Counter()
    audit=[]
    for row in study['studies']:
        detail=dict(task=row['run'],version=row['version'],status=row['state'])
        if not row['outcomes']:
            counters['no_program']+=1
            audit.append(detail)
            continue
        d=docs[row['run']]
        old=json.loads(intraday.journal.read_file(d,'train-v'+str(row['version'])+'.json'))
        require(intraday.digest(old)==row['original_hash'],'五分鐘歷史資料不同')
        new=row['outcomes']['unchanged']['hash']
        require(row['trades_match'] and row['curve_match'] and row['behavior_match'],'現金曲線、成交或行為改變')
        if row['state']=='engine_difference':
            require('overnight_breaches' not in old['metrics'],'舊指標有出入')
            old['metrics']['overnight_breaches']=0
            detail.update(status='schema_only')
        require(intraday.digest(old)==new,'未能逐欄重現')
        counters[detail['status']]+=1
        detail.update(signal=True,curve=True,trades=True,common_metrics=True)
        audit.append(detail)
    return dict(counts=dict(counters),records=audit)
def calculate(key):
    minute=latest(intraday.KIND,'primary') if key=='primary' else None
    d=latest(replay.KIND,key)
    require(d['code']==fingerprint(replay.MODULES),'重播版本有變')
    with registered(key,KIND,dict(DESIGN,replay=d['signature'],minute=minute['signature'] if minute else None),MODULES,9000) as run:
        traces=[]
        details={}
        table=[]
        for i,case in enumerate(DESIGN['cases']):
            run.note(.1+.18*i,'剔除帳戶未核實後的凍結記錄 · '+case)
            rows,rec=review_daily(d,case)
            traces+=rows
            details[case]=rec
            for k,v in rec.items():
                table.append({'交收及成本':case,'組別':k,'有效日':v['valid_days'],'可核對的重開決策':v['eligible_decisions'],
                        '重開後有計劃':v['planned_days'],'次日買到':v['next_day_filled'],
                        '原空倉改持有':v['returned_to_hold'],'失去核實的原空倉日':v['unverified_flat_days']})
        pd.DataFrame(traces).to_csv(run.at/'anchors.csv.gz',index=False,encoding='utf-8-sig',compression={'method':'gzip','mtime':0})
        gap=review_minute(minute) if minute else {}
        return run.complete(dict(replay=d['id'],daily=details,intraday=gap,public_rows=table,
            summary='只列可核實的開發日。資格重開以原規則市況未知而修復後允許持有為準。'),len(table)+len(d['config'])+len(gap.get('records',[])))
if __name__=='__main__':
    import sys,runtime
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    for key in sys.argv[1:]:calculate(key)
