"""Factorial development replay. No ranking, holdout admission or order routing."""
from collections import Counter
import gzip, json, math
import numpy as np
import pandas as pd
from ..alpha_lab import protocol
from ..phase11 import archive, experiments as ex, predict
from ..position_review import replay as reserved, design as position_design, rules
from . import material,bridge
from .boundary import registered,require,sha,latest,artifact

KIND='fusion_replay'
MODULES=['replay','material','reader','bridge']
CELLS={'A':(False,False),'B':(False,True),'C':(True,False),'D':(True,True)}
DESIGN=dict(arms=list(ex.ARMS),cases=ex.CASES,cells=CELLS,primary='strict/X/regime',currency='USD',
            frozen='A,B',retrained='C,D',repaired_risk='B,D',controls='A original all archived ledgers',
            unchanged=['membership','open','eligible','liquidity','cash','settlement','target','train_schedule'],
            supplemental_headroom=rules.RESERVE,headroom_arms=position_design.ARMS,
            headroom_hashes={m.__name__:sha(bridge.Path(m.__file__)) for m in (reserved,position_design,rules)},
            use=bridge.ACCESS,experiment='previously seen development only')
MEASURES='net gross drawdown cost_usd turnover_per_year verified_prefix_return verified_prefix_drawdown verified_days first_gap days invested_days mean_gross risk_compliant_days risk_verified_days target_risk_passes planned_active fills valid matched performance_usable unresolved max_audit_error forced_orders executed_cost_bps'.split()

def compact(stats):
    require(not stats['execution_authorized'] and stats['max_audit_error']<=1.e-4,'帳戶核對失敗')
    require((stats['net'] is not None)==stats['performance_usable'],'不可用績效')
    return {k:stats.get(k) for k in MEASURES}
def save(run,book,label):
    name=label.replace('/','_')+'.json.gz'
    payload=protocol.encode(book).encode()
    with (run.at/name).open('xb') as f:f.write(gzip.compress(payload,compresslevel=3,mtime=0))
    return name
def read(doc,name):
    return json.loads(gzip.decompress(artifact(doc,name).read_bytes()))
def flat_reason(prev,closing,fills):
    if not closing['valid']:return 'invalid_account'
    if closing['positions']:return 'invested'
    if prev is None:return 'initial_cash'
    t=prev.get('intended')
    if not t:return 'end_liquidation'
    if t['brake']=='regime_stop':
        return 'unknown_market' if prev['regime']=='unknown' else 'down_stress'
    if not t['cap']:return 'other_brake'
    if t['proposed_gross']>0:
        if any(f.get('side')=='buy' and not f['filled'] for f in fills):return 'unfilled_entry'
        return 'execution_or_corporate_event'
    if not (t['rebalance'] or t['refill']):return 'between_anchors'
    q=t['rejections']
    if q.get('unverified_risk'):return 'unverified_risk'
    if q.get('nonpositive'):return 'no_positive_signal'
    if q.get('no_eligible_position'):return 'no_candidate'
    return 'constraints'
def footprint(book):
    fills={}
    for x in book['orders']:fills.setdefault(x['day'],[]).append(x)
    out={}
    previous=None
    for t,h in zip(book['decisions'],book['daily'],strict=True):
        require(t['day']==h['day'] and bool(h['positions'])==t['invested'],'持倉或日期不同')
        choice=t.get('intended') or {}
        orders=fills.get(t['day'],[])
        out[t['day']]=dict(reason=flat_reason(previous,h,orders),held=t['invested'],regime=t['regime'],
          reason_day=previous['day'] if previous else None,rebalance=choice.get('rebalance',False),
          target=choice.get('proposed_gross'),decision=choice.get('reason'),brake=choice.get('brake'),
          buy_fills=sum(1 for a in orders if a['side']=='buy' and a['filled']>0),gross=t['gross'],
          valid=h['valid'],pnl=h['pnl'],fees=h['cost'],net=h['net'])
        previous=t
    return out
def attribution(bookmarks):
    old=bookmarks['A']
    records=[]
    for i,(day,x) in enumerate(old.items()):
        new=bookmarks['B'][day]
        next_day=list(old)[i+1] if i+1<len(old) else None
        opened=x['rebalance'] and x['regime']=='unknown' and new['regime'] not in ('unknown','down_stress')
        item={'day':day,'original_flat':not x['held'],'reopened':opened,'next_day':next_day}
        for label,daily in bookmarks.items():
            item.update({label+'_'+k:v for k,v in daily[day].items()})
            item[label+'_next_buys']=daily[next_day]['buy_fills'] if next_day else 0
        records.append(item)
    def total(k,items):
        return {'plan_days':sum((x[k+'_target'] or 0)>0 for x in items),
                'next_open_buy_days':sum(x[k+'_next_buys']>0 for x in items)}
    reopened=[r for r in records if r['reopened']]
    flat=[r for r in records if r['original_flat']]
    return records,dict(reopened=len(reopened),plan_and_fills={k:total(k,reopened) for k in bookmarks},
        prior_flat=len(flat),prior_flat_by_previous_decision=dict(Counter(t['A_reason'] for t in flat)),
        returned_to_hold={k:sum(r[k+'_held'] for r in flat) for k in bookmarks},
        changed_to_flat={k:sum(not r[k+'_held'] for r in records if not r['original_flat']) for k in bookmarks},
        decision_count=sum(x['rebalance'] for x in old.values()))
def same_or_missing(x,y):
    return (x is None and y is None) or (x is not None and y is not None and abs(x-y)<1.e-10)
def evaluate(key):
    previous=material.verified(key)
    settings=dict(DESIGN,feature_run=previous['id'],feature_hash=previous['signature'])
    with registered(key,KIND,settings,MODULES,16000) as run:
        ds=bridge.Dataset(run,previous)
        run.note(.20,'保持標籤、訓練日曆與股票池，重訓修正後市況輸入')
        scores,details,meta=predict.forecast(run.doc,ds.frame,ds.base,ds.basic,ds.corrected,run.tick,
                                               lambda s:run.note(.22,s))
        fixed=[k for k in ('A','C','D','U','V','fold') if meta['hashes'][k]==run.old['scores']['hashes'][k]]
        require(len(fixed)==6 and meta['timestamps_checked'] and meta['witnesses_read']==0,'控制組或樣本隔離不符')
        np.savez_compressed(run.at/'retrained.npz',columns=np.asarray(scores.columns.tolist(),dtype='U'),
                 matrix=scores.to_numpy(dtype='<f8'))
        trained=ds.asof(scores)
        books,trace,mark,verified={},[],{},0
        audits={}
        paths=0
        for ci,(case,(cal,pressure)) in enumerate(ex.CASES.items()):
            for ai,arm in enumerate(ex.ARMS):
                run.note(.25+.72*(ci+ai/len(ex.ARMS))/len(ex.CASES),f'逐日還原與四組配對 · {case} · {arm}')
                alias=case+'/'+arm
                method=arm.split('/')[0]
                cache={}
                for cell,(refit,new) in CELLS.items():
                    # A method whose prediction bytes are unchanged shares the same account on an identical tape.
                    key0=(new,refit and method not in fixed)
                    if key0 in cache:
                        books[alias+'/'+cell]=dict(cache[key0],reuse=True)
                        continue
                    pred=trained if refit else ds.frozen
                    states=ds.after if new else ds.before
                    book,stats=ds.run_book(arm,pred,states,case)
                    paths+=1
                    name=alias+'/'+cell
                    if cell=='A':
                        orig=archive.read(run.old,case+'_'+arm.replace('/','_'))
                        require(protocol.digest(orig)==protocol.digest(book) and protocol.digest(stats)==
                                protocol.digest(run.old['accounts'][case][arm]),'舊帳簿未能重現 '+alias)
                        verified+=1
                        del orig
                        filename=None
                    else:
                        filename=save(run,book,name)
                    books[name]=cache[key0]=dict(**compact(stats),cell=cell,trace=filename,
                                         decision_sha256=stats['decision_sha256'],reuse=False)
                    if alias==DESIGN['primary']:mark[cell]=footprint(book)
                    if cell=='D' and arm in position_design.ARMS:
                        data=(ds.days,states,ds.sectors,pred,ds.prices,ds.calendars[cal])
                        reserve_book,summary=reserved.guarded(arm,pressure,data,run.tick)
                        paths+=1
                        name=alias+'/H'
                        books[name]=dict(**compact(summary),cell='H',trace=save(run,reserve_book,name),
                                        decision_sha256=summary['decision_sha256'],reuse=False)
                        if alias==DESIGN['primary']:mark['H']=footprint(reserve_book)
                        del reserve_book
                    del book
                if arm.endswith(('/fixed','/buffer')):
                    for left,right in [('A','B'),('C','D')]:
                        require(same_or_missing(books[alias+'/'+left]['net'],books[alias+'/'+right]['net']),
                                '不使用風控的模型被外部條件改變')
        require(verified==len(ex.ARMS)*len(ex.CASES),'有缺失的重播')
        records,stats=attribution(mark)
        if key=='primary':
            require(stats['prior_flat']==803 and stats['decision_count']==101 and stats['reopened']==40,'原始核對變動')
        pd.DataFrame.from_records(records).to_csv(run.at/'attribution.csv',index=False,encoding='utf-8-sig')
        last=ds.raw['market']
        samples=last[last.scored]
        summary={'old_unknown':int(samples.original_regime.eq('unknown').sum()),'new_unknown':int(samples.regime.eq('unknown').sum()),
                'old_no_beta':int(samples.original_beta_count.eq(0).sum()),'new_no_beta':int(samples.beta_count.eq(0).sum())}
        return run.complete(dict(books=books,attribution=stats,history=summary,tape=ds.tape_hash,
              prior_verified=verified,computed_paths=paths,design_cells=len(books),scores=meta,verified_fixed=fixed),
              int(meta['trials']+len(books)+verified+len(records)+1))
if __name__=='__main__':
    import sys,runtime
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    for key in sys.argv[1:]:evaluate(key)
