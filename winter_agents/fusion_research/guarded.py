"""A candidate revision of C. Test each switch against its actual base on closed blocks only."""
from __future__ import annotations
from statistics import median
import math
from ..alpha_lab import protocol
from . import method_trial as mt,diagnostic as dg
from .boundary import require
POLICY=dict(steps=['model against price under base','rule vs base holding that model','joint effect vs incumbent'],
        minimum='three past blocks for suspected weak decision, two for the other',
        acceptance='both base and double positive paired means, most recent block matched, positive utility in a majority, leave best utility out positive, no increase in average drawdown, no unresolved most recent result',
        component='model requires positive extra value on isolated dates after removal of best per period',
        score='median worst friction advantage minus half drawdown change, coverage penalty 0.03 times missing fraction',
        tie='stable model and policy order. Retain baseline if no challenger survives.',
        compare='one precommitted action, supplied the same past scores and dates as all other selectors',
        counts='new chronological blocks from the same historical development set, no new validation evidence')
def check(history,action,base,minimum):
    pairs=[(d['cash'][action],d['cash'][base]) for d in history]
    if not pairs:return dict(accept=False,reason='few',n=0)
    valid=[(a,b) for a,b in pairs if all(z[k] is not None for z in (a,b) for k in ('net','double','drawdown'))]
    n=len(valid)
    if n<minimum:return dict(accept=False,reason='few',n=n)
    if not all(z[k] is not None for z in pairs[-1] for k in ('net','double','drawdown')):
        return dict(accept=False,reason='gap',n=n)
    delta=lambda k:[a[k]-b[k] for a,b in valid]
    net,stress,risk=delta('net'),delta('double'),delta('drawdown')
    utility=[min(a,b)-.5*c for a,b,c in zip(net,stress,risk)]
    scores=median(utility)-.03*(1-n/len(pairs))
    win=sum(v>1e-12 for v in utility)
    less=dg.mean(sorted(utility)[:-1])
    tests=dict(positive=dg.plus(dg.mean(net)),pressure=dg.plus(dg.mean(stress)),risk=dg.mean(risk)<=0,
       wins=win>n/2,without_peak=dg.plus(less),utility=scores>0)
    return dict(accept=all(tests.values()),reason=','.join(k for k,v in tests.items() if not v) or 'supported',
       n=n,score=scores,wins=win,net=dg.mean(net),double=dg.mean(stress),risk=dg.mean(risk),without_peak=less)
def choose(history,models,begin,weak):
    require(weak in ('model','policy') and models[0]=='price','未知的研究修正方案')
    original=mt.choose(history,models,begin)
    selected='price'
    investigations={}
    first,second=(3,2) if weak=='model' else (2,3)
    base=mt.key('price','base')
    candidates={}
    for name in models[1:]:
        action=mt.key(name,'base')
        detail=check(history,action,base,first)
        detail['signal']=mt.stock_grade(history,name)
        if detail['accept'] and detail['signal']>0:candidates[name]=detail['score']
        investigations[action]=detail
    if candidates:selected=mt.best(candidates,'price')
    candidate=mt.key(selected,'base')
    rule_set={}
    for rule in mt.POLICIES[1:]:
        k=mt.key(selected,rule)
        detail=check(history,k,candidate,second)
        if detail['accept']:
            if selected!='price':
                detail['joint']=check(history,k,base,3)
                if detail['joint']['accept']:rule_set[k]=detail['score']
            else:rule_set[k]=detail['score']
        investigations[k]=detail
    revised=mt.best(rule_set,candidate)
    return dict(before=original,revised=revised,diagnosis=weak,evidence=investigations,cutoff=history[-1]['end'],
                source=protocol.digest(history),begin=begin)
def outcome(plan,block):
    require(plan['begin']==block['begin']>plan['cutoff'],'違反先選擇後結算')
    methods={**plan['before']['selected'],'revised':plan['revised']}
    return dict(begin=block['begin'],end=block['end'],through=plan['cutoff'],proof=protocol.digest(plan),
       actions={a:dict(pair=k,**block['cash'][k],paused=k in plan['before']['paused']) for a,k in methods.items()})
def grade(trials):
    require(2<=len(trials)<=16 and all(t['through']<t['begin'] for t in trials),'不可超出事前比較範圍')
    controls={}
    for ref in mt.VIEWS:
        pairs=[(t['actions']['revised'],t['actions'][ref]) for t in trials]
        def changes(key):
            return [a[key]-b[key] for a,b in pairs if None not in (a[key],b[key])]
        gain=changes('net')
        friction=changes('double')
        risk=changes('drawdown')
        raw=mt.sign_flip(gain)
        correction=min(1.,raw*len(mt.VIEWS)) if raw is not None else None
        wins=sum(x>1.e-12 for x in gain)
        support=(len(pairs)==len(gain)==len(friction)==len(risk) and correction is not None and correction<=.05
          and dg.plus(dg.mean(gain)) and dg.plus(dg.mean(friction)) and dg.mean(risk)<=0 and
          wins>len(pairs)/2 and dg.plus(dg.mean(sorted(gain)[:-1])))
        controls[ref]=dict(complete=len(gain),stress_pairs=len(friction),total=len(trials),net=dg.mean(gain),
            double=dg.mean(friction),drawdown=dg.mean(risk),exposure=dg.mean(changes('exposure')),
            turnover=dg.mean(changes('turnover')),fee=dg.mean(changes('fee')),wins=wins,losses=sum(x< -1e-12 for x in gain),
            minus_best=dg.mean(sorted(gain)[:-1]),raw_p=raw,adjusted_p=correction,
            changed=sum(a['pair']!=b['pair'] for a,b in pairs),support=support)
    return controls
