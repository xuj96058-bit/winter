"""Counterfactual method trial on previously developed periods. No holdout or future session enters."""
from __future__ import annotations
from collections import Counter,defaultdict
from datetime import date
from itertools import product
import math
import numpy as np
import pandas as pd
from ..alpha_lab import protocol
from ..strategy_rsi import methods
from . import balanced,mission
from .boundary import registered,require,latest,artifact,fingerprint,sha
from pathlib import Path

KIND='fusion_learning'
MODULES=['learning',*balanced.MODULES]
# Same fixed forecasters in A/B. Disallow incompletely timestamped auxiliary data in both.
OPTIONS=('A','linear','ten','D','R','X','Y','financial','institutional','factors','context','liquidity','fee_target','momentum')
ORDER=('legacy','daily','primary')
SPEC=dict(candidates=OPTIONS,groups=['A','B'],arms_per_question=3,goal='positive and robust increment above identical price control',
    input='frozen non-overlapping 10-session ledgers, no new model training or orders',
    task='one half-year; remove positions carried across a boundary; first and last halves split by signal date with one excluded anchor',
    screen='min 2 complete observations on both sides, positive mean net, stressed advantage and leave-one-out; at least half wins',
    budget='three deterministic development trials each, same one later scored selection per group per task',
    policy='A fixed seeded priority, B adjusts only with earlier completed development trial causes',
    no_feedback='never pass later evaluation to planner, no modification after inspection; 1-sided sign-flip is descriptive',
    seed=protocol.SEED,control='price',later_minimum=3,real_independent=False,method_promotion=False,cloud_cost=0,
    reminder='the historical periods and hypotheses were previously examined, this cannot prove prospective improvement',
    implementation=sha(Path(methods.__file__)))
def timekey(r):
    day=r['day']
    return day[:4]+('-H2' if day[5:7]>='07' else '-H1')
def tasks(rows):
    blocks=defaultdict(list)
    for row in sorted(rows,key=lambda x:x['day']):
        if row['status']=='not_mature':continue
        blocks[timekey(row)].append(row)
    prev_end=''
    for name,bucket in sorted(blocks.items()):
        # Split by scheduled dates, never by successes.
        b=[r for r in bucket if r['day']>prev_end]
        mid=len(b)//2
        first=[r for r in b[:mid] if r['status']=='paired']
        last=[r for r in b[mid+1:] if r['status']=='paired']
        if len(first)<2 or len(last)<2:
            yield dict(name=name,status='insufficient',scheduled=len(bucket),train=len(first),test=len(last))
            continue
        require(first[0]['day']>prev_end and first[-1]['exit']<last[0]['day'] and
                all(a['exit']<=z['entry'] for a,z in zip(first+last,(first+last)[1:])),'跨期資料重疊')
        prev_end=last[-1]['exit']
        yield dict(name=name,status='available',train=first,test=last,scheduled=len(bucket))

def order_for(name):
    return sorted(OPTIONS,key=lambda k:protocol.digest([name,k,SPEC['seed']]))
def propose(name,memory,enabled):
    baseline=order_for(name)
    if not enabled:return baseline[:3]
    history=defaultdict(list)
    for task in memory:
        for sample in task['screen']:history[sample['method']].append(sample)
    if not history:return baseline[:3]
    # This rule is frozen before opening these task projections. No learned parameter is fed into a forecaster.
    rejected={k for k,tests in history.items() if sum(not t['pass'] for t in tests)>=2}
    prior=methods.priority({'rules':{'promising':[k for k,tests in history.items() if tests[-1]['pass']]}},['promising'])
    def value(k):
        previous=history.get(k,[])
        penalty=0 if not previous else 3 if not previous[-1]['pass'] else -1
        if k in rejected:penalty+=5
        return (penalty,0 if k in prior else 1,baseline.index(k))
    return sorted(baseline,key=value)[:3]
def score(method,records):
    by_name=Counter()
    base=[]
    gross=[]
    net=[]
    stress=[]
    for record in records:
        a=record['arms'][method]
        ref=record['arms']['price']
        require(a['exposure']==ref['exposure'],'資金與風險預算錯配')
        net.append(a['net']-ref['net'])
        stress.append(a['double']-ref['double'])
        gross.append(a['gross']-ref['gross'])
        base.append(a['net'])
        by_name.update(a['by_stock'])
        by_name.subtract(ref['by_stock'])
    n=len(net)
    require(n>=2 and abs(sum(by_name.values())-sum(net))<1.e-8,'配對歸因不符')
    deleted=(sum(net)-max([0.,*by_name.values()]))/n
    mu=math.fsum(net)/n
    paid=math.fsum(stress)/n
    if mu<=0:reason='cost' if sum(gross)>0 else 'no_prediction'
    elif paid<=0:reason='cost'
    elif deleted<=0:reason='concentration'
    elif 2*sum(v>0 for v in net)<n:reason='conditional'
    else:reason='pass'
    quality=mu-.25*float(np.std(net))-.5*max(0.,mu-deleted)
    return {'method':method,'status':reason,'pass':reason=='pass','utility':quality,'periods':n,
            'net':mu,'double':paid,'delete':deleted,'absolute':sum(base)/n}
def project(results):
    # Only development classification and family survive. Do not forward tests, effects or position details.
    return [dict(screen=[{k:r[k] for k in ('method','status','pass')} for r in t['screen']]) for t in results]
def simulate(blocks,enabled):
    history=[]
    for q in blocks:
        if q['status']!='available':continue
        memory=project(history)
        planned=propose(q['name'],memory if enabled else [],enabled)
        require(len(set(planned))==3 and set(planned)<=set(OPTIONS),'預算或方法不符')
        assignment=protocol.digest(dict(name=q['name'],arms=planned,implementation=SPEC['implementation'],
                  dev=[x['day'] for x in q['train']],test=[x['day'] for x in q['test']],seed=SPEC['seed']))
        observed=[score(k,q['train']) for k in planned]
        winner=max(observed,key=lambda r:(r['pass'],r['utility'],-planned.index(r['method'])))
        pending=dict(name=q['name'],planned=planned,assignment=assignment,screen=observed,
            winner=winner['method'],admitted=winner['pass'],from_day=q['train'][0]['day'],
            dev_until=q['train'][-1]['exit'],test_from=q['test'][0]['day'],test_until=q['test'][-1]['exit'],
            # Denied selections are still scored as diagnostics, not treated as promoted positions.
            audit=score(winner['method'],q['test']))
        history.append(pending)
    return history
def metrics(results):
    used=set()
    failures=set()
    repairs=0
    repeated=0
    rejected=0
    locations=[]
    eligible_trials=0
    for item in results:
        first_reject=None
        for i,row in enumerate(item['screen']):
            used.add(row['method'])
            if not row['pass']:
                if first_reject is None:first_reject=i+1
                rejected+=1
                hit=(row['method'],row['status'])
                repeated+=int(hit in failures)
                failures.add(hit)
            else:eligible_trials+=1
        if first_reject is not None:locations.append(first_reject)
    n=len(results)
    budget=3*n
    durable=sum(x['admitted'] and x['audit']['pass'] for x in results)
    return dict(tasks=n,trials=budget,observations=sum(s['periods'] for t in results for s in t['screen']),
       successful_dev=eligible_trials,budget_each=3,external_usd=0,distinct=len(used),novel=len(used)/budget,
       repeated=repeated,repeat_rate=repeated/budget,first_rejection=float(np.mean(locations)) if locations else None,
       rejections=rejected,mean_test_delta=math.fsum(s['audit']['net'] for s in results)/n,
       gated_test_delta=math.fsum(s['audit']['net'] if s['admitted'] else 0. for s in results)/n,
       admitted=sum(t['admitted'] for t in results),passed=durable,trials_per_robust=budget/durable if durable else None,
       rejections_per_trial=rejected/budget,positive=sum(t['audit']['net']>0 for t in results))
def results(blocks):
    a=simulate(blocks,False)
    b=simulate(blocks,True)
    require(a and a==simulate(blocks,False) and b==simulate(blocks,True),'方法對照無法重現')
    require(a[0]==b[0] and len(a)==len(b) and all(x['name']==y['name'] for x,y in zip(a,b)),'共同起點有變')
    x,y=metrics(a),metrics(b)
    require(x['observations']==y['observations'] and x['trials']==y['trials'],'資源不對稱')
    changed=[(l,r) for l,r in zip(a[1:],b[1:]) if l['winner']!=r['winner']]
    contrasts=np.array([r['audit']['net']-l['audit']['net'] for l,r in changed])
    flip=None
    if 0<len(contrasts)<=18:
        signs=np.asarray(list(product((-1,1),repeat=len(contrasts))),dtype='i1')
        flip=float(np.mean((signs@contrasts)>=contrasts.sum()-1.e-12))
    compare=dict(changed=len(changed),wins=int((contrasts>0).sum()),losses=int((contrasts<0).sum()),
       mean=float(contrasts.mean()) if len(contrasts) else None,descriptive_p=flip,
       task_win_rate=float((contrasts>0).mean()) if len(contrasts) else None,
       repeated_delta=y['repeat_rate']-x['repeat_rate'],novel_delta=y['novel']-x['novel'],
       screened_pass_delta=y['passed']-x['passed'],selection_delta=y['mean_test_delta']-x['mean_test_delta'])
    compare['development_support']=bool(len(changed)>=SPEC['later_minimum'] and
          compare['wins']>=len(changed)*2/3 and y['repeat_rate']<x['repeat_rate'] and y['passed']>=x['passed']
          and y['mean_test_delta']>x['mean_test_delta'] and flip is not None and flip<=.05)
    compare['promoted']=False
    return dict(A=x,B=y,comparison=compare),a,b
def evaluate():
    upstream={k:balanced.verified(k) for k in ORDER}
    design=dict(SPEC,sources={k:x['signature'] for k,x in upstream.items()})
    with registered('primary',KIND,design,MODULES,4000) as run:
        run.note(.14,'封存方法預算。只重讀三段已見開發實驗的衍生配對結果')
        source=[v for k in ORDER for v in balanced.records(upstream[k])]
        blocks=list(tasks(source))
        run.note(.30,'按半年分題，排除跨題持有與發現期、評估期之間的重疊')
        report,a,b=results(blocks)
        run.note(.65,'核實兩次重播、資源一致、第一題相同及記憶隔離')
        check=[{k:v for k,v in r.items() if k not in ('arms','blocked')} for r in source]
        details=dict(A=a,B=b,skipped=[q for q in blocks if q['status']!='available'],
                     dates=protocol.digest(check),prior_research_only=True)
        (run.at/'pairs.json').write_text(protocol.encode(details),encoding='utf8')
        table=[{'任務':l['name'],'末日':r['test_until'],'固定方法':l['winner'],'記憶方法':r['winner'],
                '固定後段 bp':round(l['audit']['net']*10000,2),'記憶後段 bp':round(r['audit']['net']*10000,2),
                '固定兩段均達標':l['admitted'] and l['audit']['pass'],'記憶兩段均達標':r['admitted'] and r['audit']['pass']}
               for l,r in zip(a,b)]
        pd.DataFrame(table).to_csv(run.at/'learning.csv',encoding='utf-8-sig',index=False)
        require(SPEC['implementation']==sha(Path(methods.__file__)),'方法版本不同')
        return run.complete(dict(result=report,public_rows=table,periods=details['skipped'],sources={k:d['id'] for k,d in upstream.items()},
            summary='只重播過往的開發期，兩組都使用同一套已凍結的預測。後段結果不回流選題，未啟用新方法。'),
            2*(report['A']['trials']+report['B']['trials'])+len(a)*4+8)
if __name__=='__main__':
    import runtime,sys
    from ..alpha_lab.worker import _offline
    sys.addaudithook(_offline)
    runtime.configure()
    evaluate()
