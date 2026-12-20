"""Chronological method comparisons. The chooser receives closed past blocks only."""
from __future__ import annotations
import math, statistics as st,itertools
from ..alpha_lab import protocol
from .boundary import require
from . import diagnostic as diag,execution_lab as ex

POLICIES=tuple(k for k in ex.VARIANTS if k not in ('double','thin'))
VIEWS=('fixed','A','B','last','C','blind')
TITLE={'fixed':'固定價格模型','A':'只換預測模型','B':'只換交易規則','last':'按上一期帳戶回報選擇',
    'C':'同看模型、交易和失敗記憶','blind':'固定種子盲選'}
SPEC=dict(version='past-only-1',controls=TITLE,base='price/base',past='growing prefix of completed blocks; no overlaps',
          participation='one precommitted action for each chooser per block, identical observed historical menu, first block calibration only',
          components='A positive mean paired delta after removing best isolated date. B resilient execution on price. Last prior net only.',
          C='robust net + stock selection. Median of smaller(base,double) minus 1/2 drawdown, 1/4 dispersion and .03 per missing fraction, plus 2x clipped isolated evidence. Pause recent incomplete path or repeated losses only on that combination when alternatives exist.',
          blind='stable hash seed winter-ab-1, independent of outcomes',seed='winter-ab-1',policies=POLICIES,
          primary_test='C minus fixed and vs A/B/last/blind, same observed block only, no truncation or imputed zeros. Familywise adjustment by number of controls.',
          proof='all endpoints complete, mean delta >0 including doubled fee, majority of wins, no worse mean drawdown and adjusted sign flip p<=.05 against all controls. Historical diagnostics only.',
          statistical_limit='few serially dependent years. Exact sign randomisation is a sensitivity conditional on sign symmetry, not independent proof.')
def key(model,policy):
    return model+'/'+policy
def menu(models):
    return [key(m,p) for m in models for p in POLICIES]
def gap(a,b):
    return None if a is None or b is None else a-b
def summarize_signal(gaps):
    seq=[x for x in gaps if x is not None]
    rest=sorted(seq)[:-1]
    return dict(valid=len(seq),attempted=len(gaps),mean=diag.mean(seq),minus_best=diag.mean(rest),
                positive=sum(x>0 for x in seq),negative=sum(x<0 for x in seq))
def stock_grade(rows,model):
    if model=='price':return 0.
    vals=[row['signals'][model]['minus_best'] for row in rows if row['signals'][model]['valid']>=5]
    good=diag.mean(x for x in vals if x is not None)
    return max(-.005,min(.005,good)) if good is not None else -.005
def robust(history,pair):
    outcomes=[row['cash'][pair] for row in history]
    scores=[min(r['net'],r['double'])-.5*r['drawdown'] for r in outcomes if r['net'] is not None and r['double'] is not None]
    if not scores:return None
    return st.median(scores)-.25*st.pstdev(scores)-.03*(1-len(scores)/len(outcomes))
def hold(rows,action):
    past=[row['cash'][action] for row in rows]
    if past[-1]['net'] is None or past[-1]['double'] is None:return 'gap'
    if len(past)>=2 and all(r['net'] is not None and r['net']<0 for r in past[-2:]):return 'loss'
    return ''
def best(values,default):
    finite=[z for z in values if values[z] is not None and math.isfinite(values[z])]
    return max(finite,key=values.get) if finite else default
def choose(history,models,begin):
    require(history and all(a['end']<b['begin'] for a,b in zip(history,history[1:])) and history[-1]['end']<begin,
            '選題只准讀取已結束、互不重疊的時段')
    choices=menu(models)
    require(models[0]=='price' and len(set(choices))==len(choices) and
        all(set(r['cash'])==set(choices) and set(r['signals'])==set(models) for r in history),'對照組範圍不符')
    base=key('price','base')
    grades={k:stock_grade(history,k) for k in models}
    execution={k:robust(history,k) for k in choices}
    pauses={k:hold(history,k) for k in choices if hold(history,k)}
    combined={k:execution[k]+2*grades[k.split('/')[0]] for k in choices if execution[k] is not None and k not in pauses}
    selected={'fixed':base,'A':key(best(grades,'price'),'base'),
        'B':best({k:v for k,v in execution.items() if k.startswith('price/')},base),
        'last':best({k:r['net'] for k,r in history[-1]['cash'].items()},base),
        'C':best(combined,base),
        'blind':min(choices,key=lambda k:protocol.digest([SPEC['seed'],begin,k]))}
    return dict(begin=begin,through=history[-1]['end'],past=len(history),source=protocol.digest(history),
                selected=selected,grades=grades,execution=execution,paused=pauses,combined=combined,defaulted=not combined)
def readout(base,double):
    return dict(net=base['net'],double=double['net'],drawdown=base['drawdown'],fee=base['fee'],
                exposure=base['exposure'],turnover=base['turnover'],first_gap=base['first_gap'],stress_gap=double['first_gap'])
def observe(report,block,history):
    plan=report['plan']
    require(report['signature']==protocol.digest(plan) and plan['source']==protocol.digest(history)
        and plan['through']<block['begin']==plan['begin'] and set(plan['selected'])==set(VIEWS),'決策或後續樣本有變')
    actions={}
    for mode,k in plan['selected'].items():
        score=block['signals'][k.split('/')[0]]
        actions[mode]=dict(pair=k,**block['cash'][k],increment=score['mean'],repeated=plan['paused'].get(k,''))
    return dict(begin=block['begin'],end=block['end'],through=plan['through'],precommit=report['signature'],actions=actions)
def sign_flip(vals):
    if len(vals)<2 or len(vals)>16:return None
    t=abs(math.fsum(vals))-1e-14
    return sum(abs(math.fsum(s*x for s,x in zip(signs,vals)))>=t for signs in itertools.product((-1,1),repeat=len(vals)))/(2**len(vals))
def contrasts(trials):
    require(len(trials)>0 and all(t['through']<t['begin'] for t in trials),'缺少嚴格滾動比較')
    answers={}
    for view in VIEWS:
        if view=='C':continue
        pairs=[(t['actions']['C'],t['actions'][view]) for t in trials]
        def delta(k):
            return [a[k]-b[k] for a,b in pairs if a[k] is not None and b[k] is not None]
        dif=delta('net')
        stress=delta('double')
        risk=delta('drawdown')
        p=sign_flip(dif)
        adj=min(1.,p*(len(VIEWS)-1)) if p is not None else None
        full=(len(trials)==len(dif)==len(stress)==len(risk))
        win=sum(x>1e-12 for x in dif)
        answers[view]=dict(scheduled=len(trials),common=len(dif),common_stress=len(stress),
            same_choice=sum(a['pair']==b['pair'] for a,b in pairs),wins=win,losses=sum(x< -1e-12 for x in dif),
            net=diag.mean(dif),double=diag.mean(stress),drawdown=diag.mean(risk),exposure=diag.mean(delta('exposure')),
            fee=diag.mean(delta('fee')),increment=diag.mean(delta('increment')),worst=min(dif,default=None),
            minus_best=diag.mean(sorted(dif)[:-1]),raw_p=p,adjusted_p=adj,
            support=bool(full and diag.plus(diag.mean(dif)) and diag.plus(diag.mean(stress)) and
                 win>len(dif)/2 and diag.mean(risk)<=0 and adj is not None and adj<=.05))
    methods={}
    for mode in VIEWS:
        actions=[t['actions'][mode] for t in trials]
        multiple={k:diag.mean(z[k] for z in actions) for k in ('net','drawdown','double','fee','exposure','turnover','increment')}
        methods[mode]=dict(attempts=len(actions),complete=sum(z['net'] is not None for z in actions),
           repeats=sum(bool(z['repeated']) for z in actions),profitable=sum(diag.plus(z['net']) for z in actions),
           robust=sum(diag.plus(z['net']) and diag.plus(z['double']) for z in actions),
           unique=len(set(z['pair'] for z in actions)),**multiple)
    return dict(contrasts=answers,methods=methods,all_supported=all(r['support'] for r in answers.values()),
                selection_permitted=False,development_only=True)
